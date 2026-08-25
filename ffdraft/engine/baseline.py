"""Replacement-level baselines.

This is where the draft board's power lives (spec 5.4/6.1). Phase 1's raw
points board buried DST ~82 ranks below expert consensus and put 15 QBs in
the top 30 -- exactly the distortion VOR (see `vor.py`) exists to correct,
and VOR is only as good as the replacement level computed here.

The league's shape is unconventional and drives everything: QB1/WR2/RB1/
TE1/FLEX2(W/R/T)/K1/DEF1, 12 teams. That's ONE dedicated RB slot but TWO
flex spots per team -- 12 dedicated RB slots leaguewide against 24 W/R/T
flex slots. Replacement level for RB/WR/TE therefore cannot be read off
dedicated slots alone: it depends on how the flex pool distributes, which
depends on the value curves themselves. `allocate_flex` below decides that
split iteratively from the data; nothing here hardcodes a conventional
2RB/2WR/1FLEX shape.
"""
from __future__ import annotations

import math

import polars as pl

from ffdraft.engine import types
from ffdraft.scoring.rules import ScoringRules


def allocate_flex(points: pl.DataFrame, r: ScoringRules) -> dict[str, int]:
    """Distribute this league's W/R/T flex slots by marginal value.

    Leaguewide there are `starter_slots(r)["FLEX"]` flex slots (24 in this
    league) to hand out among RB/WR/TE. Each dedicated slot at a position is
    already spoken for (see `starter_slots`), so the pool of "next best
    unclaimed player" per position starts right after its dedicated slots.
    Slots are awarded one at a time to whichever position's next unclaimed
    player has the highest points -- the marginal value of the NEXT flex
    slot -- until all flex slots are placed. This lets a deep WR class win
    more flex slots than a shallow one, and vice versa; nothing about the
    2RB/2WR/1FLEX conventional split is assumed.
    """
    slots = types.starter_slots(r)
    flex_total = slots["FLEX"]

    # Descending point order per flex-eligible position.
    sorted_points: dict[str, list[float]] = {}
    for pos in types.FLEX_POSITIONS:
        sorted_points[pos] = (
            points.filter(pl.col("position") == pos)
            .sort("points", descending=True)["points"]
            .to_list()
        )

    won = {pos: 0 for pos in types.FLEX_POSITIONS}
    for _ in range(flex_total):
        best_pos = None
        best_value = None
        for pos in types.FLEX_POSITIONS:
            idx = slots.get(pos, 0) + won[pos]
            values = sorted_points[pos]
            if idx >= len(values):
                continue  # no unclaimed player left at this position
            candidate = values[idx]
            if best_value is None or candidate > best_value:
                best_value = candidate
                best_pos = pos
        if best_pos is None:
            break  # no position has any unclaimed player left; stop early
        won[best_pos] += 1

    return won


def _nth_best(points: pl.DataFrame, pos: str, index: int) -> float | None:
    """The points value at `index` (0-based) in `pos`'s descending order.

    None if the position has fewer than `index + 1` players -- too few
    players to reach replacement level means there IS no replacement level,
    which is None, never 0.0 (a 0.0 baseline would make every player at
    that position look replacement-level-good).
    """
    values = (
        points.filter(pl.col("position") == pos)
        .sort("points", descending=True)["points"]
        .to_list()
    )
    if index >= len(values):
        return None
    return float(values[index])


def compute(
    points: pl.DataFrame,
    *,
    strategy: str,
    r: ScoringRules,
    adp: pl.DataFrame | None = None,
) -> types.Baselines:
    """Compute replacement-level baselines per position.

    `strategy` is required with no default (spec 6.1): until the backtest
    reports (Task 15), no strategy may be privileged, so a caller that omits
    one must raise rather than silently picking one.
    """
    types.validate_strategy(strategy)

    if strategy == "adp_cutoff" and adp is None:
        raise ValueError(
            "adp_cutoff strategy requires `adp` (a player_uid -> ADP "
            "frame); got None"
        )

    slots = types.starter_slots(r)
    flex_won = allocate_flex(points, r)

    positions = points["position"].unique().to_list()

    by_position: dict[str, float | None] = {}

    if strategy == "adp_cutoff":
        pool_size = r.draft_pool_size()
        ranked = adp.sort("adp").head(pool_size)
        draftable_uids = set(ranked["player_uid"].to_list())
        for pos in positions:
            pos_points = points.filter(pl.col("position") == pos)
            draftable = pos_points.filter(
                pl.col("player_uid").is_in(draftable_uids)
            )
            if draftable.is_empty():
                by_position[pos] = None
            else:
                by_position[pos] = float(draftable["points"].min())
        return types.Baselines(
            strategy=strategy, by_position=by_position, flex_allocation=flex_won
        )

    for pos in positions:
        dedicated = slots.get(pos, 0)
        won = flex_won.get(pos, 0)
        index = dedicated + won

        if strategy == "man_games":
            index = math.ceil(index * 1.15)

        # index is a 1-based "how many starters" count; the replacement
        # player is the next one after the last starter, i.e. 0-based
        # position `index` in descending order.
        by_position[pos] = _nth_best(points, pos, index)

    return types.Baselines(
        strategy=strategy, by_position=by_position, flex_allocation=flex_won
    )
