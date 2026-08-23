"""Golden-file tests for the scoring engine -- the most correctness-critical
code in the project (parent spec section 7).

A mis-applied scoring rule does not crash. It produces a confidently wrong
number that looks entirely plausible, and every downstream ranking inherits it
silently. Every golden case below therefore pins a customization of league
512030 that differs from Yahoo's defaults, i.e. exactly the values a
reasonable-looking implementation would get wrong:

  * `rec = 1.0` (full PPR, not Yahoo's 0.5)
  * `pass_ints = -3.0` (not Yahoo's -1)
  * `ret_yds = 0.05` (Yahoo's default is 0 -- return yards are free points here)
  * `def_int = 3.0`, `def_fr = 4.0` (Yahoo's defaults are 2 and 2)
  * FUMBLES STACK: a lost fumble fires BOTH `fumbles` and `fumbles_lost`,
    costing -3 total. Confirmed against the real settings page; not a bug.

And the null-safety cases, which matter more than the arithmetic ones:
NULL IS NOT ZERO. A stat no source projected is None and must contribute
nothing. For the tiered DST stats that distinction is enormous -- a
`def_pa = None` read as 0.0 would award the top 10.0 points-allowed tier to
every defense nobody projected, which is the single most dangerous silent
failure available in this file (no source in this project reliably projects
`def_pa`).

NO NETWORK. Rules come from the repo's `league.toml`; `score_board` tests
insert `projection_ensemble` rows directly into an isolated DuckDB.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ffdraft.data import db
from ffdraft.scoring import engine, rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local rather than shared: tests/conftest.py has no `con` fixture,
    and tests/test_ensemble.py and tests/test_pipeline_coverage.py each do
    exactly this. This file must not invent a shared one.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


SEASON = 2026
AS_OF = datetime(2026, 8, 23, tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# score_stat_line -- the golden file
# --------------------------------------------------------------------------


def test_golden_full_ppr_receiver(r):
    """100 rec, 1400 rec yds, 10 rec TD.
    100*1.0 + 1400*0.1 + 10*6.0 = 100 + 140 + 60 = 300.0"""
    stats = {"rec": 100.0, "rec_yds": 1400.0, "rec_tds": 10.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(300.0)


def test_golden_quarterback_with_interceptions(r):
    """4500 pass yds, 35 pass TD, 12 INT.
    4500*0.04 + 35*4 + 12*(-3) = 180 + 140 - 36 = 284.0
    Uses the league's -3 INT, NOT Yahoo's default -1."""
    stats = {"pass_yds": 4500.0, "pass_tds": 35.0, "pass_ints": 12.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(284.0)


def test_golden_lost_fumble_costs_three_because_penalties_stack(r):
    """1 fumble that is lost: -1 (fumbles) + -2 (fumbles_lost) = -3.0"""
    stats = {"fumbles": 1.0, "fumbles_lost": 1.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(-3.0)


def test_golden_return_yards_are_scored(r):
    """This league scores return yards at 20/pt; Yahoo's default is 0.
    600 ret yds * 0.05 = 30.0"""
    stats = {"ret_yds": 600.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(30.0)


def test_golden_kicker_uses_distance_tiers(r):
    """10 FG 20-29 (3), 8 FG 40-49 (4), 5 FG 50+ (5), 40 XP (1), 2 missed 30-39 (-1)
    10*3 + 8*4 + 5*5 + 40*1 + 2*(-1) = 30+32+25+40-2 = 125.0"""
    stats = {"fg_20_29": 10.0, "fg_40_49": 8.0, "fg_50p": 5.0,
             "xp_made": 40.0, "fg_miss_30_39": 2.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(125.0)


def test_golden_defense_with_both_tier_tables(r):
    """45 sacks(1), 18 INT(3), 12 FR(4), 4 TD(6), 1 safety(2),
    plus points-allowed 17.0 -> 14-20 tier = 1.0
    plus yards-allowed 320.0 -> 300-399 tier = 0.0
    45 + 54 + 48 + 24 + 2 + 1 + 0 = 174.0"""
    stats = {"def_sacks": 45.0, "def_int": 18.0, "def_fr": 12.0,
             "def_td": 4.0, "def_safety": 1.0, "def_pa": 17.0, "def_ya": 320.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(174.0)


def test_a_null_stat_contributes_nothing_and_does_not_raise(r):
    """None means 'not projected'. It must not be read as 0.0 and must not
    crash the dot product."""
    stats = {"rec": 50.0, "rec_yds": None, "pass_yds": None}
    assert engine.score_stat_line(stats, r) == pytest.approx(50.0)


def test_an_unscored_stat_in_the_line_is_ignored_not_an_error(r):
    """pass_att is projected but carries no points in this league."""
    stats = {"pass_att": 500.0, "pass_tds": 1.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(4.0)


# --------------------------------------------------------------------------
# The tiered-null trap
# --------------------------------------------------------------------------


def test_null_points_allowed_is_not_scored_as_a_shutout(r):
    """The most dangerous silent failure in this file.

    `def_pa = None` means nobody projected points allowed. Reading it as 0.0
    would hit the tier lookup at 0 and award the top 10.0 shutout tier to
    every unprojected defense, inflating them by 10 points apiece. No source
    in this project reliably projects def_pa, so this is not hypothetical.
    """
    stats = {"def_sacks": 40.0, "def_pa": None}
    assert engine.score_stat_line(stats, r) == pytest.approx(40.0)


def test_null_yards_allowed_is_not_scored_as_zero_yards(r):
    """Same trap on the yards table: 0 yards allowed sits in the top 6.0 tier."""
    stats = {"def_sacks": 40.0, "def_ya": None}
    assert engine.score_stat_line(stats, r) == pytest.approx(40.0)


def test_a_defense_missing_both_tier_stats_scores_only_its_counting_stats(r):
    """40 sacks * 1.0 + 10 INT * 3.0 = 70.0, with neither tier table firing."""
    stats = {"def_sacks": 40.0, "def_int": 10.0, "def_pa": None, "def_ya": None}
    assert engine.score_stat_line(stats, r) == pytest.approx(70.0)


def test_an_absent_tier_stat_is_the_same_as_a_null_one(r):
    """Omitting def_pa entirely must score identically to projecting it None --
    otherwise the engine's answer depends on whether the pivot emitted a
    column, which is an implementation detail of score_board."""
    absent = engine.score_stat_line({"def_sacks": 40.0}, r)
    explicit_null = engine.score_stat_line({"def_sacks": 40.0, "def_pa": None}, r)
    assert absent == pytest.approx(explicit_null)


def test_a_genuine_zero_points_allowed_does_score_the_shutout_tier(r):
    """The mirror image: an actual 0.0 projection IS a shutout and must score
    the top tier. If this and the None test do not both pass, the engine is
    conflating 'not projected' with 'projected zero'."""
    stats = {"def_pa": 0.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(10.0)


def test_tier_boundaries_are_inclusive_lower_bounds(r):
    """21.0 points allowed sits exactly on the 21 boundary -> 0.0, not the
    14-tier's 1.0. An off-by-one here shifts every defense by a full tier."""
    assert engine.score_stat_line({"def_pa": 20.999}, r) == pytest.approx(1.0)
    assert engine.score_stat_line({"def_pa": 21.0}, r) == pytest.approx(0.0)


def test_an_empty_stat_line_scores_zero(r):
    stats: dict[str, float | None] = {}
    assert engine.score_stat_line(stats, r) == pytest.approx(0.0)


# --------------------------------------------------------------------------
# score_board
# --------------------------------------------------------------------------


def _ensemble_row(con, player_uid, stat, mean, source_count, *,
                  season=SEASON, as_of=AS_OF, stddev=None):
    con.execute(
        "INSERT INTO projection_ensemble (player_uid, season, as_of, stat,"
        " mean, stddev, source_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [player_uid, season, as_of, stat, mean, stddev, source_count],
    )


def test_score_board_scores_one_player_from_ensemble_rows(cfg, con, r):
    """The same full-PPR receiver as the golden case, arriving through the DB."""
    _ensemble_row(con, "p00001", "rec", 100.0, 3)
    _ensemble_row(con, "p00001", "rec_yds", 1400.0, 3)
    _ensemble_row(con, "p00001", "rec_tds", 10.0, 3)

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.columns == ["player_uid", "points", "stat_source_count"]
    assert board.height == 1
    row = board.row(0, named=True)
    assert row["player_uid"] == "p00001"
    assert row["points"] == pytest.approx(300.0)


def test_score_board_returns_one_row_per_player(cfg, con, r):
    _ensemble_row(con, "p00001", "rec", 100.0, 3)
    _ensemble_row(con, "p00002", "pass_tds", 35.0, 2)
    _ensemble_row(con, "p00002", "pass_ints", 12.0, 2)

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.height == 2
    points = dict(zip(board["player_uid"], board["points"]))
    assert points["p00001"] == pytest.approx(100.0)
    # 35*4 + 12*(-3) = 140 - 36 = 104.0
    assert points["p00002"] == pytest.approx(104.0)


def test_score_board_stat_source_count_counts_stats_not_sources(cfg, con, r):
    """`stat_source_count` is the number of ensembled stat rows behind a
    player's score -- the thinness signal Task 10 exports so a one-line
    projection cannot masquerade as a full consensus."""
    _ensemble_row(con, "p00001", "rec", 100.0, 3)
    _ensemble_row(con, "p00001", "rec_yds", 1400.0, 3)
    _ensemble_row(con, "p00002", "rec", 40.0, 1)

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    counts = dict(zip(board["player_uid"], board["stat_source_count"]))
    assert counts["p00001"] == 2
    assert counts["p00002"] == 1


def test_score_board_ignores_other_seasons_and_as_ofs(cfg, con, r):
    """Scoring must be pinned to exactly one (season, as_of) snapshot. Mixing
    snapshots would double-count a player across pulls."""
    _ensemble_row(con, "p00001", "rec", 100.0, 3)
    _ensemble_row(con, "p00001", "rec", 999.0, 3, season=2025)
    _ensemble_row(con, "p00001", "rec", 999.0, 3,
                  as_of=datetime(2026, 8, 1, tzinfo=timezone.utc))

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.height == 1
    assert board.row(0, named=True)["points"] == pytest.approx(100.0)


def test_score_board_skips_unscored_stats_without_error(cfg, con, r):
    """pass_att is in the canonical vocabulary and gets ensembled, but carries
    no points here. It must not raise and must not contribute."""
    _ensemble_row(con, "p00001", "pass_att", 500.0, 3)
    _ensemble_row(con, "p00001", "pass_tds", 1.0, 3)

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.row(0, named=True)["points"] == pytest.approx(4.0)


def test_score_board_does_not_award_the_shutout_tier_to_an_unprojected_defense(
    cfg, con, r
):
    """End-to-end version of the null-tier trap: a DST with no def_pa row at
    all must not be scored as though it allowed zero points."""
    _ensemble_row(con, "p00003", "def_sacks", 40.0, 2)

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.row(0, named=True)["points"] == pytest.approx(40.0)


def test_score_board_treats_a_null_mean_as_not_projected(cfg, con, r):
    """A NULL `mean` in the ensemble table is 'no projection', not zero -- and
    for def_pa it must not fall into the top tier."""
    _ensemble_row(con, "p00003", "def_sacks", 40.0, 2)
    _ensemble_row(con, "p00003", "def_pa", None, 0)

    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.row(0, named=True)["points"] == pytest.approx(40.0)


def test_score_board_on_an_empty_ensemble_returns_an_empty_typed_frame(cfg, con, r):
    """Fail-closed shape, not a crash: callers get the real columns so a
    downstream select cannot fail with a confusing KeyError."""
    board = engine.score_board(con, r, season=SEASON, as_of=AS_OF)

    assert board.height == 0
    assert board.columns == ["player_uid", "points", "stat_source_count"]
