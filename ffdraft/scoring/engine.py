"""Apply one league's scoring rules to ensembled projections.

This is the most correctness-critical module in the project (parent spec
section 7). Everything downstream -- rankings, tiers, the cheat sheet a human
actually drafts from -- is this arithmetic. A mis-applied rule here does not
raise; it emits a confidently wrong number that looks entirely plausible,
which is precisely the silent-failure class the project exists to prevent.
Three invariants carry that weight:

1. NULL IS NOT ZERO. A stat no source projected is `None`, and `None` means
   "no contribution" -- a different fact from a source actively projecting
   0.0. The distinction is merely tidy for linear stats (0 * 0.1 == 0) but
   enormous for the two TIERED stats: `def_pa` and `def_ya` are looked up in
   lower-bound tables whose lowest tiers are the BEST outcomes (a shutout is
   +10.0, zero yards allowed is +6.0). Reading an unprojected `def_pa` as 0.0
   would silently gift every such defense the shutout tier. No source in this
   project reliably projects `def_pa`, so that path is the common case, not
   an edge case. Hence: the tier lookups run only when the value is present
   AND not None.

2. Unscored stats are ignored, not errors. The canonical vocabulary is wider
   than any one league's scoring settings (`pass_att`, `pass_cmp`, `rush_att`
   are projected but worth nothing here). Only the intersection of the stat
   line and `points_per_unit` contributes. The reverse direction -- a scoring
   key that is not a canonical stat -- is already rejected at load time by
   `rules.load_rules`, so a typo cannot reach here and score nothing forever.

3. Penalties stack where the league says they stack. `fumbles = -1.0` and
   `fumbles_lost = -2.0` BOTH fire on a lost fumble, for -3 total. That is
   confirmed against the real Yahoo settings page (see league.toml) and is
   not a double-count bug. This module deliberately contains no special case
   suppressing it.

The tiered stats are the ONLY non-linear rules and are handled explicitly
below rather than through `points_per_unit`; `rules.load_rules` already keeps
them in separate tier tables, so they never appear in `points_per_unit` and
cannot be double-counted by the linear sum.

NOT MODELLED: per-game yardage milestone bonuses (league.toml [unmodeled]).
They cannot be derived from season totals, and the known bias is a systematic
underrating of high-volume RB/WR. Task 10 surfaces that on every exported
row so the omission is visible on the artifact, not buried in a docstring.
"""
from __future__ import annotations

from datetime import datetime

import duckdb
import polars as pl

from ffdraft.scoring.rules import ScoringRules

#: The two stats scored by a tiered lookup table rather than a per-unit rate.
#: Kept here so `score_board` and `score_stat_line` cannot disagree about which
#: stats are special.
TIERED_STATS: tuple[str, ...] = ("def_pa", "def_ya")

#: Output schema of `score_board`. Declared once so the empty-input path
#: returns the same columns and dtypes as the populated path -- a caller
#: selecting `points` must never hit a KeyError just because a snapshot was
#: empty.
BOARD_SCHEMA: dict[str, pl.DataType] = {
    "player_uid": pl.Utf8,
    "points": pl.Float64,
    "stat_source_count": pl.Int64,
}


def score_stat_line(stats: dict[str, float | None], r: ScoringRules) -> float:
    """Score one player's stat line under `r`.

    Sums `value * r.points_per_unit[stat]` over the stats present in BOTH the
    line and the rules, skipping `None` values, then adds the tiered
    contributions for `def_pa` and `def_ya`.

    A `None` value contributes nothing anywhere, including the tier lookups --
    see invariant 1 in the module docstring. An absent key and an explicitly
    `None` key are therefore equivalent, so the result does not depend on
    whether an upstream pivot happened to emit a column.
    """
    total = 0.0

    for stat, value in stats.items():
        if value is None:
            continue
        rate = r.points_per_unit.get(stat)
        if rate is None:
            # Projected but unscored in this league (e.g. pass_att). Not an error.
            continue
        total += float(value) * rate

    points_allowed = stats.get("def_pa")
    if points_allowed is not None:
        total += r.dst_points_allowed_value(float(points_allowed))

    yards_allowed = stats.get("def_ya")
    if yards_allowed is not None:
        total += r.dst_yards_allowed_value(float(yards_allowed))

    return total


def score_board(
    con: duckdb.DuckDBPyConnection,
    r: ScoringRules,
    *,
    season: int,
    as_of: datetime,
) -> pl.DataFrame:
    """Score every player in the `projection_ensemble` snapshot `(season, as_of)`.

    Returns one row per player with columns `player_uid, points,
    stat_source_count`, where `stat_source_count` is the number of ensembled
    stat rows behind that player's score -- the thinness signal Task 10
    exports so a single-stat projection cannot masquerade as a full consensus.

    Scoped to exactly one snapshot: mixing `as_of` values would double-count a
    player across pulls.

    Rows whose `mean` is NULL are dropped before scoring rather than coerced.
    A NULL mean is "not projected", and for the tiered `def_pa` / `def_ya` a
    coercion to 0.0 would award the best tier -- see invariant 1 above.
    """
    rows = con.execute(
        """
        SELECT player_uid, stat, mean
        FROM projection_ensemble
        WHERE season = ? AND as_of = ?
        ORDER BY player_uid, stat
        """,
        [season, as_of],
    ).fetchall()

    lines: dict[str, dict[str, float | None]] = {}
    for player_uid, stat, mean in rows:
        # `setdefault` (not a check on `mean`) so a player whose only rows are
        # NULL still appears on the board with 0.0 points rather than silently
        # vanishing -- a missing player is harder to notice than a zeroed one.
        line = lines.setdefault(player_uid, {})
        if mean is not None:
            line[stat] = float(mean)

    if not lines:
        return pl.DataFrame(schema=BOARD_SCHEMA)

    records = [
        {
            "player_uid": player_uid,
            "points": score_stat_line(line, r),
            "stat_source_count": len(line),
        }
        for player_uid, line in lines.items()
    ]
    return pl.DataFrame(records, schema=BOARD_SCHEMA)
