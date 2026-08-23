"""Projection storage schema, identity resolution, and the pull pipeline.

Two rules this unit exists to enforce, both tested here directly rather than
through the CLI or a live fetch:

1. Phase 1 READS the registry, it never writes it. A projection row whose
   (source, source_player_id) has no player_xref entry is skipped and counted,
   never loaded under a placeholder or invented uid.
2. Null is not zero. A stat a source did not project produces NO ROW in
   player_projections -- an absent row, not a 0.0 row.

NO NETWORK. Every test here drives `_load_projections` / `_pull_one_projection`
with hand-built frames and stub adapters. The repo has a real .env with a live
FANTASYPROS_API_KEY, so any test touching an env-sourced Config field must
monkeypatch it -- see tests/conftest.py's clean_config_env.
"""
from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db
from ffdraft.projections import vocabulary


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local rather than shared: this mirrors tests/test_pipeline_coverage.py,
    which does exactly the same thing. There is no shared `con` fixture in
    tests/conftest.py and this test file must not invent one.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def _xref(con, source: str, source_player_id: str, player_uid: str) -> None:
    """Insert a resolvable player_xref row -- the ONLY way a projection resolves.

    Written directly rather than via Registry.get_or_assign on purpose: this
    phase must never assign a uid, so its tests must never call the assigner
    either.
    """
    now = datetime(2026, 8, 23, tzinfo=timezone.utc)
    con.execute(
        "INSERT INTO player_xref (player_uid, source, source_player_id, confidence,"
        " method, first_seen_at, last_seen_at) VALUES (?, ?, ?, 1.0, 'test', ?, ?)",
        [player_uid, source, source_player_id, now, now],
    )


def _frame(rows: list[dict]) -> pl.DataFrame:
    """A full-schema projection frame, exactly as an adapter emits one.

    Building through vocabulary.SCHEMA rather than inferring dtypes keeps these
    frames honest: an all-None stat column must be Float64, not Null, or the
    test would be exercising a frame no adapter can actually produce.
    """
    filled = [{c: row.get(c) for c in vocabulary.PROJECTION_COLUMNS} for row in rows]
    return pl.DataFrame(
        filled, schema=vocabulary.SCHEMA
    ).select(vocabulary.PROJECTION_COLUMNS)


def test_projection_tables_exist_in_the_schema():
    assert "player_projections" in db.TABLES
    assert "projection_ensemble" in db.TABLES


def test_unresolved_source_ids_are_skipped_and_counted_never_invented(cfg, con):
    """Phase 1 reads identities; it must never assign one. A projection for a
    player with no player_xref row is dropped and reported, not loaded under a
    placeholder uid."""
    frame = _frame(
        [{"source": "sleeper", "source_player_id": "does-not-exist",
          "player_uid": None, "rush_yds": 100.0}]
    )
    loaded, skipped = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert loaded == 0
    assert skipped == 1
    # And nothing at all landed -- not even under a placeholder.
    assert con.execute("SELECT count(*) FROM player_projections").fetchone()[0] == 0


def test_null_stats_are_not_written_as_zero_rows(cfg, con):
    """Long format: an unprojected stat is an ABSENT row. Writing 0.0 would
    make 'no projection' indistinguishable from 'projected zero'."""
    _xref(con, "sleeper", "1875", "p00042")
    frame = _frame(
        [{"source": "sleeper", "source_player_id": "1875", "player_uid": None,
          "rush_yds": 100.0, "pass_yds": None}]
    )
    loaded, skipped = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert loaded == 1
    assert skipped == 0

    n_pass = con.execute(
        "SELECT count(*) FROM player_projections WHERE stat = 'pass_yds'"
    ).fetchone()[0]
    n_rush = con.execute(
        "SELECT count(*) FROM player_projections WHERE stat = 'rush_yds'"
    ).fetchone()[0]
    assert n_pass == 0
    assert n_rush == 1


def test_a_projected_zero_is_kept_and_is_distinct_from_an_absent_row(cfg, con):
    """The other half of 'null is not zero': a source that ACTIVELY projects
    0.0 must produce a real row with value 0.0. Dropping falsy values (rather
    than only None values) would erase that fact and make the two cases
    identical again from the opposite direction."""
    _xref(con, "fantasypros", "8000", "p00007")
    frame = _frame(
        [{"source": "fantasypros", "source_player_id": "8000", "player_uid": None,
          "rush_tds": 0.0, "pass_yds": None}]
    )
    loaded, _ = pipeline._load_projections(
        con, frame, source="fantasypros", season=2026, as_of=pipeline._utcnow()
    )
    assert loaded == 1
    rows = con.execute(
        "SELECT stat, value FROM player_projections ORDER BY stat"
    ).fetchall()
    assert rows == [("rush_tds", 0.0)]


def test_resolution_joins_on_source_too_not_just_the_id(cfg, con):
    """player_xref's primary key is (source, source_player_id): the same id
    string means different players in different sources. Joining on the id
    alone would resolve a sleeper projection against an espn xref row and
    attach a real, wrong uid -- a silent mis-identification, worse than a skip."""
    _xref(con, "espn", "1875", "p09999")  # same id string, DIFFERENT source
    frame = _frame(
        [{"source": "sleeper", "source_player_id": "1875", "player_uid": None,
          "rush_yds": 50.0}]
    )
    loaded, skipped = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert loaded == 0
    assert skipped == 1


def test_the_registry_is_never_written_by_a_projection_load(cfg, con, monkeypatch):
    """Hard guard on the append-only rule: if _load_projections ever reaches
    for Registry.get_or_assign, this test fails loudly instead of the invented
    uid quietly reaching the board."""
    from ffdraft.identity.registry import Registry

    def _boom(*args, **kwargs):  # pragma: no cover -- must never be called
        raise AssertionError("Phase 1 must never assign a player_uid")

    monkeypatch.setattr(Registry, "get_or_assign", _boom)

    frame = _frame(
        [{"source": "sleeper", "source_player_id": "unknown-id",
          "player_uid": None, "rush_yds": 12.0}]
    )
    loaded, skipped = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert (loaded, skipped) == (0, 1)


def test_reloading_the_same_source_and_as_of_replaces_rather_than_collides(cfg, con):
    """Re-running a pull at the same (source, season, as_of) must be a clean
    replace, not a primary-key violation -- the same delete-then-insert policy
    _load_player_attributes uses."""
    _xref(con, "sleeper", "1875", "p00042")
    as_of = pipeline._utcnow()
    frame = _frame(
        [{"source": "sleeper", "source_player_id": "1875", "player_uid": None,
          "rush_yds": 100.0}]
    )
    pipeline._load_projections(con, frame, source="sleeper", season=2026, as_of=as_of)
    frame2 = _frame(
        [{"source": "sleeper", "source_player_id": "1875", "player_uid": None,
          "rush_yds": 250.0}]
    )
    loaded, _ = pipeline._load_projections(
        con, frame2, source="sleeper", season=2026, as_of=as_of
    )
    assert loaded == 1
    rows = con.execute("SELECT stat, value FROM player_projections").fetchall()
    assert rows == [("rush_yds", 250.0)]


def test_one_source_failing_does_not_kill_the_others(cfg, con, monkeypatch):
    """pull_projections mirrors pull_all: a per-source try/except so a network
    hiccup on one source still lets the others complete, with the failure
    recorded on the result rather than raised."""
    _xref(con, "sleeper", "1875", "p00042")

    def _fake_pull_one(cfg_, con_, source, **kwargs):
        if source == "espn":
            raise RuntimeError("boom")
        return pipeline.ProjectionPullResult(source, 1, "snap-" + source)

    monkeypatch.setattr(pipeline, "_pull_one_projection", _fake_pull_one)

    results = pipeline.pull_projections(
        cfg, con, client=object(), season=2026, limiter=object(), api_key="k"
    )
    by_source = {r.source: r for r in results}
    assert set(by_source) == set(pipeline.PROJECTION_SOURCES)
    assert by_source["espn"].error == "boom"
    assert by_source["espn"].row_count == 0
    assert by_source["espn"].snapshot_id is None
    for name in pipeline.PROJECTION_SOURCES:
        if name != "espn":
            assert by_source[name].error is None
            assert by_source[name].row_count == 1


def test_skipped_unresolved_is_reported_per_source(cfg, con, monkeypatch):
    """The skip count must reach the caller, mirroring PullResult.skipped_null_id
    -- a source silently losing every row is exactly what a summary exists to
    catch."""
    result = pipeline.ProjectionPullResult("sleeper", 0, "snap", skipped_unresolved=7)
    assert result.skipped_unresolved == 7
    assert result.error is None
