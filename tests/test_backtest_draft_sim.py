import polars as pl
import pytest

from ffdraft.backtest import draft_sim
from ffdraft.identity.normalize import normalize_position
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _board(n=250):
    rows = []
    for i in range(n):
        pos = ["RB", "WR", "TE", "QB", "K", "DEF"][i % 6]
        rows.append((f"p{i}", pos, float(n - i)))
    return pl.DataFrame({"player_uid": [x[0] for x in rows],
                         "position": [x[1] for x in rows],
                         "adjusted_vor": [x[2] for x in rows]})


def _adp(board):
    return board.select(["player_uid"]).with_columns(
        pl.arange(1, board.height + 1).cast(pl.Float64).alias("adp"))


def test_simulation_is_deterministic_under_a_fixed_seed(r):
    b = _board()
    a = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=42, adp_noise_sd=6.0)
    c = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=42, adp_noise_sd=6.0)
    assert a.all_uids() == c.all_uids()


def test_a_different_seed_produces_a_different_draft(r):
    b = _board()
    a = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=1, adp_noise_sd=6.0)
    c = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=2, adp_noise_sd=6.0)
    assert a.all_uids() != c.all_uids()


def test_the_roster_fills_every_required_slot(r):
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=1, r=r, seed=0, adp_noise_sd=6.0)
    for pos, count in r.roster.items():
        if pos == "FLEX":
            continue
        # Canonical code: league.toml says "DEF", the registry and the board
        # say "DST", and the simulator files under the canonical one.
        assert len(roster.slots.get(normalize_position(pos), ())) >= count, pos


def test_no_player_is_drafted_twice(r):
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=7, r=r, seed=0, adp_noise_sd=6.0)
    uids = roster.all_uids()
    assert len(uids) == len(set(uids))


def test_flex_slots_accept_only_flex_eligible_positions(r):
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=5, r=r, seed=0, adp_noise_sd=6.0)
    by_uid = {row["player_uid"]: row["position"] for row in b.iter_rows(named=True)}
    for uid in roster.slots.get("FLEX", ()):
        assert by_uid[uid] in ("RB", "WR", "TE")


def test_draft_slot_changes_who_you_get(r):
    b = _board()
    first = draft_sim.simulate(b, _adp(b), draft_slot=1, r=r, seed=0, adp_noise_sd=6.0)
    last = draft_sim.simulate(b, _adp(b), draft_slot=12, r=r, seed=0, adp_noise_sd=6.0)
    assert first.all_uids()[0] != last.all_uids()[0]


# --- Beyond the brief -------------------------------------------------------
# The six tests above never check that the order actually snakes, nor that a
# roster stops at its slot counts. Both are stated by the brief and both are
# the kind of defect a green suite has shipped before.


def test_pick_numbers_snake_rather_than_repeating_linearly(r):
    """Round 2 must run 12->1, so slot 1 picks back-to-back at 12/13.

    A linear (non-snake) order would hand slot 1 picks 1, 13, 25, ... and
    slot 12 picks 12, 24, 36, ... This pins the actual overall pick numbers
    for both ends of the order, so an off-by-one or a straight order fails.
    """
    rounds = sum(r.roster.values()) + r.bench_slots
    first = draft_sim.pick_numbers(draft_slot=1, teams=r.teams, rounds=rounds)
    last = draft_sim.pick_numbers(draft_slot=12, teams=r.teams, rounds=rounds)

    assert len(first) == rounds
    assert len(last) == rounds
    # Round 1 forward, round 2 reversed, round 3 forward again.
    assert first[:3] == (1, 24, 25)
    assert last[:3] == (12, 13, 36)
    # Every overall pick is used exactly once across all 12 draft slots.
    everyone = [
        p
        for slot in range(1, r.teams + 1)
        for p in draft_sim.pick_numbers(draft_slot=slot, teams=r.teams, rounds=rounds)
    ]
    assert sorted(everyone) == list(range(1, r.teams * rounds + 1))


def test_the_snake_order_changes_which_players_reach_your_second_pick(r):
    """End-to-end proof the snake reaches the board, not just the helper.

    With no ADP noise and a board whose VOR order equals its ADP order,
    every pick is the best remaining player, so the Nth overall pick is
    exactly player p(N-1). Slot 1's second pick lands at overall 24 under a
    snake and would land at overall 13 under a straight order.
    """
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=1, r=r, seed=0, adp_noise_sd=0.0)
    uids = roster.all_uids()
    assert "p0" in uids, "slot 1 must get the overall first pick"
    assert "p23" in uids, "slot 1's second pick is overall 24 under a snake"
    assert "p12" not in uids, "overall 13 belongs to slot 12, not slot 1"


def test_a_roster_holds_exactly_the_rounds_and_files_bench_under_real_positions(r):
    """Starters + bench = 15, and every key is a REAL position (never "BN").

    AMENDED under the user ruling of 2026-08-26. This test originally asserted
    that no slot exceeds its league.toml count and that bench picks live under
    a separate "BN" key. That structure made the bench UNSCOREABLE: roster_score
    iterates `slots` keys AS POSITIONS, so "BN" matched no dedicated slot and is
    not in FLEX_POSITIONS -- measured, a 200-yard rushing week from a bench RB
    contributed nothing, silently losing 6 of every 15 roster spots.

    So `slots` now deliberately OVERFLOWS the starting requirement, which is
    exactly what roster_score's docstring already assumed. A position holding
    more players than it has starting slots is CORRECT, not a defect -- the
    surplus are bench players, and roster_score decides week by week which of
    them actually start.

    What must still hold: the total is exactly the rounds drafted, no key is a
    non-position bucket, and FLEX holds only flex-eligible players.
    """
    rounds = sum(r.roster.values()) + r.bench_slots
    real_keys = {
        k if k == "FLEX" else normalize_position(k) for k in r.roster
    } | {"FLEX"}
    for slot in (1, 6, 12):
        roster = draft_sim.simulate(
            _board(), _adp(_board()), draft_slot=slot, r=r, seed=11, adp_noise_sd=6.0
        )
        assert len(roster.all_uids()) == rounds, slot
        assert "BN" not in roster.slots, (
            f"bench must be filed under real positions, got a BN key at slot {slot}"
        )
        extra = set(roster.slots) - real_keys
        assert not extra, f"unexpected non-position slot keys: {extra}"
        # FLEX capacity is still a hard cap -- it is a real starting slot, not
        # an overflow bucket.
        assert len(roster.slots.get("FLEX", ())) <= r.roster["FLEX"], slot


def test_a_dedicated_slot_is_filled_before_the_flex_that_could_also_take_it(r):
    """FLEX must be the fallback, never the first choice.

    Caught by mutation testing: swapping the FLEX and dedicated-slot checks
    left all six brief tests green, because they only ever assert that FLEX
    holds a flex-ELIGIBLE position -- which a wrongly-ordered simulator also
    satisfies. The cost is real: a WR banked in FLEX while the WR slot is
    still open can strand that starting slot, since only a WR can fill it.

    The board here is starved of RB/WR/TE beyond the very top so that a
    greedy FLEX-first simulator visibly runs the dedicated slots dry.
    """
    # Every 4th player is flex-eligible: enough league-wide supply that the
    # draft completes, but scarce enough near the top that a FLEX-first
    # simulator burns its flex-eligible picks before filling RB/WR/TE.
    n = 400
    uids, positions, vor = [], [], []
    flex_cycle = ["RB", "WR", "TE"]
    other_cycle = ["QB", "K", "DEF"]
    for i in range(n):
        if i % 4 == 0:
            pos = flex_cycle[(i // 4) % 3]
        else:
            pos = other_cycle[i % 3]
        uids.append(f"p{i}")
        positions.append(pos)
        vor.append(float(n - i))
    b = pl.DataFrame({"player_uid": uids, "position": positions, "adjusted_vor": vor})

    roster = draft_sim.simulate(b, _adp(b), draft_slot=1, r=r, seed=0, adp_noise_sd=0.0)
    by_uid = dict(zip(uids, positions))
    placed = {k: [by_uid[u] for u in v] for k, v in roster.slots.items()}

    # Counts alone do NOT discriminate: a FLEX-first simulator still fills
    # every slot, it just routes the wrong players there and backfills the
    # dedicated slot with a worse player later. The observable difference is
    # WHICH player lands WHERE. p0 is the best RB on the board and the first
    # flex-eligible player taken, so he belongs in the dedicated RB slot.
    assert "p0" in roster.slots.get("RB", ()), (
        f"the first RB drafted was banked in FLEX instead of the open RB "
        f"slot; slots={placed}"
    )
    # And no player sits in FLEX whose own dedicated slot was still open at
    # the time -- every FLEX occupant must be a genuine overflow.
    #
    # `>=` not `==` since the 2026-08-26 ruling: bench picks are filed under
    # their real position, so a position legitimately holds MORE than its
    # starting count. What must still hold is that the dedicated slot was
    # FILLED -- an unfilled starting slot is the defect this guards.
    for slot in ("RB", "WR", "TE"):
        assert len(roster.slots.get(slot, ())) >= r.roster[slot], (
            f"{slot} left unfilled; slots={placed}"
        )
    for uid in roster.slots.get("FLEX", ()):
        pos = by_uid[uid]
        dedicated = roster.slots.get(pos, ())
        assert dedicated, f"{uid} ({pos}) is in FLEX but {pos} is empty"
        # The dedicated slot must hold a player drafted EARLIER than the
        # flex occupant, i.e. the flex spot was a true overflow.
        assert min(uids.index(u) for u in dedicated) < uids.index(uid), (
            f"{uid} ({pos}) went to FLEX ahead of a worse player who took "
            f"the dedicated {pos} slot; slots={placed}"
        )


def test_a_defense_is_draftable_under_its_canonical_position_code(r):
    """league.toml says "DEF"; the registry says "DST". They must reconcile.

    `identity.normalize` maps DEF/D/ST -> "DST", so that is the canonical code
    and what the registry stores -- but league.toml's roster key is "DEF".
    Left unreconciled, `_slot_for("DST", ...)` matches no slot, EVERY defense
    on the board is undraftable, and the draft runs out of players: on the real
    2024 backtest board it raised at overall pick 169 of 180.

    Boards carry canonical codes, so this fixture uses "DST" deliberately.
    """
    n = 250
    uids, positions, vor = [], [], []
    for i in range(n):
        uids.append(f"p{i}")
        positions.append(["RB", "WR", "TE", "QB", "K", "DST"][i % 6])
        vor.append(float(n - i))
    b = pl.DataFrame({"player_uid": uids, "position": positions,
                      "adjusted_vor": vor})

    roster = draft_sim.simulate(b, _adp(b), draft_slot=4, r=r, seed=3,
                                adp_noise_sd=6.0)

    by_uid = dict(zip(uids, positions))
    drafted = [by_uid[u] for u in roster.all_uids()]
    assert "DST" in drafted, (
        f"no defense was drafted despite 41 on the board; slots={roster.slots}"
    )
    # And it is filed under the canonical code, which is what roster_score
    # looks the starting slot up by.
    assert roster.slots.get("DST"), f"defense not filed under DST: {roster.slots}"
