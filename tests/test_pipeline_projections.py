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
    counts = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert counts.loaded == 0
    assert counts.skipped_unresolved == 1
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
    counts = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert counts.loaded == 1
    assert counts.skipped_unresolved == 0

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
    counts = pipeline._load_projections(
        con, frame, source="fantasypros", season=2026, as_of=pipeline._utcnow()
    )
    assert counts.loaded == 1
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
    counts = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert counts.loaded == 0
    assert counts.skipped_unresolved == 1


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
    counts = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert (counts.loaded, counts.skipped_unresolved) == (0, 1)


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
    counts = pipeline._load_projections(
        con, frame2, source="sleeper", season=2026, as_of=as_of
    )
    assert counts.loaded == 1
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


def _stub_all_projection_fetches(monkeypatch, con) -> None:
    """Replace every adapter's fetch/to_records with an in-memory stub.

    NO NETWORK: the repo's real .env holds a live FANTASYPROS_API_KEY, so a
    pull_projections test that let any adapter reach httpx would make a real
    API call during the suite. Both halves are stubbed -- fetch so nothing
    leaves the process, to_records so the frame is a hand-built one whose ids
    resolve against the xref rows the test inserted.
    """
    from ffdraft.projections.sources import espn_proj, fantasypros_proj, sleeper_proj

    def _frame_for(source: str, player_id: str) -> pl.DataFrame:
        return _frame(
            [{"source": source, "source_player_id": player_id, "player_uid": None,
              "rush_yds": 100.0}]
        )

    def _positional(source: str):
        """One DISTINCT player per to_records call.

        FantasyPros and Sleeper are position-scoped, so _pull_one_projection
        calls to_records once per position and concatenates. A stub returning
        the SAME row every time would build a frame with six identical rows and
        trip player_projections' primary key -- an artifact of the stub, not of
        the code under test. Handing back a different id per call mirrors what
        the real adapters do: each position yields its own players.
        """
        calls = {"n": 0}

        def _to_records(*a, **k):
            calls["n"] += 1
            return _frame_for(source, f"p{calls['n']}")

        return _to_records

    monkeypatch.setattr(
        fantasypros_proj, "fetch", lambda *a, **k: ({}, b"{}")
    )
    monkeypatch.setattr(
        fantasypros_proj, "to_records", _positional("fantasypros")
    )
    monkeypatch.setattr(sleeper_proj, "fetch", lambda *a, **k: ({}, b"{}"))
    monkeypatch.setattr(sleeper_proj, "to_records", _positional("sleeper"))
    monkeypatch.setattr(espn_proj, "fetch", lambda *a, **k: ({}, b"{}"))
    monkeypatch.setattr(espn_proj, "to_records", _positional("espn"))


def test_one_pull_stamps_a_single_as_of_across_every_source(cfg, con, monkeypatch):
    """THE ensemble invariant: one pull, one as_of, for all three sources.

    projection_ensemble's aggregate() groups by (player_uid, season, as_of,
    stat). When each source stamps its own timestamp -- seconds apart, because
    each fetch takes time -- no two sources ever share an as_of, so a group can
    only ever contain ONE source. The consensus mean is then that one source's
    value, source_count is always 1, and the stddev is always NULL: the entire
    point of the ensemble silently produces nothing, with no error anywhere.
    Pinning count(DISTINCT as_of) == 1 is what makes that failure loud.
    """
    for source in pipeline.PROJECTION_SOURCES:
        for n in range(1, 7):
            _xref(con, source, f"p{n}", f"p{n:05d}")
    _stub_all_projection_fetches(monkeypatch, con)

    results = pipeline.pull_projections(
        cfg, con, client=object(), season=2026,
        limiter=object(), api_key="test-key-not-real",
    )
    assert [r.error for r in results] == [None, None, None]
    assert [r.row_count for r in results] == [
        len(pipeline._FANTASYPROS_POSITIONS), len(pipeline._SLEEPER_POSITIONS), 1,
    ]

    distinct = con.execute(
        "SELECT count(DISTINCT as_of) FROM player_projections"
    ).fetchone()[0]
    assert distinct == 1, (
        f"expected one as_of for the whole pull, got {distinct} --"
        " the ensemble cannot group across sources"
    )
    sources = con.execute(
        "SELECT count(DISTINCT source) FROM player_projections"
    ).fetchone()[0]
    assert sources == len(pipeline.PROJECTION_SOURCES)


def test_the_run_as_of_is_the_one_written_to_every_row(cfg, con, monkeypatch):
    """Stronger than 'they agree': the stamped instant must be the RUN's own.

    Pinning the exact value rules out the near-miss fix where each source still
    makes its own timestamp and they merely happen to collide at whatever
    resolution the assertion looks at. player_projections.as_of is a bare
    TIMESTAMP, so DuckDB stores the aware instant as its naive local
    equivalent; the comparison is therefore against that same conversion, not
    against a tz-aware value the column cannot hold."""
    for source in pipeline.PROJECTION_SOURCES:
        for n in range(1, 7):
            _xref(con, source, f"p{n}", f"p{n:05d}")
    _stub_all_projection_fetches(monkeypatch, con)

    fixed = datetime(2026, 8, 23, 7, 20, 40, 301249, tzinfo=timezone.utc)
    monkeypatch.setattr(pipeline, "_utcnow", lambda: fixed)

    pipeline.pull_projections(
        cfg, con, client=object(), season=2026,
        limiter=object(), api_key="test-key-not-real",
    )
    stamps = [
        r[0] for r in con.execute(
            "SELECT DISTINCT as_of FROM player_projections"
        ).fetchall()
    ]
    assert len(stamps) == 1
    assert stamps[0] == fixed.astimezone().replace(tzinfo=None)

    # And the snapshot log agrees with the rows it produced, for all three.
    logged = con.execute(
        "SELECT DISTINCT pulled_at FROM snapshot_log WHERE entity = ?",
        [pipeline.PROJECTION_ENTITY],
    ).fetchall()
    assert [r[0] for r in logged] == stamps


def test_a_repeated_source_player_id_is_skipped_first_wins_not_a_crash(cfg, con):
    """FantasyPros and Sleeper are pulled PER POSITION and the frames are
    concatenated, so nothing guarantees a player appears under exactly one
    position. A repeated (source, source_player_id) must be dropped and
    counted -- first occurrence wins -- exactly as _load_player_attributes
    already does for the same hazard.

    Without the guard the second row collides on player_projections' primary
    key mid-executemany. DuckDB's executemany is NOT atomic, so the rows
    already inserted stay committed while pull_projections' per-source except
    reports `0 players loaded` for that source: a partially written board that
    the summary says is empty.
    """
    _xref(con, "fantasypros", "12345", "p00001")
    frame = _frame(
        [
            {"source": "fantasypros", "source_player_id": "12345",
             "player_uid": None, "rush_yds": 100.0},
            # The SAME id again, as a second position response would carry it.
            {"source": "fantasypros", "source_player_id": "12345",
             "player_uid": None, "rush_yds": 900.0},
        ]
    )

    counts = pipeline._load_projections(
        con, frame, source="fantasypros", season=2026, as_of=pipeline._utcnow()
    )

    assert counts.loaded == 1
    assert counts.skipped_unresolved == 0
    assert counts.skipped_duplicate_id == 1
    # FIRST wins, deliberately -- a last-write-wins collapse would silently
    # keep the WRONG row.
    value = con.execute(
        "SELECT value FROM player_projections WHERE stat = 'rush_yds'"
    ).fetchall()
    assert value == [(100.0,)]


def test_a_duplicate_id_does_not_abort_the_rest_of_the_source(cfg, con):
    """The whole point of the dedup: one repeated upstream row must not
    destroy every other player in the frame. Before the guard this raised a
    ConstraintException mid-executemany and left an arbitrary committed
    prefix behind."""
    _xref(con, "fantasypros", "1", "p00001")
    _xref(con, "fantasypros", "2", "p00002")
    _xref(con, "fantasypros", "3", "p00003")
    frame = _frame(
        [
            {"source": "fantasypros", "source_player_id": "1",
             "player_uid": None, "rush_yds": 10.0},
            {"source": "fantasypros", "source_player_id": "1",
             "player_uid": None, "rush_yds": 20.0},
            {"source": "fantasypros", "source_player_id": "2",
             "player_uid": None, "rush_yds": 30.0},
            {"source": "fantasypros", "source_player_id": "3",
             "player_uid": None, "rush_yds": 40.0},
        ]
    )

    counts = pipeline._load_projections(
        con, frame, source="fantasypros", season=2026, as_of=pipeline._utcnow()
    )

    assert counts.loaded == 3
    assert counts.skipped_duplicate_id == 1
    uids = con.execute(
        "SELECT player_uid FROM player_projections ORDER BY player_uid"
    ).fetchall()
    assert uids == [("p00001",), ("p00002",), ("p00003",)]


def test_duplicate_id_count_is_separate_from_unresolved_count(cfg, con):
    """Two different upstream problems -- a repeated row versus an id identity
    resolution has never seen -- must not be merged into one opaque number;
    they have different remedies. Same policy as PullResult's separate
    skipped_null_id / skipped_duplicate_id counters."""
    _xref(con, "fantasypros", "1", "p00001")
    frame = _frame(
        [
            {"source": "fantasypros", "source_player_id": "1",
             "player_uid": None, "rush_yds": 10.0},
            {"source": "fantasypros", "source_player_id": "1",
             "player_uid": None, "rush_yds": 20.0},
            {"source": "fantasypros", "source_player_id": "unknown",
             "player_uid": None, "rush_yds": 30.0},
        ]
    )

    counts = pipeline._load_projections(
        con, frame, source="fantasypros", season=2026, as_of=pipeline._utcnow()
    )

    assert counts.loaded == 1
    assert counts.skipped_duplicate_id == 1
    assert counts.skipped_unresolved == 1


def test_projection_pull_result_carries_the_duplicate_id_count(cfg, con):
    """Surfaced on the result the same way skipped_unresolved is, so the CLI
    summary can report it -- a source quietly losing rows is exactly what a
    summary exists to catch (docs/DEFERRED.md 6.10)."""
    result = pipeline.ProjectionPullResult(
        "fantasypros", 5, "snap", skipped_duplicate_id=2
    )
    assert result.skipped_duplicate_id == 2
