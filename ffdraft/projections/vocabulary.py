"""The canonical stat vocabulary. Every projection adapter maps into this.

This is the load-bearing seam of Phase 1: adapters translate their source's
native stat names here, and nothing downstream ever sees a source's own
vocabulary. That is what keeps `rec_rec` (FantasyPros) vs `rec` (Sleeper) vs
`53` (ESPN) from leaking into the scoring engine.

Scope is deliberately narrow -- the stats league 512030 actually scores, and
that sources reliably emit. Source-specific extras (Sleeper's reception
distance buckets, FantasyPros' `scrimage_yards_*`) are dropped at the adapter
boundary. Adding a stat later is one entry here plus one adapter mapping.

NULL IS NOT ZERO. A stat a source does not project is None, never 0.0. The
scoring engine treats None as "no contribution", which is a different fact
from a source actively projecting zero.
"""
from __future__ import annotations

import polars as pl

#: Offensive stats.
_OFFENSE = (
    "pass_yds", "pass_tds", "pass_ints", "pass_att", "pass_cmp",
    "rush_yds", "rush_tds", "rush_att",
    "rec", "rec_yds", "rec_tds",
    "fumbles", "fumbles_lost", "two_pt",
    "ret_yds", "ret_tds",
)

#: Kicking. Distance-tiered because league 512030 scores 3/3/3/4/5 by distance
#: and -3/-2/-1 for misses inside 40 -- an aggregate FG count cannot express that.
_KICKING = (
    "fg_0_19", "fg_20_29", "fg_30_39", "fg_40_49", "fg_50p",
    "fg_miss_0_19", "fg_miss_20_29", "fg_miss_30_39",
    "xp_made", "xp_miss",
)

#: Defense / special teams.
_DEFENSE = (
    "def_sacks", "def_int", "def_fr", "def_td", "def_safety", "def_block",
    "def_ret_td", "def_pa", "def_ya", "def_4th_stop", "def_xp_ret",
)

CANONICAL_STATS: tuple[str, ...] = _OFFENSE + _KICKING + _DEFENSE

#: Identity columns every adapter emits before the stat columns.
#: `player_uid` is filled by the pull pipeline via the Phase 0 registry, not by
#: the adapter itself -- adapters know only their own source's native id.
IDENTITY_COLUMNS: list[str] = ["source", "source_player_id", "player_uid"]

PROJECTION_COLUMNS: list[str] = IDENTITY_COLUMNS + list(CANONICAL_STATS)

#: Every stat is a nullable float. Counting stats (receptions, TDs) are floats
#: because projections are expected values -- 10.84 rushing TDs is meaningful.
SCHEMA: dict[str, pl.DataType] = {
    **{c: pl.Utf8 for c in IDENTITY_COLUMNS},
    **{s: pl.Float64 for s in CANONICAL_STATS},
}


def empty_frame() -> pl.DataFrame:
    """An empty frame with the full projection schema.

    Adapters return this when a source yields nothing usable, so downstream
    concatenation never hits a schema mismatch.
    """
    return pl.DataFrame(schema=SCHEMA).select(PROJECTION_COLUMNS)
