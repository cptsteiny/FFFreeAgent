from pathlib import Path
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
def test_sleeper_pull_loads_player_attributes_with_placeholder_uid(cfg, con, client, limiter, fixtures_dir):
    """player_uid is not known at pull time -- resolution is Unit 2's job. DuckDB
    enforces NOT NULL on every PRIMARY KEY column, so we can't leave it NULL; we
    write a clearly-marked placeholder (UNRESOLVED_UID_PREFIX) instead, shaped so
    it can never collide with a real registry uid."""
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


def test_load_player_attributes_skips_duplicate_source_player_id_rows(cfg, con):
    """Two rows sharing one source_player_id format the identical placeholder
    uid (`unresolved:{source}:{source_player_id}`) and collide on the
    (player_uid, source, as_of) primary key -- exactly the ConstraintException
    seen in the live pull (see the task brief). The duplicate must be skipped
    and counted, not allowed to crash the whole source, same policy as a null
    source_player_id."""
    as_of = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    df = pl.DataFrame(
        {
            "source_player_id": ["1", "1", "2"],
            "position": ["QB", "RB", "WR"],
            **{c: [None, None, None] for c in SEED_COLUMNS if c not in
               ("source_player_id", "position")},
        }
    )

    result = pipeline._load_player_attributes(con, "sleeper", as_of, df)
    skipped_null, skipped_dup = result.null_id, result.duplicate_id

    assert skipped_null == 0
    assert skipped_dup == 1

    loaded = con.execute(
        "SELECT count(*) FROM player_attributes WHERE source = 'sleeper' AND as_of = ?",
        [as_of],
    ).fetchone()[0]
    assert loaded == 2  # "1" (first occurrence only) and "2"


def test_load_player_attributes_first_wins_on_duplicate_source_player_id(cfg, con):
    """Dedup direction must be deliberate: the FIRST occurrence of a repeated
    source_player_id is the one that survives, not the last. Distinguish the
    two duplicate rows by position so we can tell which one was actually
    persisted."""
    as_of = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    df = pl.DataFrame(
        {
            "source_player_id": ["1", "1"],
            "position": ["QB", "RB"],  # first row is QB, duplicate row is RB
            **{c: [None, None] for c in SEED_COLUMNS if c not in
               ("source_player_id", "position")},
        }
    )

    pipeline._load_player_attributes(con, "sleeper", as_of, df)

    position = con.execute(
        "SELECT position FROM player_attributes WHERE source = 'sleeper' AND as_of = ?",
        [as_of],
    ).fetchone()[0]
    assert position == "QB"  # the first occurrence, not the later duplicate


def test_load_player_attributes_null_and_duplicate_counts_do_not_contaminate(cfg, con):
    """A source carrying both a null source_player_id AND a duplicate
    source_player_id must report each in its own counter, with the correct
    count for each -- not merged into one number."""
    as_of = datetime(2026, 8, 21, 12, 0, tzinfo=timezone.utc)
    df = pl.DataFrame(
        {
            "source_player_id": ["1", "1", None, "2"],
            "position": ["QB", "RB", "TE", "WR"],
            **{c: [None, None, None, None] for c in SEED_COLUMNS if c not in
               ("source_player_id", "position")},
        }
    )

    result = pipeline._load_player_attributes(con, "sleeper", as_of, df)
    skipped_null, skipped_dup = result.null_id, result.duplicate_id

    assert skipped_null == 1
    assert skipped_dup == 1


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


def test_ffb_ids_pull_skips_null_source_player_id_rows(cfg, con, client, limiter, fixtures_dir, monkeypatch):
    """A real upstream row with a blank mfl_id/yahoo_id must not crash the whole
    ffb_ids pull. Unlike nflverse.to_records, ffb_ids.to_records does not filter
    null source_player_id rows -- two or more of them would format to the
    identical placeholder uid `unresolved:ffb_ids:None` and hit the
    (player_uid, source, as_of) primary key as a duplicate. The fixture is
    clean, so this scenario has to be constructed by hand (see the review
    report). Fail-closed: the pipeline must skip such rows and report the
    skip count, not crash the source or invent an id."""
    raw = pl.read_csv(fixtures_dir / "ffb_player_ids.csv", infer_schema_length=0)
    # Inject two rows with a null id in the column ffb_ids.to_records actually
    # uses (yahoo_id, since this fixture has no mfl_id column) -- two, not
    # one, so the pre-fix behavior (both collapsing to the same placeholder
    # uid) is what would raise ConstraintException.
    bad_rows = raw.head(2).with_columns(pl.lit(None, dtype=pl.Utf8).alias("yahoo_id"))
    raw_with_nulls = pl.concat([bad_rows, raw.tail(-2)])
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", lambda: raw_with_nulls)

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["ffb_ids"]
    )

    # The source completes rather than crashing.
    assert results[0].error is None
    assert results[0].skipped_null_id == 2

    loaded = con.execute(
        "SELECT count(*) FROM player_attributes WHERE source = 'ffb_ids'"
    ).fetchone()[0]
    # Snapshot row_count still reflects every fetched row (Parquet is truth,
    # unfiltered); player_attributes reflects only the loadable ones.
    assert loaded == results[0].row_count - 2


def test_ffb_ids_pull_skips_duplicate_source_player_id_rows(cfg, con, client, limiter, fixtures_dir, monkeypatch):
    """Reproduces the live full-universe crash (task-2a brief): the real
    upstream ffb_ids CSV publishes two rows sharing one source_player_id
    ("Josh Johnson" and "Chase Cota" each appear twice with the same id but
    different sleeper_id). Both format to the identical placeholder uid
    `unresolved:ffb_ids:{id}` and hit the (player_uid, source, as_of) primary
    key as a duplicate -- a live pull observed this raising
    duckdb.ConstraintException and failing the ENTIRE ffb_ids source over two
    bad upstream rows out of 3,297. Fail-closed: skip the duplicate, count
    it, and let the rest of the source load."""
    raw = pl.read_csv(fixtures_dir / "ffb_player_ids.csv", infer_schema_length=0)
    # Duplicate the first row's yahoo_id (the id column this fixture resolves
    # to, since it has no mfl_id column) onto the second row, so two DISTINCT
    # upstream rows collide on source_player_id -- exactly the ffb_ids
    # upstream shape described in the brief.
    dup_id = raw[0, "yahoo_id"]
    raw_with_dupe = raw.with_columns(
        pl.when(pl.int_range(pl.len()) == 1)
        .then(pl.lit(dup_id))
        .otherwise(pl.col("yahoo_id"))
        .alias("yahoo_id")
    )
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", lambda: raw_with_dupe)

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["ffb_ids"]
    )

    # The source completes rather than raising ConstraintException.
    assert results[0].error is None
    assert results[0].skipped_duplicate_id == 1
    assert results[0].skipped_null_id == 0

    loaded = con.execute(
        "SELECT count(*) FROM player_attributes WHERE source = 'ffb_ids'"
    ).fetchone()[0]
    assert loaded == results[0].row_count - 1


@respx.mock
def test_espn_pull_uses_pro_teams_lookup(cfg, con, client, limiter, fixtures_dir):
    """espn.to_records requires the pro_teams lookup as a second, required arg
    (brief note: an empty mapping silently yields blank team_abbr with no
    error) -- pull_all must fetch it and pass it through."""
    from ffdraft.data.sources import espn

    players_payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams_payload = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
    respx.get("https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/players").mock(
        return_value=httpx.Response(200, json=players_payload)
    )
    respx.get(espn.PRO_TEAMS_URL).mock(
        return_value=httpx.Response(200, json={"sports": [{"leagues": [{"teams": [
            {"team": {"id": k, "abbreviation": v}}
            for k, v in teams_payload.items() if k != "0"
        ]}]}]})
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["espn"]
    )

    assert results[0].error is None
    # Must check a non-DST player specifically. DST rows fill team_abbr from
    # ffdraft.identity.dst.lookup_dst(name), bypassing pro_teams entirely --
    # of the 202 fixture rows, 32 are DSTs, so `any(...)` over the whole table
    # passes even with an empty pro_teams lookup (verified by mutation: see
    # unit-1 fix report). Skill-position players have no such fallback, so a
    # non-blank team_abbr on one of them is proof the lookup was actually used.
    skill_rows = con.execute(
        "SELECT team_abbr FROM player_attributes"
        " WHERE source = 'espn' AND position != 'DST'"
    ).fetchall()
    assert skill_rows, "no non-DST espn rows were loaded -- fixture or query is wrong"
    assert all(v for (v,) in skill_rows), (
        "a non-DST espn row got a blank team_abbr -- pro_teams lookup was not wired"
    )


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
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/2026/consensus-rankings").mock(
        return_value=httpx.Response(200, json=rankings_payload)
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, api_key="KEY",
        sources=["fantasypros"],
    )

    assert results[0].error is None
    row = con.execute(
        "SELECT source, entity, retention_class FROM snapshot_log"
        " WHERE source = 'fantasypros' AND entity = 'players'"
    ).fetchone()
    assert row == ("fantasypros", "players", "reference")


@respx.mock
def test_fantasypros_pull_also_snapshots_adp(cfg, con, client, limiter, fixtures_dir):
    """pull_all must snapshot the consensus-rankings/ADP frame under its own
    entity, not just the players frame -- pipeline.coverage (Unit 3) needs an
    ADP snapshot on disk to compute draft-relevance, and nothing before this
    unit ever wrote one (fetch_consensus_rankings/rankings_to_adp were dead
    code from pull_all's perspective). Snapshotted under entity='adp' so it
    never collides with the 'players' entity's own snapshot_log rows."""
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/players").mock(
        return_value=httpx.Response(200, json=players_payload)
    )
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/2026/consensus-rankings").mock(
        return_value=httpx.Response(200, json=rankings_payload)
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, api_key="KEY",
        sources=["fantasypros"],
    )

    assert results[0].error is None
    row = con.execute(
        "SELECT source, entity, retention_class, row_count FROM snapshot_log"
        " WHERE source = 'fantasypros' AND entity = 'adp'"
    ).fetchone()
    assert row is not None, "no adp snapshot was written for fantasypros"
    assert row[:3] == ("fantasypros", "adp", "reference")
    assert row[3] > 0
    # The players snapshot must still exist too -- adding the adp snapshot
    # must not replace it.
    players_row = con.execute(
        "SELECT count(*) FROM snapshot_log WHERE source = 'fantasypros' AND entity = 'players'"
    ).fetchone()[0]
    assert players_row == 1


@respx.mock
def test_adp_outage_does_not_lose_the_players_snapshot(cfg, con, client, limiter, fixtures_dir):
    """A rankings-endpoint outage must not destroy the players snapshot that
    was already fetched successfully. FantasyPros is the ONLY source of
    draft-relevance (ADP) data, and its players frame is what resolve_all and
    the whole coverage measurement consume -- losing it to an unrelated
    endpoint's failure would be the worst single-source outage available.
    The players fetch/snapshot must happen (and succeed) independently of the
    ADP fetch, and the ADP failure must be visible on the PullResult rather
    than silently swallowed or allowed to blow up the whole source."""
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/players").mock(
        return_value=httpx.Response(200, json=players_payload)
    )
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/2026/consensus-rankings").mock(
        return_value=httpx.Response(503)
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, api_key="KEY",
        sources=["fantasypros"],
    )

    assert len(results) == 1
    result = results[0]
    # The source as a whole must NOT be reported as failed -- players still
    # came through fine, so `error` (the total-failure field pull_all's
    # per-source catch would set) must stay None.
    assert result.error is None, f"fantasypros reported as a total failure: {result.error}"
    # The ADP failure must be visible somewhere on the result, not silent.
    assert getattr(result, "adp_error", None) is not None
    assert "503" in result.adp_error or "consensus" in result.adp_error.lower()

    players_row = con.execute(
        "SELECT source, entity, retention_class, row_count FROM snapshot_log"
        " WHERE source = 'fantasypros' AND entity = 'players'"
    ).fetchone()
    assert players_row is not None, "players snapshot LOST to an unrelated rankings outage"
    assert players_row[:3] == ("fantasypros", "players", "reference")
    assert players_row[3] > 0

    adp_row = con.execute(
        "SELECT count(*) FROM snapshot_log WHERE source = 'fantasypros' AND entity = 'adp'"
    ).fetchone()[0]
    assert adp_row == 0, "no adp snapshot should have been written on a rankings failure"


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


@respx.mock
def test_sleeper_pull_also_snapshots_adp(cfg, con, client, limiter, fixtures_dir):
    """Sleeper is the SECOND ADP source. Its projections endpoint already
    carries adp_ppr per player; pull_all must snapshot that under
    (source='sleeper', entity='adp') so a second draft-position opinion is
    available on disk without a second network round at read time."""
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=payload)
    )
    adp_payload = json.loads((fixtures_dir / "sleeper_adp_wr.json").read_text())
    respx.get("https://api.sleeper.com/projections/nfl/2026").mock(
        return_value=httpx.Response(200, json=adp_payload)
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"]
    )

    assert results[0].error is None
    row = con.execute(
        "SELECT source, entity, retention_class, row_count FROM snapshot_log"
        " WHERE source = 'sleeper' AND entity = 'adp'"
    ).fetchone()
    assert row is not None, "no adp snapshot was written for sleeper"
    assert row[:3] == ("sleeper", "adp", "reference")
    assert row[3] > 0
    # The players snapshot must still be there, exactly once.
    players_rows = con.execute(
        "SELECT count(*) FROM snapshot_log WHERE source = 'sleeper' AND entity = 'players'"
    ).fetchone()[0]
    assert players_rows == 1


@respx.mock
def test_sleeper_adp_snapshot_never_stores_the_999_sentinel(cfg, con, client, limiter, fixtures_dir):
    """End-to-end guard on the sentinel: whatever lands on disk under
    (sleeper, adp) must not contain a literal 999 masquerading as an ADP."""
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=payload)
    )
    adp_payload = json.loads((fixtures_dir / "sleeper_adp_wr.json").read_text())
    respx.get("https://api.sleeper.com/projections/nfl/2026").mock(
        return_value=httpx.Response(200, json=adp_payload)
    )

    pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"]
    )

    path = con.execute(
        "SELECT path FROM snapshot_log WHERE source = 'sleeper' AND entity = 'adp'"
    ).fetchone()[0]
    stored = pl.read_parquet(Path(cfg.root) / path / "data.parquet")
    assert stored.filter(pl.col("adp") == 999.0).height == 0
    assert stored.filter(pl.col("adp") == 0.0).height == 0
    assert stored["adp"].drop_nulls().len() > 0


@respx.mock
def test_sleeper_adp_outage_does_not_lose_the_players_snapshot(cfg, con, client, limiter, fixtures_dir):
    """Same failure-isolation contract as fantasypros: the ADP half is a
    separate endpoint, so its outage must not cost the players snapshot that
    already succeeded. Reported on PullResult.adp_error, never folded into
    `error` (which means "this source produced nothing usable")."""
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=payload)
    )
    respx.get("https://api.sleeper.com/projections/nfl/2026").mock(
        return_value=httpx.Response(503)
    )

    results = pipeline.pull_all(
        cfg, con, client=client, season=2026, limiter=limiter, sources=["sleeper"]
    )

    result = results[0]
    assert result.error is None, f"sleeper reported as a total failure: {result.error}"
    assert result.adp_error is not None
    assert result.row_count > 0

    players_row = con.execute(
        "SELECT source, entity, row_count FROM snapshot_log"
        " WHERE source = 'sleeper' AND entity = 'players'"
    ).fetchone()
    assert players_row is not None, "players snapshot LOST to an unrelated projections outage"
    assert players_row[2] > 0

    adp_rows = con.execute(
        "SELECT count(*) FROM snapshot_log WHERE source = 'sleeper' AND entity = 'adp'"
    ).fetchone()[0]
    assert adp_rows == 0


# --------------------------------------------------------------------------
# FFCalculator ADP -- the third ADP source, and the only one with a stddev.
#
# The tests below are almost entirely about SNAPSHOT ENTITY SCOPING. Two
# sources already write under the shared "adp" entity, distinguished only by
# `source`, and a lookup keyed on entity alone therefore already returns
# whichever is newest. A third writer there would bury both. This exact
# mistake misfiled the historical ADP snapshots once already (see
# pipeline.BACKTEST_ADP_ENTITY_PREFIX), so it gets a test rather than a
# convention.
# --------------------------------------------------------------------------


def _ffcalc_payload():
    return {
        "status": "Success",
        "players": [
            {"player_id": 4321, "name": "Jahmyr Gibbs", "position": "RB",
             "team": "DET", "adp": 1.5, "stdev": 0.7, "high": 1, "low": 4,
             "times_drafted": 812, "bye": 5},
            {"player_id": 5555, "name": "Denver Broncos", "position": "DEF",
             "team": "DEN", "adp": 120.4, "stdev": 14.2, "high": 96, "low": 168,
             "times_drafted": 310, "bye": 14},
        ],
    }


@respx.mock
def test_ffcalculator_adp_writes_its_own_entity_never_the_shared_adp(
    cfg, con, client, limiter
):
    """THE hazard. `adp_ffcalculator`, never `adp`.

    A row under the shared entity would be picked up by any consumer reading
    ADP by newest-snapshot without a source filter -- and FFCalculator's
    frame is not even schema-compatible with that one (it has no ecr/tier).
    """
    respx.get("https://fantasyfootballcalculator.com/api/v1/adp/ppr").mock(
        return_value=httpx.Response(200, json=_ffcalc_payload())
    )

    meta = pipeline.pull_ffcalculator_adp(
        cfg, con, client=client, teams=12, year=2026, limiter=limiter
    )

    assert meta.entity == "adp_ffcalculator"
    assert pipeline.FFCALCULATOR_ADP_ENTITY == "adp_ffcalculator"
    assert pipeline.FFCALCULATOR_ADP_ENTITY != pipeline._ADP_ENTITY

    rows = con.execute(
        "SELECT source, entity, retention_class FROM snapshot_log"
    ).fetchall()
    assert rows == [("ffcalculator", "adp_ffcalculator", "reference")]

    # Nothing at all landed under the shared entity, from any source.
    buried = con.execute(
        "SELECT count(*) FROM snapshot_log WHERE entity = ?",
        [pipeline._ADP_ENTITY],
    ).fetchone()[0]
    assert buried == 0


@respx.mock
def test_ffcalculator_adp_does_not_bury_an_existing_shared_adp_snapshot(
    cfg, con, client, limiter
):
    """The failure this scoping exists to prevent, staged end to end.

    A consumer reading the newest snapshot for entity 'adp' with no source
    filter must still get the fantasypros frame after an FFCalculator pull.
    """
    existing = pl.DataFrame(
        {"fantasypros_id": ["1"], "display_name": ["Someone"],
         "merge_name": ["someone"], "position": ["RB"], "team_abbr": ["DET"],
         "adp": [1.0], "ecr": [1.0], "tier": [1.0]}
    )
    from ffdraft.data import snapshot as snap
    snap.write_snapshot(
        cfg, con, "fantasypros", pipeline._ADP_ENTITY, existing,
        retention_class="reference",
    )

    respx.get("https://fantasyfootballcalculator.com/api/v1/adp/ppr").mock(
        return_value=httpx.Response(200, json=_ffcalc_payload())
    )
    pipeline.pull_ffcalculator_adp(
        cfg, con, client=client, teams=12, year=2026, limiter=limiter
    )

    # Entity-alone lookup -- exactly what the shared-entity consumers do.
    newest_source = con.execute(
        "SELECT source FROM snapshot_log WHERE entity = ?"
        " ORDER BY pulled_at DESC, snapshot_id DESC LIMIT 1",
        [pipeline._ADP_ENTITY],
    ).fetchone()[0]
    assert newest_source == "fantasypros"


@respx.mock
def test_ffcalculator_adp_snapshot_keeps_the_stdev_on_disk(
    cfg, con, client, limiter
):
    """The dispersion must survive the parquet round trip, non-null and
    non-zero. This source has no other reason to exist."""
    respx.get("https://fantasyfootballcalculator.com/api/v1/adp/ppr").mock(
        return_value=httpx.Response(200, json=_ffcalc_payload())
    )
    meta = pipeline.pull_ffcalculator_adp(
        cfg, con, client=client, teams=12, year=2026, limiter=limiter
    )

    frame = pl.read_parquet(Path(cfg.root) / meta.path / "data.parquet")
    assert frame.height == 2
    assert "adp_stdev" in frame.columns
    assert frame["adp_stdev"].null_count() == 0
    assert frame.filter(pl.col("adp_stdev") == 0.0).height == 0
    gibbs = frame.filter(pl.col("merge_name") == "jahmyrgibbs").to_dicts()[0]
    assert gibbs["adp_stdev"] == pytest.approx(0.7)


@respx.mock
def test_ffcalculator_adp_pull_fails_closed_on_an_empty_payload(
    cfg, con, client, limiter
):
    """No snapshot at all is better than an empty-but-valid-looking one:
    a flat ADP frame makes every survival curve flat and says nothing."""
    respx.get("https://fantasyfootballcalculator.com/api/v1/adp/ppr").mock(
        return_value=httpx.Response(200, json={"status": "Success", "players": []})
    )
    with pytest.raises(ValueError, match="no players"):
        pipeline.pull_ffcalculator_adp(
            cfg, con, client=client, teams=12, year=2026, limiter=limiter
        )
    assert con.execute("SELECT count(*) FROM snapshot_log").fetchone()[0] == 0
