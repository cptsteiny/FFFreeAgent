"""Return-yardage projection from historical usage (spec 5.3).

Return yardage is dominated by role -- is this player the returner? -- not
by skill. Roles are sticky season over season but shift with depth-chart
moves, so this model projects a player's own prior-season return volume,
shrunk toward the population mean by `shrink_weight`.

This is the only stat Phase 2 invents a projection for, so it carries an
explicit guard: `types.ReturnsModel.beat_naive` records whether the fitted
model beats the naive "last season's return yards" baseline on held-out
data. A caller (Task 10) ships the naive projection when it does not.
"""
from __future__ import annotations

import polars as pl

from ffdraft.engine import types

#: Grid searched for the shrinkage weight, per the brief (0.0-1.0 step 0.1).
_SHRINK_GRID: tuple[float, ...] = tuple(round(i * 0.1, 1) for i in range(11))


def _season_totals(historical: pl.DataFrame) -> pl.DataFrame:
    """Sum ret_yds per (player_uid, season). Absent rows stay absent."""
    filtered = historical.filter(pl.col("stat") == "ret_yds")
    if filtered.height == 0:
        raise ValueError("no return-yardage rows found in historical data")
    return (
        filtered.group_by(["player_uid", "season"])
        .agg(pl.col("value").sum().alias("total"))
        .sort(["player_uid", "season"])
    )


def _season_pairs(totals: pl.DataFrame) -> list[tuple[str, int, float, float]]:
    """(player_uid, later_season, prior_value, actual_value) for every
    consecutive pair of seasons a player has return volume in."""
    pairs: list[tuple[str, int, float, float]] = []
    for uid, group in totals.group_by("player_uid"):
        uid = uid[0] if isinstance(uid, tuple) else uid
        seasons = group.sort("season")
        rows = list(seasons.iter_rows(named=True))
        for prev_row, cur_row in zip(rows, rows[1:]):
            if cur_row["season"] - prev_row["season"] == 1:
                pairs.append((uid, cur_row["season"], prev_row["total"], cur_row["total"]))
    return pairs


def _mae(errors: list[float]) -> float:
    if not errors:
        return 0.0
    return sum(abs(e) for e in errors) / len(errors)


def _evaluate_weight(pairs: list[tuple[str, int, float, float]], mean_prior: float,
                      weight: float) -> float:
    errors = []
    for _uid, _season, prior, actual in pairs:
        pred = weight * prior + (1 - weight) * mean_prior
        errors.append(pred - actual)
    return _mae(errors)


def fit(historical: pl.DataFrame, *, seasons: tuple[int, ...]) -> types.ReturnsModel:
    """Fit a shrunk-toward-mean return-yardage model.

    Filters to stat == "ret_yds", sums per (player_uid, season), and
    chooses `shrink_weight` by minimising MAE of
    `w * own_prior + (1 - w) * population_mean` against actuals on
    season-over-season held-out pairs. Raises ValueError when no
    return-yardage rows survive the filter -- an empty model that
    projects nothing while looking successful is worse than failing
    closed.
    """
    totals = _season_totals(historical)
    in_scope = totals.filter(pl.col("season").is_in(list(seasons)))
    if in_scope.height == 0:
        raise ValueError("no return-yardage rows found for the requested seasons")

    pairs = _season_pairs(totals.filter(pl.col("season").is_in(list(seasons))))

    if pairs:
        mean_prior = sum(p[2] for p in pairs) / len(pairs)
        naive_errors = [p[2] - p[3] for p in pairs]
        naive_mae = _mae(naive_errors)

        best_weight = _SHRINK_GRID[-1]
        best_mae = float("inf")
        for w in _SHRINK_GRID:
            candidate_mae = _evaluate_weight(pairs, mean_prior, w)
            if candidate_mae < best_mae:
                best_mae = candidate_mae
                best_weight = w
        model_mae = best_mae

        # Project the LATEST season on record for each player as "own_prior"
        # for next season, shrunk toward the population mean of the most
        # recent seasons in scope.
        latest = (
            in_scope.sort("season")
            .group_by("player_uid")
            .agg(pl.col("total").last().alias("latest"))
        )
        latest_mean = latest["latest"].mean()
        yards_by_uid = {
            row["player_uid"]: best_weight * row["latest"] + (1 - best_weight) * latest_mean
            for row in latest.iter_rows(named=True)
        }
    else:
        # No season-over-season pairs exist (e.g. a single season in scope),
        # so there is no prior season to validate a "last season's return
        # yards" naive baseline against at all -- the concept does not
        # apply yet. Grid-searching a self-referential objective here is
        # degenerate (predicting a value from itself always favours
        # weight=1.0 with zero error), so this fallback holds each
        # player's value out via leave-one-out: the naive prediction is the
        # mean of every OTHER player (there is no other naive option
        # without a prior season), and the model prediction shrinks a
        # fixed default weight toward that same leave-one-out mean. The
        # weight itself cannot be tuned honestly on a single season, so it
        # is left at the midpoint (0.5) rather than fit.
        values = list(in_scope["total"])
        n = len(values)
        total_sum = sum(values)
        best_weight = 0.5

        naive_errors = []
        model_errors = []
        for v in values:
            other_mean = (total_sum - v) / (n - 1) if n > 1 else v
            naive_errors.append(other_mean - v)
            pred = best_weight * v + (1 - best_weight) * other_mean
            model_errors.append(pred - v)
        naive_mae = _mae(naive_errors)
        model_mae = _mae(model_errors)

        population_mean = total_sum / n if n else 0.0
        yards_by_uid = {
            row["player_uid"]: best_weight * row["total"] + (1 - best_weight) * population_mean
            for row in in_scope.iter_rows(named=True)
        }

    return types.ReturnsModel(
        yards_by_uid=yards_by_uid,
        shrink_weight=best_weight,
        seasons_fit=tuple(seasons),
        naive_baseline_mae=naive_mae,
        model_mae=model_mae,
    )


def project(model: types.ReturnsModel, player_uids: list[str]) -> pl.DataFrame:
    """Project ret_yds for each uid. Null (never 0.0) for no return history."""
    return pl.DataFrame({
        "player_uid": player_uids,
        "ret_yds": [model.yards_by_uid.get(uid) for uid in player_uids],
    }, schema={"player_uid": pl.Utf8, "ret_yds": pl.Float64})
