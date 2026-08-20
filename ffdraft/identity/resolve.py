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

METHOD_CONFIDENCE: dict[str, float] = {
    "manual": 1.00,
    "seed": 0.99,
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


def build_seed_index(reg: Registry, seed_records: pl.DataFrame) -> dict[tuple[str, str], str]:
    """Map (source, native_id) -> player_uid from a seed frame's cross-platform id columns.

    Seed frames carry mfl_id plus yahoo/sleeper/espn/fantasypros ids. Universe frames do not,
    so this index is how a universe record finds its identity without any matching at all.
    """
    by_mfl = {e.mfl_id: e.player_uid for e in reg.entries if e.mfl_id}
    index: dict[tuple[str, str], str] = {}

    for row in seed_records.iter_rows(named=True):
        uid = by_mfl.get(row.get("mfl_id"))
        if not uid:
            continue
        for source, column in SEED_ID_COLUMNS.items():
            native = row.get(column)
            if native:
                index.setdefault((source, str(native)), uid)
    return index


def resolve_source(
    reg: Registry,
    records: pl.DataFrame,
    *,
    source: str,
    overrides: dict[tuple[str, str], str],
    aliases: dict[str, str],
    seed_index: dict[tuple[str, str], str] | None = None,
) -> list[Decision]:
    """Resolve one source's records to player_uids. Order is stable and deterministic."""
    # Candidate pool, keyed by (merge_name, position) so a position mismatch cannot cross-match.
    pool: dict[str, list[str]] = {}
    for e in reg.entries:
        if e.kind != "PLAYER" or not e.merge_name:
            continue
        pool.setdefault(e.position or "", []).append(e.merge_name)

    by_name_pos: dict[tuple[str, str], str] = {}
    for e in reg.entries:
        if e.kind == "PLAYER" and e.merge_name:
            by_name_pos.setdefault((e.merge_name, e.position or ""), e.player_uid)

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
        seed_uid = seed_index.get((source, spid)) if seed_index else None
        if seed_uid:
            decisions.append(Decision(source, spid, name, seed_uid, "seed",
                                      METHOD_CONFIDENCE["seed"], None, None, "resolved"))
            continue

        # Tier 4 -- exact match on normalized name + position.
        exact = by_name_pos.get((mname, position))
        if exact:
            decisions.append(Decision(source, spid, name, exact, "exact",
                                      METHOD_CONFIDENCE["exact"], None, None, "resolved"))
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
            decisions.append(Decision(source, spid, name, best_uid, "fuzzy",
                                      min(best_score / 100.0, 0.85),
                                      runner_uid, runner_score, "resolved"))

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
