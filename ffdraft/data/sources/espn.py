"""ESPN player universe via the unofficial but historically stable players endpoint.

The live endpoint returns a bare list of player dicts with these keys only:
defaultPositionId (int), droppable, eligibleSlots, firstName, fullName, id,
lastName, lastNewsDate, ownership{percentOwned}, proTeamId (int), universeId.
There is no `proTeamAbbreviation` field -- `proTeamId` must be resolved through
a separate `{proTeamId: abbreviation}` lookup (proTeamId 0 == "FA", free agent).
`defaultPositionId` is numeric and is mapped to our canonical positions before
being passed through `normalize_position` so the project's one normalization
rule still applies.

DST rows (defaultPositionId 16) have names like "Falcons D/ST"; we route them
through `ffdraft.identity.dst.lookup_dst` against the resolved proTeamId
abbreviation so every one of the 32 defenses gets a canonical team_abbr even
if the free-text name parsing would be ambiguous.
"""
from __future__ import annotations

import json

import httpx
import polars as pl

from ffdraft.data.sources.nflverse import SEED_COLUMNS
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import merge_name, normalize_position

BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons"

#: The `lm-api-reads` fantasy endpoint (season-scoped, `?view=proTeams`) stopped
#: returning a `settings` key -- live, for both 2025 and 2026, it returns a bare
#: season object and the old parse silently produced {}. This ESPN "site API"
#: endpoint is not season-scoped but returns the full 32-team list reliably; the
#: derived id->abbreviation map is byte-identical to the historical fixture.
PRO_TEAMS_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams"

#: ESPN's free-agent sentinel. Not a real team, so the site API doesn't carry
#: it -- added explicitly to keep the lookup's shape unchanged from the old
#: fixture (proTeamId 0 shows up on live ESPN player rows).
_FREE_AGENT_ENTRY = {"0": "FA"}

#: 32 real NFL teams is the natural floor for a usable lookup. Anything short
#: of that means the payload is degraded (wrong shape, partial response, etc.)
#: and must not be handed to callers as if it were complete.
_MIN_PRO_TEAMS = 32

#: ESPN defaultPositionId -> our canonical positions, verified against real names.
_POSITION_BY_ID = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "DST"}


def fetch(client: httpx.Client, season: int) -> list[dict]:
    resp = client.get(
        f"{BASE}/{season}/players",
        params={"view": "players_wl"},
        headers={"x-fantasy-filter": json.dumps({"filterActive": {"value": True}})},
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.json()


def fetch_pro_teams(client: httpx.Client, season: int) -> dict[str, str]:
    """Fetch the {proTeamId: abbreviation} lookup used to resolve team_abbr.

    `season` is accepted (and passed positionally by `pipeline._pull_source`)
    to document intent even though this endpoint is not season-scoped.

    Raises ValueError if fewer than `_MIN_PRO_TEAMS` real teams come back --
    a degraded lookup must not be handed to callers silently. This is what
    would have caught the `lm-api-reads` regression that motivated this
    endpoint change: that endpoint started returning a bare season object
    with no `settings` key, and the old parse quietly returned {}.
    """
    resp = client.get(PRO_TEAMS_URL, timeout=60.0)
    resp.raise_for_status()
    data = resp.json()

    teams = []
    if isinstance(data, dict):
        sports = data.get("sports") or []
        if sports and isinstance(sports[0], dict):
            leagues = sports[0].get("leagues") or []
            if leagues and isinstance(leagues[0], dict):
                teams = leagues[0].get("teams") or []

    pro_teams = {
        str(t["team"]["id"]): t["team"]["abbreviation"]
        for t in teams
        if isinstance(t, dict) and isinstance(t.get("team"), dict)
        and "id" in t["team"] and "abbreviation" in t["team"]
    }

    if len(pro_teams) < _MIN_PRO_TEAMS:
        raise ValueError(
            f"ESPN pro teams lookup only recovered {len(pro_teams)} team(s) "
            f"(need at least {_MIN_PRO_TEAMS}) from {PRO_TEAMS_URL} -- "
            "refusing to return a degraded lookup."
        )

    pro_teams.update(_FREE_AGENT_ENTRY)
    return pro_teams


def _entries(payload) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("players") or []
    return []


def _id_str(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float):
        v = int(v)
    s = str(v).strip()
    return s or None


def to_records(payload, pro_teams: dict[str, str]) -> pl.DataFrame:
    """`pro_teams` is required: the ESPN payload carries no team abbreviation.

    It is deliberately not optional. Defaulting to an empty mapping made a
    forgotten argument return every skill player with an empty team_abbr and no
    error -- the same silently-wrong-team failure this lookup exists to fix,
    just moved to the caller. A missing argument must be a TypeError.
    """
    rows = []
    for item in _entries(payload):
        p = item.get("player", item) if isinstance(item, dict) else {}
        pid = p.get("id") if p.get("id") is not None else item.get("id")
        name = p.get("fullName") or " ".join(
            x for x in (p.get("firstName"), p.get("lastName")) if x
        )
        if pid is None or not name:
            continue

        pos_id = p.get("defaultPositionId")
        resolved_position = normalize_position(_POSITION_BY_ID.get(pos_id, ""))

        pro_team_id = p.get("proTeamId")
        team_abbr = pro_teams.get(str(pro_team_id), "") if pro_team_id is not None else ""

        display_name = name
        if resolved_position == "DST":
            dst = lookup_dst(team_abbr) or lookup_dst(name)
            if dst is not None:
                display_name = dst.display_name
                team_abbr = dst.team_abbr

        rows.append(
            {
                "source_player_id": str(pid),
                "display_name": display_name,
                "merge_name": merge_name(display_name),
                "position": resolved_position,
                "team_abbr": team_abbr,
                "birthdate": None,
                "gsis_id": None,
                "mfl_id": None,
                "yahoo_id": None,
                "sleeper_id": None,
                "espn_id": _id_str(pid),
                "fantasypros_id": None,
            }
        )

    schema = {c: pl.Utf8 for c in SEED_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(SEED_COLUMNS)
