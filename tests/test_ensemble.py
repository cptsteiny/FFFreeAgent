"""Cross-source projection ensemble: unweighted mean + sample stddev, per stat.

Four rules from the approved design spec Sec 4, all enforced here:
1. Unweighted mean over the sources that have each stat.
2. Missing is skipped, never zeroed -- a stat 2 of 3 sources projected is the
   mean of those 2, and a missing source must never pull the mean toward zero.
3. No trimming -- at n=2-3 dropping the high and low would discard most of
   the evidence.
4. No weights -- Phase 2's backtest fits them; inventing weights now would
   prejudge that open question.

`stddev` is the SAMPLE standard deviation and MUST be None (not 0.0) when
`source_count == 1`: a single observation has no dispersion, and 0.0 would
falsely claim certainty.

NO NETWORK. Each test inserts player_projections rows directly via the `con`
fixture -- no adapters, no live calls. Per the brief's implementer note, each
test writes its own inserts explicitly; there is no shared helper that would
hide which rows a given assertion depends on.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ffdraft.data import db
from ffdraft.projections import ensemble


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local rather than shared: this mirrors tests/test_pipeline_coverage.py
    and tests/test_pipeline_projections.py, which do exactly the same thing.
    There is no shared `con` fixture in tests/conftest.py and this test file
    must not invent one.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


AS_OF = datetime(2026, 8, 23, tzinfo=timezone.utc)
SEASON = 2026


def _insert(con, player_uid: str, source: str, stat: str, value: float) -> None:
    con.execute(
        "INSERT INTO player_projections (player_uid, source, season, as_of,"
        " stat, value) VALUES (?, ?, ?, ?, ?, ?)",
        [player_uid, source, SEASON, AS_OF, stat, value],
    )


def test_mean_is_over_sources_that_have_the_stat_only(cfg, con):
    """Two of three sources project rush_yds; the mean is over those two.
    A missing source must not pull the mean toward zero."""
    _insert(con, "p00001", "fantasypros", "rush_yds", 100.0)
    _insert(con, "p00001", "sleeper", "rush_yds", 200.0)
    # espn does not project rush_yds for this player -- no row at all.

    n = ensemble.aggregate(con, season=SEASON, as_of=AS_OF)
    assert n == 1

    row = con.execute(
        "SELECT mean, source_count FROM projection_ensemble"
        " WHERE player_uid = 'p00001' AND stat = 'rush_yds'"
    ).fetchone()
    assert row is not None
    mean, source_count = row
    # (100 + 200) / 2 = 150, NOT (100 + 200 + 0) / 3 = 100.
    assert mean == pytest.approx(150.0)
    assert source_count == 2


def test_source_count_travels_with_every_stat(cfg, con):
    """A one-source projection must be visibly thinner than a three-source
    consensus, not silently equal to it."""
    # rec_yds: all three sources agree.
    _insert(con, "p00002", "fantasypros", "rec_yds", 900.0)
    _insert(con, "p00002", "sleeper", "rec_yds", 900.0)
    _insert(con, "p00002", "espn", "rec_yds", 900.0)
    # rec_td: only fantasypros projects it.
    _insert(con, "p00002", "fantasypros", "rec_td", 6.0)

    ensemble.aggregate(con, season=SEASON, as_of=AS_OF)

    rows = {
        stat: source_count
        for stat, source_count in con.execute(
            "SELECT stat, source_count FROM projection_ensemble"
            " WHERE player_uid = 'p00002'"
        ).fetchall()
    }
    assert rows["rec_yds"] == 3
    assert rows["rec_td"] == 1


def test_stddev_is_none_for_a_single_source(cfg, con):
    """One observation has no dispersion. 0.0 would claim false certainty."""
    _insert(con, "p00003", "fantasypros", "pass_yds", 4000.0)

    ensemble.aggregate(con, season=SEASON, as_of=AS_OF)

    row = con.execute(
        "SELECT stddev, source_count FROM projection_ensemble"
        " WHERE player_uid = 'p00003' AND stat = 'pass_yds'"
    ).fetchone()
    assert row is not None
    stddev, source_count = row
    assert source_count == 1
    assert stddev is None


def test_stddev_is_the_sample_deviation_for_multiple_sources(cfg, con):
    """Values 100 and 200 -> mean 150, sample stddev 70.7106..."""
    _insert(con, "p00004", "fantasypros", "rush_yds", 100.0)
    _insert(con, "p00004", "sleeper", "rush_yds", 200.0)

    ensemble.aggregate(con, season=SEASON, as_of=AS_OF)

    row = con.execute(
        "SELECT mean, stddev FROM projection_ensemble"
        " WHERE player_uid = 'p00004' AND stat = 'rush_yds'"
    ).fetchone()
    assert row is not None
    mean, stddev = row
    assert mean == pytest.approx(150.0)
    assert stddev == pytest.approx(70.71067811865476)


def test_no_trimming_occurs_at_small_source_counts(cfg, con):
    """Values 10, 20, 300 with n=3: the mean is 110.0. Trimming the high and
    low would give 20.0 and discard two thirds of the evidence."""
    _insert(con, "p00005", "fantasypros", "rush_yds", 10.0)
    _insert(con, "p00005", "sleeper", "rush_yds", 20.0)
    _insert(con, "p00005", "espn", "rush_yds", 300.0)

    ensemble.aggregate(con, season=SEASON, as_of=AS_OF)

    row = con.execute(
        "SELECT mean, source_count FROM projection_ensemble"
        " WHERE player_uid = 'p00005' AND stat = 'rush_yds'"
    ).fetchone()
    assert row is not None
    mean, source_count = row
    assert mean == pytest.approx(110.0)
    assert source_count == 3
