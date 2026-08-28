"""VONA -- value over next available. The ranked answer to "who now?".

THE QUESTION THIS ANSWERS is not "who is best?" -- the board already says
that -- but "who do I lose by waiting?". A back who is 5 points better than
the next one at his position and will still be there in 20 picks costs you
almost nothing to pass on. A receiver with no comparable replacement costs
you his whole margin.

    vona = marginal_multiplier * (vor - E[best VOR still available at my
                                        next pick, same position,
                                        EXCLUDING HIM])

E[...] is an EXPECTATION over the survival curve, not a max over survivors:

    E = sum(survival_i * vor_i) / sum(survival_i)     over the OTHER players

The max would be wildly optimistic -- it assumes the single best survivor is
the one who actually falls, which is the least likely outcome among many.
The survival-weighted mean is what you should actually expect to see on the
clock.

*** WHY LEAVE-ONE-OUT (user ruling, 2026-08-27). *** The expectation is the
bar a player is measured AGAINST, so he must not be in it. Including him is
not a rounding error -- it collapses to nonsense exactly where the tool is
most useful, on a SCARCE player:

    a position whose surviving weight is carried by one player:
      lone elite WR, vor 210, survival 1.76e-16 at the next pick
      E[WR] = (s * 210) / s = 210.0        -> vona = 210 - 210 = 0.00
      THE SCARCEST PLAYER ON THE BOARD SCORES ZERO.

The `s` cancels, so the answer is exactly his own VOR no matter how small
the survival is, and a `if total > 0` guard never fires: the denominator is
1.76e-16, not 0. He ranks dead last precisely because nobody can replace
him. Measuring him against the OTHERS is what makes the number mean "what
waiting costs", and the general form of the same defect -- a player dragging
his own bar toward himself -- understates every scarce player, not just the
lone ones.

A PLAYER WHO IS THE ONLY ONE AT HIS POSITION has no others to average over,
and the honest reading is that he has NO REPLACEMENT: `E = 0.0`, so his
whole value is at stake and `vona = mult * vor`. That is a DECISION, not a
fallthrough. It is deliberately computed from an EMPTY POOL rather than from
a zero denominator, so the two cases stay distinguishable -- a pool whose
weights merely sum to something tiny is a real pool with a real bar, and
must never take this branch by accident.

`marginal_multiplier` (engine.roster) is what makes this "best for MY team"
rather than "best": a fourth WR is discounted to his flex or bench value. It
RAISES on a uid in `state.my_uids` that `positions` does not cover, and that
raise is passed straight through -- a degraded mapping overstates remaining
need, and failing closed here beats quietly mispricing the board.

EVERY RECOMMENDATION CARRIES A SENTENCE. Parent spec 3.3 requires it, and
under a 60-second clock an unexplained ranking cannot be sanity-checked --
which means it will either be followed blindly or ignored entirely.
"""
from __future__ import annotations

import polars as pl

from ffdraft.engine import roster as roster_mod
from ffdraft.engine import survival as survival_mod
from ffdraft.engine import types
from ffdraft.scoring.rules import ScoringRules

#: How many of my own upcoming picks to look ahead across.
LOOKAHEAD_PICKS = 2

#: E for a player who is the ONLY one at his position. He has no
#: replacement, so his whole value is at stake. See the module docstring --
#: this is a decision about an EMPTY pool, never a divide-by-zero fallback.
NO_REPLACEMENT = 0.0


def _expected_without(
    weights: list[float], vors: list[float], skip: int
) -> float:
    """Survival-weighted mean VOR over every player at a position EXCEPT
    `skip` -- the bar the skipped player is measured against.

    Returns `NO_REPLACEMENT` only when the remaining pool is genuinely
    EMPTY. A pool that is non-empty but whose survival weights sum to
    (near) zero is a different situation: everyone who could replace him is
    also going to be gone, so the bar is their unweighted mean rather than a
    fabricated zero. Collapsing those two cases into one `if total > 0`
    guard is what let the lone-scarce-player defect hide.
    """
    others_w = [w for i, w in enumerate(weights) if i != skip]
    others_v = [v for i, v in enumerate(vors) if i != skip]
    if not others_v:
        return NO_REPLACEMENT
    total = sum(others_w)
    if total <= 0.0:
        # Every candidate is equally (certainly) gone; the weights carry no
        # information, so fall back to the plain mean of a REAL pool rather
        # than claiming there is no replacement at all.
        return sum(others_v) / len(others_v)
    return sum(w * v for w, v in zip(others_w, others_v)) / total


def rank(
    board: pl.DataFrame,
    state: types.DraftState,
    r: ScoringRules,
    *,
    positions: dict[str, str],
    count: int = 10,
) -> list[types.Recommendation]:
    """The `count` best picks for THIS roster at THIS moment.

    `board` needs `player_uid, display_name, position, vor, tier, adp,
    adp_stdev`. `positions` maps player_uid -> canonical position and must
    cover every uid in `state.my_uids`.

    Drafted players are removed FIRST -- recommending someone already taken
    is the single most embarrassing possible output, and a drafted player
    left in the pool would also prop up an expectation that no longer
    exists.
    """
    available = board.filter(~pl.col("player_uid").is_in(list(state.picked)))
    if available.height == 0:
        raise ValueError(
            "no available players left on the board -- refusing to return an"
            " empty recommendation that reads like 'nobody is worth taking'."
        )

    upcoming = state.my_next_picks(count=LOOKAHEAD_PICKS + 1)
    # The pick AFTER this one is what "waiting" costs you.
    next_pick = upcoming[1] if len(upcoming) > 1 else state.overall_pick + state.teams

    with_survival = survival_mod.attach(available, pick=next_pick)

    # Per-position pools, in row order, so a row can find its own index and
    # exclude itself from the bar it is measured against.
    pools: dict[str, tuple[list[float], list[float]]] = {}
    index_in_pool: list[int] = []
    for row in with_survival.iter_rows(named=True):
        pos = row["position"]
        w, v = pools.setdefault(pos, ([], []))
        index_in_pool.append(len(v))
        w.append(float(row["survival"]))
        v.append(float(row["vor"]))

    recs: list[types.Recommendation] = []
    for i, row in enumerate(with_survival.iter_rows(named=True)):
        pos = row["position"]
        mult = roster_mod.marginal_multiplier(state, r, pos, positions=positions)
        weights, vors = pools[pos]
        expected = _expected_without(weights, vors, index_in_pool[i])
        edge = float(row["vor"]) - expected
        vona = mult * edge
        surv = float(row["survival"])

        if surv < 0.15:
            urgency = f"only a {surv:.0%} chance he lasts to pick {next_pick}"
        elif surv > 0.60:
            urgency = f"likely still there at pick {next_pick} ({surv:.0%})"
        else:
            urgency = f"{surv:.0%} chance he lasts to pick {next_pick}"
        need = {
            roster_mod.DEDICATED_VALUE: "fills a starting slot",
            roster_mod.FLEX_VALUE: "fills your flex",
            roster_mod.BENCH_VALUE: "bench depth only",
        }.get(mult, "")
        tier = row.get("tier")
        tier_txt = f"tier {tier} {pos}" if tier is not None else pos

        recs.append(
            types.Recommendation(
                player_uid=row["player_uid"],
                display_name=row["display_name"],
                position=pos,
                vor=float(row["vor"]),
                vona=vona,
                survival_next=surv,
                tier=tier,
                reason=f"{tier_txt}; {urgency}; {need}",
            )
        )

    recs.sort(key=lambda x: (-x.vona, x.player_uid))
    return recs[:count]
