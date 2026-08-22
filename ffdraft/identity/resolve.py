"""Tiered identity resolution. Fails closed: a near-tie escalates, never guesses."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone

import duckdb
import polars as pl
from rapidfuzz import fuzz, process

from ffdraft.config import Config
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import apply_alias
from ffdraft.identity.registry import Registry

#: A fuzzy candidate must clear this absolute score...
FUZZY_MIN_SCORE = 88.0
#: ...and beat the runner-up by this margin, or it escalates as ambiguous.
FUZZY_MIN_MARGIN = 5.0

#: Sentinel strings that mean "no birthdate", not a literal date, when a source
#: emits its null as text rather than an actual null. Compared case-insensitively.
_ABSENT_BIRTHDATE_TOKENS = {"", "none", "null"}


def _normalized_birthdate(value: object) -> str | None:
    """Reduce a source or registry birthdate to a comparable 'YYYY-MM-DD' string.

    The two sides arrive in different shapes: the registry's `RegistryEntry.birthdate`
    is a `datetime.date | None`, while a source row's `birthdate` (a polars string
    column, part of SEED_COLUMNS) may be `None`, `""`, the literal text "none"/"null",
    or a full timestamp string. This exists so Tier 5's evidence gate (see
    docs/superpowers/specs/2026-08-21-evidence-gated-fuzzy-design.md sec 2) compares
    both sides the same way instead of duplicating this normalization at each call site.
    Returns None when the value should be treated as absent.
    """
    if value is None:
        return None
    text = str(value).strip()
    if text.lower() in _ABSENT_BIRTHDATE_TOKENS:
        return None
    return text[:10]

METHOD_CONFIDENCE: dict[str, float] = {
    "manual": 1.00,
    "seed_dynastyprocess": 0.99,
    "seed_ffb_ids": 0.95,
    "seed_fantasypros": 0.95,
    "dst": 1.00,
    "exact": 0.90,
}

SEED_ID_COLUMNS = {
    "yahoo": "yahoo_id",
    "sleeper": "sleeper_id",
    "espn": "espn_id",
    "fantasypros": "fantasypros_id",
}


@dataclass(frozen=True)
class SeedMatch:
    """One (source, native_id) -> uid mapping produced by build_seed_index.

    `conflict=True` means the mapping fails closed: chosen_uid is None and any surfaced
    candidate uids are recorded for audit, via `conflicting_uids`. Two causes, told apart
    by `method`:
    - `method="seed_conflict"`: two equal-confidence seeds disagreed on this native id.
    - `method="seed_id_collision"`: a single seed source's own data claims this native id
      for two different players (two different mfl_ids) -- upstream data is ambiguous,
      not a cross-seed disagreement. See build_seed_index's docstring.
    """
    chosen_uid: str | None
    method: str
    confidence: float
    conflict: bool = False
    conflicting_uids: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    source: str
    source_player_id: str
    source_name: str
    chosen_uid: str | None
    method: str
    confidence: float
    runner_up_uid: str | None
    runner_up_score: float | None
    outcome: str  # 'resolved' | 'ambiguous' | 'unresolved'


def load_overrides(cfg: Config) -> dict[tuple[str, str], str]:
    path = cfg.registry_dir / "manual_overrides.csv"
    out: dict[tuple[str, str], str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                out[(row["source"].strip(), row["source_player_id"].strip())] = row[
                    "player_uid"
                ].strip()
    return out


def build_seed_index(
    reg: Registry, seeds: dict[str, pl.DataFrame]
) -> dict[tuple[str, str], SeedMatch]:
    """Map (source, native_id) -> SeedMatch from each seed's cross-platform id columns.

    `seeds` is keyed by seed name (e.g. "seed_dynastyprocess", "seed_ffb_ids",
    "seed_fantasypros") so provenance is explicit -- each seed carries its own spec
    confidence (METHOD_CONFIDENCE), and that confidence, not call/frame order, decides who
    wins a conflict on the same (source, native_id):

    - A higher-confidence seed always beats a lower one, regardless of the order `seeds`
      is given in.
    - Two seeds at *equal* confidence that disagree cannot be rank-broken. That failure
      mode is recorded, not guessed: the entry's chosen_uid is None and conflict=True, so
      resolve_source escalates it to "ambiguous" instead of picking one arbitrarily.
    - Two seeds (equal or different confidence) that *agree* on the uid are not a
      conflict; the highest-confidence seed among the agreeing ones is reported.
    - A native id claimed by two DIFFERENT mfl_ids WITHIN one seed source is upstream data
      being ambiguous about identity, not a cross-seed disagreement -- see the
      "Integrity guard (Task 9)" block below for why this needs its own detection pass
      over the raw seed rows, separate from (and prior to) the candidate accumulation the
      cross-seed conflict check above relies on.

    Seed frames carry mfl_id plus yahoo/sleeper/espn/fantasypros ids. Universe frames do not,
    so this index is how a universe record finds its identity without any matching at all.

    Every row is keyed off `row.get("mfl_id")` via `by_mfl` below -- a row with no mfl_id
    contributes nothing, silently. This currently makes "seed_fantasypros" a no-op seed in
    practice: fantasypros.players_to_records always emits `mfl_id: None` (fantasypros' API
    has no such field), so none of its rows ever match `by_mfl`. See pipeline.py's
    resolve_all, where seed_frames["seed_fantasypros"] is built, for the full note -- this
    is dead-but-intentional, not a bug: it goes live the day fantasypros supplies a real
    mfl_id, with no further changes needed on either side.
    """
    by_mfl = {e.mfl_id: e.player_uid for e in reg.entries if e.mfl_id}

    # Integrity guard (Task 9): a native id claimed by two DIFFERENT mfl_ids within
    # the SAME seed source is upstream-ambiguous data, not a resolvable mapping --
    # this is what let the live nflverse seed merge two real people onto one uid
    # (sleeper_id=2295 claimed by both mfl 12459 'Fred Williams' and mfl 12571
    # 'Kevin Smith'; only Fred Williams was registered).
    #
    # This MUST be detected on the raw seed frame, before by_mfl filtering below --
    # the existing equal-confidence-disagreement guard runs after that filtering and
    # cannot see this case: an unregistered colliding row (like Kevin Smith's) is
    # silently dropped by `by_mfl.get(...)` before it ever becomes a candidate,
    # leaving only the registered row, which looks like unanimous agreement.
    #
    # Identity here is per seed ROW, keyed by mfl_id: two rows sharing an mfl_id are
    # the same player re-asserting the same native id, not a collision. A row whose
    # mfl_id is null is excluded from collision detection -- it cannot be identified
    # as a distinct player (there is no key to compare it against), and it already
    # contributes nothing downstream since `by_mfl.get(None)` is always None.
    #
    # Keyed by (seed_name, source, native_id) so this stays strictly per-seed-source:
    # two DIFFERENT seeds disagreeing is the existing, already-handled conflict case
    # below and must not be touched by this guard.
    seed_native_mfls: dict[tuple[str, str, str], set[str]] = {}
    for seed_name, seed_records in seeds.items():
        for row in seed_records.iter_rows(named=True):
            mfl_id = row.get("mfl_id")
            if not mfl_id:
                continue
            for source, column in SEED_ID_COLUMNS.items():
                native = row.get(column)
                if native:
                    seed_native_mfls.setdefault((seed_name, source, str(native)), set()).add(
                        mfl_id
                    )
    # (source, native_id) -> set of seed_names in which that native id is claimed by
    # 2+ distinct mfl_ids -- i.e. ambiguous within that one seed source.
    internally_ambiguous: dict[tuple[str, str], set[str]] = {}
    for (seed_name, source, native), mfl_ids in seed_native_mfls.items():
        if len(mfl_ids) > 1:
            internally_ambiguous.setdefault((source, native), set()).add(seed_name)

    # (source, native_id) -> list of (confidence, method, uid), one per seed that mapped it.
    candidates: dict[tuple[str, str], list[tuple[float, str, str]]] = {}

    for seed_name, seed_records in seeds.items():
        confidence = METHOD_CONFIDENCE[seed_name]
        for row in seed_records.iter_rows(named=True):
            uid = by_mfl.get(row.get("mfl_id"))
            if not uid:
                continue
            for source, column in SEED_ID_COLUMNS.items():
                native = row.get(column)
                if native:
                    key = (source, str(native))
                    candidates.setdefault(key, []).append((confidence, seed_name, uid))

    index: dict[tuple[str, str], SeedMatch] = {}
    for key, ambiguous_seed_names in internally_ambiguous.items():
        # Fail closed immediately: this native id is proven ambiguous by the seed
        # data itself, regardless of what by_mfl-filtered candidates survived.
        # conflicting_uids reports whatever registered uids DID surface for it (may
        # be zero, one, or more -- the collision is upstream-data-level, not a
        # disagreement between resolved uids), for audit purposes only.
        entries = candidates.get(key, [])
        conflicting = tuple(sorted({u for _, _, u in entries}))
        best_confidence = max(
            (METHOD_CONFIDENCE[n] for n in ambiguous_seed_names), default=0.0
        )
        index[key] = SeedMatch(
            chosen_uid=None,
            method="seed_id_collision",
            confidence=best_confidence,
            conflict=True,
            conflicting_uids=conflicting,
        )

    for key, entries in candidates.items():
        if key in index:
            # Already failed closed above via the internal-collision guard.
            continue
        best_confidence = max(c for c, _, _ in entries)
        top = [(c, m, u) for c, m, u in entries if c == best_confidence]
        distinct_uids = {u for _, _, u in top}

        if len(distinct_uids) == 1:
            # All top-tier seeds agree (or there's only one) -- deterministic winner.
            # Sort by method name for a stable pick among agreeing equal-tier seeds.
            confidence, method, uid = sorted(top, key=lambda t: t[1])[0]
            index[key] = SeedMatch(chosen_uid=uid, method=method, confidence=confidence)
        else:
            # Equal-confidence seeds genuinely disagree -- fail closed.
            conflicting = tuple(sorted(distinct_uids))
            index[key] = SeedMatch(
                chosen_uid=None,
                method="seed_conflict",
                confidence=best_confidence,
                conflict=True,
                conflicting_uids=conflicting,
            )
    return index


def resolve_source(
    reg: Registry,
    records: pl.DataFrame,
    *,
    source: str,
    overrides: dict[tuple[str, str], str],
    aliases: dict[str, str],
    seed_index: dict[tuple[str, str], SeedMatch] | None = None,
) -> list[Decision]:
    """Resolve one source's records to player_uids. Order is stable and deterministic."""
    # Candidate pool, keyed by (merge_name, position) so a position mismatch cannot cross-match.
    pool: dict[str, list[str]] = {}
    for e in reg.entries:
        if e.kind != "PLAYER" or not e.merge_name:
            continue
        pool.setdefault(e.position or "", []).append(e.merge_name)

    # All PLAYER candidates sharing (merge_name, position), keyed for the exact tier.
    # Team alone never drops a candidate from consideration here -- it is only used
    # afterwards to disambiguate when more than one candidate exists for the pair.
    by_name_pos_all: dict[tuple[str, str], list[str]] = {}
    # First-registered uid per (merge_name, position) -- used only by the fuzzy tier
    # (Tier 5), which is unrelated to this fix and never consulted team_abbr before.
    by_name_pos: dict[tuple[str, str], str] = {}
    for e in reg.entries:
        if e.kind == "PLAYER" and e.merge_name:
            key = (e.merge_name, e.position or "")
            by_name_pos_all.setdefault(key, []).append(e.player_uid)
            by_name_pos.setdefault(key, e.player_uid)

    decisions: list[Decision] = []
    for row in records.iter_rows(named=True):
        spid = str(row["source_player_id"])
        name = row.get("display_name") or ""
        position = (row.get("position") or "").strip()
        mname = apply_alias(row.get("merge_name") or "", aliases)

        # Tier 1 -- manual override wins over everything.
        if (source, spid) in overrides:
            decisions.append(Decision(source, spid, name, overrides[(source, spid)],
                                      "manual", 1.0, None, None, "resolved"))
            continue

        # Tier 2 -- DSTs bypass matching entirely.
        if position == "DST":
            team = lookup_dst(name) or lookup_dst(row.get("team_abbr") or "")
            uid = None
            if team:
                uid = next(
                    (e.player_uid for e in reg.entries
                     if e.kind == "DST" and e.team_abbr == team.team_abbr), None
                )
            if uid:
                decisions.append(Decision(source, spid, name, uid, "dst", 1.0,
                                          None, None, "resolved"))
            else:
                decisions.append(Decision(source, spid, name, None, "dst", 0.0,
                                          None, None, "unresolved"))
            continue

        # Tier 3 -- direct hit on a seed crosswalk id for this source.
        seed_match = seed_index.get((source, spid)) if seed_index else None
        if seed_match is not None:
            if seed_match.conflict:
                # Fail closed. Carry SeedMatch.method through rather than hardcoding
                # "seed_conflict": the two conflict causes need different human
                # responses, and the review list shows `method` to whoever is
                # deciding. "seed_conflict" means two seeds disagreed -- pick the
                # right one. "seed_id_collision" means one seed's own data claims
                # this native id for two different players -- the upstream crosswalk
                # is wrong and no choice between candidates is safe.
                decisions.append(Decision(source, spid, name, None, seed_match.method,
                                          seed_match.confidence,
                                          seed_match.conflicting_uids[0]
                                          if seed_match.conflicting_uids else None,
                                          None, "ambiguous"))
            else:
                decisions.append(Decision(source, spid, name, seed_match.chosen_uid,
                                          seed_match.method, seed_match.confidence,
                                          None, None, "resolved"))
            continue

        # Tier 4 -- exact match on normalized name + position, disambiguated by team
        # per spec Tier 5 ("normalized name + position + team, all three matching").
        #
        # Disambiguation rule (deliberately asymmetric on candidate count):
        #   - Zero candidates: fall through to fuzzy, as before.
        #   - Exactly one candidate: resolve via exact regardless of the source
        #     record's team_abbr (absent, stale, or mismatched). This is the
        #     overwhelmingly common case and teams legitimately change mid-season,
        #     so team is never allowed to veto an otherwise-unambiguous match.
        #   - Two or more candidates: team_abbr is the only thing that can tell them
        #     apart. If the source record's team_abbr matches EXACTLY ONE candidate's
        #     registry team_abbr, resolve to that one via "exact". Otherwise -- no
        #     team on the record, the team matches none of the candidates, or (in a
        #     data anomaly) it matches more than one -- fail closed to "ambiguous"
        #     with chosen_uid=None rather than guessing. The candidate uids are
        #     recorded via runner_up_uid (first other candidate, sorted for
        #     determinism) so the review list has something to show; runner_up_score
        #     is left None since there is no fuzzy score here, only a name/position
        #     tie needing human review.
        name_pos_key = (mname, position)
        candidate_uids = by_name_pos_all.get(name_pos_key, [])
        record_team = (row.get("team_abbr") or "").strip().upper()

        if len(candidate_uids) == 1:
            decisions.append(Decision(source, spid, name, candidate_uids[0], "exact",
                                      METHOD_CONFIDENCE["exact"], None, None, "resolved"))
            continue
        elif len(candidate_uids) > 1:
            team_matches = [
                uid for uid in candidate_uids
                if (reg.by_uid[uid].team_abbr or "").strip().upper() == record_team
            ] if record_team else []
            if len(team_matches) == 1:
                decisions.append(Decision(source, spid, name, team_matches[0], "exact",
                                          METHOD_CONFIDENCE["exact"], None, None, "resolved"))
            else:
                sorted_candidates = sorted(candidate_uids)
                decisions.append(Decision(source, spid, name, None, "exact",
                                          METHOD_CONFIDENCE["exact"],
                                          sorted_candidates[0], None, "ambiguous"))
            continue

        # Tier 5 -- fuzzy, position-gated and margin-tested.
        candidates = pool.get(position, [])
        if not mname or not candidates:
            decisions.append(Decision(source, spid, name, None, "fuzzy", 0.0,
                                      None, None, "unresolved"))
            continue

        matches = process.extract(mname, candidates, scorer=fuzz.token_sort_ratio, limit=2)
        best_name, best_score = matches[0][0], float(matches[0][1])
        runner_name = matches[1][0] if len(matches) > 1 else None
        runner_score = float(matches[1][1]) if len(matches) > 1 else None
        best_uid = by_name_pos.get((best_name, position))
        runner_uid = by_name_pos.get((runner_name, position)) if runner_name else None

        if best_score < FUZZY_MIN_SCORE:
            decisions.append(Decision(source, spid, name, None, "fuzzy", best_score / 100.0,
                                      runner_uid, runner_score, "unresolved"))
        elif runner_score is not None and (best_score - runner_score) < FUZZY_MIN_MARGIN:
            decisions.append(Decision(source, spid, name, None, "fuzzy", best_score / 100.0,
                                      runner_uid, runner_score, "ambiguous"))
        else:
            # Evidence gate (2026-08-21 design spec sec 2): a name match alone is not
            # sufficient evidence that two records are the same person -- it must be
            # corroborated by a birthdate that is present and equal on both sides.
            # Fails closed: any conflict, or an absence on either side, escalates
            # rather than merging. Strictly additive -- can only move resolved ->
            # ambiguous, never the reverse, and never touches the unresolved case above.
            source_birthdate = _normalized_birthdate(row.get("birthdate"))
            registry_birthdate = _normalized_birthdate(
                reg.by_uid[best_uid].birthdate if best_uid else None
            )
            if (
                source_birthdate is not None
                and registry_birthdate is not None
                and source_birthdate == registry_birthdate
            ):
                decisions.append(Decision(source, spid, name, best_uid, "fuzzy",
                                          best_score / 100.0,
                                          runner_uid, runner_score, "resolved"))
            else:
                decisions.append(Decision(source, spid, name, None, "fuzzy",
                                          best_score / 100.0,
                                          runner_uid, runner_score, "ambiguous"))

    return decisions


def write_resolution_log(
    con: duckdb.DuckDBPyConnection, run_id: str, decisions: list[Decision]
) -> None:
    now = datetime.now(timezone.utc)
    con.executemany(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome, decided_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            [run_id, d.source, d.source_player_id, d.source_name, d.chosen_uid, d.method,
             d.confidence, d.runner_up_uid, d.runner_up_score, d.outcome, now]
            for d in decisions
        ],
    )
