"""Historical (backtest) projection + ADP ingestion -- Phase 2, Task 11.

NO NETWORK. Every test here monkeypatches the adapters' `fetch`/`to_records`.
The repo has a real .env with a live FANTASYPROS_API_KEY; a test that reached
the network would be both slow and non-deterministic, and would silently
depend on whatever upstream happens to be serving today.

The load-bearing test in this file is `test_each_season_gets_exactly_one_as_of`.
It guards the Phase 1 defect where each SOURCE stamped its own timestamp: the
fetches are seconds apart so no two sources ever shared
projection_ensemble.aggregate's (player_uid, season, as_of, stat) group key,
every player came back source_count = 1 with a NULL stddev, and the entire
cross-source consensus silently produced nothing while reporting success.
Do not delete that test.
"""
from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db, snapshot
from ffdraft.projections import vocabulary


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local, mirroring tests/test_pipeline_projections.py and
    tests/test_pipeline_coverage.py -- there is no shared `con` fixture in
    tests/conftest.py and this file must not invent one.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def _xref(con, source: str, source_player_id: str, player_uid: str) -> None:
    """Insert a resolvable player_xref row -- the ONLY way a projection resolves.

    Written directly rather than via Registry.get_or_assign: this phase READS
    the registry and must never assign a uid, so its tests must not call the
    assigner either.
    """
    now = datetime(2026, 8, 23, tzinfo=timezone.utc)
    con.execute(
        "INSERT INTO player_xref (player_uid, source, source_player_id, confidence,"
        " method, first_seen_at, last_seen_at) VALUES (?, ?, ?, 1.0, 'test', ?, ?)",
        [player_uid, source, source_player_id, now, now],
    )


def _frame(source_player_id: str, points: float) -> pl.DataFrame:
    """A one-row, full-schema projection frame, exactly as an adapter emits one."""
    row = {c: None for c in vocabulary.SCHEMA}
    row["source"] = "fantasypros"
    row["source_player_id"] = source_player_id
    row["display_name"] = "Test Player"
    row["position"] = "RB"
    row["team_abbr"] = "SF"
    row["pass_yds"] = points
    return pl.DataFrame([row], schema=vocabulary.SCHEMA)


def test_backtest_seasons_are_the_four_verified_ones():
    assert pipeline.BACKTEST_SEASONS == (2022, 2023, 2024, 2025)


def test_each_season_gets_exactly_one_as_of(cfg, con, monkeypatch):
    """The Phase 1 defect: per-source timestamps made the ensemble silently
    single-source. Historical pulls must not reintroduce it.

    One season, several position fetches, one ADP fetch -- and exactly ONE
    distinct as_of in player_projections for that season.
    """
    _xref(con, "fantasypros", "1", "p00001")

    monkeypatch.setattr(
        pipeline.fantasypros_proj, "fetch",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros_proj, "to_records",
        lambda payload: _frame("1", 100.0),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_consensus_rankings",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_players",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "rankings_to_adp",
        lambda *a, **k: pl.DataFrame(
            {c: [] for c in ["fantasypros_id", "display_name", "merge_name",
                             "position", "team_abbr", "adp", "ecr", "tier"]}
        ),
    )

    results = pipeline.pull_backtest_data(
        cfg, con, client=None, seasons=[2022],
        api_key="test-key", limiter=None,
    )

    assert len(results) == 1
    assert results[0].error is None, results[0].error

    (distinct_as_of,) = con.execute(
        "SELECT count(DISTINCT as_of) FROM player_projections WHERE season = ?",
        [2022],
    ).fetchone()
    assert distinct_as_of == 1


def test_adp_players_payload_is_scoped_to_the_pulled_season(
    cfg, con, monkeypatch
):
    """Historical ADP must not be joined from the CURRENT season's players.

    /nfl/players is not season-scoped in its path and defaults to today, so an
    unscoped fetch attaches 2026 ADP to a 2022 ranking -- look-ahead bias. The
    fix (measured live 2026-08-25) is the `year=` param, threaded as
    fetch_players(..., season=season). This asserts the pull actually passes
    it; without it a backtest drafts against ADP that did not exist yet, which
    is confidently wrong rather than merely wrong.
    """
    _xref(con, "fantasypros", "1", "p00001")
    seen: dict = {}

    def spy_fetch_players(client, api_key, *, limiter=None, con=None, season=None):
        seen["season"] = season
        return ({"players": []}, b"")

    monkeypatch.setattr(
        pipeline.fantasypros_proj, "fetch",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros_proj, "to_records",
        lambda payload: _frame("1", 100.0),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_consensus_rankings",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(pipeline.fantasypros, "fetch_players", spy_fetch_players)
    monkeypatch.setattr(
        pipeline.fantasypros, "rankings_to_adp",
        lambda *a, **k: pl.DataFrame(
            {c: [] for c in ["fantasypros_id", "display_name", "merge_name",
                             "position", "team_abbr", "adp", "ecr", "tier"]}
        ),
    )

    results = pipeline.pull_backtest_data(
        cfg, con, client=None, seasons=[2022],
        api_key="test-key", limiter=None,
    )

    assert results[0].adp_error is None, results[0].adp_error
    assert seen["season"] == 2022


def test_an_adp_outage_does_not_fail_a_season_whose_projections_loaded(
    cfg, con, monkeypatch
):
    """An ADP failure is reported on adp_error, never folded into `error`.

    The projections snapshot is already durable and its rows are loaded by the
    time ADP is fetched. Failing the whole season over an unrelated endpoint
    would discard good data -- the same reasoning as PullResult.adp_error.
    """
    _xref(con, "fantasypros", "1", "p00001")

    monkeypatch.setattr(
        pipeline.fantasypros_proj, "fetch",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros_proj, "to_records",
        lambda payload: _frame("1", 100.0),
    )

    def boom(*a, **k):
        raise RuntimeError("rankings endpoint down")

    monkeypatch.setattr(pipeline.fantasypros, "fetch_consensus_rankings", boom)

    results = pipeline.pull_backtest_data(
        cfg, con, client=None, seasons=[2022],
        api_key="test-key", limiter=None,
    )

    (result,) = results
    assert result.error is None
    assert result.adp_error is not None
    assert "rankings endpoint down" in result.adp_error
    # The projections half survived the ADP outage.
    assert result.row_count == 1


def test_a_failing_season_is_recorded_without_aborting_the_others(
    cfg, con, monkeypatch
):
    """Per-season isolation, the same contract pull_projections gives per-source.

    A season whose fetch raises is recorded on its own ProjectionPullResult
    (row_count 0, error set) and the surviving seasons still load. A raise that
    propagated would cost us every season after the failure -- losing good data
    to an unrelated upstream hiccup.
    """
    _xref(con, "fantasypros", "1", "p00001")

    def flaky_fetch(client, api_key, season, position, **kwargs):
        if season == 2023:
            raise RuntimeError("upstream 500 for 2023")
        return ({"players": []}, b"")

    monkeypatch.setattr(pipeline.fantasypros_proj, "fetch", flaky_fetch)
    monkeypatch.setattr(
        pipeline.fantasypros_proj, "to_records",
        lambda payload: _frame("1", 100.0),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_consensus_rankings",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_players",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "rankings_to_adp",
        lambda *a, **k: pl.DataFrame(
            {c: [] for c in ["fantasypros_id", "display_name", "merge_name",
                             "position", "team_abbr", "adp", "ecr", "tier"]}
        ),
    )

    results = pipeline.pull_backtest_data(
        cfg, con, client=None, seasons=[2022, 2023, 2024],
        api_key="test-key", limiter=None,
    )

    by_season = {r.source: r for r in results}
    assert set(by_season) == {"2022", "2023", "2024"}

    failed = by_season["2023"]
    assert failed.row_count == 0
    assert failed.error is not None
    assert "2023" in failed.error

    # The other two seasons still loaded -- the failure was isolated.
    assert by_season["2022"].error is None
    assert by_season["2024"].error is None

    seasons_loaded = [
        r[0] for r in con.execute(
            "SELECT DISTINCT season FROM player_projections ORDER BY season"
        ).fetchall()
    ]
    assert seasons_loaded == [2022, 2024]


def _stub_backtest_adapters(monkeypatch, adp_rows: int = 1) -> None:
    """Monkeypatch every network-touching adapter pull_backtest_data reaches.

    NO NETWORK: the repo's .env carries a live FANTASYPROS_API_KEY, so an
    un-stubbed adapter here would make a real request.
    """
    monkeypatch.setattr(
        pipeline.fantasypros_proj, "fetch",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros_proj, "to_records",
        lambda payload: _frame("1", 100.0),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_consensus_rankings",
        lambda *a, **k: ({"players": []}, b""),
    )
    monkeypatch.setattr(
        pipeline.fantasypros, "fetch_players",
        lambda *a, **k: ({"players": []}, b""),
    )
    cols = ["fantasypros_id", "display_name", "merge_name", "position",
            "team_abbr", "adp", "ecr", "tier"]
    monkeypatch.setattr(
        pipeline.fantasypros, "rankings_to_adp",
        lambda *a, **k: pl.DataFrame({
            "fantasypros_id": [str(i) for i in range(adp_rows)],
            "display_name": ["Backtest Player"] * adp_rows,
            "merge_name": ["backtest player"] * adp_rows,
            "position": ["RB"] * adp_rows,
            "team_abbr": ["SF"] * adp_rows,
            "adp": [float(i + 1) for i in range(adp_rows)],
            "ecr": [float(i + 1) for i in range(adp_rows)],
            "tier": [1] * adp_rows,
        }, schema={c: (pl.Int64 if c == "tier" else
                       pl.Float64 if c in ("adp", "ecr") else pl.Utf8)
                   for c in cols}),
    )


def test_backtest_adp_does_not_bury_the_live_boards_adp_snapshot(
    cfg, con, monkeypatch
):
    """FINDING 2. `pipeline.coverage` selects the ADP frame with
    `_newest_snapshot_path(con, "fantasypros", "adp")` -- source+entity, with
    NO season filter. A backtest pull writing its historical ADP under the
    SAME "adp" entity stamps a newer pulled_at than the live board's, so
    coverage silently starts measuring the 2025 draft pool while still
    reporting measurable=True over a green-looking denominator. Measured on
    the live DB: four backtest ADP snapshots sit on top of the live one and 66
    genuinely 2026-relevant players fell out of the coverage population.

    The fix is a season-scoped ENTITY, following HISTORICAL_ENTITY's own
    documented precedent -- NOT `params={"season": ...}`, which write_snapshot
    persists only to meta.json and never inserts into snapshot_log, so it
    cannot filter this lookup at all.
    """
    _xref(con, "fantasypros", "1", "p00001")
    _stub_backtest_adapters(monkeypatch)

    # The LIVE board's ADP snapshot, written first and therefore OLDER.
    live_adp = pl.DataFrame({
        "fantasypros_id": ["1"], "display_name": ["Live Player"],
        "merge_name": ["live player"], "position": ["RB"],
        "team_abbr": ["SF"], "adp": [1.0], "ecr": [1.0], "tier": [1],
    })
    live_meta = snapshot.write_snapshot(
        cfg, con, "fantasypros", pipeline._ADP_ENTITY, live_adp,
        retention_class="reference",
        now=datetime(2026, 8, 23, 15, 57, 56, tzinfo=timezone.utc),
    )

    results = pipeline.pull_backtest_data(
        cfg, con, client=None, seasons=[2022],
        api_key="test-key", limiter=None,
    )
    assert results[0].adp_error is None, results[0].adp_error

    newest = pipeline._newest_snapshot_path(con, "fantasypros", pipeline._ADP_ENTITY)
    assert newest == live_meta.path, (
        "a backtest ADP pull buried the live board's ADP snapshot -- "
        "coverage now measures a historical draft pool"
    )


def test_backtest_pull_rejects_a_season_outside_backtest_seasons(cfg, con):
    """FINDING 3. `_load_projections` deletes scoped to (source, season,
    as_of); a fresh as_of matches nothing, so `backtest pull --season 2026`
    INSERTS a second as_of onto the live board rather than replacing it. That
    re-splits ensemble.aggregate's (player_uid, season, as_of, stat) groups
    and makes the ensemble silently single-source -- the exact condition
    test_each_season_gets_exactly_one_as_of exists to prevent, reached by one
    plausible operator command. Fail closed, naming the offending season.
    """
    with pytest.raises(ValueError) as excinfo:
        pipeline.pull_backtest_data(
            cfg, con, client=None, seasons=[2026],
            api_key="test-key", limiter=None,
        )
    assert "2026" in str(excinfo.value)
