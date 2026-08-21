"""Pulls every configured player-universe source into a snapshot + player_attributes.

Thin CLI callers (`ffdraft players pull`) delegate here so the logic is reachable
by tests without going through `CliRunner` -- see docs/DEFERRED.md #3.1.
"""
from __future__ import annotations

from dataclasses import dataclass

import duckdb
import httpx

from ffdraft.config import Config
from ffdraft.data import snapshot
from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources import espn, fantasypros, ffb_ids, nflverse, sleeper

#: Every source this unit knows how to pull, in a fixed, deterministic order.
#: Order matters only for the CLI's printed summary and for test determinism --
#: each source's fetch is independent and a failure in one never affects
#: another (see the per-source try/except in pull_all).
ALL_SOURCES = ["nflverse", "ffb_ids", "sleeper", "espn", "fantasypros"]

#: (entity name, retention_class) per source. Every one of these is a player
#: universe / reference dataset -- see the brief and design 4.8 -- so every
#: source here is 'reference', which retains indefinitely. 'yahoo_user' is
#: reserved for raw Yahoo response bodies, which this unit never writes
#: (Tasks 12-15 are blocked/out of scope): getting this backwards either
#: destroys reference data on purge or illegally over-retains user data.
_ENTITY = {
    "nflverse": "playerids",
    "ffb_ids": "playerids",
    "sleeper": "players",
    "espn": "players",
    "fantasypros": "players",
}


@dataclass(frozen=True)
class PullResult:
    source: str
    entity: str
    row_count: int
    snapshot_id: str | None
    error: str | None = None
    #: Rows dropped from player_attributes because source_player_id was null.
    #: See _load_player_attributes' docstring for why this is fail-closed
    #: (skip + report) rather than fail-crash or invent-an-id. Surfaced here,
    #: not just logged, so the CLI summary and callers can see it -- a source
    #: silently losing rows is exactly the kind of thing a summary exists to
    #: catch.
    skipped_null_id: int = 0


#: Prefix for the placeholder we write into player_attributes.player_uid at pull
#: time, before Unit 2 (`ffdraft identity resolve`) has run. A real registry uid
#: is always "p" + exactly 5 digits (see ffdraft.identity.registry.SENTINEL_UID
#: and Registry._high_water_mark) -- this prefix can never collide with one, so
#: Unit 2 can find and overwrite every unresolved row with a targeted UPDATE
#: instead of guessing which rows are placeholders.
UNRESOLVED_UID_PREFIX = "unresolved:"


def _placeholder_uid(source: str, source_player_id: str) -> str:
    return f"{UNRESOLVED_UID_PREFIX}{source}:{source_player_id}"


def _load_player_attributes(
    con: duckdb.DuckDBPyConnection, source: str, as_of, df
) -> int:
    """Upsert `df` into player_attributes for (source, as_of).

    Returns the number of rows skipped for a null source_player_id (see
    below) so the caller can surface it on PullResult.

    player_uid is not knowable at pull time -- resolving a source's native ids
    to a permanent player_uid is Unit 2's job (`ffdraft identity resolve`),
    which runs after this and fills the column in.

    The brief's stated preference was to leave player_uid NULL, on the premise
    that "the primary key tolerates NULL in DuckDB." That premise does not
    hold against the schema as built: DuckDB enforces NOT NULL on every column
    that is part of a PRIMARY KEY (confirmed directly against duckdb 1.5.5;
    unlike SQLite, which is lenient here), so `INSERT ... player_uid=NULL`
    raises a ConstraintException. We take the brief's other defensible
    option instead: a clearly-marked placeholder (see UNRESOLVED_UID_PREFIX)
    that can never collide with a real registry uid, so it is unambiguous
    which rows are "not yet resolved" versus "resolved to nothing."

    A null source_player_id must be skipped, not loaded. Two reasons this is
    fail-closed rather than a shortcut: (1) `_placeholder_uid` would format
    every such row as the identical `unresolved:{source}:None`, and a second
    one in the same batch collides on the primary key and raises
    ConstraintException -- crashing the *entire* source's pull over one bad
    upstream row, which is worse than dropping that one row. (2) even if only
    one such row existed, "unresolved:{source}:None" is not a real,
    traceable source_player_id -- it would be indistinguishable from a
    genuine id that happened to be the string "None". Only nflverse's adapter
    happens to pre-filter nulls (ffdraft/data/sources/nflverse.py); the other
    adapters do not, so this guard has to live here, once, rather than be
    duplicated (or missed) per adapter. Skipped rows are counted and returned
    so the caller can report them instead of the pull silently losing data.

    Re-running a pull for the same (source, as_of) must not violate the
    primary key `(player_uid, source, as_of)` -- we delete-then-insert scoped
    to this exact (source, as_of) rather than relying on ON CONFLICT, so a
    second pull at the same instant (as_of) is a clean replace, not a
    constraint violation.
    """
    con.execute(
        "DELETE FROM player_attributes WHERE source = ? AND as_of = ?", [source, as_of]
    )
    rows = list(df.iter_rows(named=True))
    good = [r for r in rows if r["source_player_id"] is not None]
    skipped = len(rows) - len(good)
    con.executemany(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, ?, ?, ?, ?, NULL, NULL)",
        [
            [
                _placeholder_uid(source, row["source_player_id"]),
                source, as_of, row["position"], row["team_abbr"],
            ]
            for row in good
        ],
    )
    return skipped


def _pull_one(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    source: str,
    *,
    client: httpx.Client,
    season: int,
    limiter: RateLimiter,
    api_key: str | None,
) -> PullResult:
    """Fetch, convert, snapshot, and load exactly one source.

    Raises on failure -- the caller (pull_all) is what catches per-source, so
    that catch lives in one place instead of being duplicated in every branch
    here. The one exception is FantasyPros' missing-api-key case, which is not
    really a failure of the pull itself (nothing was attempted) and is
    reported as a ValueError with a clear message for the same catch to turn
    into a PullResult.error.
    """
    entity = _ENTITY[source]

    if source == "nflverse":
        raw = nflverse.fetch_playerids()
        df = nflverse.to_records(raw)
    elif source == "ffb_ids":
        raw = ffb_ids.fetch()
        df = ffb_ids.to_records(raw)
    elif source == "sleeper":
        payload = sleeper.fetch(client)
        df = sleeper.to_records(payload)
    elif source == "espn":
        pro_teams = espn.fetch_pro_teams(client, season)
        payload = espn.fetch(client, season)
        df = espn.to_records(payload, pro_teams)
    elif source == "fantasypros":
        if not api_key:
            # Reported, not crashed on: FantasyPros is the only source that
            # needs a credential, and a missing .env entry is an expected,
            # recoverable state -- not a bug in the pull itself.
            raise ValueError("FANTASYPROS_API_KEY is not configured -- skipping fantasypros")
        payload, _raw_bytes = fantasypros.fetch_players(client, api_key, limiter=limiter, con=con)
        df = fantasypros.players_to_records(payload)
    else:
        raise ValueError(f"unknown source: {source!r}")

    meta = snapshot.write_snapshot(cfg, con, source, entity, df, retention_class="reference")
    skipped = _load_player_attributes(con, source, meta.pulled_at, df)
    return PullResult(source, entity, meta.row_count, meta.snapshot_id, skipped_null_id=skipped)


def pull_all(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    season: int,
    limiter: RateLimiter,
    api_key: str | None = None,
    sources: list[str] | None = None,
) -> list[PullResult]:
    """Pull every requested source into a snapshot + player_attributes.

    One source failing must not abort the others: each is wrapped in its own
    try/except so a network hiccup on, say, espn still lets sleeper, nflverse,
    ffb_ids, and fantasypros complete. The failure is recorded on the returned
    PullResult (row_count=0, snapshot_id=None, error=str(exc)) rather than
    raised, so the CLI can print a full per-source summary and exit non-zero
    only after every source has had its chance to run.
    """
    wanted = sources if sources is not None else ALL_SOURCES
    results: list[PullResult] = []

    for source in wanted:
        try:
            results.append(
                _pull_one(cfg, con, source, client=client, season=season,
                          limiter=limiter, api_key=api_key)
            )
        except Exception as exc:  # noqa: BLE001 -- deliberately broad, see docstring
            results.append(
                PullResult(source, _ENTITY.get(source, ""), 0, None, error=str(exc))
            )

    return results
