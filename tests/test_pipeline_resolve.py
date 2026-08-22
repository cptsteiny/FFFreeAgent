"""Tests for `pipeline.resolve_all` -- wires `ffdraft identity resolve` end to end."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db, snapshot
from ffdraft.identity import resolve as rz
from ffdraft.identity.registry import Registry


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def _sleeper_df(rows: list[dict]) -> pl.DataFrame:
    from ffdraft.data.sources.nflverse import SEED_COLUMNS

    schema = {c: pl.Utf8 for c in SEED_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(SEED_COLUMNS)


def _row(spid: str, name: str, position: str = "QB", team: str = "BUF") -> dict:
    return {
        "source_player_id": spid,
        "display_name": name,
        "merge_name": name.lower().replace(" ", ""),
        "position": position,
        "team_abbr": team,
        "birthdate": None,
        "gsis_id": None,
        "mfl_id": None,
        "yahoo_id": None,
        "sleeper_id": spid,
        "espn_id": None,
        "fantasypros_id": None,
    }


def _seed_df(rows: list[dict]) -> pl.DataFrame:
    """Build a frame shaped like a real seed crosswalk (nflverse.SEED_COLUMNS)."""
    from ffdraft.data.sources.nflverse import SEED_COLUMNS

    schema = {c: pl.Utf8 for c in SEED_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(SEED_COLUMNS)


def _seed_row(
    spid: str, name: str, position: str, birthdate: str | None, mfl_id: str | None,
) -> dict:
    return {
        "source_player_id": spid,
        "display_name": name,
        "merge_name": name.lower().replace(" ", ""),
        "position": position,
        "team_abbr": "BUF",
        "birthdate": birthdate,
        "gsis_id": None,
        "mfl_id": mfl_id,
        "yahoo_id": None,
        "sleeper_id": None,
        "espn_id": None,
        "fantasypros_id": None,
    }


def test_seed_source_ordering_prevents_two_distinct_players_merging_into_one_uid(cfg):
    """Guards the invariant documented at pipeline._SEED_SOURCES: a seed source
    carrying birthdates (nflverse) MUST be registered before one that does not
    (ffb_ids).

    Registry.get_or_assign's natural key degrades to (merge_name, position, '')
    when birthdate is None (see registry._natural_keys) -- two genuinely
    DISTINCT players who share a merge_name and position (a same-name rookie/
    veteran collision, or simply two players a birthdate-free source cannot
    tell apart) collapse onto the SAME natural key once birthdate drops out of
    it. The registry is APPEND-ONLY, so that merge can never be undone by
    later, better data.

    This is only safe today because nflverse (which carries mfl_id AND
    birthdate) is registered FIRST, establishing two distinct ('mfl', ...)
    keys -- keys that outrank the degraded ('nmp', ...) key in
    `_natural_keys`' authority order -- before ffb_ids' null-birthdate rows
    ever reach get_or_assign. If a caller registered ffb_ids first (or a
    single seed source only ever supplied null-birthdate rows), these two
    same-name-and-position, different-mfl_id players would merge into one
    uid, silently and unrecoverably.

    This test drives `_register_seed_players` through `pipeline._SEED_SOURCES`
    itself (in its declared iteration order), not a hand-picked order, so
    reordering the dict literal (or otherwise weakening the guarantee) flips
    this test red -- see the mutation proof in the finding-2 report.
    """
    from ffdraft.identity.registry import Registry

    # Two DISTINCT players: same merge_name + position (the exact case a
    # null-birthdate source cannot disambiguate), but different mfl_ids and
    # different real birthdates -- i.e. genuinely different people.
    nflverse_rows = _seed_df([
        _seed_row("1001", "Mike Williams", "WR", "1998-01-01", "60001"),
        _seed_row("1002", "Mike Williams", "WR", "1995-06-15", "60002"),
    ])
    # ffb_ids carries no birthdate at all (its adapter always emits null --
    # see ffb_ids.py's own module docstring) but DOES carry mfl_id, so its
    # rows correctly backfill onto the nflverse-established identities
    # PROVIDED nflverse went first.
    ffb_ids_rows = _seed_df([
        _seed_row("60001", "Mike Williams", "WR", None, "60001"),
        _seed_row("60002", "Mike Williams", "WR", None, "60002"),
    ])

    seed_frames_by_source = {"nflverse": nflverse_rows, "ffb_ids": ffb_ids_rows}

    reg = Registry.load(cfg)
    now = datetime(2026, 8, 20, tzinfo=timezone.utc)
    for source in pipeline._SEED_SOURCES:  # declared order IS the invariant under test
        pipeline._register_seed_players(reg, seed_frames_by_source[source], now)
    reg.save(cfg)

    uids = {e.mfl_id: e.player_uid for e in reg.entries if e.mfl_id in ("60001", "60002")}
    assert len(uids) == 2, (
        "two distinct players (different mfl_id, different birthdate) merged "
        f"into one registry uid: {uids!r}"
    )
    assert uids["60001"] != uids["60002"]


def test_resolve_all_reads_the_newer_of_two_sleeper_snapshots(cfg, con):
    """Write two sleeper snapshots at different pulled_at instants -- resolve_all
    must read the newer one (proof: only the newer snapshot's player shows up
    in resolution_log)."""
    older = _sleeper_df([_row("1", "Old Player")])
    newer = _sleeper_df([_row("2", "New Player")])

    snapshot.write_snapshot(
        cfg, con, "sleeper", "players", older, retention_class="reference",
        now=datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc),
    )
    snapshot.write_snapshot(
        cfg, con, "sleeper", "players", newer, retention_class="reference",
        now=datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc),
    )

    pipeline.resolve_all(cfg, con, run_id="run-1")

    spids = {
        r[0] for r in con.execute(
            "SELECT source_player_id FROM resolution_log WHERE source = 'sleeper'"
        ).fetchall()
    }
    assert spids == {"2"}


def _fantasypros_adp_df(fantasypros_ids: list[str]) -> pl.DataFrame:
    """Build a frame shaped like the REAL fantasypros ADP entity -- the one
    fantasypros.rankings_to_adp actually produces (see ADP_COLUMNS): keyed by
    `fantasypros_id`, with no `source_player_id` column at all. This is the
    exact shape that crashes rz.resolve_source with `KeyError:
    'source_player_id'` if it is ever handed to resolve_all as if it were the
    "players" universe frame -- see fantasypros.py:171 (resolve_source reads
    row["source_player_id"] unconditionally for every universe source)."""
    from ffdraft.data.sources.fantasypros import ADP_COLUMNS

    rows = [
        {
            "fantasypros_id": fid, "display_name": f"Player {fid}", "merge_name": f"player{fid}",
            "position": "QB", "team_abbr": "BUF", "adp": 1.0, "ecr": 1.0, "tier": 1.0,
        }
        for fid in fantasypros_ids
    ]
    schema = {c: (pl.Float64 if c in {"adp", "ecr", "tier"} else pl.Utf8) for c in ADP_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(ADP_COLUMNS)


def test_resolve_all_picks_the_fantasypros_players_entity_not_adp_on_a_pulled_at_tie(cfg, con):
    """Regression for the bug introduced alongside _ADP_ENTITY (see pipeline.py's
    _newest_snapshot_paths docstring): fantasypros writes TWO entities under
    the same source, "players" and "adp". _newest_snapshot_paths partitions
    `row_number() OVER (PARTITION BY source ...)` by source ALONE, so it
    collapses those two entities into one {source: path} slot and returns
    whichever snapshot the window function's arbitrary tiebreak (or write
    order) happens to prefer.

    This test pins the worst case: an EXACT pulled_at tie (the realistic
    scenario -- write_snapshot's stamp has one-second resolution and both
    fantasypros snapshots are written inside a single _pull_one call, so they
    routinely share a pulled_at) with the ADP snapshot written LAST, which is
    the ordering most likely to make a naive "last row wins" tiebreak pick it.

    Before the fix: resolve_all's source-keyed lookup can return the ADP
    frame's path for "fantasypros", and rz.resolve_source raises
    `KeyError: 'source_player_id'` (the ADP frame only has `fantasypros_id`)
    when it iterates that frame's rows. After the fix: resolve_all must
    always resolve the "players" frame for fantasypros regardless of write
    order or a pulled_at tie, so this must complete and log exactly the
    players-frame record.
    """
    tie = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)

    players_df = _sleeper_df([_row("1", "Josh Allen")])
    adp_df = _fantasypros_adp_df(["999"])

    # ADP snapshot written FIRST, players snapshot LAST, both stamped with
    # the SAME pulled_at -- reproduced directly against duckdb 1.5.5: on an
    # exact pulled_at tie, the buggy `row_number() OVER (PARTITION BY source
    # ORDER BY pulled_at DESC)` (with no secondary sort key) breaks the tie
    # by *insertion* order, most-recently-inserted row first -- i.e. it is
    # NOT "first pull wins" or "players entity wins", it is whichever
    # snapshot happened to be written last. This ordering (adp last) is the
    # one that makes the buggy lookup return the ADP path for "fantasypros".
    snapshot.write_snapshot(
        cfg, con, "fantasypros", "adp", adp_df, retention_class="reference", now=tie,
    )
    snapshot.write_snapshot(
        cfg, con, "fantasypros", "players", players_df, retention_class="reference", now=tie,
    )

    # Must not raise KeyError: 'source_player_id'.
    summary = pipeline.resolve_all(cfg, con, run_id="run-1")

    assert summary.ran is True
    spids = {
        r[0] for r in con.execute(
            "SELECT source_player_id FROM resolution_log WHERE source = 'fantasypros'"
        ).fetchall()
    }
    # The players frame's record ("1"), never the ADP frame's fantasypros_id ("999").
    assert spids == {"1"}


def test_decisions_land_in_resolution_log_with_a_shared_run_id(cfg, con):
    df = _sleeper_df([_row("1", "Josh Allen"), _row("2", "Nobody Real")])
    snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")

    summary = pipeline.resolve_all(cfg, con, run_id="shared-run")

    assert summary.run_id == "shared-run"
    run_ids = {
        r[0] for r in con.execute("SELECT DISTINCT run_id FROM resolution_log").fetchall()
    }
    assert run_ids == {"shared-run"}
    count = con.execute("SELECT count(*) FROM resolution_log").fetchone()[0]
    assert count == 2


def test_only_resolved_decisions_reach_player_xref(cfg, con):
    """Josh Allen has no registry entry to match, so it resolves via nothing --
    both rows in this fixture must be unresolved/ambiguous, never inserted into
    player_xref (the review list's job, not a guess)."""
    df = _sleeper_df([_row("1", "Totally Unknown Player Name")])
    snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")

    pipeline.resolve_all(cfg, con, run_id="run-1")

    xref_count = con.execute("SELECT count(*) FROM player_xref").fetchone()[0]
    assert xref_count == 0


def test_ambiguous_decision_with_a_chosen_uid_is_still_excluded(cfg, con):
    """Both `_apply_resolved_uids` and `_upsert_player_xref` guard on
    `outcome == 'resolved'`, not merely `chosen_uid is not None`. Today every
    `ambiguous` path in resolve.py happens to leave chosen_uid None, so a
    test built only against real resolve_source() output can never exercise
    the outcome half of that guard -- it would pass even if the outcome
    check were deleted, as long as chosen_uid stayed None by coincidence.
    Construct an ambiguous Decision with a NON-None chosen_uid directly (the
    shape a future resolve.py change could produce, e.g. "best guess, but
    flagged ambiguous for review") and assert it reaches neither
    player_xref nor player_attributes. This is the regression test for the
    outcome filter itself, independent of resolve.py's current behavior."""
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    reg.save(cfg)

    df = _sleeper_df([_row("1", "Josh Allen", position="QB", team="BUF")])
    meta = snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [pipeline._placeholder_uid("sleeper", "1"), meta.pulled_at],
    )

    # Ambiguous, but carrying a chosen_uid -- the case the outcome check
    # alone (not the chosen_uid-is-None check) must catch.
    decision = rz.Decision(
        source="sleeper", source_player_id="1", source_name="Josh Allen",
        chosen_uid=uid, method="fuzzy", confidence=0.9,
        runner_up_uid="p99999", runner_up_score=0.88, outcome="ambiguous",
    )

    collisions = pipeline._apply_resolved_uids(con, "sleeper", [decision])
    pipeline._upsert_player_xref(con, [decision], datetime(2026, 8, 20, tzinfo=timezone.utc))

    assert collisions == 0
    xref_count = con.execute("SELECT count(*) FROM player_xref").fetchone()[0]
    assert xref_count == 0
    row = con.execute(
        "SELECT player_uid FROM player_attributes WHERE source = 'sleeper'"
    ).fetchone()
    assert row[0] == pipeline._placeholder_uid("sleeper", "1")  # untouched


def test_apply_resolved_uids_updates_every_matching_as_of_row(cfg, con):
    """_apply_resolved_uids' placeholder lookup filters on (player_uid, source)
    only, but the primary key is (player_uid, source, as_of) -- so more than
    one as_of can legitimately match (e.g. two separate pulls of the same
    source on different days, both still carrying the placeholder because
    resolution hadn't run yet). Using fetchone() there silently handles only
    the first such row and leaves the rest as unresolved placeholders. This
    is self-healing on the next resolve run, not a stuck state -- but it
    should still fix every matching row in THIS run, not just one.
    """
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    reg.save(cfg)

    placeholder = pipeline._placeholder_uid("sleeper", "1")
    as_of_1 = datetime(2026, 8, 18, tzinfo=timezone.utc)
    as_of_2 = datetime(2026, 8, 19, tzinfo=timezone.utc)
    for as_of in (as_of_1, as_of_2):
        con.execute(
            "INSERT INTO player_attributes (player_uid, source, as_of, position,"
            " team_abbr, status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
            [placeholder, as_of],
        )

    decision = rz.Decision(
        source="sleeper", source_player_id="1", source_name="Josh Allen",
        chosen_uid=uid, method="exact", confidence=1.0,
        runner_up_uid=None, runner_up_score=None, outcome="resolved",
    )

    collisions = pipeline._apply_resolved_uids(con, "sleeper", [decision])

    assert collisions == 0
    rows = con.execute(
        "SELECT as_of, player_uid FROM player_attributes WHERE source = 'sleeper'"
        " ORDER BY as_of"
    ).fetchall()
    assert [r[1] for r in rows] == [uid, uid]
    remaining_placeholders = con.execute(
        "SELECT count(*) FROM player_attributes WHERE player_uid = ?", [placeholder]
    ).fetchone()[0]
    assert remaining_placeholders == 0


def test_rerun_preserves_first_seen_at_and_advances_last_seen_at(cfg, con):
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    reg.save(cfg)

    df = _sleeper_df([_row("1", "Josh Allen", position="QB", team="BUF")])
    snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")

    # DuckDB's TIMESTAMP column silently converts a tz-aware Python datetime to
    # the session's local TimeZone setting and stores it naive (confirmed
    # against duckdb 1.5.5: a UTC noon in becomes a different naive wall-clock
    # value depending on the machine's DuckDB session timezone). We only care
    # here that the SAME instant round-trips identically and that it advances
    # between runs -- not what the naive value literally reads as -- so the
    # assertions compare the two stored values to each other rather than to a
    # hand-computed naive literal.
    t1 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)
    pipeline.resolve_all(cfg, con, run_id="run-1", now=t1)
    first_seen, last_seen = con.execute(
        "SELECT first_seen_at, last_seen_at FROM player_xref WHERE source_player_id = '1'"
    ).fetchone()
    assert first_seen == last_seen  # first run: both timestamps are t1

    pipeline.resolve_all(cfg, con, run_id="run-2", now=t2)
    first_seen2, last_seen2 = con.execute(
        "SELECT first_seen_at, last_seen_at FROM player_xref WHERE source_player_id = '1'"
    ).fetchone()
    assert first_seen2 == first_seen  # unchanged across the re-run
    assert last_seen2 > last_seen  # advanced to t2
    assert uid  # sanity: fixture actually created the entry resolved against


def test_rerun_produces_byte_identical_registry_csv(cfg, con):
    """Exit criterion 6: running resolve twice against the same snapshots must
    not reassign or touch any uid -- the registry CSV bytes must match exactly."""
    df = _sleeper_df([_row("1", "Josh Allen"), _row("NYG", "New York Giants D/ST", position="DST", team="NYG")])
    snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")

    pipeline.resolve_all(cfg, con, run_id="run-1")
    first_bytes = (cfg.registry_dir / "player_registry.csv").read_bytes()

    pipeline.resolve_all(cfg, con, run_id="run-2")
    second_bytes = (cfg.registry_dir / "player_registry.csv").read_bytes()

    assert first_bytes == second_bytes


def test_player_attributes_placeholder_uid_replaced_for_resolved_records(cfg, con):
    reg = Registry.load(cfg)
    reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    reg.save(cfg)

    df = _sleeper_df([_row("1", "Josh Allen", position="QB", team="BUF")])
    meta = snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [pipeline._placeholder_uid("sleeper", "1"), meta.pulled_at],
    )

    pipeline.resolve_all(cfg, con, run_id="run-1")

    row = con.execute(
        "SELECT player_uid FROM player_attributes WHERE source = 'sleeper'"
    ).fetchone()
    assert row[0] is not None
    assert not row[0].startswith(pipeline.UNRESOLVED_UID_PREFIX)
    assert row[0].startswith("p") and row[0][1:].isdigit()


def test_attribute_update_not_blocked_by_older_as_of_same_uid(cfg, con):
    """A prior pull's row already resolved to the real uid at an OLDER as_of
    must NOT block today's placeholder from being resolved to that same uid.
    The primary key is (player_uid, source, as_of) -- the collision guard must
    be correlated on as_of, not just (player_uid, source), or every second-
    and-later pull-then-resolve cycle strands a fresh placeholder permanently
    even though the new row's as_of makes the UPDATE perfectly legal."""
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    reg.save(cfg)

    df = _sleeper_df([_row("1", "Josh Allen", position="QB", team="BUF")])
    meta = snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")

    # An older pull already resolved and sitting at the real uid.
    older_as_of = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [uid, older_as_of],
    )
    # Today's placeholder row, at the snapshot's own (newer) as_of.
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [pipeline._placeholder_uid("sleeper", "1"), meta.pulled_at],
    )

    summary = pipeline.resolve_all(cfg, con, run_id="run-1")

    assert summary.attribute_update_collisions == 0
    rows = con.execute(
        "SELECT player_uid, as_of FROM player_attributes WHERE source = 'sleeper' ORDER BY as_of"
    ).fetchall()
    assert rows[0][0] == uid  # older row untouched
    assert rows[1][0] == uid  # placeholder replaced, not stranded
    assert rows[1][1] != rows[0][1]


def test_attribute_uid_update_collision_is_reported_not_crashed(cfg, con):
    """Two source records that resolve to the SAME player_uid in the same pull
    must not crash the whole run when both placeholder rows already exist in
    player_attributes -- the primary key is (player_uid, source, as_of), so the
    second UPDATE would otherwise collide with the first's new value. Fail
    closed: skip and count the collision, do not raise, do not silently drop
    the first row's real update."""
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    reg.save(cfg)

    # Two distinct sleeper source_player_ids that both resolve via exact match
    # to the same registry entry (a real-world duplicate upstream row).
    df = _sleeper_df([
        _row("1", "Josh Allen", position="QB", team="BUF"),
        _row("2", "Josh Allen", position="QB", team="BUF"),
    ])
    meta = snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="reference")

    # Simulate pull_all having already loaded both placeholder rows, AND a
    # pre-existing row already sitting at the real uid for this (source, as_of)
    # -- the exact scenario that makes the second UPDATE collide.
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [pipeline._placeholder_uid("sleeper", "1"), meta.pulled_at],
    )
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [pipeline._placeholder_uid("sleeper", "2"), meta.pulled_at],
    )
    # Pre-seed the real uid's row at this exact (source, as_of) so the FIRST
    # resolved update already collides -- proving no exception escapes and the
    # collision count reflects it, not just the second-of-two case.
    con.execute(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, 'sleeper', ?, 'QB', 'BUF', NULL, NULL)",
        [uid, meta.pulled_at],
    )

    summary = pipeline.resolve_all(cfg, con, run_id="run-1")  # must not raise

    assert summary.attribute_update_collisions >= 1
    # The pre-existing real-uid row must be untouched, not duplicated/crashed.
    count = con.execute(
        "SELECT count(*) FROM player_attributes WHERE player_uid = ? AND source = 'sleeper'",
        [uid],
    ).fetchone()[0]
    assert count == 1


def test_no_snapshots_present_gives_a_clear_message_no_crash(cfg, con):
    summary = pipeline.resolve_all(cfg, con, run_id="run-1")
    assert summary.ran is False
    # No decisions should have been logged -- nothing to resolve against.
    count = con.execute("SELECT count(*) FROM resolution_log").fetchone()[0]
    assert count == 0


def test_end_to_end_cli_identity_resolve_against_fixtures(monkeypatch, cfg, tmp_path):
    """The full CLI command, driven against committed fixtures."""
    import json

    import httpx
    import respx
    from typer.testing import CliRunner

    from ffdraft.cli import app

    monkeypatch.chdir(cfg.root)
    monkeypatch.delenv("FANTASYPROS_API_KEY", raising=False)
    monkeypatch.setenv("FANTASYPROS_API_KEY", "KEY")

    fixtures_dir = Path(__file__).parent / "fixtures"

    raw_nflverse = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")
    monkeypatch.setattr("ffdraft.data.sources.nflverse.fetch_playerids", lambda: raw_nflverse)
    raw_ffb = pl.read_csv(fixtures_dir / "ffb_player_ids.csv", infer_schema_length=0)
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", lambda: raw_ffb)

    runner = CliRunner()
    with respx.mock:
        sleeper_payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
        respx.get("https://api.sleeper.app/v1/players/nfl").mock(
            return_value=httpx.Response(200, json=sleeper_payload)
        )
        from ffdraft.data.sources import espn

        espn_players = json.loads((fixtures_dir / "espn_players.json").read_text())
        espn_teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
        respx.get(
            "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/players"
        ).mock(return_value=httpx.Response(200, json=espn_players))
        respx.get(espn.PRO_TEAMS_URL).mock(
            return_value=httpx.Response(200, json={"sports": [{"leagues": [{"teams": [
                {"team": {"id": k, "abbreviation": v}}
                for k, v in espn_teams.items() if k != "0"
            ]}]}]})
        )
        fp_players = json.loads((fixtures_dir / "fp_players.json").read_text())
        respx.get("https://api.fantasypros.com/public/v2/json/nfl/players").mock(
            return_value=httpx.Response(200, json=fp_players)
        )
        fp_rankings = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
        respx.get("https://api.fantasypros.com/public/v2/json/nfl/2026/consensus-rankings").mock(
            return_value=httpx.Response(200, json=fp_rankings)
        )

        pull_result = runner.invoke(app, ["players", "pull"])
        assert pull_result.exit_code == 0, pull_result.stdout

    resolve_result = runner.invoke(app, ["identity", "resolve"])
    assert resolve_result.exit_code == 0, resolve_result.stdout
    assert "run_id" in resolve_result.stdout

    # The real proof the CLI is wired to pipeline.resolve_all rather than the
    # old stub (which printed run_id and stopped without reading a snapshot):
    # resolution_log and player_xref must actually be populated.
    con = db.connect(cfg)
    log_count = con.execute("SELECT count(*) FROM resolution_log").fetchone()[0]
    xref_count = con.execute("SELECT count(*) FROM player_xref").fetchone()[0]
    con.close()
    assert log_count > 0, "identity resolve did not log any decisions -- still the stub?"
    assert xref_count > 0, "identity resolve resolved nothing into player_xref"
