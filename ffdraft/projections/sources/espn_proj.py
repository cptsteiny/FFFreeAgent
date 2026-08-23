"""ESPN projections adapter.

`GET /apis/v3/games/ffl/seasons/{season}/segments/0/leaguedefaults/3
    ?view=kona_player_info`
with header `x-fantasy-filter: {"players":{"limit":N,"sortPercOwned":...}}`
returns `{"players":[...]}`. Each entry is `{"id", "player":{"id","fullName",
"defaultPositionId","stats":[...]}}`.

**Do not use the flat `/seasons/{season}/players?view=kona_player_info`
endpoint** -- it returns the player universe (11,613 players, 39MB) with no
`stats` key at all. `leaguedefaults/3` is the endpoint that actually carries
projections.

Each player carries ~57 stat entries spanning multiple seasons, sources, and
splits. A projection row is identified by exactly three fields:
    statSourceId == 1       (1 = projection, 0 = actual production)
    statSplitTypeId == 0    (0 = season total, 1 = weekly split)
    seasonId == season      (THE TRAP -- see below)

THE TRAP: a season-total projection row (statSourceId=1, statSplitTypeId=0)
can carry a `seasonId` from a PRIOR season (observed: 2025 present alongside
2026 for the same player). Taking the first `(statSourceId==1,
statSplitTypeId==0)` match without also checking `seasonId == season` would
silently price the board off last year's projection. This adapter requires
the exact `(statSourceId=1, statSplitTypeId=0, seasonId=season)` combination
and emits NO row for a player lacking it -- it never falls back to another
season's row. This is why `season` is a required second argument to
`to_records`, mirroring `ffdraft.data.sources.espn.to_records(payload,
pro_teams)`.

Stat-id mapping verified live 2026-08-23 -- see `docs/reference/espn-stat-ids.md`,
which is the source of truth for every id below. Ids that document could not
confidently identify are deliberately omitted, never guessed: a wrong stat id
silently produces a wrong projection, the exact silent-failure class this
project forbids.

Notably omitted (see the doc for why):
  - `fumbles` / `fumbles_lost`: candidate ids 68/72/73 are plausible but
    unconfirmed by any independent source.
  - `ret_yds`, `two_pt`, `def_pa`, `def_safety`, `def_block`, `def_ret_td`,
    `def_4th_stop`, `def_xp_ret`: no confidently-identified id.
  - `fg_0_19` / `fg_20_29` / `fg_30_39` and all `fg_miss_*`: ESPN's id 80 is
    one combined under-40 bucket; this league scores 0-19/20-29/30-39
    separately, and splitting the aggregate would invent data.

Two subtleties baked into the mapping below:
  1. `def_ya` is id 137, the PER-GAME yards-allowed average -- NOT id 127,
     the season total (5,452.8 yards). Proven by `127 / 17 == 137` exactly.
     This league's yards-allowed tiers are per-game bounds; feeding the
     season total would park every defense in the bottom tier.
  2. The under-40 FG tiers stay null -- see "notably omitted" above.
"""
from __future__ import annotations

import json

import httpx
import polars as pl

from ffdraft.projections import vocabulary

BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons"

#: ESPN numeric stat id -> canonical vocabulary key. Hardcoded per the
#: verified mapping in `docs/reference/espn-stat-ids.md`. Add NOTHING to this
#: dict without re-verifying against that document -- ids omitted there are
#: omitted here deliberately.
_STAT_ID_MAP: dict[str, str] = {
    # Offense
    "0": "pass_att",
    "1": "pass_cmp",
    "3": "pass_yds",
    "4": "pass_tds",
    "20": "pass_ints",
    "23": "rush_att",
    "24": "rush_yds",
    "25": "rush_tds",
    "42": "rec_yds",
    "43": "rec_tds",
    "53": "rec",
    # Kicking
    "74": "fg_50p",
    "77": "fg_40_49",
    "86": "xp_made",
    "88": "xp_miss",
    # Defense
    "99": "def_sacks",
    "95": "def_int",
    "106": "def_fr",
    "105": "def_td",
    "137": "def_ya",  # per-game average -- NOT id 127 (season total)
}

_PROJECTION_SOURCE_ID = 1
_SEASON_TOTAL_SPLIT_ID = 0


def fetch(client: httpx.Client, season: int, *, limit: int) -> tuple[list, bytes]:
    flt = {"players": {"limit": limit, "sortPercOwned": {"sortAsc": False, "sortPriority": 1}}}
    resp = client.get(
        f"{BASE}/{season}/segments/0/leaguedefaults/3",
        params={"view": "kona_player_info"},
        headers={"x-fantasy-filter": json.dumps(flt)},
        timeout=90.0,
    )
    resp.raise_for_status()
    data = resp.json()
    players = data.get("players") if isinstance(data, dict) else None
    return (players or []), resp.content


def _entries(payload) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        value = payload.get("players")
        if isinstance(value, list):
            return [p for p in value if isinstance(p, dict)]
    return []


def _season_projection_stats(player: dict, season: int) -> dict | None:
    """Return the `stats` dict for the exact (projection, season-total,
    this season) row, or None if that exact combination is absent.

    Never falls back to another seasonId -- see module docstring.
    """
    for entry in player.get("stats") or []:
        if not isinstance(entry, dict):
            continue
        if (
            entry.get("statSourceId") == _PROJECTION_SOURCE_ID
            and entry.get("statSplitTypeId") == _SEASON_TOTAL_SPLIT_ID
            and entry.get("seasonId") == season
        ):
            stats = entry.get("stats")
            return stats if isinstance(stats, dict) else {}
    return None


def to_records(payload: object, season: int) -> pl.DataFrame:
    rows = []
    for item in _entries(payload):
        player = item.get("player") if isinstance(item.get("player"), dict) else {}
        pid = player.get("id") if player.get("id") is not None else item.get("id")
        if pid is None:
            continue

        native_stats = _season_projection_stats(player, season)
        if native_stats is None:
            continue

        row: dict[str, object] = {
            "source": "espn",
            "source_player_id": str(pid),
            "player_uid": None,
        }
        for stat_id, canonical_key in _STAT_ID_MAP.items():
            value = native_stats.get(stat_id)
            row[canonical_key] = float(value) if value is not None else None

        rows.append(row)

    if not rows:
        return vocabulary.empty_frame()

    return (
        pl.DataFrame(rows, schema=vocabulary.SCHEMA)
        .select(vocabulary.PROJECTION_COLUMNS)
    )
