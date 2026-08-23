"""FantasyPros projections adapter.

`GET /public/v2/json/nfl/{season}/projections?position={POS}&week=draft`
returns `{"season","week","count","positions","scoring","players":[...]}`.
Each player: `{"fpid","mflid","name","position_id","team_id","stats":{...}}`.

`source_player_id` is emitted as `fpid` (the FantasyPros native id) -- NOT
`mflid`. Phase 0's `player_xref` stores `source='fantasypros'` rows keyed on
fpid, so using mflid would silently break the identity join even though
mflid is otherwise a perfectly good crosswalk key.

Native stats -> canonical mapping (verified live 2026-08-22/23):

    pass_yds, pass_tds, pass_ints, pass_att, pass_cmp  -> same name
    rush_yds, rush_tds, rush_att                        -> same name
    rec_rec  -> rec
    rec_yds, rec_tds                                    -> same name
    fumbles                                             -> same name
    2pt_tds  -> two_pt
    ret_tds                                             -> same name
    xpt      -> xp_made

Dropped deliberately (parent spec 3.2, 1): `points`, `points_ppr`,
`points_half` (pre-scored under someone else's rules -- this project stores
stat lines, never fantasy points), and the milestone bonus fields
`rush_yds_100/200`, `rec_yds_100/200`, `pass_yds_300/400`,
`scrimage_yards_100/200` (unmodeled in Phase 1).

KICKER GAP: FantasyPros emits only aggregate `fg`/`fga`/`xpt` -- no distance
tiers. `xpt` maps to `xp_made`; every `fg_*` and `fg_miss_*` tier is left
None. Distributing the aggregate across tiers would invent data the source
never provided, so it is not attempted.

DST: verified live 2026-08-23. The native DST keys are exactly
`def_ff, def_fr, def_int, def_pa_a..def_pa_g, def_retd, def_sack,
def_safety, def_td, points, points_half, points_ppr`. Mapped:
`def_sack` -> `def_sacks`, `def_int` -> `def_int`, `def_fr` -> `def_fr`,
`def_td` -> `def_td`, `def_safety` -> `def_safety`,
`def_retd` -> `def_ret_td`. `def_ff` (forced fumbles) is deliberately NOT
mapped to `def_fr` (fumble recoveries) -- they are different stats, and
`def_ff` has no canonical entry, so it is dropped. `def_pa_a`..`def_pa_g`
are present for all 32 teams but are literally `0` in every case (verified
live) -- structurally present, semantically empty. Mapping them would write
a fabricated zero into a scoring-relevant field, violating "null is not
zero", so `def_pa` is left None. `def_ya`, `def_block`, `def_4th_stop`, and
`def_xp_ret` have no FantasyPros source field at all and are also left None.
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.projections import vocabulary

BASE = "https://api.fantasypros.com/public/v2/json"

#: Native FantasyPros stat key -> canonical vocabulary key. Only keys present
#: here are mapped; every other native stat (points, milestone bonuses,
#: def_ff, def_pa_*) is deliberately dropped -- see module docstring.
_STAT_MAP: dict[str, str] = {
    "pass_yds": "pass_yds",
    "pass_tds": "pass_tds",
    "pass_ints": "pass_ints",
    "pass_att": "pass_att",
    "pass_cmp": "pass_cmp",
    "rush_yds": "rush_yds",
    "rush_tds": "rush_tds",
    "rush_att": "rush_att",
    "rec_rec": "rec",
    "rec_yds": "rec_yds",
    "rec_tds": "rec_tds",
    "fumbles": "fumbles",
    "2pt_tds": "two_pt",
    "ret_tds": "ret_tds",
    "xpt": "xp_made",
    "def_sack": "def_sacks",
    "def_int": "def_int",
    "def_fr": "def_fr",
    "def_td": "def_td",
    "def_safety": "def_safety",
    "def_retd": "def_ret_td",
}


def _get(client, url, api_key, *, limiter, con, params=None) -> httpx.Response:
    return request_with_backoff(
        client, "GET", url, limiter=limiter, con=con, source="fantasypros",
        headers={"x-api-key": api_key}, params=params or {},
    )


def fetch(
    client: httpx.Client,
    api_key: str,
    season: int,
    position: str,
    *,
    limiter: RateLimiter,
    con=None,
) -> tuple[dict, bytes]:
    resp = _get(
        client, f"{BASE}/nfl/{season}/projections", api_key,
        limiter=limiter, con=con,
        params={"position": position, "week": "draft"},
    )
    return resp.json(), resp.content


def _entries(payload) -> list[dict]:
    if isinstance(payload, dict):
        value = payload.get("players")
        if isinstance(value, list):
            return [p for p in value if isinstance(p, dict)]
    return []


def to_records(payload: object) -> pl.DataFrame:
    rows = []
    for p in _entries(payload):
        fpid = p.get("fpid")
        if fpid is None:
            continue

        stats = p.get("stats") or {}
        row: dict[str, object] = {
            "source": "fantasypros",
            "source_player_id": str(fpid),
            "player_uid": None,
        }
        for native_key, canonical_key in _STAT_MAP.items():
            value = stats.get(native_key)
            row[canonical_key] = float(value) if value is not None else None

        rows.append(row)

    if not rows:
        return vocabulary.empty_frame()

    return (
        pl.DataFrame(rows, schema=vocabulary.SCHEMA)
        .select(vocabulary.PROJECTION_COLUMNS)
    )
