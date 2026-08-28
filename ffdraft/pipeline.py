"""Pulls every configured player-universe source into a snapshot + player_attributes,
resolves those snapshots into permanent player identities, and (Phase 1) pulls
season projections into player_projections against those identities.

Thin CLI callers (`ffdraft players pull`, `ffdraft identity resolve`,
`ffdraft projections pull`) delegate here so the logic is reachable by tests
without going through `CliRunner` -- see docs/DEFERRED.md #3.1 and #3.2.

The identity direction differs sharply between the two halves of this module and
must not be blurred: the player-universe pull WRITES placeholder uids that Unit 2
later overwrites, whereas the projection pull only ever READS player_xref and
skips (counting) any row it cannot resolve. The registry is append-only; Phase 1
never assigns a uid.
"""
from __future__ import annotations

import os
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import httpx
import polars as pl

from ffdraft.config import Config
from ffdraft.data import snapshot
from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources import (
    espn,
    fantasypros,
    ffb_ids,
    ffcalculator,
    nflverse,
    nflverse_stats,
    sleeper,
)
from ffdraft.identity import resolve as rz
from ffdraft.identity.normalize import load_aliases
from ffdraft.identity.registry import Registry, seed_dst_entries
from ffdraft.projections import vocabulary
from ffdraft.projections.sources import espn_proj, fantasypros_proj, sleeper_proj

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

#: The ADP snapshot the ADP-bearing sources ALSO write, under their own
#: entity, alongside their "players" snapshot -- see _pull_one's fantasypros
#: and sleeper branches. TWO sources write under this entity now
#: (fantasypros' consensus-rankings ADP and sleeper's adp_ppr), each under
#: its own `source`, so any lookup here must be keyed on (source, entity)
#: and never on entity alone. Coverage
#: (pipeline.coverage, Unit 3) needs draft-relevance, which needs the ADP
#: frame (fantasypros.rankings_to_adp), and that frame previously had no
#: snapshot at all: pull_all only ever wrote players_to_records. A separate
#: entity name, not a second row under "players", is what lets
#: _newest_snapshot_paths (entity-scoped per source via _ENTITY -- see its
#: docstring) tell the two frames apart at all; callers still MUST pass the
#: right entity per source, since two rows sharing a source and differing
#: only by entity remain genuinely ambiguous to any lookup keyed on source alone.
_ADP_ENTITY = "adp"

#: FFCalculator's ADP entity. Its OWN, never the shared `_ADP_ENTITY` above.
#:
#: TWO sources already write under "adp" (fantasypros and sleeper),
#: distinguished ONLY by `source`. Any lookup keyed on entity alone therefore
#: already gets whichever of the two is newest; adding a THIRD writer there
#: would bury both for any consumer reading by newest-snapshot without a
#: source filter. That is not hypothetical -- it is exactly the scoping
#: mistake that misfiled the historical ADP snapshots in Phase 2 (see
#: BACKTEST_ADP_ENTITY_PREFIX for the measurement: four backtest snapshots
#: buried the live board and 66 draft-relevant players silently left the
#: coverage population).
#:
#: A distinct ENTITY, following the `adp_backtest_YYYY` precedent, makes the
#: separation structural rather than a convention someone has to remember.
#: FFCalculator's frame is also NOT schema-compatible with the shared "adp"
#: frame -- it carries adp_stdev/adp_high/adp_low/times_drafted and no
#: ecr/tier -- so a consumer that picked it up by accident would break on
#: columns, or worse, silently read an `adp` column measured against a
#: different population.
FFCALCULATOR_ADP_ENTITY = "adp_ffcalculator"


def pull_ffcalculator_adp(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    teams: int,
    year: int,
    limiter: RateLimiter,
) -> snapshot.SnapshotMeta:
    """Snapshot FFCalculator's ADP. Its OWN entity, never the shared `adp`.

    Raises rather than returning a degraded result: unlike the ADP halves of
    _pull_one (which must not cost an already-durable players snapshot), this
    pull has nothing else riding on it -- the whole command IS the ADP -- so
    there is no partial success worth preserving and the caller gets the real
    error.
    """
    payload, _raw = ffcalculator.fetch(
        client, teams=teams, year=year, limiter=limiter, con=con
    )
    frame = ffcalculator.to_adp(payload)
    return snapshot.write_snapshot(
        cfg, con, "ffcalculator", FFCALCULATOR_ADP_ENTITY, frame,
        retention_class="reference",
        # An on-disk record only -- params never reaches snapshot_log and
        # cannot scope any lookup (see BACKTEST_ADP_ENTITY_PREFIX). Recorded
        # anyway because a 10-team ADP and a 12-team ADP are different
        # populations and the meta.json is the only place that is written down.
        params={"teams": teams, "year": year},
    )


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
    #: Rows dropped from player_attributes because source_player_id repeated
    #: an EARLIER row's source_player_id (first occurrence wins -- see
    #: _load_player_attributes' docstring). Same fail-closed policy as
    #: skipped_null_id and, deliberately, a SEPARATE counter rather than
    #: folded into it: a null id and a duplicate id are different upstream
    #: problems (missing data vs. a genuinely repeated row), and a reader of
    #: the summary needs to tell them apart rather than see one opaque
    #: number. Added as a defaulted field (same pattern as skipped_null_id)
    #: so positional construction elsewhere keeps working.
    skipped_duplicate_id: int = 0
    #: Set when the source's players fetch/snapshot succeeded but its ADP
    #: fetch or that snapshot failed. Used by BOTH ADP-bearing sources:
    #: fantasypros (consensus-rankings) and sleeper (the projections endpoint,
    #: which carries adp_ppr). Added as a
    #: defaulted field (same pattern as skipped_null_id) so positional
    #: construction elsewhere keeps working. Deliberately NOT folded into
    #: `error`: `error` means "this source produced nothing usable" and
    #: triggers pull_all's total-failure accounting in the CLI (the
    #: `len(failed)` / non-zero exit path) -- an ADP outage must not trip
    #: that, because the players snapshot (the thing resolve_all and coverage
    #: actually need for identity resolution) is still intact. Reported
    #: separately so it is visible, never silent, without being conflated
    #: with a real total failure.
    adp_error: str | None = None


#: Prefix for the placeholder we write into player_attributes.player_uid at pull
#: time, before Unit 2 (`ffdraft identity resolve`) has run. A real registry uid
#: is always "p" + exactly 5 digits (see ffdraft.identity.registry.SENTINEL_UID
#: and Registry._high_water_mark) -- this prefix can never collide with one, so
#: Unit 2 can find and overwrite every unresolved row with a targeted UPDATE
#: instead of guessing which rows are placeholders.
UNRESOLVED_UID_PREFIX = "unresolved:"


def _placeholder_uid(source: str, source_player_id: str) -> str:
    return f"{UNRESOLVED_UID_PREFIX}{source}:{source_player_id}"


@dataclass(frozen=True)
class _SkipCounts:
    """Counts of rows _load_player_attributes dropped, by distinct cause.

    A small named type rather than a bare tuple/int so both call sites (and
    PullResult, which these feed directly) read the field names instead of
    positional counts -- see the function's docstring for why null and
    duplicate ids are never merged into one number.
    """

    null_id: int = 0
    duplicate_id: int = 0


def _load_player_attributes(
    con: duckdb.DuckDBPyConnection, source: str, as_of, df
) -> _SkipCounts:
    """Upsert `df` into player_attributes for (source, as_of).

    Returns the number of rows skipped for a null source_player_id and,
    separately, for a duplicate source_player_id (see below) as a
    _SkipCounts, so the caller can surface both on PullResult.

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

    A duplicate source_player_id -- a second row sharing an EARLIER row's
    source_player_id -- must be skipped for exactly the same reason: it
    formats to the identical placeholder uid as the first occurrence, and the
    second INSERT collides on the same primary key and raises the same
    ConstraintException. This is real, observed upstream behavior, not a
    hypothetical: a live full-universe pull hit it against ffb_ids, whose
    published CSV has two ids each covering two distinct players ("Josh
    Johnson" and "Chase Cota"). Two bad rows out of thousands must not
    destroy the whole source, so we keep the FIRST occurrence -- deliberately,
    not as an accident of dict/list ordering -- and drop every later row that
    repeats its source_player_id. The null-id and duplicate-id counts are
    tracked and returned separately (see _SkipCounts): they are different
    upstream problems -- missing data versus a genuinely repeated row -- and
    a reader of the summary needs to tell them apart, not see one merged
    number.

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
    skipped_null = len(rows) - len(good)

    # First-wins dedup, deliberately: iterate in order and keep only the
    # first row seen for each source_player_id, via an explicit "seen" set --
    # not, say, a dict-keyed-by-id collapse, whose "last write wins" would
    # silently keep the WRONG row. `seen` is populated in the same order
    # `good` is iterated, so the first occurrence is always the one that
    # passes the `not in` check.
    seen: set[str] = set()
    deduped = []
    for row in good:
        if row["source_player_id"] in seen:
            continue
        seen.add(row["source_player_id"])
        deduped.append(row)
    skipped_duplicate = len(good) - len(deduped)

    con.executemany(
        "INSERT INTO player_attributes (player_uid, source, as_of, position, team_abbr,"
        " status, bye_week) VALUES (?, ?, ?, ?, ?, NULL, NULL)",
        [
            [
                _placeholder_uid(source, row["source_player_id"]),
                source, as_of, row["position"], row["team_abbr"],
            ]
            for row in deduped
        ],
    )
    return _SkipCounts(null_id=skipped_null, duplicate_id=skipped_duplicate)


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

        # Players snapshot + player_attributes load FIRST and outside any
        # try/except, exactly as in the fantasypros branch below -- that half
        # of the pull is unconditional. Only once it is durable do we attempt
        # the ADP half.
        meta = snapshot.write_snapshot(cfg, con, source, entity, df, retention_class="reference")
        skipped = _load_player_attributes(con, source, meta.pulled_at, df)

        # Sleeper is the SECOND ADP source (fantasypros is the first). Its
        # ADP rides on the projections endpoint, which is a DIFFERENT host and
        # a different endpoint from the players universe fetched above, so it
        # gets its OWN try/except for exactly the reason the fantasypros ADP
        # fetch does: a projections outage is unrelated to the players
        # endpoint's health, and must not propagate up through pull_all's
        # per-source catch and cost us a players snapshot that already
        # succeeded. That players frame is what resolve_all and the entire
        # coverage measurement consume; losing it to an unrelated failure
        # would be the worst outage available here. The failure is captured on
        # PullResult.adp_error instead -- reported, never silent, but never
        # conflated with `error` (which means "this source produced nothing
        # usable" and drives the CLI's non-zero exit).
        adp_error: str | None = None
        try:
            adp_payload = sleeper.fetch_all_adp(client, season, limiter=limiter, con=con)
            adp_df = sleeper.projections_to_adp(adp_payload)
            snapshot.write_snapshot(cfg, con, source, _ADP_ENTITY, adp_df, retention_class="reference")
        except Exception as exc:  # noqa: BLE001 -- deliberately broad, see comment above
            adp_error = str(exc)

        return PullResult(
            source, entity, meta.row_count, meta.snapshot_id,
            skipped_null_id=skipped.null_id, skipped_duplicate_id=skipped.duplicate_id,
            adp_error=adp_error,
        )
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

        # Players snapshot + player_attributes load happen FIRST and outside
        # any try/except, exactly like every other source -- the whole point
        # is that this half of the pull is unconditional. Only once it is
        # durable do we attempt the ADP half.
        meta = snapshot.write_snapshot(cfg, con, source, entity, df, retention_class="reference")
        skipped = _load_player_attributes(con, source, meta.pulled_at, df)

        # Also snapshot the ADP frame, under its own entity. Coverage (Unit 3,
        # pipeline.coverage) needs fantasypros.draft_relevant_ids(adp, n), and
        # that needs an ADP snapshot to read back -- no network at coverage
        # time. This was previously dead: pull_all snapshotted only
        # players_to_records, so fetch_consensus_rankings/rankings_to_adp
        # were never actually called from the pull path.
        #
        # This fetch/snapshot is wrapped in its own try/except, separate from
        # pull_all's per-source catch: FantasyPros is the ONLY source of
        # draft-relevance (ADP) data, and the players frame written above is
        # what resolve_all and the whole coverage measurement consume. A
        # rankings-endpoint outage is unrelated to the players endpoint's
        # health, so it must not propagate up and cost us a snapshot that
        # already succeeded -- that would be losing good data to an unrelated
        # failure, the worst single-source outage available. The failure is
        # captured on PullResult.adp_error instead: reported, never silent,
        # but not treated as a total failure of the source (see adp_error's
        # docstring on PullResult for why it is not folded into `error`).
        adp_error: str | None = None
        try:
            rankings_payload, _raw = fantasypros.fetch_consensus_rankings(
                client, api_key, season, limiter=limiter, con=con
            )
            adp_df = fantasypros.rankings_to_adp(rankings_payload, payload)
            snapshot.write_snapshot(cfg, con, source, _ADP_ENTITY, adp_df, retention_class="reference")
        except Exception as exc:  # noqa: BLE001 -- deliberately broad, see docstring above
            adp_error = str(exc)

        return PullResult(
            source, entity, meta.row_count, meta.snapshot_id,
            skipped_null_id=skipped.null_id, skipped_duplicate_id=skipped.duplicate_id,
            adp_error=adp_error,
        )
    else:
        raise ValueError(f"unknown source: {source!r}")

    meta = snapshot.write_snapshot(cfg, con, source, entity, df, retention_class="reference")
    skipped = _load_player_attributes(con, source, meta.pulled_at, df)
    return PullResult(
        source, entity, meta.row_count, meta.snapshot_id,
        skipped_null_id=skipped.null_id, skipped_duplicate_id=skipped.duplicate_id,
    )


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

    ONE `as_of` FOR THE WHOLE RUN. The timestamp is stamped once here and
    threaded into every source, because projection_ensemble.aggregate groups by
    (player_uid, season, as_of, stat) -- an as_of is the identifier of a pull,
    not of a source within it. When each source stamped its own (the fetches
    are seconds apart, so they never collided), no two sources ever shared a
    group key: the ensemble could only ever see ONE source at a time, every
    player came back with source_count = 1 and a NULL stddev, and the entire
    cross-source consensus silently produced nothing. Nothing errored -- the
    run reported success over a board priced off a single source.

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


# ---------------------------------------------------------------------------
# `ffdraft identity resolve` -- turns pulled snapshots into resolved identities.
# ---------------------------------------------------------------------------

#: Sources whose snapshots ALSO serve as seed crosswalks (mfl_id plus native
#: yahoo/sleeper/espn/fantasypros ids) -- see rz.build_seed_index and
#: rz.SEED_ID_COLUMNS. Keyed by the seed name rz.METHOD_CONFIDENCE expects, so
#: a typo here surfaces immediately as a KeyError out of build_seed_index
#: rather than silently resolving at the wrong (or no) confidence tier.
#: fantasypros is deliberately absent from this map even though its adapter
#: emits the same crosswalk columns: it is resolved as an ordinary universe
#: source below (its own player_id needs resolving, same as sleeper/espn), so
#: treating it as a *seed* here would use it to resolve itself.
#:
#: ORDERING IS LOAD-BEARING. `resolve_all` iterates this dict and calls
#: `_register_seed_players` for each entry in iteration order (Python dict
#: literals preserve insertion order) -- do not reorder this literal, and do
#: not assume the order is cosmetic just because nothing enforces it at the
#: type level. `nflverse` MUST be registered before `ffb_ids`:
#:
#:   nflverse carries both `mfl_id` and a real `birthdate` for ~all rows.
#:   ffb_ids carries `mfl_id` too, but ALWAYS emits a null `birthdate` (see
#:   ffb_ids.py's module docstring -- it has no such column at all).
#:
#:   Registry.get_or_assign's natural key (`registry._natural_keys`) tries
#:   `('gsis', ...)`, then `('mfl', ...)`, then falls back to
#:   `('nmp', merge_name, position, birthdate.isoformat() or '')` -- and a
#:   None birthdate degrades that last key to `(merge_name, position, '')`,
#:   dropping birthdate from the key entirely. Two GENUINELY DISTINCT players
#:   who share a merge_name and position (a same-name rookie/veteran, e.g.)
#:   collapse onto that same degraded key.
#:
#:   Registering nflverse first establishes a distinct `('mfl', ...)` key
#:   for each such player BEFORE any null-birthdate row can be looked up --
#:   `('mfl', ...)` keys outrank the degraded `('nmp', ...)` key in
#:   `_natural_keys`' authority order, so ffb_ids' later, birthdate-less rows
#:   hit the existing mfl-keyed entry and correctly backfill onto it instead
#:   of falling through to the collapsing name/position key. Reverse the
#:   order (or ever have a null-birthdate-only source run alone) and two
#:   distinct players merge into ONE registry uid.
#:
#:   The registry is APPEND-ONLY -- a uid, once assigned, is never split or
#:   reassigned. That merge is therefore permanent: no later, better-quality
#:   birthdate data can ever undo it. This exact class of bug has shipped
#:   twice before in this component (two real players merged; two team
#:   defenses merged into one uid) -- see
#:   test_seed_source_ordering_prevents_two_distinct_players_merging_into_one_uid
#:   in tests/test_pipeline_resolve.py, which fails if this order is swapped.
_SEED_SOURCES = {
    "nflverse": "seed_dynastyprocess",
    "ffb_ids": "seed_ffb_ids",
}

#: Universe sources resolved against the registry once seeding is done.
#: nflverse/ffb_ids are consumed as seeds only (they carry no "native" id of
#: their own beyond the crosswalk); every other pulled source, fantasypros
#: included, gets its own player_uid via rz.resolve_source.
_UNIVERSE_SOURCES = ["fantasypros", "sleeper", "espn"]


def _parse_birthdate(raw) -> date | None:
    """Parse an adapter's birthdate string defensively.

    Adapter frames carry birthdate as a string or null (see nflverse.to_records
    et al.) -- never as a `date`. An unparseable or malformed value must become
    None, not raise: registering seed players into the registry is a bulk
    operation, and one bad upstream birthdate string must not crash the whole
    resolve run. `get_or_assign` already treats a null birthdate as "not part
    of the natural key", so downgrading to None here is safe, not lossy.
    """
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class ResolveSummary:
    run_id: str
    #: {source: {outcome: count}}, e.g. {"sleeper": {"resolved": 900, "unresolved": 12}}.
    by_source: dict[str, dict[str, int]] = field(default_factory=dict)
    total_resolved: int = 0
    total_escalated: int = 0  # ambiguous + unresolved, across every source
    registry_size: int = 0
    #: True only when at least one snapshot existed to resolve against. False
    #: means the run did nothing (no snapshots) -- the CLI uses this to print
    #: a clear "run `players pull` first" message instead of a 0%-looking report.
    ran: bool = True
    #: player_attributes rows that resolved to a real uid but could not be
    #: UPDATEd because another row already occupies that (player_uid, source,
    #: as_of) primary key -- see the module-level note on _apply_resolved_uids.
    attribute_update_collisions: int = 0


def _newest_snapshot_path(con: duckdb.DuckDBPyConnection, source: str, entity: str) -> str | None:
    """The most recent 'ok' snapshot path for exactly (source, entity), or None.

    A sibling of _newest_snapshot_paths (below), which is keyed by source
    alone -- that is fine for the universe/seed sources it serves (each has
    exactly one entity), but fantasypros now writes TWO entities under the
    same source ("players" and "adp"; see pull_all's _ADP_ENTITY). Keying by
    source alone there would make it ambiguous which of the two rows
    "newest" even refers to, so coverage's ADP lookup needs its own,
    entity-scoped query rather than reusing that helper.
    """
    # `pulled_at DESC` alone has no deterministic tiebreak: two snapshots can
    # share an exact pulled_at (write_snapshot's stamp has one-second
    # resolution, and fantasypros writes its "players" and "adp" snapshots
    # back-to-back within one _pull_one call), and DuckDB's plan can then
    # return either row depending on physical/insertion order -- arbitrary,
    # and observed to differ by insertion order alone (confirmed against
    # duckdb 1.5.5). snapshot_id is a str(uuid.uuid4()) per write_snapshot,
    # so ordering by it second makes "newest" a well-defined, reproducible
    # choice on a tie instead of "whichever the query planner felt like" --
    # it does not encode recency itself, only breaks the tie deterministically.
    row = con.execute(
        "SELECT path FROM snapshot_log WHERE source = ? AND entity = ? AND status = 'ok'"
        " ORDER BY pulled_at DESC, snapshot_id DESC LIMIT 1",
        [source, entity],
    ).fetchone()
    return row[0] if row else None


def newest_snapshot_path(
    con: duckdb.DuckDBPyConnection, source: str, entity: str
) -> str | None:
    """Public seam over `_newest_snapshot_path` for callers outside this module.

    Phase 2's board assembly (`ffdraft.engine.board`) needs the newest ADP
    snapshot to compute an `adp_cutoff` replacement level, and the snapshot
    log is the only place that mapping lives. Exposing a supported name is
    preferable to a second module reaching into the private one: this is now
    a cross-module contract, and a rename of the private helper must not
    silently break the board.

    Deliberately a thin alias rather than a reimplementation -- the tiebreak
    reasoning documented on `_newest_snapshot_path` (pulled_at DESC then
    snapshot_id DESC, because pulled_at alone is not deterministic) is
    load-bearing and must not be duplicated where the two copies could drift.
    """
    return _newest_snapshot_path(con, source, entity)


def _newest_snapshot_paths(
    con: duckdb.DuckDBPyConnection, entity_by_source: dict[str, str]
) -> dict[str, str]:
    """{source: path} for the most recent 'ok' snapshot of entity_by_source[source], per source.

    MUST be entity-scoped, not source-scoped: fantasypros writes TWO entities
    under the same source ("players" and "adp"; see pull_all's _ADP_ENTITY).
    An earlier version of this helper partitioned `row_number() OVER
    (PARTITION BY source ORDER BY pulled_at DESC)` by source ALONE, which
    collapsed those two rows into one slot and returned whichever one the
    window function's (undefined, on a pulled_at tie) internal tiebreak
    preferred -- observed in practice to follow insertion order, so write
    order or a same-second pull could silently hand resolve_all the ADP
    frame's path under the key "fantasypros". rz.resolve_source then reads
    `row["source_player_id"]` unconditionally for every universe source and
    raises KeyError, since the ADP frame's id column is `fantasypros_id` --
    see ffdraft/identity/resolve.py:171. Callers (resolve_all) must always
    pass _ENTITY, the map of the correct UNIVERSE entity per source, so this
    can never be asked to pick between two different frame shapes.

    The fix below still partitions by `s.source` alone (see the SQL) -- that
    is safe, NOT because the partition itself is entity-aware, but because
    the JOIN against `wanted(source, entity)` runs first and filters
    snapshot_log down to only the rows matching the caller's requested
    (source, entity) pair for each source, before the window function ever
    sees them. Since entity_by_source is a plain dict (exactly one entity per
    source by construction), that join can never let two different entities'
    rows reach the same source's partition -- so a source-only PARTITION BY
    is equivalent to a (source, entity) one here, without needing entity in
    the PARTITION BY clause itself. If a caller ever needed more than one
    entity per source, this would need to partition by (source, entity)
    directly instead of relying on the join to pre-narrow it.

    Deliberately keyed off snapshot_log.pulled_at, never the snapshot directory
    name -- directory names carry a uuid suffix (`{stamp}-{snapshot_id[:8]}`)
    that is not safe to sort or glob for recency (two snapshots can share a
    stamp; see the brief). DuckDB's window function picks the true newest row
    per (source, entity) in one query rather than requiring a second
    round-trip per source. `snapshot_id DESC` is the same deterministic
    tiebreak as _newest_snapshot_path above -- see that docstring.
    """
    if not entity_by_source:
        return {}
    pairs = list(entity_by_source.items())
    values_sql = ", ".join("(?, ?)" for _ in pairs)
    params: list[str] = [v for pair in pairs for v in pair]
    rows = con.execute(
        "SELECT source, path FROM ("
        "  SELECT s.source, s.path, s.pulled_at, s.snapshot_id,"
        "         row_number() OVER ("
        "           PARTITION BY s.source ORDER BY s.pulled_at DESC, s.snapshot_id DESC"
        "         ) AS rn"
        "  FROM snapshot_log s"
        f"  JOIN (VALUES {values_sql}) AS wanted(source, entity)"
        "    ON s.source = wanted.source AND s.entity = wanted.entity"
        "  WHERE s.status = 'ok'"
        ") WHERE rn = 1",
        params,
    ).fetchall()
    return {source: path for source, path in rows}


def _read_seed_frame(cfg: Config, path: str) -> pl.DataFrame:
    return snapshot.read_snapshot(Path(cfg.root) / path / "data.parquet")


def _register_seed_players(reg: Registry, seed_records: pl.DataFrame, now: datetime) -> int:
    """Register every PLAYER row from a seed crosswalk into the registry.

    This is the step that decides whether measured coverage is ~0% or ~98%:
    without it, universe sources are resolved against a registry containing
    only the 32 DSTs, and every skill player is unresolved by construction.
    Returns the number of rows processed (not the number of NEW uids -- most
    calls are re-registrations of an already-known identity via
    get_or_assign's natural-key dedup).
    """
    n = 0
    for row in seed_records.iter_rows(named=True):
        position = row.get("position") or None
        if not position:
            # A seed row with no position cannot form the (merge_name, position)
            # natural key and has no gsis/mfl id path either in the pathological
            # case of a fully-blank row -- get_or_assign would still accept it
            # (kind="PLAYER" does not require any key), but registering an
            # identity nothing can ever natural-key back onto is pure noise in
            # the registry. Skip rather than pollute.
            continue
        reg.get_or_assign(
            kind="PLAYER",
            display_name=row.get("display_name") or "",
            merge_name=row.get("merge_name") or None,
            position=position,
            birthdate=_parse_birthdate(row.get("birthdate")),
            gsis_id=row.get("gsis_id") or None,
            mfl_id=row.get("mfl_id") or None,
            team_abbr=row.get("team_abbr") or None,
            now=now,
        )
        n += 1
    return n


def _apply_resolved_uids(
    con: duckdb.DuckDBPyConnection, source: str, decisions: list[rz.Decision]
) -> int:
    """Overwrite player_attributes placeholder uids with real ones for `resolved` decisions.

    Targets rows with `player_uid LIKE 'unresolved:{source}:{spid}'` -- the exact
    placeholder pull_all wrote for this (source, source_player_id) -- rather than
    a bare `LIKE 'unresolved:%'` scan, so a decision for one source_player_id can
    never touch another's row.

    The primary key is (player_uid, source, as_of), so a collision is only real
    when a row already carries the target uid at the SAME (source, as_of) as the
    placeholder row being updated -- not merely the same (player_uid, source) at
    some OTHER as_of (e.g. a prior day's already-resolved pull). The guard is
    therefore correlated on that placeholder row's own as_of, fetched per row
    rather than assumed to be uniform across `decisions`, since a batch can in
    principle span snapshots. The genuine case this must still catch: two
    DIFFERENT source records resolving to the SAME player_uid within the SAME
    pull (e.g. a genuine duplicate upstream row) -- that would make the UPDATE
    collide with a row that already carries that real uid for this exact
    (source, as_of). We fail closed on that one row -- skip it and count it --
    rather than let DuckDB raise and abort every other update in the batch,
    since one bad collision must not block hundreds of good ones.
    """
    collisions = 0
    for d in decisions:
        if d.outcome != "resolved" or d.chosen_uid is None:
            continue
        placeholder = _placeholder_uid(source, d.source_player_id)
        # More than one as_of can legitimately match this (player_uid, source)
        # placeholder -- e.g. two separate pulls of the same source on
        # different days, both still carrying the placeholder because
        # resolution hadn't run yet. fetchall() + loop so every matching
        # as_of gets updated, not just the first.
        placeholder_rows = con.execute(
            "SELECT as_of FROM player_attributes WHERE player_uid = ? AND source = ?",
            [placeholder, source],
        ).fetchall()
        if not placeholder_rows:
            # No placeholder row for this source_player_id in this pull --
            # nothing to update. Not a collision; just nothing to do.
            continue
        for placeholder_row in placeholder_rows:
            as_of = placeholder_row[0]
            existing = con.execute(
                "SELECT 1 FROM player_attributes WHERE player_uid = ? AND source = ? AND as_of = ?",
                [d.chosen_uid, source, as_of],
            ).fetchone()
            if existing is not None:
                # The target (player_uid, source, as_of) row already exists --
                # updating the placeholder row to this uid would collide on the
                # primary key. Report rather than silently drop.
                collisions += 1
                continue
            con.execute(
                "UPDATE player_attributes SET player_uid = ? WHERE player_uid = ? AND source = ? AND as_of = ?",
                [d.chosen_uid, placeholder, source, as_of],
            )
    return collisions


def _upsert_player_xref(
    con: duckdb.DuckDBPyConnection, decisions: list[rz.Decision], now: datetime
) -> None:
    """Insert/update player_xref for `resolved` decisions only.

    `ambiguous` and `unresolved` decisions must never appear here -- they are
    the review list's job (ffdraft identity review), and writing a guess into
    the permanent crosswalk would defeat the entire fail-closed design: a
    human reviewing an ambiguous case would find it already "resolved" and
    have no reason to look.

    first_seen_at is preserved across re-runs (only last_seen_at advances) --
    that is the whole point of carrying two timestamp columns instead of one.
    DuckDB's INSERT ... ON CONFLICT DO UPDATE lets us express "keep the old
    first_seen_at, bump last_seen_at" in one statement per row rather than a
    SELECT-then-branch.
    """
    for d in decisions:
        if d.outcome != "resolved" or d.chosen_uid is None:
            continue
        con.execute(
            "INSERT INTO player_xref (player_uid, source, source_player_id, confidence,"
            " method, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (source, source_player_id) DO UPDATE SET"
            " player_uid = excluded.player_uid, confidence = excluded.confidence,"
            " method = excluded.method, last_seen_at = excluded.last_seen_at",
            [d.chosen_uid, d.source, d.source_player_id, d.confidence, d.method, now, now],
        )


def resolve_all(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    run_id: str | None = None,
    now: datetime | None = None,
) -> ResolveSummary:
    """Turn every source's newest snapshot into resolved player identities.

    Steps (see the brief for the full rationale of each):
      1. Load the registry, ensure the 32 DSTs exist, save.
      2. Read the newest 'ok' snapshot per source.
      3. Register seed-source (nflverse, ffb_ids) players into the registry --
         the step that determines whether coverage is ~0% or ~98%.
      4. Build the seed index from those same seed frames.
      5. Resolve every universe source (fantasypros, sleeper, espn) against
         the now-populated registry.
      6. Write every decision to resolution_log under one shared run_id.
      7. Upsert `resolved` decisions into player_xref.
      8. Replace player_attributes placeholder uids with real ones.
      9. Save the registry again if seeding assigned any new uids.
    """
    run_id = run_id or str(uuid.uuid4())
    now = now or datetime.now(timezone.utc)

    reg = Registry.load(cfg)
    seed_dst_entries(reg, now=now)
    reg.save(cfg)

    # Always ask for the UNIVERSE entity per source (_ENTITY), never a bare
    # per-source lookup -- fantasypros also has an "adp" snapshot under the
    # same source, and resolve_all must never be handed that frame. See
    # _newest_snapshot_paths' docstring for the full history of this bug.
    newest = _newest_snapshot_paths(con, _ENTITY)
    if not newest:
        # Nothing pulled yet. Exiting cleanly here (rather than resolving
        # against an empty set and reporting a hollow 0%) is deliberate: a 0%
        # coverage number would look like a resolution FAILURE, when the real
        # state is simply "no input yet" -- a different problem with a
        # different fix (`ffdraft players pull`).
        return ResolveSummary(run_id=run_id, registry_size=len(reg.entries), ran=False)

    aliases = load_aliases(cfg)
    overrides = rz.load_overrides(cfg)

    # Step 3+4: seed the registry, then build the id-crosswalk index, from
    # every seed source that actually has a snapshot. A seed source with no
    # snapshot yet (e.g. only `players pull --sources sleeper` was ever run)
    # is simply absent from `seeds` -- build_seed_index and the registration
    # loop both tolerate a partial seed set.
    seed_frames: dict[str, pl.DataFrame] = {}
    for source, seed_name in _SEED_SOURCES.items():
        path = newest.get(source)
        if path is None:
            continue
        records = _read_seed_frame(cfg, path)
        _register_seed_players(reg, records, now)
        seed_frames[seed_name] = records

    # fantasypros carries crosswalk ids too (yahoo/sleeper/espn ids alongside
    # its own) and is added to seed_frames under "seed_fantasypros" for that
    # reason -- but it is resolved as an ordinary universe source below,
    # never registered as a seed player itself, since doing so would let it
    # resolve against its own freshly-added entries.
    #
    # CURRENTLY A DEAD PATH: build_seed_index (ffdraft/identity/resolve.py)
    # keys every seed row exclusively off `by_mfl.get(row["mfl_id"])` --
    # fantasypros.players_to_records always emits `mfl_id: None` (fantasypros'
    # public API carries no mfl_id field), so `by_mfl.get(None)` can never hit
    # (registry entries with a null mfl_id are excluded from `by_mfl` itself).
    # Every row added here today is silently skipped inside build_seed_index's
    # loop and contributes nothing to the seed index. This is not a bug to
    # fix -- see the fail-closed design note above -- just dead code kept
    # alive on purpose: the moment fantasypros' API (or a future adapter
    # change) supplies a real mfl_id per player, this same wiring starts
    # seeding the index with fantasypros' yahoo/sleeper/espn crosswalk ids
    # with zero further changes needed here.
    fp_path = newest.get("fantasypros")
    fp_records = _read_seed_frame(cfg, fp_path) if fp_path is not None else None
    if fp_records is not None:
        seed_frames["seed_fantasypros"] = fp_records

    seed_index = rz.build_seed_index(reg, seed_frames)

    all_decisions: list[rz.Decision] = []
    by_source: dict[str, dict[str, int]] = {}
    total_collisions = 0

    for source in _UNIVERSE_SOURCES:
        path = newest.get(source)
        if path is None:
            continue
        records = _read_seed_frame(cfg, path)
        decisions = rz.resolve_source(
            reg, records, source=source, overrides=overrides,
            aliases=aliases, seed_index=seed_index,
        )
        all_decisions.extend(decisions)

        counts: dict[str, int] = {}
        for d in decisions:
            counts[d.outcome] = counts.get(d.outcome, 0) + 1
        by_source[source] = counts

        # Deliberately applied per-source, inside this loop, rather than once
        # after it alongside write_resolution_log/_upsert_player_xref below:
        # _apply_resolved_uids needs `source` to target that source's own
        # placeholder rows (`_placeholder_uid(source, spid)`), and doing it
        # here -- right after this source's decisions are known -- avoids
        # either re-deriving `source` from each Decision or accumulating a
        # second (source, decisions) list purely to defer the call. The two
        # steps after the loop are batched across ALL sources instead because
        # both write_resolution_log and _upsert_player_xref want the full
        # cross-source decision list at once (one run_id per log write; one
        # xref upsert pass), not a per-source split.
        total_collisions += _apply_resolved_uids(con, source, decisions)

    rz.write_resolution_log(con, run_id, all_decisions)
    _upsert_player_xref(con, all_decisions, now)

    # Registering seed players (step 3) may have assigned brand-new uids
    # (a seed player never seen before) -- persist those. Re-running resolve
    # against the SAME snapshots must not change any uid the second time
    # (exit criterion 6): every seed player will already be present via its
    # natural key, so get_or_assign returns the existing uid and this save()
    # is a no-op diff.
    reg.save(cfg)

    total_resolved = sum(c.get("resolved", 0) for c in by_source.values())
    total_escalated = sum(
        c.get("ambiguous", 0) + c.get("unresolved", 0) for c in by_source.values()
    )

    return ResolveSummary(
        run_id=run_id,
        by_source=by_source,
        total_resolved=total_resolved,
        total_escalated=total_escalated,
        registry_size=len(reg.entries),
        ran=True,
        attribute_update_collisions=total_collisions,
    )


# ---------------------------------------------------------------------------
# `ffdraft doctor` / `ffdraft identity review` -- measures the project's
# headline exit criterion: >=98% identity resolution of the draft-relevant
# set. See docs/DEFERRED.md #2.2 and the Unit 3 brief for the full rationale.
# ---------------------------------------------------------------------------

#: Default size of the ADP-ranked draft pool `pipeline.coverage` measures
#: against, absent an explicit `n`. No league-size config knob exists yet
#: (same situation as players_pull's `season`), so this is a standalone
#: default rather than derived from league.toml. 300 covers a deep 12-team,
#: ~20-round draft board (a common "top-300" sizing in fantasy tooling) with
#: room to spare over a typical league's actual roster depth; every K and
#: DST is included on top of this regardless of rank (draft_relevant_ids'
#: plan-mandated behavior), so the real denominator always exceeds 300.
DEFAULT_DRAFT_POOL_SIZE = 300


@dataclass(frozen=True)
class CoverageReport:
    #: False only when there is no ADP snapshot at all to measure against --
    #: e.g. before the first `ffdraft players pull`. Distinct from a real 0%:
    #: reporting 0% here would read as "resolution is failing", when the
    #: actual state is "nothing to measure yet". See the module docstring's
    #: "not measurable" requirement -- both 0% and 100% are lies in this state.
    measurable: bool
    #: Size of the draft-relevant set (fantasypros_id space, deduplicated to
    #: one row per PLAYER identity -- see coverage()'s docstring for exactly
    #: how a resolved player collapses its cross-source duplicates to one).
    total: int = 0
    resolved: int = 0
    #: Unresolved-and-draft-relevant -- the set `ffdraft identity review`
    #: must list with a paste-ready override line (exit criterion 4).
    blocking: int = 0
    #: {source: {"resolved": n, "unresolved": n}} restricted to the
    #: draft-relevant set, for `doctor` to print per-source detail.
    by_source: dict[str, dict[str, int]] = field(default_factory=dict)
    #: The (source, source_player_id) tuples build_review needs -- every
    #: cross-source record that resolves to a draft-relevant player_uid, PLUS
    #: the fantasypros record itself for every draft-relevant player that did
    #: NOT resolve (there is no player_uid to expand from in that case; the
    #: bare fantasypros tuple is the only representation available).
    relevant_tuples: frozenset[tuple[str, str]] = frozenset()

    @property
    def pct(self) -> float:
        return (self.resolved / self.total * 100) if self.total else 0.0


def coverage(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    n: int = DEFAULT_DRAFT_POOL_SIZE,
) -> CoverageReport:
    """Measure resolution coverage over the draft-relevant set.

    This is the bridge between two identity spaces that do not line up on
    their own (see the Unit 3 brief for the full rationale):

    `fantasypros.draft_relevant_ids(adp, n)` returns bare `fantasypros_id`
    strings -- FantasyPros' own identity space. `player_xref` maps
    `(source, source_player_id) -> player_uid` -- the registry's identity
    space, which is what actually tells us whether an espn or sleeper record
    is "the same player" as a resolved fantasypros one.

    THE TRAP (read before touching this function): a draft-relevant player
    who is UNRESOLVED has no `player_xref` row -- that is exactly what
    "unresolved" means. Walking only player_xref to build the denominator
    would silently drop every such player from the count, and coverage would
    read closest to 100% exactly when resolution is failing worst. To avoid
    that, this function never trusts player_xref alone to enumerate the
    draft-relevant set -- it always starts from `draft_relevant_ids` (the
    fantasypros id space) and asks, for EVERY one of those ids, whether it
    resolved or not. An id with no player_xref row is counted as unresolved
    (denominator +1, resolved +0), not skipped.

    Steps:
      1. Read the newest fantasypros 'adp' snapshot. None on disk at all ->
         not measurable (no network call here; Unit 1's `players pull` is
         what populates it, extended in this unit to snapshot the ADP frame
         alongside the players frame -- see pull_all/_ADP_ENTITY).
      2. `fp_ids = draft_relevant_ids(adp, n)` -- the bare fantasypros id set.
      3. For each fp_id, look it up in player_xref (source='fantasypros').
         A hit gives a player_uid -- a resolved, draft-relevant player.
         A miss means unresolved -- still counted in the denominator, via
         the resolution_log row rather than a made-up xref entry (writing a
         placeholder xref row would defeat the entire fail-closed resolver
         design the same way a guessed match would).
      4. Expand every resolved player_uid back out through player_xref to
         EVERY (source, source_player_id) that maps to it -- e.g. a
         draft-relevant fantasypros player who also matched an espn record
         pulls that espn tuple into the relevant set too, so build_review
         classifies it correctly regardless of which source's row a human
         is looking at.
      5. Denominator = one entry per draft-relevant PLAYER identity: each
         resolved player_uid counts once (never once per source it expanded
         to -- that would double count a player who matched in three
         sources), plus one for each unresolved fp_id. Resolved = the count
         of resolved player_uids. blocking = the count of unresolved fp_ids.

    per-source `by_source` counts (resolved/unresolved) are keyed on the
    SOURCE SIDE of each relevant tuple -- e.g. a resolved fantasypros player
    that also expanded to an espn tuple contributes one resolved count under
    'fantasypros' and one under 'espn' -- this is deliberately a per-source
    view of the same underlying players, not a second denominator; `doctor`
    uses `total`/`resolved`/`pct` (fp-id-space, no double count) for the
    headline number and `by_source` only for detail.
    """
    from ffdraft.data.sources import fantasypros as fp_mod

    adp_path = _newest_snapshot_path(con, "fantasypros", _ADP_ENTITY)
    if adp_path is None:
        # Nothing to measure against yet -- report "not measurable", never a
        # 0% or 100% number. Both are lies in this state (see CoverageReport
        # docstring); the caller (doctor) is responsible for not treating
        # this as a failure, since the user cannot fix "no data yet" by
        # anything other than running `ffdraft players pull`.
        return CoverageReport(measurable=False)

    adp = _read_seed_frame(cfg, adp_path)
    fp_ids = fp_mod.draft_relevant_ids(adp, n)

    if not fp_ids:
        # An ADP snapshot exists but is empty (e.g. a malformed pull) -- still
        # not measurable, for the same reason as the missing-snapshot case:
        # 0/0 is not a real percentage.
        return CoverageReport(measurable=False)

    # Step 3: resolve every draft-relevant fantasypros id to a player_uid,
    # where one exists. DuckDB's `IN` with a Python list parameter binds
    # correctly for a list this size (draft pools are hundreds, not millions,
    # of rows) -- no temp table needed.
    fp_id_list = list(fp_ids)
    xref_rows = con.execute(
        "SELECT source_player_id, player_uid FROM player_xref"
        " WHERE source = 'fantasypros' AND source_player_id IN ("
        + ",".join("?" * len(fp_id_list)) + ")",
        fp_id_list,
    ).fetchall()
    resolved_uid_by_fp_id: dict[str, str] = dict(xref_rows)

    resolved_uids = set(resolved_uid_by_fp_id.values())
    unresolved_fp_ids = [fid for fid in fp_id_list if fid not in resolved_uid_by_fp_id]

    # Step 4: expand every resolved player_uid to EVERY (source,
    # source_player_id) that maps to it, cross-source included. A
    # draft-relevant player who resolved via fantasypros AND also has an
    # espn/sleeper xref row must classify build_review's espn/sleeper items
    # too -- not just its own fantasypros tuple.
    relevant_tuples: set[tuple[str, str]] = set()
    by_source: dict[str, dict[str, int]] = {}

    if resolved_uids:
        uid_list = list(resolved_uids)
        expanded = con.execute(
            "SELECT source, source_player_id FROM player_xref WHERE player_uid IN ("
            + ",".join("?" * len(uid_list)) + ")",
            uid_list,
        ).fetchall()
        for source, spid in expanded:
            relevant_tuples.add((source, spid))
            by_source.setdefault(source, {"resolved": 0, "unresolved": 0})
            by_source[source]["resolved"] += 1

    # Every unresolved draft-relevant fantasypros id is ALSO part of the
    # relevant tuple set -- this is the fix for the trap described above.
    # There is no player_uid to expand from (that is what "unresolved"
    # means), so the bare fantasypros tuple is the only representation
    # available, and it is exactly the tuple build_review needs to classify
    # that resolution_log row as blocking.
    for fid in unresolved_fp_ids:
        relevant_tuples.add(("fantasypros", fid))
        by_source.setdefault("fantasypros", {"resolved": 0, "unresolved": 0})
        by_source["fantasypros"]["unresolved"] += 1

    total = len(resolved_uids) + len(unresolved_fp_ids)
    resolved = len(resolved_uids)
    blocking = len(unresolved_fp_ids)

    return CoverageReport(
        measurable=True,
        total=total,
        resolved=resolved,
        blocking=blocking,
        by_source=by_source,
        relevant_tuples=frozenset(relevant_tuples),
    )


# ---------------------------------------------------------------------------
# `ffdraft projections pull` -- Phase 1. Pulls each source's season projections
# into a snapshot + player_projections, resolving identities READ-ONLY.
# ---------------------------------------------------------------------------

#: Projection sources, in a fixed deterministic order. Order matters only for
#: the CLI's printed summary and test determinism -- each source's fetch is
#: independent and a failure in one never affects another (see the per-source
#: try/except in pull_projections). Deliberately a SEPARATE list from
#: ALL_SOURCES: nflverse and ffb_ids are crosswalk/universe feeds with no
#: projections at all, and espn/sleeper/fantasypros use entirely different
#: endpoints here than they do for the player universe.
PROJECTION_SOURCES = ["fantasypros", "sleeper", "espn"]

#: Snapshot entity for every projection pull. One name across all three
#: sources, distinct from the universe entities in _ENTITY ("players") so a
#: newest-snapshot lookup can never confuse a projection frame for a player
#: universe frame -- the exact ambiguity _newest_snapshot_path exists to fix
#: for fantasypros' two entities.
PROJECTION_ENTITY = "projections"

#: Positions to request per position-scoped source. Both FantasyPros and
#: Sleeper require a `position` query parameter and return only that position,
#: so a full board is one request per position, not one request total. The
#: DST token differs by source -- FantasyPros says "DST", Sleeper says "DEF"
#: (see each adapter's module docstring) -- so these are two separate lists,
#: not one shared constant with a rename at the call site. ESPN is absent:
#: its `leaguedefaults/3` endpoint returns every position in a single response
#: bounded by `limit`, so it takes no position argument at all.
_FANTASYPROS_POSITIONS = ["QB", "RB", "WR", "TE", "K", "DST"]
_SLEEPER_POSITIONS = ["QB", "RB", "WR", "TE", "K", "DEF"]

#: How many players to ask ESPN for in the single kona_player_info request.
#: Generous enough to cover the full draftable universe plus deep bench --
#: the endpoint sorts by percent-owned descending, so a too-small limit
#: silently truncates the tail of the board rather than erroring.
_ESPN_LIMIT = 1500


def _utcnow() -> datetime:
    """The current instant, timezone-aware.

    A named helper rather than an inline `datetime.now(timezone.utc)` at each
    of the several call sites below, so tests have one thing to reach for as
    an `as_of` and so a naive datetime can never sneak into a snapshot's
    `require_aware` check by way of a hand-rolled call.
    """
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ProjectionPullResult:
    source: str
    row_count: int
    snapshot_id: str | None
    error: str | None = None
    #: Projection rows dropped because (source, source_player_id) had no
    #: player_xref entry -- i.e. Phase 0's identity resolution has never seen
    #: that id. Fail-closed by design: Phase 1 READS the registry and must
    #: never assign a uid (the registry is append-only, and an invented uid is
    #: permanent and unsplittable -- see _SEED_SOURCES' docstring for what that
    #: costs). Loading such a row under a placeholder would put a projection on
    #: the board attached to nothing, so it is skipped instead. Surfaced here
    #: as a defaulted field, mirroring PullResult.skipped_null_id exactly, so
    #: the CLI summary and callers can see a source quietly losing rows -- the
    #: usual remedy is "run `ffdraft identity resolve` first".
    skipped_unresolved: int = 0
    #: Projection rows dropped because (source, source_player_id) repeated an
    #: EARLIER row's source_player_id -- first occurrence wins, see
    #: _load_projections. FantasyPros and Sleeper are pulled PER POSITION and
    #: the frames concatenated, so nothing upstream guarantees a player appears
    #: under exactly one position. Surfaced here, and deliberately as a
    #: SEPARATE counter from skipped_unresolved rather than folded into it:
    #: they are different upstream problems with different remedies (a
    #: genuinely repeated row versus an id identity resolution has never seen),
    #: and a reader of the summary needs to tell them apart rather than see one
    #: opaque number. Exactly mirrors PullResult.skipped_duplicate_id, and
    #: added as a defaulted field for the same reason -- positional
    #: construction elsewhere keeps working (docs/DEFERRED.md 6.10).
    skipped_duplicate_id: int = 0
    #: Set when the projections half of a pull succeeded but the ADP fetch or
    #: its snapshot failed. Currently written only by the backtest pull
    #: (_pull_one_backtest_season), the only projection path that also fetches
    #: ADP. Deliberately NOT folded into `error`, for exactly the reason
    #: PullResult.adp_error is not: `error` means "this unit produced nothing
    #: usable" and drives the CLI's non-zero exit, whereas an ADP outage leaves
    #: the projections snapshot and every loaded row intact. Conflating them
    #: would throw away a good season over an unrelated endpoint, and would
    #: also mark a season failed that a reader can plainly see loaded rows.
    #: Defaulted so positional construction elsewhere keeps working.
    adp_error: str | None = None


@dataclass(frozen=True)
class _ProjectionLoadCounts:
    """What one _load_projections call loaded, and what it dropped and why.

    A small named type rather than a bare tuple, mirroring _SkipCounts above:
    there are now three numbers, and three positional ints at every call site
    is exactly how a caller ends up reporting the duplicate count as the
    unresolved one. See _load_projections for why the two skip causes are
    never merged.
    """

    loaded: int = 0
    skipped_unresolved: int = 0
    skipped_duplicate_id: int = 0


def _load_projections(
    con: duckdb.DuckDBPyConnection,
    df: pl.DataFrame,
    *,
    source: str,
    season: int,
    as_of: datetime,
) -> _ProjectionLoadCounts:
    """Load `df` into player_projections. Returns a _ProjectionLoadCounts.

    Three rules, one per section of this function.

    IDENTITIES ARE READ, NEVER ASSIGNED. Each row's (source, source_player_id)
    is looked up in player_xref -- whose PRIMARY KEY is exactly that pair -- to
    get a real registry player_uid. A row whose pair has no xref entry is
    SKIPPED and COUNTED, never loaded under a placeholder or an invented uid.
    This is the opposite of _load_player_attributes' policy above, and
    deliberately so: that function writes a clearly-marked
    `unresolved:{source}:{id}` placeholder because Unit 2 runs *afterwards* and
    overwrites it. Nothing runs afterwards here. A placeholder written into
    player_projections would never be resolved, and would put a projection on
    the board attached to no real player -- so an unresolvable projection is
    dropped and reported rather than stored.

    The lookup joins on BOTH columns. Joining on source_player_id alone would
    be an outright mis-identification rather than a miss: '1875' is a real
    sleeper id and could equally be a real espn id for a completely different
    player, and the cross-source match would attach a real, WRONG uid --
    silently, and worse than any skip. The ids are VARCHAR on both sides
    (verified live: all three sources store and emit strings, including
    sleeper's DST rows keyed 'HOU'), so this is a straight string equality with
    no casting.

    NULL IS NOT ZERO. The table is long -- one row per (player, source, season,
    as_of, stat) -- and a stat whose value is None produces NO ROW AT ALL. A
    stat a source did not project is therefore absent, which is a genuinely
    different fact from a source projecting 0.0, and a projected 0.0 IS
    written (the guard is `is None`, never a falsy test -- see the
    corresponding test). Sources disagree substantially about which stats they
    even cover -- FantasyPros publishes no field-goal distance tiers at all,
    ESPN omits fumbles -- so collapsing "absent" into "zero" here would price a
    kicker's board off fabricated zeroes.

    A REPEATED source_player_id IS DROPPED, FIRST WINS. FantasyPros and
    Sleeper are pulled PER POSITION and the six frames are concatenated
    upstream (see _pull_one_projection), so nothing guarantees a player appears
    in exactly one position response. A repeated id produces a second row with
    an identical (player_uid, source, season, as_of, stat) primary key, and
    without this guard that collides mid-`executemany`. DuckDB's `executemany`
    is NOT atomic, so the rows inserted before the collision stay committed
    while pull_projections' per-source `except` records `row_count=0` for that
    source -- a partially written board that the summary reports as empty, and
    the worst of both worlds. That partial board would then be aggregated with
    players before the collision point showing a higher source_count than
    players after it, with no single signal anything was wrong.

    This mirrors _load_player_attributes' policy exactly, including keeping the
    FIRST occurrence deliberately (via an explicit `seen` set, not a
    dict-keyed collapse whose last-write-wins would silently keep the WRONG
    row) and counting duplicates SEPARATELY from unresolved ids: a repeated row
    and an unknown id are different upstream problems with different remedies.
    The dedup runs on source_player_id BEFORE the xref lookup, so a duplicate
    is reported as a duplicate rather than being double-counted as two
    resolutions.

    Re-running at the same (source, season, as_of) must be a clean replace, not
    a primary-key violation: we delete-then-insert scoped to exactly that
    triple, the same policy _load_player_attributes uses, rather than relying
    on ON CONFLICT.
    """
    con.execute(
        "DELETE FROM player_projections WHERE source = ? AND season = ? AND as_of = ?",
        [source, season, as_of],
    )

    stat_columns = [c for c in df.columns if c in set(vocabulary.CANONICAL_STATS)]

    loaded = 0
    skipped = 0
    skipped_duplicate = 0
    rows: list[list] = []
    # First-wins dedup, populated in iteration order so the first occurrence of
    # an id is always the one that passes the `not in` check below. Same shape
    # as _load_player_attributes' `seen` set, deliberately.
    seen: set[str] = set()
    for record in df.iter_rows(named=True):
        source_player_id = record.get("source_player_id")
        if source_player_id is not None:
            key = str(source_player_id)
            if key in seen:
                # A later row repeating an earlier id: drop and count, never
                # insert -- it would collide on the primary key and abort the
                # whole source mid-executemany. See the docstring.
                skipped_duplicate += 1
                continue
            seen.add(key)

        player_uid = None
        if source_player_id is not None:
            # Joined on BOTH source and source_player_id -- see the docstring:
            # the id alone is not unique across sources and would mis-resolve.
            found = con.execute(
                "SELECT player_uid FROM player_xref"
                " WHERE source = ? AND source_player_id = ?",
                [source, str(source_player_id)],
            ).fetchone()
            player_uid = found[0] if found else None

        if player_uid is None:
            # No xref entry: skip and count. NEVER Registry.get_or_assign --
            # Phase 1 reads identities and must not create them.
            skipped += 1
            continue

        loaded += 1
        for stat in stat_columns:
            value = record.get(stat)
            if value is None:
                # Absent row, not a zero row. `is None`, deliberately: a real
                # projected 0.0 is falsy and must still be written.
                continue
            rows.append([player_uid, source, season, as_of, stat, float(value)])

    if rows:
        con.executemany(
            "INSERT INTO player_projections"
            " (player_uid, source, season, as_of, stat, value)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    return _ProjectionLoadCounts(
        loaded=loaded,
        skipped_unresolved=skipped,
        skipped_duplicate_id=skipped_duplicate,
    )


def _pull_one_projection(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    source: str,
    *,
    client: httpx.Client,
    season: int,
    limiter: RateLimiter,
    api_key: str | None,
    as_of: datetime,
) -> ProjectionPullResult:
    """Fetch, convert, snapshot, and load exactly one projection source.

    `as_of` is REQUIRED and belongs to the RUN, not to this source. It is
    keyword-only and undefaulted on purpose: a default would let a future call
    site quietly fall back to a per-source timestamp again, which is precisely
    the silent failure this signature exists to prevent. See pull_projections'
    docstring for what that costs.

    Raises on failure -- the caller (pull_projections) is what catches
    per-source, so that catch lives in one place instead of being duplicated in
    every branch here. Mirrors _pull_one's contract exactly.

    FantasyPros and Sleeper are position-scoped: each returns only the position
    asked for, so a full board is one request PER POSITION, concatenated into a
    single frame before the snapshot. That concatenation is what makes the
    snapshot a complete board rather than six partial ones, and it is why a
    single position erroring aborts the whole source (the caller records it)
    instead of quietly snapshotting five-sixths of a board -- fail closed,
    never a degraded-but-valid-looking result.
    """
    if source == "fantasypros":
        if not api_key:
            raise ValueError(
                "fantasypros projections need FANTASYPROS_API_KEY -- set it in .env"
            )
        frames = []
        for position in _FANTASYPROS_POSITIONS:
            payload, _raw = fantasypros_proj.fetch(
                client, api_key, season, position, limiter=limiter, con=con
            )
            frames.append(fantasypros_proj.to_records(payload))
        df = pl.concat(frames, how="vertical")
    elif source == "sleeper":
        frames = []
        for position in _SLEEPER_POSITIONS:
            payload, _raw = sleeper_proj.fetch(
                client, season, position, limiter=limiter, con=con
            )
            frames.append(sleeper_proj.to_records(payload))
        df = pl.concat(frames, how="vertical")
    elif source == "espn":
        # Single request: leaguedefaults/3 returns every position at once,
        # bounded by `limit`. `season` is a REQUIRED argument to to_records --
        # the adapter uses it to reject season-total rows carrying a PRIOR
        # season's seasonId, which would otherwise silently price the board off
        # last year's projections (see espn_proj's module docstring).
        payload, _raw = espn_proj.fetch(client, season, limit=_ESPN_LIMIT)
        df = espn_proj.to_records(payload, season)
    else:
        raise ValueError(f"unknown projection source: {source!r}")

    # Snapshot BEFORE loading, and snapshot the adapter's frame as-emitted --
    # unresolved rows included. Parquet is truth: a row we could not resolve
    # today may well resolve after the next `identity resolve`, and dropping it
    # from the snapshot would destroy data the DB cache does not own.
    # `now=as_of` so the snapshot log and player_projections agree on one
    # instant: a snapshot stamped independently of the row load would make the
    # parquet on disk untraceable to the rows it produced.
    meta = snapshot.write_snapshot(
        cfg, con, source, PROJECTION_ENTITY, df,
        retention_class="reference", now=as_of,
    )
    counts = _load_projections(
        con, df, source=source, season=season, as_of=as_of
    )
    return ProjectionPullResult(
        source, counts.loaded, meta.snapshot_id,
        skipped_unresolved=counts.skipped_unresolved,
        skipped_duplicate_id=counts.skipped_duplicate_id,
    )


def pull_projections(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    season: int,
    limiter: RateLimiter,
    api_key: str | None = None,
    sources: list[str] | None = None,
) -> list[ProjectionPullResult]:
    """Pull every requested projection source into a snapshot + player_projections.

    ONE `as_of` FOR THE WHOLE RUN. The timestamp is stamped once here and
    threaded into every source, because projection_ensemble.aggregate groups by
    (player_uid, season, as_of, stat) -- an as_of is the identifier of a pull,
    not of a source within it. When each source stamped its own (the fetches
    are seconds apart, so they never collided), no two sources ever shared a
    group key: the ensemble could only ever see ONE source at a time, every
    player came back with source_count = 1 and a NULL stddev, and the entire
    cross-source consensus silently produced nothing. Nothing errored -- the
    run reported success over a board priced off a single source.

    One source failing must not abort the others: each is wrapped in its own
    try/except so a network hiccup on, say, espn still lets sleeper and
    fantasypros complete. The failure is recorded on the returned
    ProjectionPullResult (row_count=0, snapshot_id=None, error=str(exc)) rather
    than raised, so the CLI can print a full per-source summary and exit
    non-zero only after every source has had its chance to run. Same structure
    as pull_all, deliberately.
    """
    wanted = sources if sources is not None else PROJECTION_SOURCES
    results: list[ProjectionPullResult] = []
    # Stamped ONCE, outside the loop -- see the docstring.
    as_of = _utcnow()

    for source in wanted:
        try:
            results.append(
                _pull_one_projection(
                    cfg, con, source, client=client, season=season,
                    limiter=limiter, api_key=api_key, as_of=as_of,
                )
            )
        except Exception as exc:  # noqa: BLE001 -- deliberately broad, see docstring
            results.append(ProjectionPullResult(source, 0, None, error=str(exc)))

    return results


# ---------------------------------------------------------------------------
# `ffdraft backtest pull` -- Phase 2, Task 11. Pulls FantasyPros PRESEASON
# projections and ADP for the historical seasons, so the backtest has the
# inputs a drafter would actually have had at the time.
# ---------------------------------------------------------------------------

#: Seasons the backtest pulls FantasyPros projections + ADP for. Spec 1.2
#: verified all four are available upstream.
#:
#: DELIBERATELY SEPARATE from DEFAULT_HISTORICAL_SEASONS, which happens to hold
#: the same four seasons today. That one bounds the nflverse ACTUALS pull; this
#: one bounds the FantasyPros PROJECTIONS pull. They are different upstreams
#: with independent coverage, and either can gain or lose a season without the
#: other -- aliasing them would turn one upstream's availability change into a
#: silent, unrelated change in the other's range.
BACKTEST_SEASONS = (2022, 2023, 2024, 2025)

#: Snapshot entity for the backtest's ADP frames, distinct from the live
#: board's _ADP_ENTITY ("adp") -- the same convention, and for the same
#: reason, as HISTORICAL_ENTITY below.
#:
#: pipeline.coverage selects the ADP frame with
#: _newest_snapshot_path(con, "fantasypros", "adp"): source + entity, with NO
#: season filter, because "adp" has only ever meant the live draft board.
#: Writing historical ADP under that same entity stamps a pulled_at NEWER than
#: the live board's, so coverage silently starts measuring a years-old draft
#: pool while still reporting measurable=True over a green denominator --
#: measured on the real DB, four backtest snapshots buried the live one and 66
#: genuinely draft-relevant players fell out of the coverage population. Same
#: shape as the Phase 0 corrupted-registry incident: a passing metric over the
#: wrong population.
#:
#: A separate ENTITY, not a `params={"season": ...}` sidecar: write_snapshot
#: persists `params` only into meta.json on disk and never inserts it into the
#: snapshot_log table (whose columns are snapshot_id, source, entity,
#: pulled_at, row_count, path, sha256, retention_class, purge_after, status),
#: so no params dict can filter the lookup that actually chooses the frame.
#: The season is carried IN THE ENTITY NAME so the two populations are
#: structurally unconfusable and each backtest season keeps its own
#: newest-snapshot lineage.
BACKTEST_ADP_ENTITY_PREFIX = "adp_backtest"


def backtest_adp_entity(season: int) -> str:
    """The snapshot entity for one backtest season's ADP frame.

    Season-scoped so a newest-snapshot lookup can never confuse two backtest
    seasons for each other either -- `adp_backtest_2022` and
    `adp_backtest_2023` are separate lineages, exactly as the live `adp`
    entity is separate from both.
    """
    return f"{BACKTEST_ADP_ENTITY_PREFIX}_{season}"


def _pull_one_backtest_season(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    season: int,
    limiter: RateLimiter,
    api_key: str | None,
    as_of: datetime,
) -> ProjectionPullResult:
    """Fetch, snapshot, and load ONE historical season's projections + ADP.

    `as_of` is REQUIRED, keyword-only and undefaulted, for exactly the reason
    _pull_one_projection's is: it identifies the PULL, not a source or a
    position within it. See pull_projections' docstring for what a per-source
    timestamp cost the ensemble.

    Raises on projection failure -- pull_backtest_data catches per SEASON, so
    that catch lives in one place. Mirrors _pull_one_projection's contract.

    ADP is fetched in its own try/except, mirroring _pull_one's `adp_error`: a
    rankings-endpoint outage must not cost a projections snapshot that already
    succeeded. Reported on the result, never silent.
    """
    if not api_key:
        raise ValueError(
            "backtest pull needs FANTASYPROS_API_KEY -- set it in .env"
        )

    # Position-scoped, concatenated before the snapshot -- one position erroring
    # aborts the whole SEASON (recorded by the caller) rather than quietly
    # snapshotting a partial board. Fail closed, same as _pull_one_projection.
    frames = []
    for position in _FANTASYPROS_POSITIONS:
        payload, _raw = fantasypros_proj.fetch(
            client, api_key, season, position, limiter=limiter, con=con
        )
        frames.append(fantasypros_proj.to_records(payload))
    df = pl.concat(frames, how="vertical")

    meta = snapshot.write_snapshot(
        cfg, con, "fantasypros", PROJECTION_ENTITY, df,
        retention_class="reference", now=as_of,
    )
    counts = _load_projections(
        con, df, source="fantasypros", season=season, as_of=as_of
    )

    # ADP, under its own SEASON-SCOPED entity and its own error budget.
    #
    # The entity is backtest_adp_entity(season), NOT the live board's
    # _ADP_ENTITY: coverage reads "adp" by newest-snapshot with no season
    # filter, so a historical frame written there buries the live board. See
    # BACKTEST_ADP_ENTITY_PREFIX for the measurements.
    #
    # fetch_players is passed `season=season` -- WITHOUT it this join is
    # look-ahead biased, attaching today's ADP to a historical ranking. See
    # fantasypros.fetch_players' docstring for the live measurements.
    adp_error: str | None = None
    try:
        rankings_payload, _raw = fantasypros.fetch_consensus_rankings(
            client, api_key, season, limiter=limiter, con=con
        )
        players_payload, _raw2 = fantasypros.fetch_players(
            client, api_key, limiter=limiter, con=con, season=season
        )
        adp_df = fantasypros.rankings_to_adp(rankings_payload, players_payload)
        snapshot.write_snapshot(
            cfg, con, "fantasypros", backtest_adp_entity(season), adp_df,
            retention_class="reference", now=as_of,
            # params is an on-disk record only -- it never reaches snapshot_log
            # and cannot scope any lookup. The ENTITY above is what does that.
            params={"season": season},
        )
    except Exception as exc:  # noqa: BLE001 -- deliberately broad, see docstring
        adp_error = str(exc)

    # `source` carries the SEASON, not the upstream name: this result type is
    # per-source by origin, and here the per-unit axis is the season. The CLI
    # summary prints it as the season column.
    return ProjectionPullResult(
        str(season), counts.loaded, meta.snapshot_id,
        skipped_unresolved=counts.skipped_unresolved,
        skipped_duplicate_id=counts.skipped_duplicate_id,
        adp_error=adp_error,
    )


def pull_backtest_data(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    seasons: list[int] | tuple[int, ...] | None = None,
    api_key: str | None = None,
    limiter: RateLimiter,
) -> list[ProjectionPullResult]:
    """Pull FantasyPros projections + ADP for each historical season.

    ONE `as_of` PER SEASON, stamped once inside the loop and threaded into the
    projections load, both snapshots, and nothing else. Per season -- not per
    run -- because player_projections is keyed
    (player_uid, source, season, as_of, stat) and each season is genuinely its
    own pull; the invariant that matters is that a season never carries TWO
    as_of values, which is what would re-split projection_ensemble.aggregate's
    (player_uid, season, as_of, stat) groups and silently make the ensemble
    single-source again. See pull_projections' docstring.

    One season failing must not abort the others: each is wrapped in its own
    try/except and the failure recorded on the returned ProjectionPullResult
    (row_count=0, snapshot_id=None, error=str(exc)), so the CLI can print a
    full per-season summary and exit non-zero only after every season has had
    its chance. Same structure as pull_projections, deliberately.

    RAISES ValueError for any requested season outside BACKTEST_SEASONS,
    before any fetch -- see the check below for why that one is a raise rather
    than a per-season recorded failure.
    """
    wanted = seasons if seasons is not None else BACKTEST_SEASONS

    # FAIL CLOSED on a season this pull has no business writing, BEFORE any
    # fetch or load. _load_projections is delete-then-insert scoped to
    # (source, season, as_of); a fresh as_of matches nothing to delete, so
    # `backtest pull --season 2026` does not REPLACE the live 2026 board -- it
    # ADDS a second as_of to it. That re-splits ensemble.aggregate's
    # (player_uid, season, as_of, stat) groups and silently makes the ensemble
    # single-source again: the literal condition
    # test_each_season_gets_exactly_one_as_of exists to prevent, reachable by
    # one plausible operator command. Raised (not recorded per season) because
    # it is an invalid REQUEST, not an upstream failure -- there is no partial
    # result worth keeping and nothing for the caller's retry to fix.
    unknown = [s for s in wanted if s not in BACKTEST_SEASONS]
    if unknown:
        raise ValueError(
            "backtest pull refuses season(s) "
            + ", ".join(str(s) for s in unknown)
            + " -- not in BACKTEST_SEASONS "
            + str(BACKTEST_SEASONS)
            + ". Pulling a non-backtest season adds a SECOND as_of to that"
            " season instead of replacing it, which silently makes the"
            " ensemble single-source. Use `ffdraft projections pull` for the"
            " live board."
        )

    results: list[ProjectionPullResult] = []

    for season in wanted:
        # Stamped ONCE per season -- see the docstring.
        as_of = _utcnow()
        try:
            results.append(
                _pull_one_backtest_season(
                    cfg, con, client=client, season=season,
                    limiter=limiter, api_key=api_key, as_of=as_of,
                )
            )
        except Exception as exc:  # noqa: BLE001 -- deliberately broad, see docstring
            results.append(
                ProjectionPullResult(str(season), 0, None, error=str(exc))
            )

    return results


# ---------------------------------------------------------------------------
# `ffdraft history pull` -- Phase 2. Pulls nflverse weekly actuals into a
# snapshot + historical_stats, resolving identities READ-ONLY, exactly like
# pull_projections above.
# ---------------------------------------------------------------------------

#: Snapshot entity for every historical pull, distinct from the player
#: universe's "players" entity and from "projections" -- keeps a
#: newest-snapshot lookup from ever confusing this frame for either.
HISTORICAL_ENTITY = "historical_stats"

#: Seasons pulled by default when the CLI is given none explicitly. nflverse's
#: `stats_player_week_{season}.parquet` releases cover 2022-2025 on the
#: current path (see nflverse_stats' module docstring).
DEFAULT_HISTORICAL_SEASONS = (2022, 2023, 2024, 2025)


@dataclass(frozen=True)
class HistoricalPullResult:
    season: int
    row_count: int
    snapshot_id: str | None
    error: str | None = None
    #: Rows dropped because nflverse's source_player_id (its GSIS id, format
    #: "00-00XXXXX") had no matching `gsis_id` in the registry CSV
    #: (Registry.load(cfg).entries). NOT a player_xref lookup: nflverse is a
    #: seed-only source (see _SEED_SOURCES) and player_xref has zero rows for
    #: it by design. Fail-closed, mirroring ProjectionPullResult.
    #: skipped_unresolved exactly: Phase 2 READS the registry and must never
    #: assign a uid. Surfaced here so the CLI summary shows a season quietly
    #: losing rows, with the remedy named -- run `ffdraft identity resolve`.
    skipped_unresolved: int = 0


def _load_historical(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    df: pl.DataFrame,
    *,
    season: int,
) -> tuple[int, int]:
    """Load `df` into historical_stats. Returns (loaded, skipped_unresolved).

    IDENTITIES ARE READ, NEVER ASSIGNED. nflverse is a SEED-ONLY source (see
    _SEED_SOURCES' docstring): it is consumed as a crosswalk during Unit 2's
    resolve pass and never gets its own player_xref rows, so a
    `player_xref WHERE source = 'nflverse'` lookup returns zero rows, always
    -- that is not a bug in the xref table, it is nflverse's design. What
    nflverse's source_player_id actually IS, though, is the player's GSIS id
    (format "00-00XXXXX"), and the registry carries that same id on each
    entry as `gsis_id` (seeded in from nflverse/dynastyprocess during
    Unit 2's resolve). So resolution here goes through the registry CSV via
    `Registry.load(cfg)`, keyed on gsis_id, not through player_xref. A row
    whose id has no matching registry entry is SKIPPED and COUNTED, never
    loaded under a placeholder or an invented uid -- the registry is
    append-only and Phase 2 only ever reads it (never Registry.get_or_assign).

    The registry is loaded ONCE into a dict rather than looked up per row.
    `to_records` fans one native player-week row out into up to ~14 long-format
    stat rows, so a full season is a quarter-million-plus rows here (measured:
    ~272,000 for a real 2024 pull) -- a per-row lookup at that scale takes
    minutes and pegs a CPU core the whole time, even though every one of those
    rows performs the identical lookup against a gsis_id set numbering in the
    thousands. One `Registry.load` building an in-memory dict, then a plain
    dict lookup per row, is the same fail-closed behavior (still skip-and-count
    on a miss) at a cost proportional to the registry's size instead of the
    input frame's.

    Re-running at the same season must be a clean replace, not a primary-key
    violation: delete-then-insert scoped to exactly that season, same policy
    _load_projections uses for (source, season, as_of).
    """
    con.execute("DELETE FROM historical_stats WHERE season = ?", [season])

    registry = Registry.load(cfg)
    gsis_to_uid = {e.gsis_id: e.player_uid for e in registry.entries if e.gsis_id}

    if df.height == 0:
        return 0, 0

    # Resolution is a VECTORIZED JOIN and the load is ONE bulk
    # INSERT ... SELECT read_parquet(), not a per-row Python loop feeding
    # executemany. This is not micro-optimisation: a season is ~270,000
    # long-format rows, and the row-at-a-time version measured ~33 MINUTES
    # per season against ~0.09s for this path (benchmarked at exactly that
    # row count). DuckDB reads Parquet natively, so this needs no pyarrow --
    # con.register()/replacement scans on a polars frame DO require it and
    # are therefore deliberately not used.
    #
    # Semantics are unchanged: an id with no registry entry yields a null uid
    # and is still SKIPPED AND COUNTED, never invented. The registry stays
    # read-only -- Phase 2 never calls Registry.get_or_assign.
    xref = pl.DataFrame(
        {
            "source_player_id": list(gsis_to_uid.keys()),
            "_uid": list(gsis_to_uid.values()),
        },
        schema={"source_player_id": pl.Utf8, "_uid": pl.Utf8},
    )

    resolved = df.with_columns(
        pl.col("source_player_id").cast(pl.Utf8)
    ).join(xref, on="source_player_id", how="left")

    matched = resolved.filter(pl.col("_uid").is_not_null())
    loaded = matched.height
    skipped = resolved.height - loaded

    if loaded:
        payload = matched.select(
            pl.col("_uid").alias("player_uid"),
            pl.col("season").cast(pl.Int32),
            pl.col("week").cast(pl.Int32),
            pl.col("stat"),
            pl.col("value").cast(pl.Float64),
        )
        # A temp Parquet file is the handoff: DuckDB reads it natively and
        # vectorised. Written under the OS temp dir, never the repo, and
        # always removed -- including on an exception, so a failed load
        # cannot leave a stray quarter-million-row file behind.
        handle, tmp_path = tempfile.mkstemp(suffix=".parquet", prefix="ffdraft_hist_")
        os.close(handle)
        try:
            payload.write_parquet(tmp_path)
            con.execute(
                "INSERT INTO historical_stats"
                " (player_uid, season, week, stat, value)"
                " SELECT player_uid, season, week, stat, value"
                " FROM read_parquet(?)",
                [tmp_path],
            )
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return loaded, skipped


def _pull_one_historical_season(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    season: int,
    *,
    client: httpx.Client,
) -> HistoricalPullResult:
    """Fetch, validate, convert, snapshot, and load exactly one season.

    Raises on failure -- the caller (pull_historical) is what catches
    per-season, so that catch lives in one place instead of being duplicated
    here. Mirrors _pull_one_projection's contract exactly.

    `validate_season` runs before loading so a moved release path raises
    rather than silently loading a thin season into the DB.
    """
    # _raw (the raw parquet response bytes) is discarded here, matching every
    # other call site in this module (e.g. _pull_one_projection): the `raw=`
    # sidecar snapshot.write_snapshot accepts is for a raw JSON API response,
    # and no existing pull passes it -- the converted long-format `df` below
    # is what write_snapshot persists as the parquet of record.
    payload, _raw = nflverse_stats.fetch(client, season)
    nflverse_stats.validate_season(payload, season)
    df = nflverse_stats.to_records(payload, season)

    # Snapshot BEFORE loading, and snapshot the adapter's frame as-emitted --
    # unresolved rows included. Parquet is truth: a row we cannot resolve
    # today may resolve after the next `identity resolve`, and dropping it
    # from the snapshot would destroy data the DB cache does not own.
    meta = snapshot.write_snapshot(
        cfg, con, "nflverse", HISTORICAL_ENTITY, df,
        retention_class="reference",
    )
    loaded, skipped = _load_historical(cfg, con, df, season=season)
    return HistoricalPullResult(
        season, loaded, meta.snapshot_id, skipped_unresolved=skipped
    )


def pull_historical(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    seasons: list[int] | None = None,
) -> list[HistoricalPullResult]:
    """Pull every requested season of nflverse weekly actuals into a snapshot
    + historical_stats.

    One season failing must not abort the others: each is wrapped in its own
    try/except so a moved release path or a network hiccup on one season
    still lets the rest complete. The failure is recorded on the returned
    HistoricalPullResult (row_count=0, snapshot_id=None, error=str(exc))
    rather than raised, so the CLI can print a full per-season summary and
    exit non-zero only after every season has had its chance to run. Same
    structure as pull_projections, deliberately.
    """
    wanted = seasons if seasons is not None else list(DEFAULT_HISTORICAL_SEASONS)
    results: list[HistoricalPullResult] = []

    for season in wanted:
        try:
            results.append(
                _pull_one_historical_season(cfg, con, season, client=client)
            )
        except Exception as exc:  # noqa: BLE001 -- deliberately broad, see docstring
            results.append(HistoricalPullResult(season, 0, None, error=str(exc)))

    return results
