"""P(a player is still available at pick k).

THE MODEL (parent spec 5.2): a logistic CDF centered on the player's ADP.

    P(available at k) = 1 / (1 + exp((k - adp) / s))
    s = adp_stdev * sqrt(3) / pi

The scale conversion is not decoration: a logistic distribution with scale
`s` has standard deviation `s * pi / sqrt(3)`, so dividing out that factor
makes `adp_stdev` mean what the source says it means. Skipping it silently
inflates every curve's spread by about 1.8x -- and the ORDERING tests cannot
see that, because both curves widen together. See
`test_the_sd_to_logistic_scale_conversion_is_pinned_to_an_exact_value`,
which pins the magnitude at a point where the two hypotheses are far apart
(0.1402 correct vs 0.2689 unconverted) precisely because the ordering
assertions survive the mutant.

At `k == adp` this is exactly 0.5, which is the definition of average draft
position and the cheapest possible check that the curve is centered right.

WHY THE DISPERSION IS REQUIRED AND NEVER DEFAULTED. Two players with the
same ADP and different market agreement have genuinely different curves --
a consensus pick at ADP 24 with stdev 1 is gone by pick 30 (p < 0.01),
while a contested one at stdev 20 is still a live chance (p > 0.30). A
model that ignores dispersion collapses those two into one answer, and it
is the answer that gets you sniped. `adp_stdev` comes from FFCalculator,
the only ingested source that carries it.

NULL IS NOT ZERO, and here the difference is stark: `adp_stdev = 0.0` makes
this a STEP FUNCTION -- certainly available up to the ADP, certainly gone
after. That is the most confident possible claim built from the least
information. `probability` therefore RAISES on a null dispersion, and
`attach` substitutes the position's median with a visible flag.

NON-FINITE IS NOT A MEASUREMENT EITHER, and it is the least visible form of
the same bug. A NaN is not None, so it defeats every null check; NaN
compares False against everything, so it never raises -- it just returns a
NaN probability that sorts unpredictably in the recommendation ranking.
Commit 5ea14fb coerced non-finite to None at the FFCalculator boundary;
`probability` is public and other ADP sources (which carry no stdev at all)
feed this module, so it fails closed on non-finite input here too, and
`attach` routes a non-finite cell down the same path as a null.
"""
from __future__ import annotations

import math

import polars as pl

#: sd = scale * pi / sqrt(3) for a logistic distribution; invert it.
_SCALE_FROM_SD = math.sqrt(3.0) / math.pi

#: Floor on the logistic scale. A real stdev of 0 (every drafter took him at
#: exactly the same pick) would divide by zero; this keeps the curve steep
#: but finite.
_MIN_SCALE = 1e-3


def _measured(value: object) -> bool:
    """True only for a real, finite number. None is unmeasured; so is NaN or
    an infinity, which claim to be measurements and are not."""
    if value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def probability(*, adp: float, adp_stdev: float | None, pick: int) -> float:
    """P(available at `pick`). Raises on a null dispersion -- see module docs."""
    if not _measured(adp_stdev):
        raise ValueError(
            "adp_stdev is not a measurement: the market dispersion for this"
            " player was never measured (or arrived non-finite), and"
            " substituting 0.0 would make the survival curve a step function"
            " -- the most confident possible claim from the least"
            " information. Use `attach`, which substitutes the position"
            f" median and flags the row. Got {adp_stdev!r}."
        )
    if not _measured(adp):
        raise ValueError(
            f"adp is not a measurement: got {adp!r}. A non-finite or missing"
            " ADP cannot centre a survival curve; a NaN would propagate"
            " through the arithmetic and sort unpredictably rather than"
            " raise. `attach` handles a null ADP explicitly."
        )
    scale = max(float(adp_stdev) * _SCALE_FROM_SD, _MIN_SCALE)
    # Guard the exponent: at ~700 this overflows, and the answer is 0.0 anyway.
    z = (float(pick) - float(adp)) / scale
    if z > 700:
        return 0.0
    if z < -700:
        return 1.0
    return 1.0 / (1.0 + math.exp(z))


def attach(frame: pl.DataFrame, *, pick: int) -> pl.DataFrame:
    """Add `survival` and `survival_estimated` for one pick number.

    `frame` needs `position`, `adp` and `adp_stdev`. A row whose `adp_stdev`
    is null takes its POSITION's median dispersion -- never 0.0, and never
    the board-wide median, because positions genuinely differ in how much
    drafters agree about them. `survival_estimated` is True on exactly those
    rows, so a substituted value is never mistaken for a measured one.

    A non-finite `adp_stdev` takes the same path as a null, and is likewise
    kept OUT of the median it would otherwise poison: polars keeps NaN
    distinct from null in a Float64 column, so `is_not_null()` alone is not
    enough (`median` of a column containing NaN is NaN).

    A row with a null `adp` gets `survival = 0.0` and `survival_estimated =
    True`: a player the market never ranked is not in the room's consensus
    order at all, so he will not be taken by an ADP-driven opponent. That is
    a different claim from "certainly gone" and the flag records it.

    FAIL CLOSED: an empty frame raises, and a position with no measured
    dispersion anywhere raises rather than borrowing a number from another
    position.
    """
    if frame.height == 0:
        raise ValueError("cannot attach survival to an empty frame")

    # Per-position medians over MEASURED dispersions only. Computed in
    # python rather than with a polars aggregate so that NaN is excluded on
    # exactly the same rule `probability` uses -- one definition of
    # "measured", not two that can drift apart.
    measured_by_pos: dict[object, list[float]] = {}
    for pos, sd in zip(
        frame["position"].to_list(), frame["adp_stdev"].to_list(), strict=True
    ):
        if _measured(sd):
            measured_by_pos.setdefault(pos, []).append(float(sd))
    by_pos = {
        pos: float(pl.Series(vals).median()) for pos, vals in measured_by_pos.items()
    }

    surv: list[float] = []
    estimated: list[bool] = []
    for row in frame.iter_rows(named=True):
        adp, sd = row.get("adp"), row.get("adp_stdev")
        if not _measured(adp):
            surv.append(0.0)
            estimated.append(True)
            continue
        if not _measured(sd):
            sd = by_pos.get(row.get("position"))
            estimated.append(True)
            if sd is None:
                # No measured dispersion anywhere in this position: fail
                # closed rather than invent one.
                raise ValueError(
                    f"no measured adp_stdev for position"
                    f" {row.get('position')!r}, so there is no median to"
                    " substitute -- refusing to fabricate a dispersion."
                )
        else:
            estimated.append(False)
        surv.append(probability(adp=adp, adp_stdev=sd, pick=pick))

    return frame.with_columns(
        pl.Series("survival", surv, dtype=pl.Float64),
        pl.Series("survival_estimated", estimated, dtype=pl.Boolean),
    )
