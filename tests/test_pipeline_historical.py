# tests/test_pipeline_historical.py
import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local rather than shared: mirrors tests/test_ensemble.py. There is
    no shared `con` fixture in tests/conftest.py and this test file must not
    invent one.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def test_new_tables_exist_in_the_schema():
    for t in ("historical_stats", "player_value", "backtest_results"):
        assert t in db.TABLES


def test_unresolved_source_ids_are_skipped_and_counted_never_invented(cfg, con):
    """Phase 2 reads identities; it must never assign one."""
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["does-not-exist"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_historical(con, frame, season=2024)
    assert loaded == 0
    assert skipped == 1


def test_a_resolvable_row_loads(cfg, con):
    con.execute(
        "INSERT INTO player_xref VALUES (?,?,?,?,?,?,?)",
        ["p00001", "nflverse", "00-0000001", 1.0, "seed",
         "2026-01-01 00:00:00", "2026-01-01 00:00:00"],
    )
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["00-0000001"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_historical(con, frame, season=2024)
    assert (loaded, skipped) == (1, 0)
    got = con.execute(
        "SELECT player_uid, value FROM historical_stats WHERE stat='rush_yds'"
    ).fetchone()
    assert got == ("p00001", 50.0)


def test_reloading_the_same_season_replaces_rather_than_duplicating(cfg, con):
    """A second pull of a season must be a clean replace, matching how
    _load_projections handles re-runs."""
    con.execute(
        "INSERT INTO player_xref VALUES (?,?,?,?,?,?,?)",
        ["p00001", "nflverse", "00-0000001", 1.0, "seed",
         "2026-01-01 00:00:00", "2026-01-01 00:00:00"],
    )
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["00-0000001"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    pipeline._load_historical(con, frame, season=2024)
    pipeline._load_historical(con, frame, season=2024)
    n = con.execute("SELECT count(*) FROM historical_stats").fetchone()[0]
    assert n == 1
