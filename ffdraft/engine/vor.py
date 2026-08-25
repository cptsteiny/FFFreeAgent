"""Value over replacement.

Deliberately trivial -- points above the position's replacement level. All
the judgment lives in `baseline.py`; this module only subtracts. VOR must be
allowed to go negative (a bench player is genuinely worth less than
replacement; clamping at zero would hide that), and a null baseline must
yield null VOR, never the raw points -- a missing replacement level is not
the same as a replacement level of zero.
"""
from __future__ import annotations

import polars as pl

from ffdraft.engine import types


def compute(points: pl.DataFrame, baselines: types.Baselines) -> pl.DataFrame:
    """Add a `vor` column: points minus the player's position baseline.

    Null when the position has no baseline (`by_position[pos] is None`) or
    is entirely absent from `baselines.by_position` -- both mean "no
    replacement level," which must never silently become 0.0.
    """
    baseline_map = {
        pos: (None if value is None else float(value))
        for pos, value in baselines.by_position.items()
    }

    baseline_series = pl.Series(
        "_baseline",
        [baseline_map.get(pos) for pos in points["position"].to_list()],
        dtype=pl.Float64,
    )

    return points.with_columns(baseline_series).with_columns(
        (pl.col("points") - pl.col("_baseline")).alias("vor")
    ).drop("_baseline")
