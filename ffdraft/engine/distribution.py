"""Per-player outcome distribution (spec 5.6).

Phase 1's board carries a single point estimate per player. This module
turns that into a SPREAD -- how uncertain that estimate is -- by combining
three independent variance sources in quadrature:

  1. Cross-source dispersion (Phase 1's ensemble `stddev`): how much the
     projection sources disagree on this player.
  2. Position-level historical residual variance: how far actual outcomes
     have historically strayed from projections at this position, even when
     sources agree.
  3. The milestone model's residual SD (`types.MilestoneModel.residual_sd`,
     passed in as a plain dict so this module never has to import or wait
     on the module that fits it): a player whose milestone-bonus trajectory
     is less predictable is genuinely less certain, independent of the
     projection itself.

Variances add in quadrature (independent-source assumption) because each
input is a standard deviation on a distinct, roughly-independent source of
error; summing SDs directly would double count agreement between them.

NULL DISPERSION IS UNKNOWN, NOT ZERO. Phase 1 emits `dispersion = None` for
a player only one source projected -- there was nothing to disagree about,
not agreement. Treating that as a 0.0 variance would mark the least-known
players on the board as the most certain, and every downstream risk
adjustment would then confidently prefer them. Instead, a null dispersion
falls back to the position's historical residual SD as the cross-source
component: "we don't know how much this projection wobbles, so assume it
wobbles as much as this position typically does."

SKEW. Fantasy scoring is bounded below (points can't go negative in any way
that matters for a draft) and effectively unbounded above (a huge game, a
role change, a lucky touchdown run) -- so realized outcomes have a long
right tail relative to the median projection. A symmetric (Gaussian) spread
would therefore understate upside exactly where late-round, boom-or-bust
picks are drafted for it. `build` emits a positive `skew` per position,
sized as a fixed fraction of that position's historical residual SD. This
is a deliberate simplification: the "true" third moment of the residual
distribution is not estimated here (that requires the full historical
residual sample, not just its SD, which is all `build` receives) -- Phase 5
is expected to fit skew empirically once outcome data supports it. The
constant is documented, not tuned, and is always strictly positive so the
right-skew property holds unconditionally.
"""
from __future__ import annotations

import polars as pl

#: Skew emitted per position: a fixed fraction of that position's historical
#: residual SD. Deliberately simple (see module docstring) -- Phase 5 should
#: replace this with a skew fit from the actual residual sample's third
#: moment once enough historical seasons are available.
_SKEW_FRACTION_OF_RESIDUAL_SD = 0.25

#: Floor so a position with a measured residual_sd of exactly 0.0 (or a
#: position absent from `historical_residuals` entirely) still emits a
#: strictly positive skew, per the right-skew requirement.
_MIN_SKEW = 0.01


def position_residual_variance(historical: pl.DataFrame, projections: pl.DataFrame) -> pl.DataFrame:
    """Position-level residual SD between historical actuals and projections.

    `historical` carries (player_uid, position, actual); `projections`
    carries (player_uid, projected). Joined on player_uid, residual is
    actual - projected, and residual_sd is the POPULATION SD (ddof=0) of
    that residual within each position -- population, not sample, so a
    single joined observation yields a defined 0.0 rather than an
    undefined/null result that would then have to be handled specially by
    every caller.
    """
    joined = historical.join(projections, on="player_uid", how="inner")
    joined = joined.with_columns((pl.col("actual") - pl.col("projected")).alias("residual"))
    out = (
        joined.group_by("position")
        .agg(pl.col("residual").std(ddof=0).fill_null(0.0).alias("residual_sd"))
    )
    return out


def _milestone_component(position: str, milestone_residual_sd: dict[tuple[str, str], float]) -> float:
    """Combine every stat group's milestone residual SD for `position`.

    A player's total milestone bonus sums across (up to three) independent
    stat groups (rushing/receiving/passing), so their residual variances
    add in quadrature. For each group, the position-specific (group,
    position) entry is PREFERRED; when absent, the pooled (group, "ALL")
    entry is used as a fallback -- `milestone.fit` always emits an ALL
    entry alongside any position-specific ones, precisely so a position
    with no fit of its own (or a caller whose historical frame carried no
    position column at all) still gets a usable uncertainty contribution.
    A group contributes AT MOST ONE variance term per player: never both
    the position-specific and ALL SDs summed together. A group with
    neither entry contributes zero -- there is no milestone-driven
    uncertainty to add because there is no milestone model coverage for
    it, which is different from claiming the position has no other
    uncertainty.
    """
    groups = {group for group, _ in milestone_residual_sd}
    variance = 0.0
    for group in groups:
        sd = milestone_residual_sd.get((group, position))
        if sd is None:
            sd = milestone_residual_sd.get((group, "ALL"))
        if sd is not None:
            variance += sd * sd
    return variance


def build(
    ensemble_dispersion: pl.DataFrame,
    historical_residuals: pl.DataFrame,
    milestone_residual_sd: dict[tuple[str, str], float],
) -> pl.DataFrame:
    """Combine the three variance sources into a per-player spread and skew.

    `ensemble_dispersion`: player_uid, position, dispersion (nullable
    Float64), source_count.
    `historical_residuals`: position, residual_sd (see
    `position_residual_variance`).
    `milestone_residual_sd`: dict[(stat_group, position), sd], the frozen
    `types.MilestoneModel.residual_sd` field passed by value.

    Returns player_uid, spread, skew. Fails closed: a player whose position
    has no entry in `historical_residuals` cannot be given a fallback for
    null dispersion, nor a defined skew, so that raises rather than
    silently emitting a 0.0 that would read as "certain".
    """
    resid_by_pos = dict(zip(historical_residuals["position"], historical_residuals["residual_sd"]))

    uids: list[str] = []
    spreads: list[float] = []
    skews: list[float] = []

    for row in ensemble_dispersion.iter_rows(named=True):
        uid = row["player_uid"]
        position = row["position"]
        dispersion = row["dispersion"]

        if position not in resid_by_pos:
            raise ValueError(
                f"no historical residual for position {position!r} (player "
                f"{uid!r}); cannot compute a spread without either a "
                f"cross-source dispersion or a position fallback"
            )
        position_resid_sd = resid_by_pos[position]

        # Cross-source component: use the measured dispersion when we have
        # one; otherwise fall back to the position's historical residual SD.
        # A null dispersion is UNKNOWN, never zero.
        cross_source_sd = dispersion if dispersion is not None else position_resid_sd

        milestone_variance = _milestone_component(position, milestone_residual_sd)

        total_variance = (
            cross_source_sd * cross_source_sd
            + position_resid_sd * position_resid_sd
            + milestone_variance
        )
        spread = total_variance ** 0.5

        skew = max(_MIN_SKEW, _SKEW_FRACTION_OF_RESIDUAL_SD * position_resid_sd)

        uids.append(uid)
        spreads.append(spread)
        skews.append(skew)

    return pl.DataFrame({"player_uid": uids, "spread": spreads, "skew": skews})
