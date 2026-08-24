# tests/test_pipeline_historical.py
import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db
from ffdraft.identity.registry import Registry, RegistryEntry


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


def _seed_registry(cfg, entries: list[RegistryEntry]) -> None:
    """Write a registry _load_historical can read gsis_id from.

    Uses the public save/load surface only (mirrors test_scoring_export.py's
    _seed_registry). The registry is append-only and read-only in Phase 2 --
    nothing here calls get_or_assign.
    """
    Registry(entries).save(cfg)


def test_new_tables_exist_in_the_schema():
    for t in ("historical_stats", "player_value", "backtest_results"):
        assert t in db.TABLES


def test_unresolved_source_ids_are_skipped_and_counted_never_invented(cfg, con):
    """Phase 2 reads identities; it must never assign one.

    No registry entry carries this gsis_id (there is no registry CSV at all
    here), so the row must be skipped and counted, never invented.
    """
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["does-not-exist"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_historical(cfg, con, frame, season=2024)
    assert loaded == 0
    assert skipped == 1


def test_a_resolvable_row_loads_via_registry_gsis_id(cfg, con):
    """nflverse's source_player_id IS the registry's gsis_id (format
    00-00XXXXX) -- player_xref carries no 'nflverse' rows because nflverse is
    a seed-only source (see _SEED_SOURCES), so resolution must go through
    the registry CSV, not player_xref.
    """
    _seed_registry(
        cfg,
        [RegistryEntry("p00001", "PLAYER", "Seed Player", gsis_id="00-0000001")],
    )
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["00-0000001"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_historical(cfg, con, frame, season=2024)
    assert (loaded, skipped) == (1, 0)
    got = con.execute(
        "SELECT player_uid, value FROM historical_stats WHERE stat='rush_yds'"
    ).fetchone()
    assert got == ("p00001", 50.0)


def test_reloading_the_same_season_replaces_rather_than_duplicating(cfg, con):
    """A second pull of a season must be a clean replace, matching how
    _load_projections handles re-runs."""
    _seed_registry(
        cfg,
        [RegistryEntry("p00001", "PLAYER", "Seed Player", gsis_id="00-0000001")],
    )
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["00-0000001"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    pipeline._load_historical(cfg, con, frame, season=2024)
    pipeline._load_historical(cfg, con, frame, season=2024)
    n = con.execute("SELECT count(*) FROM historical_stats").fetchone()[0]
    assert n == 1
