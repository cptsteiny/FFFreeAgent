"""Sleeper projections adapter.

`GET https://api.sleeper.com/projections/nfl/{season}
    ?season_type=regular&position[]={POS}&order_by=pts_ppr`
returns a **list** (not a dict) of entries shaped
`{"player_id","player":{...},"stats":{...},"team","opponent",...}`.

`source_player_id` is emitted as the top-level `player_id` -- Phase 0's
`player_xref` stores `source='sleeper'` rows keyed on exactly that id.

Native stats -> canonical mapping (verified live 2026-08-22/23):

    pass_yd -> pass_yds     rush_yd -> rush_yds     rec_yd -> rec_yds
    pass_td -> pass_tds     rush_td -> rush_tds     rec_td -> rec_tds
    pass_int -> pass_ints   rush_att -> rush_att     rec -> rec
    pass_att -> pass_att
    pass_cmp -> pass_cmp
    fum_lost -> fumbles_lost
    pass_2pt, rush_2pt, rec_2pt -> two_pt (SUM whichever are present; None
        if none are present -- absence means unprojected, not zero)

SINGULAR/PLURAL TRAP: Sleeper uses singular native names (`rush_yd`,
`rec_yd`, `pass_yd`) where FantasyPros uses plural (`rush_yds`, `rec_yds`,
`pass_yds`). Mapping the wrong one silently yields an all-null column.

Dropped deliberately (parent spec 3.2, 1): `pts_ppr`, `pts_half_ppr`,
`pts_std` (pre-scored points -- this project stores stat lines, never
fantasy points), every `adp_*` key (ADP is Phase 0's concern, already
snapshotted), the reception distance buckets `rec_0_4`/`rec_5_9`/
`rec_10_19`/`rec_20_29`/`rec_30_39`/`rec_40p`, `rec_fd`/`rush_fd` (first
downs), `bonus_*`, `gp`, `cmp_pct`.

KICKER DISTANCE TIERS: unlike FantasyPros, Sleeper DOES project some kicker
distance tiers (verified live 2026-08-23, 157 kickers). Native keys:
`fgm_40_49, fgm_50p, fgm_yds, fgmiss_40_49, fgmiss_50p, xpm, xpmiss, gp,
pts_*, adp_*`. Mapped: `fgm_40_49` -> `fg_40_49`, `fgm_50p` -> `fg_50p`,
`xpm` -> `xp_made`, `xpmiss` -> `xp_miss`. `fg_0_19`, `fg_20_29`,
`fg_30_39`, and every `fg_miss_*` tier are left None: Sleeper has no source
data for the low tiers at all, and while it does carry `fgmiss_40_49`/
`fgmiss_50p`, the canonical vocabulary only has miss tiers for
0-19/20-29/30-39 (this league only penalizes misses inside 40) -- those two
Sleeper fields have no canonical home and are dropped. `fgm_yds` and `gp`
are also dropped.

DST: verified live 2026-08-23, 32 teams. Native keys: `blk_kick,
def_fum_td, def_kr_td, fum_rec, int, sack, pts_allow_0, yds_allow_0_100,
gp, pts_*, adp_*` (plus occasional `pass_int_td`, `pr_td`). Mapped:
`sack` -> `def_sacks`, `int` -> `def_int`, `fum_rec` -> `def_fr`,
`blk_kick` -> `def_block`. Two canonical columns are each fed by TWO
native keys that must be SUMMED, not 1:1 mapped (None if neither is
present, never 0.0 -- same present-or-None semantics as the `two_pt`
summing above): `def_kr_td` (kick-return TD) and `pr_td` (punt-return TD)
sum into `def_ret_td`; `def_fum_td` (fumble-return TD) and `pass_int_td`
(interception-return TD, i.e. a pick-six) sum into `def_td`. `pts_allow_0`
and `yds_allow_0_100` are deliberately NOT mapped to `def_pa`/`def_ya`:
they are counts of games falling in a single points/yards bucket, not the
points-allowed / yards-allowed per-game averages the canonical fields
represent -- mapping them would put a game-count into a field the scoring
engine reads as a per-game average. `def_pa` and `def_ya` are left None.
`def_safety`, `def_4th_stop`, and `def_xp_ret` have no Sleeper source field
at all and are also left None.
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.projections import vocabulary

BASE = "https://api.sleeper.com/projections/nfl"

#: Native Sleeper stat key -> canonical vocabulary key. Only keys present
#: here are mapped; every other native stat (pts_*, adp_*, rec_0_4.., gp,
#: fgm_yds, pts_allow_0, yds_allow_0_100, ...) is deliberately dropped --
#: see module docstring. Two-point conversions are handled separately
#: (summed across play types) rather than through this 1:1 table.
_STAT_MAP: dict[str, str] = {
    "pass_yd": "pass_yds",
    "pass_td": "pass_tds",
    "pass_int": "pass_ints",
    "pass_att": "pass_att",
    "pass_cmp": "pass_cmp",
    "rush_yd": "rush_yds",
    "rush_td": "rush_tds",
    "rush_att": "rush_att",
    "rec": "rec",
    "rec_yd": "rec_yds",
    "rec_td": "rec_tds",
    "fum_lost": "fumbles_lost",
    "fgm_40_49": "fg_40_49",
    "fgm_50p": "fg_50p",
    "xpm": "xp_made",
    "xpmiss": "xp_miss",
    "sack": "def_sacks",
    "int": "def_int",
    "fum_rec": "def_fr",
    "blk_kick": "def_block",
}

#: Two-point conversions are split by play type in the source; the
#: canonical vocabulary has a single `two_pt`. Sum whichever are present;
#: if none are present the result is None, not 0.0.
_TWO_PT_KEYS: tuple[str, ...] = ("pass_2pt", "rush_2pt", "rec_2pt")

#: Two or more native keys collide onto a single canonical column and must
#: be summed rather than 1:1 mapped (same present-or-None semantics as
#: `_TWO_PT_KEYS`/`_sum_present` below): `def_kr_td` (kick-return TD) and
#: `pr_td` (punt-return TD) are both return touchdowns -> `def_ret_td`;
#: `def_fum_td` (fumble-return TD) and `pass_int_td` (interception-return
#: TD, i.e. a pick-six) are both defensive touchdowns -> `def_td`.
_SUMMED_STAT_MAP: dict[str, tuple[str, ...]] = {
    "def_ret_td": ("def_kr_td", "pr_td"),
    "def_td": ("def_fum_td", "pass_int_td"),
}


def _get(client, url, *, limiter, con, params=None) -> httpx.Response:
    return request_with_backoff(
        client, "GET", url, limiter=limiter, con=con, source="sleeper",
        params=params or {},
    )


def fetch(
    client: httpx.Client,
    season: int,
    position: str,
    *,
    limiter: RateLimiter,
    con=None,
) -> tuple[list, bytes]:
    resp = _get(
        client, f"{BASE}/{season}",
        limiter=limiter, con=con,
        params={"season_type": "regular", "position[]": position, "order_by": "pts_ppr"},
    )
    return resp.json(), resp.content


def _entries(payload) -> list[dict]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    return []


def _sum_present(stats: dict, keys: tuple[str, ...]) -> float | None:
    """Sum whichever of `keys` are present in `stats`; None if none are."""
    present = [stats[k] for k in keys if stats.get(k) is not None]
    if not present:
        return None
    return float(sum(present))


def _two_pt(stats: dict) -> float | None:
    return _sum_present(stats, _TWO_PT_KEYS)


def to_records(payload: object) -> pl.DataFrame:
    rows = []
    for p in _entries(payload):
        player_id = p.get("player_id")
        if player_id is None:
            continue

        stats = p.get("stats") or {}
        row: dict[str, object] = {
            "source": "sleeper",
            "source_player_id": str(player_id),
            "player_uid": None,
        }
        for native_key, canonical_key in _STAT_MAP.items():
            value = stats.get(native_key)
            row[canonical_key] = float(value) if value is not None else None

        row["two_pt"] = _two_pt(stats)
        for canonical_key, native_keys in _SUMMED_STAT_MAP.items():
            row[canonical_key] = _sum_present(stats, native_keys)

        rows.append(row)

    if not rows:
        return vocabulary.empty_frame()

    return (
        pl.DataFrame(rows, schema=vocabulary.SCHEMA)
        .select(vocabulary.PROJECTION_COLUMNS)
    )
