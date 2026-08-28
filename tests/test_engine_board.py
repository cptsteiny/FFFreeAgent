"""Board assembly -- the composition of Tasks 4-9 into one valued draft board.

This is the module a human's draft decisions actually rest on, so the tests
here pin the properties that, if broken, still produce a board that LOOKS
right. Four of them are carried user rulings that no unit test upstream can
enforce, because each one is a property of the COMPOSITION rather than of any
single module:

1. `strategy` and `profile` have NO DEFAULT (spec 6.1). A caller who omits
   either gets a TypeError from Python itself. Until Task 15's backtest
   reports, an unvalidated strategy must never be able to silently become the
   shipped board.

2. `risk_unadjusted` is CONSUMED, not merely carried. `uncertainty.apply_risk`
   leaves `adjusted_vor == vor` for a null-spread player -- correct at that
   layer, because lambda's sign flips by round and fabricating a magnitude
   would invent a number the backtest never validated. But at the SORT layer
   that equality means a null-spread player passively outranks an equally
   valued measured peer in early rounds, where lambda is negative and the
   measured peer is penalised DOWN. `build` must break that tie toward the
   MEASURED player. `test_a_null_spread_player_does_not_outrank_an_equally_valued_measured_player`
   is the discriminating test for that ruling.

3. Milestone fitting is restricted to SKILL POSITIONS. Non-skill positions
   (CB/DT/DE/S) carry hundreds of `pass_yds` rows of exactly 0.0 from fumble
   laterals; their season-total SD is exactly 0.0 and `milestone._ols`
   correctly RAISES. That fail-closed guard is working as intended and the
   filter is the CALLER's job -- this module's.

4. `ret_yds` ships NAIVE (the grid search chose shrink weight 1.000, which IS
   the naive baseline; `beat_naive` is False) and its points are labelled
   MODELED, never "projected".

NO NETWORK. Every fixture is inserted directly into an isolated DuckDB from
the `cfg` fixture's temp root, and positions come from a registry written into
that same isolated Config's registry dir via the public save/load surface.
Nothing here calls `Registry.get_or_assign`.
"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft.data import db
from ffdraft.engine import board, types
from ffdraft.identity.registry import Registry, RegistryEntry
from ffdraft.scoring import rules


SEASON = 2026
AS_OF = datetime(2026, 8, 23, tzinfo=timezone.utc)

#: Historical seasons seeded by the tests below. Two CONSECUTIVE seasons is
#: the floor: `returns.fit` raises on a single season because there is then no
#: held-out "next season" to validate the naive baseline against, and
#: `milestone.fit` needs distinct player-seasons.
HIST_SEASONS = (2024, 2025)


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local rather than shared: tests/conftest.py has no `con` fixture,
    and test_scoring_export.py / test_ensemble.py each do exactly this.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


#: Module-level buffer drained by `_flush_ensemble`, for the same reason
#: `_WEEKLY_BUFFER` exists -- see `_bulk_insert` for the measurement.
_ENSEMBLE_BUFFER: list[list] = []


def _ensemble(con, player_uid, stat, mean, stddev, source_count, *, season=SEASON,
              as_of=AS_OF):
    """Buffer one ensembled projection stat row (flushed by `_flush_ensemble`)."""
    _ENSEMBLE_BUFFER.append(
        [player_uid, season, as_of, stat, mean, stddev, source_count]
    )


def _flush_ensemble(con):
    """Write the buffered projection rows and clear the buffer."""
    global _ENSEMBLE_BUFFER
    _bulk_insert(
        con, "projection_ensemble",
        ["player_uid", "season", "as_of", "stat", "mean", "stddev", "source_count"],
        _ENSEMBLE_BUFFER,
    )
    _ENSEMBLE_BUFFER = []


def _bulk_insert(con, table, columns, rows):
    """One INSERT ... SELECT read_parquet(), never con.executemany over tuples.

    Same lesson as docs/DEFERRED.md 8.2 and ffdraft.engine.board._write_player_value:
    DuckDB probes for `pandas` on every execute() and pandas is NOT installed, so
    each probe walks the whole import path and fails. MEASURED on this suite's own
    seeding volume (4,080 rows, in-memory DuckDB):

        con.executemany                    20.02 s
        INSERT ... SELECT read_parquet()    0.031 s   -> 649x

    That difference was the whole reason a board test took ~38 s. The rows written
    are identical either way; this hides nothing about which rows an assertion
    depends on, since each caller still writes out every row it depends on.

    DTYPES ARE INFERRED, never declared. Declaring `as_of` as `pl.Datetime("us")`
    silently DROPS the timezone, and the resulting naive timestamp then fails to
    match the tz-aware `AS_OF` every query uses -- `build` saw an empty snapshot
    and raised "no scored players". Inference yields Datetime(us, "UTC") and the
    match succeeds. Declaring the tz explicitly is not an option either: polars
    needs `tzdata` to materialise a tz-aware dtype and this project does not
    install it (same no-extra-dependency stance as pyarrow).
    """
    if not rows:
        return
    frame = pl.DataFrame(rows, schema=columns, orient="row")
    handle, tmp_path = tempfile.mkstemp(suffix=".parquet", prefix="ffdraft_test_")
    os.close(handle)
    try:
        frame.write_parquet(tmp_path)
        con.execute(
            f"INSERT INTO {table} ({', '.join(columns)})"
            f" SELECT {', '.join(columns)} FROM read_parquet(?)",
            [tmp_path],
        )
    finally:
        os.unlink(tmp_path)


def _weekly(con, player_uid, season, week, stat, value):
    """Buffer one weekly historical actual row.

    Buffered rather than executed immediately, and flushed by `_flush_weekly`,
    purely for speed: a seeded board is thousands of weekly rows and a
    per-row `con.execute` against DuckDB turns a one-second test into a
    thirty-second one. The rows written are identical either way -- this is
    not a shortcut that hides which rows an assertion depends on, since each
    caller still writes out every row it depends on explicitly.
    """
    _WEEKLY_BUFFER.append([player_uid, season, week, stat, value])


#: Module-level buffer drained by `_flush_weekly`. Reset on every flush, and
#: every seeding helper flushes before returning, so no test can inherit
#: another test's rows.
_WEEKLY_BUFFER: list[list] = []


def _flush_weekly(con):
    """Write the buffered weekly rows and clear the buffer."""
    global _WEEKLY_BUFFER
    _bulk_insert(
        con, "historical_stats",
        ["player_uid", "season", "week", "stat", "value"],
        _WEEKLY_BUFFER,
    )
    _WEEKLY_BUFFER = []


def _registry(cfg, entries):
    """Write a registry the board reads positions from. Public surface only --
    the registry is append-only and READ-ONLY to this path."""
    Registry(entries).save(cfg)


DISABLED_RISK = types.RiskProfile(0.0, 0.0, 15, enabled=False)


# ---------------------------------------------------------------------------
# The plan's two verbatim tests. Do not delete.
# ---------------------------------------------------------------------------


def test_build_requires_an_explicit_strategy(cfg):
    """Spec 6.1: no silent default until the backtest reports."""
    con = db.connect(cfg)
    r = rules.load_rules("league.toml")
    with pytest.raises(TypeError):
        board.build(con, r, season=2026, as_of=None)


def test_an_unknown_strategy_raises(cfg):
    con = db.connect(cfg)
    r = rules.load_rules("league.toml")
    from datetime import datetime, timezone
    with pytest.raises(ValueError, match="nonsense"):
        board.build(con, r, season=2026, as_of=datetime.now(timezone.utc),
                    strategy="nonsense",
                    profile=types.RiskProfile(0.0, 0.0, 15, enabled=False))


# ---------------------------------------------------------------------------
# A seeded board: enough players per position to reach a replacement level.
# ---------------------------------------------------------------------------


def _seed_a_full_board(con, cfg, *, n_per_pos=30):
    """Seed a board with enough depth that every skill position has a
    replacement level, plus two consecutive historical seasons.

    Written out inline rather than parameterised into oblivion so a reader can
    see exactly which rows an assertion depends on. Returns the list of uids.
    """
    global _WEEKLY_BUFFER, _ENSEMBLE_BUFFER
    _WEEKLY_BUFFER = []
    _ENSEMBLE_BUFFER = []
    entries = []
    uids = []
    # rec = 1.0 point in this league, rec_yds = 0.1, rush_yds = 0.1 -- so the
    # projected volumes below drive both `points` and the milestone fit.
    for pos_i, position in enumerate(("QB", "RB", "WR", "TE")):
        for i in range(n_per_pos):
            uid = f"p{pos_i}{i:03d}"
            uids.append(uid)
            entries.append(
                RegistryEntry(uid, "PLAYER", f"{position} Player {i}",
                              position=position, team_abbr="KC")
            )
            # Descending volume within the position so a baseline exists.
            scale = float(n_per_pos - i)
            if position == "QB":
                _ensemble(con, uid, "pass_yds", 150.0 * scale, 20.0, 3)
                _ensemble(con, uid, "pass_tds", 0.4 * scale, 0.1, 3)
            elif position == "RB":
                _ensemble(con, uid, "rush_yds", 40.0 * scale, 8.0, 3)
                _ensemble(con, uid, "rec", 1.5 * scale, 0.5, 3)
            else:
                _ensemble(con, uid, "rec_yds", 45.0 * scale, 9.0, 3)
                _ensemble(con, uid, "rec", 2.0 * scale, 0.6, 3)

            # Two consecutive historical seasons of weekly actuals for the
            # milestone fit and the returns fit. 17 weeks each.
            for season in HIST_SEASONS:
                for week in range(1, 18):
                    if position == "QB":
                        _weekly(con, uid, season, week, "pass_yds", 14.0 * scale)
                    elif position == "RB":
                        _weekly(con, uid, season, week, "rush_yds", 4.0 * scale)
                    else:
                        _weekly(con, uid, season, week, "rec_yds", 4.5 * scale)
                    # Return yardage: only the RBs and WRs return kicks, so
                    # `returns.project` legitimately emits null for the rest.
                    if position in ("RB", "WR") and i < 5:
                        _weekly(con, uid, season, week, "ret_yds", 20.0)

    # NON-SKILL POSITIONS, deliberately: a cornerback with hundreds of
    # `pass_yds` rows of exactly 0.0 from fumble laterals. Their season-total
    # SD is exactly 0.0 and `milestone._ols` correctly RAISES on them. This
    # seeding is what makes requirement 2 (filter to QB/RB/WR/TE before
    # fitting) an actual load-bearing precondition rather than a comment.
    for i in range(6):
        uid = f"cb{i:03d}"
        entries.append(
            RegistryEntry(uid, "PLAYER", f"Corner {i}", position="CB", team_abbr="SF")
        )
        for season in HIST_SEASONS:
            for week in range(1, 18):
                _weekly(con, uid, season, week, "pass_yds", 0.0)

    _flush_weekly(con)
    _flush_ensemble(con)
    _registry(cfg, entries)
    return uids


def test_every_seeded_player_receives_a_non_null_vor(cfg, con, r):
    """(a) A player on the board with a position that has a replacement level
    gets a real VOR -- never a null that silently drops them from a sort."""
    uids = _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    assert frame.height == len(uids)
    assert frame["vor"].null_count() == 0


def test_player_value_records_the_strategy_that_produced_it(cfg, con, r):
    """(b) The board's own row says which replacement-level rule priced it.
    A board whose strategy is not recorded cannot be told apart from one
    priced by any other strategy -- and the whole point of Task 15 is
    comparing them."""
    _seed_a_full_board(con, cfg)

    board.build(con, r, season=SEASON, as_of=AS_OF,
                strategy="man_games", profile=DISABLED_RISK, cfg=cfg)

    strategies = con.execute(
        "SELECT DISTINCT baseline_strategy FROM player_value"
        " WHERE season = ? AND as_of = ?",
        [SEASON, AS_OF],
    ).fetchall()
    assert strategies == [("man_games",)]


def test_a_disabled_risk_profile_leaves_adjusted_vor_equal_to_vor(cfg, con, r):
    """(c) The ship-lambda=0 path, asserted byte-for-byte rather than
    numerically: `RiskProfile.enabled=False` means the board ships
    unadjusted (spec 5.6), so no float may drift."""
    _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    assert frame["adjusted_vor"].to_list() == frame["vor"].to_list()


def test_rebuilding_the_same_key_replaces_rather_than_raising(cfg, con, r):
    """`player_value`'s primary key is (player_uid, season, as_of,
    baseline_strategy). A bare INSERT on a re-run raises a raw DuckDB
    ConstraintException, so an interrupted-then-retried build could not be
    re-run -- the same delete-then-insert-scoped-to-the-key convention
    `ensemble.aggregate` and `_load_projections` already use."""
    _seed_a_full_board(con, cfg)

    board.build(con, r, season=SEASON, as_of=AS_OF,
                strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)
    first = con.execute("SELECT count(*) FROM player_value").fetchone()[0]

    board.build(con, r, season=SEASON, as_of=AS_OF,
                strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)
    second = con.execute("SELECT count(*) FROM player_value").fetchone()[0]

    assert first == second

    # And a DIFFERENT strategy coexists rather than clobbering the first.
    board.build(con, r, season=SEASON, as_of=AS_OF,
                strategy="man_games", profile=DISABLED_RISK, cfg=cfg)
    both = con.execute(
        "SELECT DISTINCT baseline_strategy FROM player_value ORDER BY 1"
    ).fetchall()
    assert both == [("man_games",), ("worst_starter",)]


# ---------------------------------------------------------------------------
# (d) THE risk_unadjusted RULING. This is the discriminating test.
# ---------------------------------------------------------------------------


def test_a_null_spread_player_does_not_outrank_an_equally_valued_measured_player(
    cfg, con, r
):
    """(d) User ruling 2026-08-24 -- CONSUME `risk_unadjusted`, do not merely
    carry it.

    `apply_risk` deliberately leaves `adjusted_vor == vor` for a null-spread
    player: lambda's sign flips by round, so fabricating a magnitude would
    invent a number the backtest never validated. In EARLY rounds lambda is
    negative, so a measured peer is penalised DOWN while the unmeasured
    player does not move -- and at the sort layer the UNKNOWN player then
    passively outranks the equally-valued MEASURED one. That is the exact
    "unknown looks safer than known" inversion this project forbids.

    `build` must break that tie toward the MEASURED player. This test
    constructs the trap directly: two players at the same position with
    IDENTICAL projected points, one with a measured cross-source dispersion
    and one with none, under a negative early-round lambda.
    """
    global _WEEKLY_BUFFER, _ENSEMBLE_BUFFER
    _WEEKLY_BUFFER = []
    _ENSEMBLE_BUFFER = []
    entries = []
    # Depth so WR has a replacement level AT ALL. This league is WR2 x 12
    # teams = 24 dedicated WR slots, plus up to 24 W/R/T flex slots that a
    # WR-only board wins entirely -- so replacement level can sit as deep as
    # the 48th WR, and a shallower fixture leaves `baseline.compute` returning
    # None for WR (correctly: too few players to reach replacement level) and
    # every VOR on the board null. 60 fillers clears that with room to spare.
    n_filler = 60
    for i in range(2, n_filler + 2):
        uid = f"wr{i:03d}"
        entries.append(
            RegistryEntry(uid, "PLAYER", f"WR Filler {i}", position="WR",
                          team_abbr="KC")
        )
        _ensemble(con, uid, "rec_yds", 20.0 * (n_filler + 2 - i), 9.0, 3)
        for season in HIST_SEASONS:
            for week in range(1, 18):
                _weekly(con, uid, season, week, "rec_yds",
                        2.0 * (n_filler + 2 - i))
                _weekly(con, uid, season, week, "ret_yds", 15.0)

    # THE PAIR. Same position, same projected rec_yds -> same points, so the
    # only thing separating them is whether their dispersion was measured.
    entries.append(
        RegistryEntry("measured", "PLAYER", "Measured Player", position="WR",
                      team_abbr="SF")
    )
    entries.append(
        RegistryEntry("unknown", "PLAYER", "Unknown Player", position="WR",
                      team_abbr="NYJ")
    )
    # Identical mean. `stddev` non-null for the measured one (3 sources
    # disagreed), NULL for the unknown one -- exactly the one-source shape
    # `projection_ensemble` emits, where a sample stddev does not exist.
    _ensemble(con, "measured", "rec_yds", 1400.0, 60.0, 3)
    _ensemble(con, "unknown", "rec_yds", 1400.0, None, 1)
    for season in HIST_SEASONS:
        for week in range(1, 18):
            _weekly(con, "measured", season, week, "rec_yds", 82.0)
            _weekly(con, "unknown", season, week, "rec_yds", 82.0)

    _flush_weekly(con)
    _flush_ensemble(con)
    _registry(cfg, entries)

    # A NEGATIVE early-round lambda: protect the foundation pick. This is the
    # sign under which the inversion actually happens.
    profile = types.RiskProfile(lambda_early=-0.5, lambda_late=0.5, rounds=15,
                                enabled=True)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=profile, cfg=cfg)

    rows = {row["player_uid"]: row for row in frame.iter_rows(named=True)}
    measured = rows["measured"]
    unknown = rows["unknown"]

    # Precondition: the trap really is set. Same points, and the unknown
    # player really did go unadjusted while the measured one was penalised.
    assert measured["points"] == pytest.approx(unknown["points"])
    assert unknown["risk_unadjusted"] is True
    assert measured["risk_unadjusted"] is False
    assert unknown["adjusted_vor"] > measured["adjusted_vor"], (
        "precondition failed: apply_risk did not produce the inversion this"
        " test exists to correct"
    )

    # THE RULING: despite the strictly HIGHER adjusted_vor, the unknown player
    # must NOT sort above the equally valued measured player on the board
    # `build` returns -- the frame a drafter actually reads top-down.
    #
    # Note this is deliberately NOT a tie: the gap is a full lambda*spread
    # wide (200.0 vs 190.0 in the ruling's own worked example), so a tiebreak
    # on exact float equality would not fire here at all. `board._rank`
    # therefore compares an unadjusted row on its OWN `vor` and a measured row
    # on its `adjusted_vor`, so the unmeasured player never collects the
    # benefit of an adjustment his measured peers paid for.
    order = frame["player_uid"].to_list()
    assert order.index("measured") < order.index("unknown")

    # NO FABRICATED MAGNITUDE. `adjusted_vor` must still be exactly what
    # `apply_risk` produced -- the ordering changed, the number did not. If a
    # future change "fixes" the sort by inventing a penalty for the unmeasured
    # player, this assertion is what catches it.
    assert unknown["adjusted_vor"] == pytest.approx(unknown["vor"])
    assert measured["adjusted_vor"] < measured["vor"]

    # And the gap must be VISIBLE on the row, not only in the ordering: a
    # drafter re-sorting the board in a spreadsheet destroys the ordering, and
    # the flag is what survives it.
    assert unknown["risk_unadjusted"] is True


def test_a_null_spread_player_does_not_outrank_a_measured_peer_in_late_rounds(
    cfg, con, r
):
    """The same ruling in the OTHER lambda regime.

    Late-round lambda is POSITIVE (chase upside), so measured peers are lifted
    UP rather than penalised down. The inversion of the early-round case does
    not occur -- but the rule must still not let an unmeasured player benefit
    from an adjustment he never received. This pins the direction in the
    regime where the naive fix ("always penalise the unmeasured player") would
    be wrong, so the chosen rule is shown to be directional rather than a
    one-sided hack that happens to pass the early-round test.
    """
    global _WEEKLY_BUFFER, _ENSEMBLE_BUFFER
    _WEEKLY_BUFFER = []
    _ENSEMBLE_BUFFER = []
    entries = []
    n_filler = 60
    for i in range(2, n_filler + 2):
        uid = f"wr{i:03d}"
        entries.append(
            RegistryEntry(uid, "PLAYER", f"WR Filler {i}", position="WR",
                          team_abbr="KC")
        )
        _ensemble(con, uid, "rec_yds", 20.0 * (n_filler + 2 - i), 9.0, 3)
        for season in HIST_SEASONS:
            for week in range(1, 18):
                _weekly(con, uid, season, week, "rec_yds",
                        2.0 * (n_filler + 2 - i))
                # `returns.fit` fails closed with "no return-yardage rows
                # found" when the whole historical frame has none, so the
                # fillers carry return volume here exactly as they do in the
                # early-round case.
                _weekly(con, uid, season, week, "ret_yds", 15.0)

    entries.append(
        RegistryEntry("measured", "PLAYER", "Measured Player", position="WR",
                      team_abbr="SF")
    )
    entries.append(
        RegistryEntry("unknown", "PLAYER", "Unknown Player", position="WR",
                      team_abbr="NYJ")
    )
    _ensemble(con, "measured", "rec_yds", 1400.0, 60.0, 3)
    _ensemble(con, "unknown", "rec_yds", 1400.0, None, 1)
    for season in HIST_SEASONS:
        for week in range(1, 18):
            _weekly(con, "measured", season, week, "rec_yds", 82.0)
            _weekly(con, "unknown", season, week, "rec_yds", 82.0)

    _flush_weekly(con)
    _flush_ensemble(con)
    _registry(cfg, entries)

    # BOTH lambdas positive, so every round is the chase-upside regime.
    profile = types.RiskProfile(lambda_early=0.5, lambda_late=0.5, rounds=15,
                                enabled=True)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=profile, cfg=cfg)

    rows = {row["player_uid"]: row for row in frame.iter_rows(named=True)}
    measured = rows["measured"]
    unknown = rows["unknown"]

    assert unknown["risk_unadjusted"] is True
    assert measured["risk_unadjusted"] is False
    # Positive lambda LIFTS the measured player above the unmeasured one on
    # adjusted_vor alone, so no inversion exists to correct here...
    assert measured["adjusted_vor"] > unknown["adjusted_vor"]
    # ...and the rule must not manufacture one in the opposite direction.
    order = frame["player_uid"].to_list()
    assert order.index("measured") < order.index("unknown")
    assert unknown["adjusted_vor"] == pytest.approx(unknown["vor"])


def test_risk_unadjusted_is_carried_on_every_row_as_a_real_boolean(cfg, con, r):
    """Not-null and boolean on EVERY row, including the measured ones. A null
    here would read as "unknown whether it was adjusted", which is a third
    state this board does not have."""
    _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    assert frame["risk_unadjusted"].dtype == pl.Boolean
    assert frame["risk_unadjusted"].null_count() == 0


# ---------------------------------------------------------------------------
# (e) ret_yds is MODELED, not projected. Settled negative result.
# ---------------------------------------------------------------------------


def test_ret_yds_points_are_labelled_modeled_not_projected(cfg, con, r):
    """(e) Requirement 3, spec 5.3 / DEFERRED 8.3.

    The grid search chose shrink weight 1.000, which IS the naive baseline, so
    `ReturnsModel.beat_naive` is False and the NAIVE version ships. Those
    points are a MODEL's output, not any source's projection, and the board
    must say so -- a drafter who reads them as "projected" would think a
    source stood behind a number no source ever emitted.
    """
    _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    assert "ret_yds_source" in frame.columns
    labels = set(frame["ret_yds_source"].to_list())
    assert labels == {board.RET_YDS_MODELED}
    assert board.RET_YDS_MODELED == "modeled"
    assert "projected" not in board.RET_YDS_MODELED

    # And a player with return history really did receive return points, so
    # the label is describing a live contribution and not an empty column.
    with_returns = frame.filter(pl.col("ret_yds_points") > 0.0)
    assert with_returns.height > 0


def test_a_player_with_no_return_history_gets_null_ret_yds_not_zero(cfg, con, r):
    """`returns.project` emits null (never 0.0) for a player with no return
    history. Null is not zero: a 0.0 would claim the model measured this
    player and found no returns, which is a different fact from never having
    seen them return a kick.

    The seeded board gives return history ONLY to the first five RBs and WRs,
    so every QB and TE is a genuine no-history case.
    """
    _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    # p0xxx are the QBs -- none of them returned a kick in the seeded history.
    qbs = frame.filter(pl.col("player_uid").str.starts_with("p0"))
    assert qbs.height > 0
    assert qbs["ret_yds"].null_count() == qbs.height
    # ...and their ret_yds POINTS are 0.0 contribution, because a null stat
    # contributes nothing to a total. The distinction is preserved in the
    # `ret_yds` column, which stays null.
    assert set(qbs["ret_yds_points"].to_list()) == {0.0}


# ---------------------------------------------------------------------------
# Requirement 2: skill-position filter before the milestone fit.
# ---------------------------------------------------------------------------


def test_milestone_fit_survives_non_skill_positions_in_historical_stats(cfg, con, r):
    """Requirement 2. `_seed_a_full_board` deliberately seeds six cornerbacks
    with 34 weeks of `pass_yds = 0.0` each -- fumble-lateral rows, exactly
    what the real `historical_stats` carries. Their season-total SD is
    exactly 0.0, so `milestone._ols` RAISES "insufficient variance".

    That guard is CORRECT and must not be softened in `milestone.py`. Filtering
    to QB/RB/WR/TE is the caller's precondition, and this module is the caller.
    Without the filter this test raises ValueError rather than failing an
    assertion -- which is the point.
    """
    _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    # High-volume RB/WR must carry a real milestone bonus -- the systematic
    # underrating spec section 1 declared is exactly what this corrects.
    top_rb = frame.filter(pl.col("position") == "RB").sort(
        "points", descending=True
    ).head(1)
    assert top_rb["milestone_points"][0] > 0.0


def test_a_board_with_no_projections_fails_closed(cfg, con, r):
    """An empty snapshot must raise, never return an empty-but-valid frame.
    A zero-row board is indistinguishable at a glance from a real one and the
    failure would be discovered at the draft table."""
    _registry(cfg, [])
    with pytest.raises(ValueError, match="no scored players"):
        board.build(con, r, season=SEASON, as_of=AS_OF,
                    strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)


def test_adp_cutoff_requires_an_adp_frame(cfg, con, r):
    """`baseline.compute` needs `adp` for the adp_cutoff strategy and raises
    without it. `build` must supply one from the ADP snapshot -- and when no
    snapshot exists, fail closed with a message naming the remedy rather than
    silently falling back to another strategy."""
    _seed_a_full_board(con, cfg)

    with pytest.raises(ValueError, match="adp"):
        board.build(con, r, season=SEASON, as_of=AS_OF,
                    strategy="adp_cutoff", profile=DISABLED_RISK, cfg=cfg)


def test_tiers_are_contiguous_in_vor_order_within_each_position(cfg, con, r):
    """Spec 5.7 invariant. `tiers.assign` relabels GMM components by
    descending mean VOR precisely so tier 1 is the top block -- but that is a
    property of the composed board, measured here on the frame `build`
    returns, not assumed from the unit test one layer down."""
    _seed_a_full_board(con, cfg)

    frame = board.build(con, r, season=SEASON, as_of=AS_OF,
                        strategy="worst_starter", profile=DISABLED_RISK, cfg=cfg)

    for position in frame["position"].unique().to_list():
        pos_frame = (
            frame.filter(
                (pl.col("position") == position) & pl.col("vor").is_not_null()
            )
            .sort("vor", descending=True)
        )
        tiers_in_vor_order = pos_frame["tier"].to_list()
        # Contiguity: sorted by descending VOR, the tier sequence must be
        # non-decreasing. Any dip means a better-VOR player landed in a worse
        # tier than someone below them -- interleaved tiers.
        assert tiers_in_vor_order == sorted(tiers_in_vor_order), (
            f"tiers are not contiguous in VOR order for {position}:"
            f" {tiers_in_vor_order}"
        )


def test_adp_snapshot_path_resolves_against_cfg_root_not_the_process_cwd(
    cfg, con, r, tmp_path, monkeypatch
):
    """`adp_cutoff` -- the SHIPPED DEFAULT strategy -- must not depend on CWD.

    `snapshot_log.path` is stored relative to the repo root
    (`snapshot.write_snapshot` writes `rel.as_posix()`), so reading it as a
    bare relative path only works while the process CWD happens to equal
    `cfg.root`. It does in production, which is why this survived; run the CLI
    from any other directory, or hand it an isolated Config, and the default
    strategy raised FileNotFoundError.

    The test CHANGES DIRECTORY, because that is the entire condition the bug
    depended on -- a fixture that stayed in the root could not express it.
    """
    import os

    from ffdraft import pipeline
    from ffdraft.data import snapshot
    from ffdraft.engine import board as board_mod

    adp = pl.DataFrame(
        {
            "fantasypros_id": ["1", "2"],
            "merge_name": ["aaa", "bbb"],
            "adp": [1.0, 2.0],
        }
    )
    snapshot.write_snapshot(
        cfg, con, "fantasypros", pipeline.backtest_adp_entity(2024), adp,
        retention_class="reference",
        now=datetime(2026, 8, 25, 6, 0, 0, tzinfo=timezone.utc),
    )
    con.execute(
        "INSERT INTO player_xref (source, source_player_id, player_uid,"
        " confidence, method, first_seen_at, last_seen_at)"
        " VALUES ('fantasypros', '1', 'p00001', 1.0, 'exact', now(), now()),"
        "        ('fantasypros', '2', 'p00002', 1.0, 'exact', now(), now())"
    )

    # Somewhere that is definitively NOT cfg.root.
    elsewhere = tmp_path / "somewhere_else"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert os.getcwd() != str(cfg.root)

    frame = board_mod._adp_frame(cfg, con, 2024)

    assert frame.height == 2
    assert set(frame["player_uid"]) == {"p00001", "p00002"}
