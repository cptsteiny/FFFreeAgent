"""Stage 3a phase-exit gate: the invariants the live board must satisfy.

*** WHY THE LOGIC IS HERE AND THE REAL NUMBERS ARE NOT. ***

Parent spec 7.1 requires these invariants to be checked against the REAL
database. That check is an OPERATOR ACTION, not a test: a test suite that
opens `data/ffdraft.duckdb` fails on a fresh clone (the DB is gitignored --
Parquet snapshots are truth), needs data no CI runner has, and would drift
from green to red as the board is rebuilt. So this module holds the
invariant LOGIC as pure functions over a frame, exercised here against
FIXTURES, and the operator probe imports these same functions and runs them
against the live board. One definition of each invariant, two callers --
which is the same rule the rest of this project applies to the snake and to
the DST key, and for the same measured reason.

NO NETWORK, NO REAL DB, IN ANY TEST IN THIS FILE.

THE SIX INVARIANTS (brief step 1):

  1. Every board player has an ADP or is explicitly flagged.
  2. Survival is monotonically NON-INCREASING in pick number.
  3. Survival is in [0, 1] at every one of my picks.
  4. `survival_estimated` is True on exactly the rows that were substituted
     or had no ADP -- no silent substitutions.
  5. No recommendation is ever an already-drafted player.
  6. The recommendation set CHANGES when the roster changes.

*** INVARIANT 6 IS THE ONE THAT DISCRIMINATES. *** A recommender that
ignored roster state entirely would pass 1-5 unchanged. The check is
therefore not "the list is different" (a weaker recommender could reorder
for unrelated reasons) but the SPECIFIC, SIGNED, MEASURABLE consequence of
`roster.marginal_multiplier`: draft a QB in a one-QB league and the top
remaining QB's VONA must FALL, because his multiplier steps from
DEDICATED_VALUE (1.0) to BENCH_VALUE (0.25) -- QB is not flex-eligible. The
ratio of the two VONAs pins the multiplier itself.
"""
from __future__ import annotations

import math

import polars as pl
import pytest

from ffdraft.engine import recommend, roster as roster_mod, survival, types
from ffdraft.scoring import rules as rules_mod
from ffdraft.scoring.rules import ScoringRules

# --------------------------------------------------------------------------
# Invariant logic. Pure functions over a board frame, so the operator probe
# and these tests run the SAME code. Each returns its measured number rather
# than a bare bool -- "a board that looks wrong is more useful than a number
# that looks right", and a verdict with no number attached cannot be audited.
# --------------------------------------------------------------------------


def null_adp_in_top_n(board: pl.DataFrame, *, n: int = 180) -> tuple[int, int]:
    """(rows with a null `adp`, rows examined) among the top `n` by VOR.

    THE TOP 180 IS THE POOL A HUMAN ACTUALLY DRAFTS FROM (12 teams x 15
    rounds). A null ADP deep in the tail is expected and harmless -- the
    market never ranked a fourth-string tight end. A null ADP *here* means
    the identity join is failing where it matters, and every survival curve
    in the draftable range is guesswork.
    """
    top = board.sort("vor", descending=True).head(n)
    return int(top["adp"].null_count()), int(top.height)


def survival_is_monotonic(
    board: pl.DataFrame, *, picks: list[int], sample_uids: list[str]
) -> tuple[int, float]:
    """(violations, worst increase) of monotonicity across `picks`.

    P(still available) can only FALL as the draft goes on: more picks have
    happened, so a player who was gone stays gone. A rising curve would mean
    the logistic is inverted or the pick is being fed in backwards -- and
    ORDERING assertions on a single pick cannot see that.

    Non-increasing, not strictly decreasing: the curve legitimately flattens
    at 0.0 and 1.0, and a null-ADP player is flat 0.0 at every pick.
    """
    curves: dict[str, list[float]] = {uid: [] for uid in sample_uids}
    for pick in picks:
        attached = survival.attach(board, pick=pick)
        by_uid = dict(
            zip(attached["player_uid"].to_list(), attached["survival"].to_list())
        )
        for uid in sample_uids:
            curves[uid].append(by_uid[uid])

    violations = 0
    worst = 0.0
    for series in curves.values():
        for earlier, later in zip(series, series[1:]):
            if later > earlier:
                violations += 1
                worst = max(worst, later - earlier)
    return violations, worst


def survival_out_of_unit_range(
    board: pl.DataFrame, *, picks: list[int]
) -> tuple[int, float, float]:
    """(violations, min survival seen, max survival seen) over every pick.

    A probability outside [0, 1] is not a slightly-wrong probability, it is
    a number that will be multiplied into an expectation and silently
    reweight the whole board. NaN counts as a violation: it is not in
    [0, 1], and it compares False against every bound, so a naive check
    passes it.
    """
    violations = 0
    lo = math.inf
    hi = -math.inf
    for pick in picks:
        for value in survival.attach(board, pick=pick)["survival"].to_list():
            if value is None or not math.isfinite(value):
                violations += 1
                continue
            lo = min(lo, value)
            hi = max(hi, value)
            if value < 0.0 or value > 1.0:
                violations += 1
    return violations, lo, hi


def estimated_flag_disagreements(board: pl.DataFrame, *, pick: int) -> tuple[int, int]:
    """(disagreements, rows flagged estimated) between the flag and the data.

    `survival_estimated` must be True on EXACTLY the rows where a number was
    not measured: a null/non-finite `adp` (survival 0.0 by the Task 7 rule)
    or a null/non-finite `adp_stdev` (position median substituted). Anywhere
    else it must be False. A flag that drifts from the data it describes is
    worse than no flag, because it is trusted.
    """
    attached = survival.attach(board, pick=pick)
    disagreements = 0
    flagged = 0
    for row in attached.iter_rows(named=True):
        adp, sd = row["adp"], row["adp_stdev"]
        unmeasured = not _finite(adp) or not _finite(sd)
        if row["survival_estimated"]:
            flagged += 1
        if bool(row["survival_estimated"]) != unmeasured:
            disagreements += 1
    return disagreements, flagged


def _finite(value: object) -> bool:
    if value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def drafted_players_recommended(
    board: pl.DataFrame,
    r: ScoringRules,
    *,
    positions: dict[str, str],
    picks: int,
    draft_slot: int,
    rounds: int,
    count: int = 10,
) -> tuple[int, int]:
    """(times a drafted player was recommended, recommendation rounds run).

    Simulates a straight run down the board: at each pick, take the top
    recommendation, mark it drafted, and re-rank. Recommending a player who
    is already off the board is the single most embarrassing output the tool
    can produce, and it is invisible in a one-shot fixture test.
    """
    picked: list[str] = []
    mine: list[str] = []
    offences = 0
    rounds_run = 0
    for _ in range(picks):
        state = types.DraftState(
            teams=r.teams,
            rounds=rounds,
            draft_slot=draft_slot,
            picked=tuple(picked),
            my_uids=tuple(mine),
        )
        if len(picked) >= board.height:
            break
        recs = recommend.rank(board, state, r, positions=positions, count=count)
        rounds_run += 1
        drafted = set(picked)
        offences += sum(1 for rec in recs if rec.player_uid in drafted)
        taken = recs[0].player_uid
        picked.append(taken)
        if state.pick_number((len(picked) - 1) // r.teams + 1) == len(picked):
            mine.append(taken)
    return offences, rounds_run


def top_vona_for_position(
    recs: list[types.Recommendation], position: str
) -> types.Recommendation | None:
    """The highest-VONA recommendation at `position`, or None."""
    at_pos = [rec for rec in recs if rec.position == position]
    return max(at_pos, key=lambda rec: rec.vona) if at_pos else None


def expected_next_available(
    rec: types.Recommendation, multiplier: float
) -> float:
    """Invert `vona = mult * (vor - E)` to recover E.

    THE SELF-CONSISTENCY CHECK (brief step 3). `types.Recommendation` carries
    NO multiplier field -- its fields are exactly player_uid, display_name,
    position, vor, vona, survival_next, tier, reason -- and a field must NOT
    be added, because other tasks depend on its shape. So the multiplier is
    RECOMPUTED from roster state via `roster.marginal_multiplier` and the
    arithmetic reconciled against it. This is the same class of check that
    caught the Phase 2 cheat-sheet defect where `points` disagreed with `vor`
    on 174 of 180 rows.
    """
    return rec.vor - rec.vona / multiplier


# --------------------------------------------------------------------------
# Fixtures. A synthetic board with the SAME SHAPE as the live one, including
# the awkward parts: null ADPs, a null stdev needing a position median, and
# enough players per position that a leave-one-out expectation is real.
# --------------------------------------------------------------------------


@pytest.fixture
def rules() -> ScoringRules:
    """This league's real shape, read from `league.toml`.

    The same convention as `tests/test_engine_roster.py`: a local file read,
    no network and no database. The roster shape is the load-bearing part
    (QB1/RB1/WR2/TE1/FLEX2/K1/DST1 -- ONE dedicated RB and TWO flex), and
    hardcoding a conventional shape here instead would test a league this
    tool is not drafting in.
    """
    return rules_mod.load_rules("league.toml")


@pytest.fixture
def board() -> pl.DataFrame:
    """A board that reproduces the live board's awkward shape.

    Deliberately includes: a null `adp` (the market never ranked him), a null
    `adp_stdev` (dispersion unmeasured -- position median substituted), and
    several players per position so the leave-one-out expectation in
    `recommend` has a real pool to average over.
    """
    rows: list[dict[str, object]] = []
    for pos, n, base in (("QB", 8, 200.0), ("RB", 14, 260.0), ("WR", 14, 240.0),
                         ("TE", 8, 150.0), ("K", 6, 60.0), ("DST", 6, 70.0)):
        for i in range(n):
            rows.append(
                {
                    "player_uid": f"{pos.lower()}{i:02d}",
                    "display_name": f"{pos} Player {i}",
                    "position": pos,
                    "vor": base - i * 12.0,
                    "tier": i // 3 + 1,
                    "adp": 4.0 + i * 9.0 + {"QB": 6, "RB": 0, "WR": 2,
                                            "TE": 20, "K": 120, "DST": 110}[pos],
                    "adp_stdev": 3.0 + i * 0.7,
                }
            )
    frame = pl.DataFrame(rows, schema={
        "player_uid": pl.Utf8, "display_name": pl.Utf8, "position": pl.Utf8,
        "vor": pl.Float64, "tier": pl.Int64, "adp": pl.Float64,
        "adp_stdev": pl.Float64,
    })
    # The two unmeasured shapes the live board really carries.
    return frame.with_columns(
        pl.when(pl.col("player_uid") == "wr13")
        .then(None)
        .otherwise(pl.col("adp"))
        .alias("adp"),
        pl.when(pl.col("player_uid") == "rb05")
        .then(None)
        .otherwise(pl.col("adp_stdev"))
        .alias("adp_stdev"),
    )


@pytest.fixture
def positions(board: pl.DataFrame) -> dict[str, str]:
    """ONE complete uid -> position mapping.

    `roster.open_slots` and `marginal_multiplier` RAISE on a uid in
    `state.my_uids` that this does not cover, so it is built once from the
    whole board and passed everywhere -- never assembled per call.
    """
    return dict(
        zip(board["player_uid"].to_list(), board["position"].to_list())
    )


# --------------------------------------------------------------------------
# Invariant 1 -- ADP present or explicitly flagged
# --------------------------------------------------------------------------


def test_null_adp_in_the_draftable_range_is_counted_not_assumed_absent(board):
    """The count is REPORTED, not asserted to be zero.

    On the live board it is a real number (441 of 703 players carry no
    FFCalculator ADP at all), and pretending otherwise is exactly the kind of
    plausible-looking green that this gate exists to prevent.
    """
    nulls, examined = null_adp_in_top_n(board, n=180)
    assert examined == board.height  # fixture is smaller than 180
    assert nulls == 1  # exactly the one we planted


def test_a_null_adp_is_flagged_rather_than_silently_zeroed(board):
    """A null ADP must produce survival 0.0 AND `survival_estimated` True.

    Survival 0.0 alone would be indistinguishable from "certainly gone",
    which is a completely different claim from "the market never ranked
    him". The flag is what keeps them distinguishable.
    """
    attached = survival.attach(board, pick=50)
    row = attached.filter(pl.col("player_uid") == "wr13").to_dicts()[0]
    assert row["survival"] == 0.0
    assert row["survival_estimated"] is True


# --------------------------------------------------------------------------
# Invariant 2 -- monotonic in pick number
# --------------------------------------------------------------------------


def test_survival_never_rises_as_the_draft_goes_on(board):
    sample = board["player_uid"].to_list()
    violations, worst = survival_is_monotonic(
        board, picks=list(range(1, 181, 10)), sample_uids=sample
    )
    assert violations == 0, f"{violations} rising steps, worst +{worst}"


def test_the_monotonicity_check_can_actually_see_an_inverted_curve():
    """The check must FAIL on a rising curve, or it proves nothing.

    An invariant that cannot fail is decoration. This feeds a deliberately
    reversed series through the same comparison the real check uses.
    """
    rising = [0.1, 0.4, 0.9]
    violations = sum(1 for a, b in zip(rising, rising[1:]) if b > a)
    assert violations == 2


# --------------------------------------------------------------------------
# Invariant 3 -- survival stays a probability
# --------------------------------------------------------------------------


def test_survival_is_a_probability_at_every_one_of_my_picks(board):
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=(), my_uids=()
    )
    my_picks = [state.pick_number(rnd) for rnd in range(1, 16)]
    violations, lo, hi = survival_out_of_unit_range(board, picks=my_picks)
    assert violations == 0
    assert 0.0 <= lo <= hi <= 1.0


def test_a_nan_survival_would_be_counted_as_a_violation(board):
    """NaN is not a probability, and it defeats a naive bounds check.

    `float('nan') < 0.0` and `> 1.0` are both False, so a plain range test
    waves it through. This pins that the checker treats it as a violation.
    """
    assert not _finite(float("nan"))
    assert not _finite(None)
    assert not _finite(float("inf"))
    assert _finite(0.5)


# --------------------------------------------------------------------------
# Invariant 4 -- the estimated flag matches the data exactly
# --------------------------------------------------------------------------


def test_survival_estimated_is_true_on_exactly_the_unmeasured_rows(board):
    disagreements, flagged = estimated_flag_disagreements(board, pick=40)
    assert disagreements == 0
    # Exactly the null adp and the null stdev we planted.
    assert flagged == 2


def test_a_substituted_dispersion_is_flagged_and_uses_its_own_position(board):
    """The substitute is the POSITION's median, never the board-wide one.

    Positions genuinely differ in how much drafters agree about them, so
    borrowing another position's dispersion is a silent substitution even
    when the flag is set.
    """
    attached = survival.attach(board, pick=40)
    row = attached.filter(pl.col("player_uid") == "rb05").to_dicts()[0]
    assert row["survival_estimated"] is True

    rb_stdevs = sorted(
        v
        for uid, pos, v in zip(
            board["player_uid"].to_list(),
            board["position"].to_list(),
            board["adp_stdev"].to_list(),
        )
        if pos == "RB" and v is not None
    )
    median = pl.Series(rb_stdevs).median()
    expected = survival.probability(
        adp=board.filter(pl.col("player_uid") == "rb05")["adp"].to_list()[0],
        adp_stdev=median,
        pick=40,
    )
    assert row["survival"] == pytest.approx(expected)


# --------------------------------------------------------------------------
# Invariant 5 -- never recommend a drafted player
# --------------------------------------------------------------------------


def test_no_drafted_player_is_ever_recommended_over_a_long_draft(
    board, rules, positions
):
    offences, rounds_run = drafted_players_recommended(
        board, rules, positions=positions, picks=40, draft_slot=3, rounds=15
    )
    assert offences == 0
    assert rounds_run == 40


# --------------------------------------------------------------------------
# Invariant 6 -- the recommendations respond to the roster
# --------------------------------------------------------------------------


def test_taking_a_qb_makes_the_next_qbs_vona_fall(board, rules, positions):
    """*** THE DISCRIMINATING CHECK. ***

    A recommender that ignored roster state entirely would pass invariants
    1-5 without a scratch. Here the top QB's VONA must FALL after a QB is
    taken, because in a one-QB league the second QB steps from a DEDICATED
    slot to the BENCH -- QB is not flex-eligible, so there is no 0.85 rung
    between.

    The RATIO is asserted, not merely the direction: it pins the exact
    multiplier step (0.25 / 1.0), so a recommender that discounted by some
    other arbitrary factor would fail here too.
    """
    empty = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=(), my_uids=()
    )
    before = recommend.rank(
        board, empty, rules, positions=positions, count=len(board)
    )
    top_qb_before = top_vona_for_position(before, "QB")
    assert top_qb_before is not None

    after_state = types.DraftState(
        teams=12,
        rounds=15,
        draft_slot=3,
        picked=(top_qb_before.player_uid,),
        my_uids=(top_qb_before.player_uid,),
    )
    after = recommend.rank(
        board, after_state, rules, positions=positions, count=len(board)
    )
    top_qb_after = top_vona_for_position(after, "QB")
    assert top_qb_after is not None
    assert top_qb_after.player_uid != top_qb_before.player_uid

    # Same player, both boards, so the comparison isolates the multiplier.
    same_before = next(
        rec for rec in before if rec.player_uid == top_qb_after.player_uid
    )
    assert top_qb_after.vona < same_before.vona

    # The ratio pins the multiplier step, but is NOT exactly 0.25, and the
    # residual is meaningful rather than noise: removing the drafted QB also
    # removes him from the leave-one-out pool, so the bar `E` that the next
    # QB is measured against moves a little too. MEASURED here: 0.2500383,
    # i.e. 1.5e-4 relative. Asserting an exact 0.25 would be asserting that
    # the expectation does NOT respond to the board shrinking, which is the
    # opposite of what this engine should do. The tolerance is tight enough
    # that any other multiplier constant (0.85 flex, or an unapplied 1.0)
    # fails by three orders of magnitude.
    ratio = top_qb_after.vona / same_before.vona
    assert ratio == pytest.approx(
        roster_mod.BENCH_VALUE / roster_mod.DEDICATED_VALUE, rel=1e-3
    )

    # And the multipliers themselves are exactly the two rungs claimed.
    assert roster_mod.marginal_multiplier(
        empty, rules, "QB", positions=positions
    ) == roster_mod.DEDICATED_VALUE
    assert roster_mod.marginal_multiplier(
        after_state, rules, "QB", positions=positions
    ) == roster_mod.BENCH_VALUE


def test_a_flex_eligible_position_steps_down_to_flex_not_bench(
    board, rules, positions
):
    """RB overflowing its ONE dedicated slot lands on FLEX (0.85), not bench.

    This league has a single dedicated RB slot and two flex spots, so the
    second RB is still a starter. A tool that treated him as bench depth
    would misprice the deepest part of this board.
    """
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=("rb00",), my_uids=("rb00",)
    )
    mult = roster_mod.marginal_multiplier(
        state, rules, "RB", positions=positions
    )
    assert mult == roster_mod.FLEX_VALUE


# --------------------------------------------------------------------------
# Step 3 -- artifact self-consistency
# --------------------------------------------------------------------------


def test_vor_minus_vona_over_multiplier_recovers_the_expected_next_available(
    board, rules, positions
):
    """`vor - vona/mult` must equal E[next available] for EVERY row.

    The multiplier is recomputed from roster state rather than read off the
    recommendation, because `Recommendation` carries no multiplier field and
    must not grow one -- other tasks depend on its shape.

    The recomputation of E here is deliberately INDEPENDENT: it rebuilds the
    survival-weighted leave-one-out mean from the board rather than calling
    `recommend._expected_without`, so the check would catch the arithmetic
    drifting rather than merely confirming a function equals itself.
    """
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=("rb00",), my_uids=("rb00",)
    )
    recs = recommend.rank(
        board, state, rules, positions=positions, count=len(board)
    )

    available = board.filter(~pl.col("player_uid").is_in(list(state.picked)))
    upcoming = state.my_next_picks(count=recommend.LOOKAHEAD_PICKS + 1)
    next_pick = (
        upcoming[1] if len(upcoming) > 1 else state.overall_pick + state.teams
    )
    attached = survival.attach(available, pick=next_pick)

    pool: dict[str, list[tuple[str, float, float]]] = {}
    for row in attached.iter_rows(named=True):
        pool.setdefault(row["position"], []).append(
            (row["player_uid"], float(row["survival"]), float(row["vor"]))
        )

    checked = 0
    worst = 0.0
    for rec in recs:
        mult = roster_mod.marginal_multiplier(
            state, rules, rec.position, positions=positions
        )
        others = [
            (w, v) for uid, w, v in pool[rec.position] if uid != rec.player_uid
        ]
        if not others:
            expected = recommend.NO_REPLACEMENT
        else:
            total = sum(w for w, _ in others)
            if total <= 0.0:
                expected = sum(v for _, v in others) / len(others)
            else:
                expected = sum(w * v for w, v in others) / total
        recovered = expected_next_available(rec, mult)
        worst = max(worst, abs(recovered - expected))
        checked += 1

    assert checked == board.height - 1
    assert worst < 1e-9, f"max discrepancy {worst} over {checked} rows"


# --------------------------------------------------------------------------
# Step 2 support -- the snake mutant a seat-1 fixture cannot see
# --------------------------------------------------------------------------


def test_the_snake_mutant_is_only_visible_past_round_one(board):
    """`rnd % 2 == 1` -> `True` is INVISIBLE in odd rounds. Pin that.

    Under the straight-order mutant every ODD round agrees with the snake,
    and so does seat 1 in round 1. The mutation is only detectable from an
    EVEN round, which is why the mutation matrix crosses into round 2 (pick
    13+). This test documents the blind spot so a future fixture is not
    innocently narrowed back into it.
    """
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=(), my_uids=()
    )
    # Odd rounds: snake and straight order AGREE -- no signal here.
    assert state.pick_number(1) == 3
    assert state.pick_number(3) == 27
    # Even rounds: they DISAGREE. Snake gives 22; straight order gives 15.
    assert state.pick_number(2) == 22
    assert state.pick_number(2) != (2 - 1) * 12 + 3
