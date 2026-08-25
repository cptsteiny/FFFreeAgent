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

FITTING POPULATION vs PREDICTION (user ruling, controller-measured
2026-08-25): `fit` restricts its regression to player-seasons whose season
total in that stat group is >= `MIN_FIT_YARDS`. Unfiltered, hundreds of
zero- and near-zero-yardage player-seasons drag the slope toward the
origin and land ~20% flatter than the plan's validated targets -- see
`MIN_FIT_YARDS` for the measured numbers. This threshold changes the
FITTING population ONLY: `apply` still predicts a (zero-clamped) bonus for
EVERY player regardless of their volume, including those under the
threshold -- it never skips, nulls, or zeroes a sub-threshold player's
prediction at predict time.

CALLER CONSTRAINT: callers of `fit` must filter `historical` to SKILL
POSITIONS (QB/RB/WR/TE) first. Non-skill positions (CB, DT, DE, S, ...)
carry hundreds of `pass_yds` rows of exactly 0.0 from fumble-recovery
lateral plays; their season-total standard deviation is exactly 0.0 and
`_ols` correctly raises "insufficient variance in season totals to fit a
slope" -- the fail-closed guard working as intended. An unfiltered caller
(e.g. a naive board-assembly join across every position in the historical
frame) will hit that exception. Task 10 (board assembly) must pre-filter.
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

#: Minimum SEASON TOTAL (in the group's yardage stat) a player-season must
#: have to be INCLUDED IN THE FIT. User ruling after a controller
#: measurement on real 2023-24 data (2026-08-25): `fit` had no volume
#: threshold, so hundreds of zero- and near-zero-yardage player-seasons
#: dragged the regression slope toward the origin -- ~20% flatter than the
#: plan's validated targets. Measured reproduction (rushing):
#:
#:              slope     intercept   r       n
#:   all        0.01338   -1.033      0.965   313
#:   >=200      0.01654   -3.790      0.974   135
#:   plan target 0.01637   -3.750      0.972   174
#:
#: and receiving's >=200 fit (slope 0.01599, n=391) landed on the SAME
#: population as the plan's own validated target (slope 0.01600, n=390).
#: Restricting the FITTING population to >=200 yards recovers the plan's
#: targets. This does NOT affect prediction: `apply` still predicts a
#: (zero-clamped) bonus for every player, including those under this
#: threshold, from whatever line the qualifying population produced.
MIN_FIT_YARDS = 200.0


def _thresholds_cleared(value: float, thresholds: tuple[int, ...]) -> int:
    """Count of thresholds a single game's yardage clears.

    Every increment in this league is worth +1, so the count itself IS the
    bonus for that game.
    """
    return sum(1 for t in thresholds if value >= t)


def realized_bonus(weekly: pl.DataFrame, group: str) -> dict[tuple[str, int], float]:
    """Sum, per (player_uid, season), the milestone bonus actually realized
    across that season's weeks.

    `weekly` is long format (player_uid, season, week, stat, value) already
    filtered to the stat rows relevant to this group's caller. Only rows
    whose `stat` matches this group's canonical stat are used, so a caller
    may pass a frame that mixes stats.

    The unit of observation is the PLAYER-SEASON, not the bare player:
    milestone bonuses accrue per game WITHIN a season, so two seasons for
    the same player must sum separately, never pooled together.
    """
    thresholds = types.MILESTONE_THRESHOLDS[group]
    stat = _GROUP_STAT[group]

    rows = weekly.filter(pl.col("stat") == stat)
    out: dict[tuple[str, int], float] = {}
    for uid, season, value in zip(rows["player_uid"], rows["season"], rows["value"]):
        if value is None:
            continue
        key = (uid, season)
        out[key] = out.get(key, 0.0) + _thresholds_cleared(value, thresholds)
    return out


def _season_totals(weekly: pl.DataFrame, stat: str) -> dict[tuple[str, int], float]:
    """Sum, per (player_uid, season), the season total for `stat` (nulls
    skipped). Keyed on the pair -- NOT the bare player_uid -- so a player's
    two seasons remain two distinct player-season observations rather than
    collapsing into one pooled total."""
    rows = weekly.filter(pl.col("stat") == stat)
    totals = (
        rows.group_by(["player_uid", "season"])
        .agg(pl.col("value").sum().alias("total"))
    )
    return {
        (uid, season): total
        for uid, season, total in zip(totals["player_uid"], totals["season"], totals["total"])
    }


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


def _fit_one(totals: dict[tuple[str, int], float], bonuses: dict[tuple[str, int], float],
             keys: list[tuple[str, int]], *, group: str) -> tuple[float, float, float]:
    """Run `_ols` for one (group, subset-of-player-seasons) fit, gated on
    distinct player-season count. Raises ValueError mentioning
    "insufficient" when fewer than `_MIN_PLAYER_SEASONS` distinct
    player-seasons are available -- see `_MIN_PLAYER_SEASONS` docstring for
    why this is a player-season count, not a weekly-row count.

    NOTE: `keys` are (player_uid, season) pairs, so this now counts distinct
    PLAYER-SEASONS, which is more permissive than distinct players (the
    same player contributes one key per season). That is correct and
    intended -- n is the number of regression observations, and each
    season is its own observation -- do NOT "fix" this back to counting
    bare player_uids.
    """
    n_player_seasons = len(keys)
    if n_player_seasons < _MIN_PLAYER_SEASONS:
        raise ValueError(
            f"insufficient data to fit milestone model for group "
            f"{group!r}: {n_player_seasons} distinct player-seasons, need "
            f"at least {_MIN_PLAYER_SEASONS}"
        )

    xs = [totals[k] for k in keys]
    ys = [bonuses.get(k, 0.0) for k in keys]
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

    Only player-seasons whose season total in this group's stat is
    >= `MIN_FIT_YARDS` are included in the regression (see that constant
    for why). Thresholding shrinks each (group, position)'s qualifying
    population, which can push a position below `_MIN_PLAYER_SEASONS`
    even though it had enough RAW player-seasons -- that position is then
    skipped exactly like any other thin position, never raised out of the
    whole fit, as long as the pooled ALL fit still clears the floor from
    its own qualifying population.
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

        # Every (player_uid, season) pair that has a season total for this
        # stat is a player-season observation; a player-season with no
        # bonus weeks realized zero bonus (not "no data" -- it was observed
        # and scored 0). Keys are (player_uid, season) pairs, NEVER bare
        # uids -- two seasons for the same player are two observations.
        all_keys = sorted(totals.keys())

        # FITTING population only (see MIN_FIT_YARDS): a player-season under
        # this season-total floor does not get to pull the regression line.
        # This does not affect `apply` -- prediction still runs on every
        # player at every volume, using whatever line the qualifying
        # population above produces.
        qualifying_keys = [k for k in all_keys if totals[k] >= MIN_FIT_YARDS]

        if has_position:
            # Position doesn't vary by season, so this lookup stays keyed
            # on the bare uid -- only the totals/bonuses/fit keys need the
            # (uid, season) pair.
            uid_position = dict(zip(stat_rows["player_uid"], stat_rows["position"]))
            positions = sorted({
                uid_position[u] for (u, _season) in qualifying_keys if u in uid_position
            })
            for position in positions:
                pos_keys = [
                    k for k in qualifying_keys if uid_position.get(k[0]) == position
                ]
                # A position too thin to fit on its own is exactly the case
                # the ALL fallback exists for -- skip it silently rather
                # than raising, so one sparse position doesn't block every
                # other position's fit (or the pooled ALL fit) for this
                # group. This mirrors the group-absent skip above: "not
                # enough data for THIS position" is not "insufficient data
                # for the group". Thresholding can push a position below
                # the floor even though it had enough RAW player-seasons --
                # that is correct fail-closed behaviour, handled identically.
                if len(pos_keys) < _MIN_PLAYER_SEASONS:
                    continue
                slope, intercept, resid_sd = _fit_one(totals, bonuses, pos_keys, group=group)
                key = (group, position)
                coefficients[key] = (slope, intercept)
                residual_sd[key] = resid_sd

        # Always emit the pooled ALL entry -- fallback for a caller with no
        # position column, and for a position too thin to fit on its own.
        # Fit on the qualifying (>=MIN_FIT_YARDS) population; this is the
        # one fit every caller depends on, so it alone fails closed (via
        # `_fit_one`'s own guard) rather than fabricate a fit no one asked
        # for.
        slope, intercept, resid_sd = _fit_one(totals, bonuses, qualifying_keys, group=group)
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
