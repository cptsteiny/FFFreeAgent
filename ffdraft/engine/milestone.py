"""Empirical milestone bonus model.

This league awards per-game yardage milestone bonuses (league.toml marks
them `[unmodeled]`) that Phase 1's raw-points board could not represent.
This module fits, from historical weekly stats, the relationship between a
player's SEASON yardage total and the bonus points they actually realized
week-by-week, then predicts an expected milestone-bonus contribution for a
projected season total.

Bonus values are INCREMENTAL: for this league every threshold clears at
+1 point, so a 120-yard rushing game (clears 50 and 100) earns 2, and a
160-yard game (clears 50, 100, 150) earns 3.

The fit is deliberately a plain closed-form OLS (no numpy/scipy dependency)
of realized-season-bonus on season-yardage-total, one fit per (stat_group,
position) -- see `types.MilestoneModel`. Predictions are clamped at zero:
both measured fits (spec 1.1) have negative intercepts, which would
otherwise predict a negative bonus for low-volume players.
"""
from __future__ import annotations

import polars as pl

from ffdraft.engine import types

#: Canonical yardage stat per milestone group. Long-format `historical`
#: frames carry `stat` values from this vocabulary.
_GROUP_STAT: dict[str, str] = {
    "rushing": "rush_yds",
    "receiving": "rec_yds",
    "passing": "pass_yds",
}

#: Minimum DISTINCT player-seasons required for a (group, position) fit to
#: be trusted. Fail closed rather than return a garbage few-point fit.
#: Gated on distinct player_uids, not weekly observation rows -- two
#: players contributing many weekly rows each is still only a two-point
#: fit, and a 2-point OLS has dof = n - 2 = 0, which forces a fabricated
#: residual_sd of 0.0 (false certainty) rather than an honest failure.
#: The floor for a *defined* residual SD is dof > 0, i.e. n >= 3; this
#: threshold sits one above that so the smallest trusted fit still has a
#: nonzero degree of freedom to spare.
_MIN_PLAYER_SEASONS = 4


def _thresholds_cleared(value: float, thresholds: tuple[int, ...]) -> int:
    """Count of thresholds a single game's yardage clears.

    Every increment in this league is worth +1, so the count itself IS the
    bonus for that game.
    """
    return sum(1 for t in thresholds if value >= t)


def realized_bonus(weekly: pl.DataFrame, group: str) -> dict[str, float]:
    """Sum, per player_uid, the milestone bonus actually realized across weeks.

    `weekly` is long format (player_uid, season, week, stat, value) already
    filtered to the stat rows relevant to this group's caller. Only rows
    whose `stat` matches this group's canonical stat are used, so a caller
    may pass a frame that mixes stats.
    """
    thresholds = types.MILESTONE_THRESHOLDS[group]
    stat = _GROUP_STAT[group]

    rows = weekly.filter(pl.col("stat") == stat)
    out: dict[str, float] = {}
    for uid, value in zip(rows["player_uid"], rows["value"]):
        if value is None:
            continue
        out[uid] = out.get(uid, 0.0) + _thresholds_cleared(value, thresholds)
    return out


def _season_totals(weekly: pl.DataFrame, stat: str) -> dict[str, float]:
    """Sum, per player_uid, the season total for `stat` (nulls skipped)."""
    rows = weekly.filter(pl.col("stat") == stat)
    totals = (
        rows.group_by("player_uid")
        .agg(pl.col("value").sum().alias("total"))
    )
    return dict(zip(totals["player_uid"], totals["total"]))


def _ols(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """Closed-form simple OLS: returns (slope, intercept, residual_sd).

    No external numerics dependency (no numpy/scipy in this project) --
    plain arithmetic is exact and sufficient for a one-variable fit.
    """
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    ss_xx = sum((x - mean_x) ** 2 for x in xs)
    ss_xy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    if ss_xx == 0:
        raise ValueError("insufficient variance in season totals to fit a slope")
    slope = ss_xy / ss_xx
    intercept = mean_y - slope * mean_x
    residuals = [y - (slope * x + intercept) for x, y in zip(xs, ys)]
    # Residual SD with n-2 degrees of freedom (two fitted parameters).
    dof = n - 2
    if dof <= 0:
        residual_sd = 0.0
    else:
        residual_sd = (sum(r * r for r in residuals) / dof) ** 0.5
    return slope, intercept, residual_sd


def _fit_one(totals: dict[str, float], bonuses: dict[str, float], uids: list[str],
             *, group: str) -> tuple[float, float, float]:
    """Run `_ols` for one (group, subset-of-uids) fit, gated on distinct
    player count. Raises ValueError mentioning "insufficient" when fewer
    than `_MIN_PLAYER_SEASONS` distinct players are available -- see
    `_MIN_PLAYER_SEASONS` docstring for why this is a player count, not a
    weekly-row count.
    """
    n_players = len(uids)
    if n_players < _MIN_PLAYER_SEASONS:
        raise ValueError(
            f"insufficient data to fit milestone model for group "
            f"{group!r}: {n_players} distinct player-seasons, need at "
            f"least {_MIN_PLAYER_SEASONS}"
        )

    xs = [totals[u] for u in uids]
    ys = [bonuses.get(u, 0.0) for u in uids]
    return _ols(xs, ys)


def fit(historical: pl.DataFrame, *, seasons: tuple[int, ...]) -> types.MilestoneModel:
    """Fit realized-bonus-on-season-total per (stat_group, position).

    `historical` is long format (player_uid, season, week, stat, value),
    optionally carrying a `position` column.

    When a position column IS present, fits are keyed by the REAL position
    code for each position with enough data, AND a pooled ("<group>",
    "ALL") entry is ALSO always emitted -- across every player regardless
    of position -- as a fallback for a caller whose frame has no position
    column, or a position with too little data to fit on its own.

    When NO position column is present, behaves as before: every fit is
    keyed ("<group>", "ALL") only.

    A position with fewer than `_MIN_PLAYER_SEASONS` DISTINCT player-
    seasons is skipped silently (not fitted, not raised) -- that is
    exactly the case the pooled ALL fallback exists for, so one sparse
    position must not block every other position's fit, nor the group's
    ALL fit. Raises ValueError mentioning "insufficient" only when the
    pooled ALL fit ITSELF has fewer than `_MIN_PLAYER_SEASONS` distinct
    players (or, with no position column, the sole ALL fit is thin) --
    that is the one fit every caller depends on, so it alone fails closed
    rather than fabricate a fit no one asked for.
    """
    has_position = "position" in historical.columns

    coefficients: dict[tuple[str, str], tuple[float, float]] = {}
    residual_sd: dict[tuple[str, str], float] = {}

    for group in types.MILESTONE_GROUPS:
        stat = _GROUP_STAT[group]
        stat_rows = historical.filter(pl.col("stat") == stat)
        non_null_rows = stat_rows.filter(pl.col("value").is_not_null())

        # A group entirely absent from this input is not "insufficient data
        # for group X" -- the caller simply isn't fitting that group here
        # (e.g. a rushing-only historical frame). Skip it silently; `apply`
        # already treats a group missing from model.coefficients as
        # contributing nothing. But a group that IS present, just too
        # thin to trust, must fail closed rather than fit a garbage line.
        if non_null_rows.height == 0:
            continue

        totals = _season_totals(historical, stat)
        bonuses = realized_bonus(historical, group)

        # Every player who has a season total for this stat is a
        # player-season observation; a player with no bonus weeks realized
        # zero bonus (not "no data" -- they were observed and scored 0).
        all_uids = sorted(totals.keys())

        if has_position:
            uid_position = dict(zip(stat_rows["player_uid"], stat_rows["position"]))
            positions = sorted({uid_position[u] for u in all_uids if u in uid_position})
            for position in positions:
                pos_uids = [u for u in all_uids if uid_position.get(u) == position]
                # A position too thin to fit on its own is exactly the case
                # the ALL fallback exists for -- skip it silently rather
                # than raising, so one sparse position doesn't block every
                # other position's fit (or the pooled ALL fit) for this
                # group. This mirrors the group-absent skip above: "not
                # enough data for THIS position" is not "insufficient data
                # for the group".
                if len(pos_uids) < _MIN_PLAYER_SEASONS:
                    continue
                slope, intercept, resid_sd = _fit_one(totals, bonuses, pos_uids, group=group)
                key = (group, position)
                coefficients[key] = (slope, intercept)
                residual_sd[key] = resid_sd

        # Always emit the pooled ALL entry -- fallback for a caller with no
        # position column, and for a position too thin to fit on its own.
        slope, intercept, resid_sd = _fit_one(totals, bonuses, all_uids, group=group)
        key = (group, "ALL")
        coefficients[key] = (slope, intercept)
        residual_sd[key] = resid_sd

    return types.MilestoneModel(
        coefficients=coefficients,
        residual_sd=residual_sd,
        seasons_fit=seasons,
    )


def apply(points: pl.DataFrame, model: types.MilestoneModel) -> pl.DataFrame:
    """Add a `milestone_points` column: summed, clamped per-group bonus.

    Never mutates `points`. For each stat group, looks up the fitted
    (slope, intercept) for (group, position) -- falling back to
    (group, "ALL") when no position-specific fit exists -- and predicts
    max(0.0, slope * total + intercept). A null yardage value contributes
    nothing (not zero-as-a-fitted-prediction) rather than raising.
    Predictions for groups with no fit at all also contribute nothing.
    """
    positions = points["position"] if "position" in points.columns else None
    n = points.height

    total_bonus = [0.0] * n
    for group in types.MILESTONE_GROUPS:
        stat = _GROUP_STAT[group]
        if stat not in points.columns:
            continue
        values = points[stat]
        for i in range(n):
            value = values[i]
            if value is None:
                continue
            pos = positions[i] if positions is not None else "ALL"
            key = (group, pos)
            if key not in model.coefficients:
                key = (group, "ALL")
            if key not in model.coefficients:
                continue
            slope, intercept = model.coefficients[key]
            total_bonus[i] += max(0.0, slope * value + intercept)

    return points.with_columns(pl.Series("milestone_points", total_bonus))
