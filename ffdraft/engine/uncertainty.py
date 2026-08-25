"""Uncertainty score and round-dependent risk posture (spec 5.6).

Two things live here, and they treat a null dispersion differently on
purpose:

`score` turns per-player outcome spread (`distribution.build`'s output) and
cross-source rank disagreement into the single `uncertainty` column that
ships on the board (`player_value.uncertainty`). This is a *descriptive*
number -- it tells a drafter how much a player's projection could be wrong,
so it must never make an unknown player look safer than a known one. A
null spread (one-source player, see `distribution.py`) is therefore folded
in as being AT LEAST AS uncertain as any player with a measured spread,
never less.

`apply_risk` turns VOR into `adjusted_vor` by adding a round-dependent
multiple of dispersion (`vor + lambda(round) * dispersion`, spec 5.6). This
is a *prescriptive* per-pick adjustment, and a null dispersion here means
there is no adjustment to make with the pick in front of you -- not "treat
it as maximally risky," because lambda can be negative (protect-the-floor,
early rounds) or positive (chase-upside, late rounds), and guessing a
magnitude for the missing spread would silently invent a number the
backtest never validated. A null spread therefore leaves `adjusted_vor ==
vor` for that player: null is not zero, but here it is also not a
license to fabricate a penalty or bonus whose sign we cannot even choose
consistently. This is the same posture `distribution.build` documents for
its own null-dispersion fallback, applied at the point where the number is
actually spent rather than where it is estimated.

Leaving `adjusted_vor == vor` for a null spread would be invisible at the
sort layer, though: a null-spread player would then passively outrank an
equally-valued measured player in early rounds, because the measured peer
gets penalized down while the unmeasured one does not move -- the exact
"unknown looks safer than known" shape this project forbids, one layer
below where `score` already prevents it. `apply_risk` therefore also emits
`risk_unadjusted` (bool), True for every row that received no adjustment
because its spread was null. See its docstring for the intended use.

`RiskProfile.lambda_for_round` (frozen in `types.py`) is reused verbatim,
never reimplemented -- it already encodes the enabled=False / rounds<=1
short-circuit to lambda=0.

NO SILENT DEFAULTS FOR LAMBDA. `apply_risk` takes a `RiskProfile` as a
required positional argument; a caller that omits one gets a `TypeError`
from Python itself, not a fabricated lambda=0 profile. Until Task 15's
backtest reports a fitted (and validated) lambda, no code path here may
privilege one.
"""
from __future__ import annotations

import polars as pl

from ffdraft.engine import types


def score(distribution: pl.DataFrame, rank_disagreement: pl.DataFrame) -> pl.DataFrame:
    """Combine per-player spread and cross-source rank disagreement into `uncertainty`.

    `distribution`: player_uid, spread (nullable Float64), skew.
    `rank_disagreement`: player_uid, rank_stddev -- how much projection
    sources disagree on this player's rank (0.0 for a player only one
    source ranked, which is a DIFFERENT null-shaped situation than a null
    `spread`: `distribution.build` already resolved a one-source player's
    cross-source component via the position residual-SD fallback, so
    `spread` is null only when `distribution` itself was never able to
    compute one -- e.g. this frame was built without going through
    `distribution.build` at all).

    Variances add in quadrature, matching `distribution.py`'s convention:
    both inputs are standard-deviation-shaped quantities on independent
    error sources (how wrong the point estimate is, and how much sources
    disagree on ordering), so summing them directly would double count
    agreement between the two. The result is a spread-like number, not a
    0-1 probability -- callers that want a bounded score can rescale, but
    inventing a scale here would hide the units from anyone using it
    downstream.

    NULL SPREAD IS UNKNOWN, NOT ZERO -- and for this descriptive score,
    unknown must never look *safer* than known. A null spread is replaced
    by the maximum spread observed elsewhere in this frame (or, if every
    row is null, contributes nothing beyond rank disagreement -- there is
    nothing on the board to compare against). That is a deliberately
    conservative substitution: "we don't know this player's spread, so
    assume it is at least as wide as the widest one we DO know," which is
    the opposite error from treating it as 0.0.
    """
    joined = distribution.join(rank_disagreement, on="player_uid", how="inner")

    known_spreads = joined.filter(pl.col("spread").is_not_null())["spread"]
    fallback_spread = float(known_spreads.max()) if known_spreads.len() > 0 else 0.0

    filled = joined.with_columns(
        pl.col("spread").fill_null(fallback_spread).alias("_spread_filled")
    )

    out = filled.with_columns(
        (
            (pl.col("_spread_filled") ** 2 + pl.col("rank_stddev") ** 2) ** 0.5
        ).alias("uncertainty")
    )

    return out.select("player_uid", "uncertainty")


def apply_risk(
    vor_frame: pl.DataFrame,
    profile: types.RiskProfile,
    *,
    picks_per_round: int,
) -> pl.DataFrame:
    """Add `adjusted_vor` and the `round` each player's VOR rank implies.

    `vor_frame`: player_uid, vor, spread (nullable Float64) -- `spread` is
    the dispersion term added at lambda(round) strength, per spec 5.6:
    `adjusted_vor = vor + lambda(round) * dispersion`.

    `profile` is REQUIRED and positional -- a caller that omits it gets a
    TypeError from Python itself. There is no default RiskProfile exported
    from this module or anywhere else pre-Task-15: an unvalidated lambda
    must never be able to silently become the shipped board.

    `round` is derived from each player's rank by `vor` descending (ties
    broken by input order, via polars' stable rank), 1-indexed:
    `round = (rank - 1) // picks_per_round + 1`. This mirrors how a real
    snake draft consumes the board -- the Nth-best player by VOR is drafted
    in round `ceil(N / picks_per_round)`.

    When `profile.enabled` is False (or `profile.rounds <= 1`),
    `lambda_for_round` returns 0.0 for every round, so `adjusted_vor` comes
    out algebraically equal to `vor` -- this is the ship-lambda=0 path and
    is exercised byte-for-byte by a test, not just numerically.

    A null `spread` leaves that player's `adjusted_vor` exactly equal to
    `vor`: see the module docstring for why this differs from `score`'s
    null handling.

    That equality is exactly the trap: at the sort layer -- what a
    draft-time recommender actually acts on -- a null-spread player then
    passively OUTRANKS an equally-valued measured player in early rounds,
    because the measured peer gets penalized down while the unknown one
    does not move. "No adjustment was applied" must never silently read
    as "this player is fine." `risk_unadjusted` (bool) makes that gap
    visible: True for every row whose `spread` was null and therefore
    received no risk adjustment, False everywhere else. A downstream sort
    must consult it and break ties toward the MEASURED player (or the row
    can be annotated for the drafter) rather than let an unknown float to
    the top on an unadjusted `adjusted_vor` alone.
    """
    if picks_per_round < 1:
        raise ValueError(f"picks_per_round must be >= 1, got {picks_per_round}")

    ranked = vor_frame.with_columns(
        pl.col("vor").rank(method="ordinal", descending=True).cast(pl.Int64).alias("_rank")
    ).with_columns(
        ((pl.col("_rank") - 1) // picks_per_round + 1).alias("round")
    )

    lambdas = {
        rnd: profile.lambda_for_round(rnd)
        for rnd in ranked["round"].unique().to_list()
    }
    lambda_series = pl.Series(
        "_lambda", [lambdas[r] for r in ranked["round"].to_list()], dtype=pl.Float64
    )

    out = ranked.with_columns(lambda_series).with_columns(
        pl.when(pl.col("spread").is_not_null())
        .then(pl.col("vor") + pl.col("_lambda") * pl.col("spread"))
        .otherwise(pl.col("vor"))
        .alias("adjusted_vor"),
        pl.col("spread").is_null().alias("risk_unadjusted"),
    )

    return out.drop("_rank", "_lambda")
