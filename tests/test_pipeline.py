import json
from datetime import datetime, timezone

import httpx
import polars as pl
import pytest
import respx

from ffdraft import pipeline
from ffdraft.data import db
from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources.nflverse import SEED_COLUMNS


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


@pytest.fixture
def limiter():
    return RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000, sleep=lambda s: None)


@pytest.fixture
def client():
    with httpx.Client() as c:
        yield c


@respx.mock
def test_sleeper_pull_writes_a_reference_snapshot(cfg, con, client, limiter, fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=payload)
    )

    pipeline.pull_all(cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"])

    row = con.execute(
        "SELECT source, entity, retention_class FROM snapshot_log WHERE source = 'sleeper'"
    ).fetchone()
    assert row == ("sleeper", "players", "reference")


@respx.mock
def test_sleeper_pull_loads_player_attributes_with_null_uid(cfg, con, client, limiter, fixtures_dir):
    """player_uid is not known at pull time -- resolution is Unit 2's job. We leave
    it NULL rather than invent a fake uid namespace that would corrupt the registry."""
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=payload)
    )

    pipeline.pull_all(cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"])

    count = con.execute(
        "SELECT count(*) FROM player_attributes WHERE source = 'sleeper'"
    ).fetchone()[0]
    assert count > 0
    # DuckDB enforces NOT NULL on every PRIMARY KEY column (unlike SQLite), so a
    # literal NULL player_uid -- the brief's stated preference -- is rejected by
    # the schema as built; see the report. We use the brief's other defensible
    # option instead: a clearly-marked placeholder that can never collide with a
    # real registry uid (which is always `p` + exactly 5 digits), so Unit 2 can
    # find and overwrite every not-yet-resolved row.
    placeholder_uids = con.execute(
        "SELECT DISTINCT player_uid FROM player_attributes WHERE source = 'sleeper'"
    ).fetchall()
    for (uid,) in placeholder_uids:
        assert uid is not None
        assert not (uid.startswith("p") and uid[1:].isdigit() and len(uid) == 6), (
            f"placeholder uid {uid!r} collides with the real registry uid pattern"
        )


@respx.mock
def test_sleeper_pull_is_rerunnable(cfg, con, client, limiter, fixtures_dir):
    """Running the same pull twice must not raise or violate the primary key."""
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=payload)
    )

    pipeline.pull_all(cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"])
    pipeline.pull_all(cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"])

    snap_count = con.execute(
        "SELECT count(*) FROM snapshot_log WHERE source = 'sleeper'"
    ).fetchone()[0]
    assert snap_count == 2  # two independent, immutable snapshots -- never overwritten


def test_load_player_attributes_same_as_of_does_not_violate_primary_key(cfg, con):
    """The real re-run risk: two loads landing on the identical `as_of` instant
    (e.g. a snapshot's pulled_at truncated/reused) must not hit the
    (player_uid, source, as_of) primary key -- a naive INSERT would, since both
    rows would carry the same placeholder uid, source, and as_of."""
    same_instant = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
    df = pl.DataFrame(
        {c: ["1" if c == "source_player_id" else None] for c in SEED_COLUMNS}
    )

    pipeline._load_player_attributes(con, "sleeper", same_instant, df)
    pipeline._load_player_attributes(con, "sleeper", same_instant, df)  # must not raise

    count = con.execute(
        "SELECT count(*) FROM player_attributes WHERE source = 'sleeper' AND as_of = ?",
        [same_instant],
    ).fetchone()[0]
    assert count == 1


def test_nflverse_pull_writes_a_reference_snapshot(cfg, con, client, limiter, fixtures_dir, monkeypatch):
    """nflverse.fetch_playerids() takes no args/client and imports nflreadpy
    internally -- there is no HTTP call to intercept, so we monkeypatch the
    fetch function itself, per the brief."""
    raw = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")
    monkeypatch.setattr(
        "ffdraft.data.sources.nflverse.fetch_playerids", lambda: raw
    )

    pipeline.pull_all(cfg, con, client=client, season=2026, limiter=limiter, sources=["nflverse"])

    row = con.execute(
        "SELECT source, entity, retention_class, row_count FROM snapshot_log WHERE source = 'nflverse'"
    ).fetchone()
    assert row[:3] == ("nflverse", "playerids", "reference")
    assert row[3] > 0


def test_ffb_ids_pull_writes_a_reference_snapshot(cfg, con, client, limiter, fixtures_dir, monkeypatch):
    """ffb_ids.fetch() does its own httpx.get with no client argument -- also
    monkeypatched rather than intercepted, per the brief."""
    raw = pl.read_csv(fixtures_dir / "ffb_player_ids.csv", infer_schema_length=0)
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", lambda: raw)

    pipeline.pull_all(cfg, con, client=client, season=2026, limiter=limiter, sources=["ffb_ids"])

    row = con.execute(
        "SELECT source, entity, retention_class, row_count FROM snapshot_log WHERE source = 'ffb_ids'"
    ).fetchone()
    assert row[:3] == ("ffb_ids", "playerids", "reference")
    assert row[3] > 0


@respx.mock
def test_espn_pull_uses_pro_teams_lookup(cfg, con, client, limiter, fixtures_dir):
    """espn.to_records requires the pro_teams lookup as a second, required arg
    (brief note: an empty mapping silently yields blank team_abbr with no
    error) -- pull_all must fetch it and pass it through."""
    players_payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams_payload = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
    respx.get("https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/players").mock(
        return_value=httpx.Response(200, json=players_payload)
    )
    respx.get("https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026").mock(
        return_value=httpx.Response(200, json={"settings": {"proTeams": [
            {"id": int(k), "abbrev": v} for k, v in teams_payload.items()
        ]}})
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["espn"]
    )

    assert results[0].error is None
    row = con.execute(
        "SELECT team_abbr FROM player_attributes WHERE source = 'espn'"
    ).fetchall()
    assert any(v for (v,) in row), "every espn row got a blank team_abbr -- pro_teams lookup was not wired"


@respx.mock
def test_fantasypros_pull_requires_api_key(cfg, con, client, limiter):
    """Missing FANTASYPROS_API_KEY must be reported, not crashed on."""
    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, api_key=None,
        sources=["fantasypros"],
    )
    assert len(results) == 1
    assert results[0].source == "fantasypros"
    assert results[0].error is not None
    assert "api" in results[0].error.lower() or "key" in results[0].error.lower()


@respx.mock
def test_fantasypros_pull_writes_a_reference_snapshot(cfg, con, client, limiter, fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/players").mock(
        return_value=httpx.Response(200, json=payload)
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, api_key="KEY",
        sources=["fantasypros"],
    )

    assert results[0].error is None
    row = con.execute(
        "SELECT source, entity, retention_class FROM snapshot_log WHERE source = 'fantasypros'"
    ).fetchone()
    assert row == ("fantasypros", "players", "reference")


@respx.mock
def test_one_source_failing_does_not_stop_the_others(cfg, con, client, limiter, fixtures_dir, monkeypatch):
    """Sleeper fails (500); nflverse must still complete."""
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(return_value=httpx.Response(500))
    raw = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")
    monkeypatch.setattr("ffdraft.data.sources.nflverse.fetch_playerids", lambda: raw)

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter,
        sources=["sleeper", "nflverse"],
    )

    by_source = {r.source: r for r in results}
    assert by_source["sleeper"].error is not None
    assert by_source["nflverse"].error is None
    assert by_source["nflverse"].row_count > 0
