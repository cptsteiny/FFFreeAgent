"""Sleeper player universe, plus Sleeper's ADP -- the project's SECOND ADP source.

DEF rows are structurally different from skill-player rows: `full_name` is
None, and the dict key (== `player_id`) is the team abbreviation itself
(e.g. "HOU") rather than a numeric id. We route every row through
`ffdraft.identity.dst.lookup_dst` first so team defenses get a canonical
`team_abbr` and "DST" position regardless of which fields are populated;
skill players fall through to the normal name/position/team handling.

ADP (`projections_to_adp`) rides on the SAME projections endpoint the
projections adapter already calls -- each entry's `stats` carries `adp_ppr`
alongside `adp_std`, `adp_half_ppr`, and the dynasty/2QB/IDP/rookie
variants. This league is full PPR, so `adp_ppr` is the only one we read;
the rest are dropped. The emitted frame deliberately mirrors
`fantasypros.ADP_COLUMNS` (with `sleeper_id` standing in for
`fantasypros_id`) so the two sources' ADP frames are directly comparable
without a reshaping step.

THE 999 SENTINEL (verified live 2026-08-23). Sleeper writes a literal
`999.0` into `adp_ppr` to mean "undrafted" -- 1,916 of 3,301 values (58%)
are exactly 999.0, while real values span 1.5-700.8. It is a sentinel, not
a draft position, and it MUST become None: averaging a stored 999 against
FantasyPros' real 229 for the same player yields a meaningless ~614, and
the frame would look perfectly valid while every consensus number derived
from it was garbage. This is the project's "null is not zero" rule wearing
a different hat -- the absence of an ADP is not a very-late ADP, so it is
neither 999 nor 0.0. Any other missing/absent/unparseable value is None for
the same reason.

POSITION CODE TRAP: the projections endpoint wants `position[]=DEF` for team
defenses. `DST` returns HTTP 200 with ZERO entries -- a silent failure that
looks like "Sleeper has no DSTs" rather than an error.
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.data.sources.fantasypros import ADP_COLUMNS
from ffdraft.data.sources.nflverse import SEED_COLUMNS
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

PLAYERS_URL = "https://api.sleeper.app/v1/players/nfl"
PROJECTIONS_BASE = "https://api.sleeper.com/projections/nfl"

#: The shared ADP schema, with fantasypros' id column swapped for sleeper's.
#: Derived from fantasypros.ADP_COLUMNS rather than restated, so the two
#: frames cannot drift apart silently.
ADP_ID_COLUMN = "sleeper_id"
SLEEPER_ADP_COLUMNS = [ADP_ID_COLUMN] + ADP_COLUMNS[1:]

#: Positions to request for ADP. `DEF`, NOT `DST` -- see module docstring.
ADP_POSITIONS = ("QB", "RB", "WR", "TE", "K", "DEF")

#: Sleeper's "undrafted" marker in `adp_ppr`. Never stored, never averaged.
ADP_UNDRAFTED_SENTINEL = 999.0


def fetch(client: httpx.Client) -> dict:
    resp = client.get(PLAYERS_URL, timeout=60.0)
    resp.raise_for_status()
    return resp.json()


def fetch_projections(
    client: httpx.Client,
    season: int,
    position: str,
    *,
    limiter: RateLimiter,
    con=None,
) -> list:
    """One position's projections page, which carries that position's ADP.

    Kept separate from `ffdraft.projections.sources.sleeper_proj.fetch` on
    purpose: that module is a FROZEN projections adapter and this call orders
    by `adp_ppr` rather than `pts_ppr`. Same endpoint, different concern.
    """
    resp = request_with_backoff(
        client, "GET", f"{PROJECTIONS_BASE}/{season}",
        limiter=limiter, con=con, source="sleeper",
        params={"season_type": "regular", "position[]": position, "order_by": "adp_ppr"},
    )
    return resp.json()


def fetch_all_adp(
    client: httpx.Client, season: int, *, limiter: RateLimiter, con=None
) -> list:
    """Every ADP_POSITIONS page concatenated into one payload.

    A position returning zero entries is NOT tolerated silently: `DST` vs
    `DEF` is exactly the kind of typo that returns HTTP 200 with an empty
    list, and swallowing it would quietly drop a whole position group from
    the ADP frame. Fail closed instead.
    """
    entries: list = []
    for position in ADP_POSITIONS:
        page = fetch_projections(client, season, position, limiter=limiter, con=con)
        rows = _proj_entries(page)
        if not rows:
            raise ValueError(
                f"sleeper projections returned no entries for position {position!r} "
                f"(season {season}) -- refusing to snapshot a silently-truncated ADP frame"
            )
        entries.extend(rows)
    return entries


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


def _proj_entries(payload) -> list[dict]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    return []


def _as_float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _adp_ppr(stats) -> float | None:
    """`adp_ppr` as a real draft position, or None.

    999 is Sleeper's "undrafted" sentinel, not a 999th-overall pick -- see the
    module docstring. It becomes None here and nowhere else, so there is a
    single place this rule can be got wrong. Absent/unparseable is also None,
    never 0.0.
    """
    if not isinstance(stats, dict):
        return None
    value = _as_float(stats.get("adp_ppr"))
    if value is None or value == ADP_UNDRAFTED_SENTINEL:
        return None
    return value


def projections_to_adp(payload) -> pl.DataFrame:
    """Sleeper's ADP frame, in the shared ADP schema.

    `ecr` and `tier` are columns of that shared schema that Sleeper simply
    does not publish; they are emitted as all-null rather than dropped (so
    the frame stays directly comparable to FantasyPros') and rather than
    faked from `adp` (which would invent a second opinion out of the first).
    """
    rows = []
    for p in _proj_entries(payload):
        pid = p.get("player_id")
        if pid is None:
            continue
        pid_str = _id_str(pid)
        if pid_str is None:
            continue

        player = p.get("player") if isinstance(p.get("player"), dict) else {}
        name = player.get("full_name") or " ".join(
            x for x in (player.get("first_name"), player.get("last_name")) if x
        )
        position = player.get("position") or ""
        team = p.get("team") or player.get("team") or player.get("team_abbr") or ""

        dst = None
        if position.strip().upper() in {"DEF", "DST", "D/ST"} or not name:
            # Team-defense rows key off the team abbreviation (player_id is
            # e.g. "HOU"), exactly as in to_records above; lookup_dst
            # bypasses fuzzy name resolution entirely for these.
            dst = lookup_dst(team) or lookup_dst(pid_str) or lookup_dst(name or "")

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
                ADP_ID_COLUMN: pid_str,
                "display_name": display_name,
                "merge_name": merge_name(display_name),
                "position": resolved_position,
                "team_abbr": resolved_team,
                "adp": _adp_ppr(p.get("stats")),
                "ecr": None,
                "tier": None,
            }
        )

    schema = {
        c: (pl.Float64 if c in {"adp", "ecr", "tier"} else pl.Utf8)
        for c in SLEEPER_ADP_COLUMNS
    }
    return pl.DataFrame(rows, schema=schema).select(SLEEPER_ADP_COLUMNS)
