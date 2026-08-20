"""Sleeper player universe. Undocumented and explicitly unstable -- never the only leg.

DEF rows are structurally different from skill-player rows: `full_name` is
None, and the dict key (== `player_id`) is the team abbreviation itself
(e.g. "HOU") rather than a numeric id. We route every row through
`ffdraft.identity.dst.lookup_dst` first so team defenses get a canonical
`team_abbr` and "DST" position regardless of which fields are populated;
skill players fall through to the normal name/position/team handling.
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.sources.nflverse import SEED_COLUMNS
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

PLAYERS_URL = "https://api.sleeper.app/v1/players/nfl"


def fetch(client: httpx.Client) -> dict:
    resp = client.get(PLAYERS_URL, timeout=60.0)
    resp.raise_for_status()
    return resp.json()


def _id_str(v) -> str | None:
    """Coalesce an upstream id to a clean string, never '' / 'None' / a float artifact."""
    if v is None:
        return None
    if isinstance(v, float):
        v = int(v)
    s = str(v).strip()
    return s or None


def to_records(payload: dict) -> pl.DataFrame:
    rows = []
    for pid, p in payload.items():
        if not isinstance(p, dict):
            continue

        name = p.get("full_name") or " ".join(
            x for x in (p.get("first_name"), p.get("last_name")) if x
        )

        position = p.get("position") or ""
        team = p.get("team") or ""

        dst = None
        if position.strip().upper() in {"DEF", "DST", "D/ST"} or not name:
            # Team-defense rows key off team abbreviation, not a numeric id;
            # lookup_dst bypasses fuzzy name resolution entirely for these.
            dst = lookup_dst(team) or lookup_dst(str(pid)) or lookup_dst(name or "")

        if dst is not None:
            display_name = dst.display_name
            resolved_position = "DST"
            resolved_team = dst.team_abbr
        else:
            if not name:
                continue
            display_name = name
            resolved_position = normalize_position(position)
            resolved_team = normalize_team(team)

        rows.append(
            {
                "source_player_id": str(pid),
                "display_name": display_name,
                "merge_name": merge_name(display_name),
                "position": resolved_position,
                "team_abbr": resolved_team,
                "birthdate": p.get("birth_date"),
                "gsis_id": _id_str(p.get("gsis_id")),
                "mfl_id": None,
                "yahoo_id": _id_str(p.get("yahoo_id")),
                "sleeper_id": _id_str(pid),
                "espn_id": _id_str(p.get("espn_id")),
                "fantasypros_id": None,
            }
        )

    schema = {c: pl.Utf8 for c in SEED_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(SEED_COLUMNS)
