"""Value-cliff tiering: Gaussian mixture clustering on VOR within position.

A tier marks a value cliff -- the point where the next player is
meaningfully worse -- so a drafter knows when to reach and when to wait.
This is deliberately GMM on VOR, not on consensus rank (spec's original
"GMM on ranks" idea): ranks are merely ordinal, so the gap between RB1 and
RB2 may be huge while RB20-to-RB21 is negligible, yet ranks treat both as
one step. VOR measures value directly.

Positions are tiered INDEPENDENTLY: an RB and a WR with equal VOR are not
necessarily the same tier, because tiers express scarcity *within* a
position, not a global ranking.

TWO traps, and the second is the one that survived two reviews.

First: scikit-learn's GaussianMixture assigns component labels in no
meaningful order. Using them directly as tier numbers produces interleaved
tiers -- tier 1 would not be the top block. Every fit here is followed by a
relabel step: components are sorted by descending mean VOR before being
turned into 1-indexed tier numbers, so tier 1 is always the most valuable
block.

Second: that relabel is NECESSARY BUT NOT SUFFICIENT for contiguity, which
is what spec 5.7 actually requires. GMM components overlap, and a wide
component can claim points on the far side of a tight one -- so a player with
WORSE VOR can land in a BETTER tier. That is not hypothetical: it was
measured on the real 2026 QB board, where the two lowest-VOR quarterbacks
landed in tier 2 beneath fifty tier-3 players. `_enforce_contiguity` closes
it by clamping labels to be non-decreasing in descending-VOR order, moving
players only ever DOWN. See that function for the measured numbers.

Null VOR is left untiered (tier None), never dropped and never treated as
zero -- a missing valuation is not the same as replacement-level value.
"""
from __future__ import annotations

import warnings

import numpy as np
import polars as pl
from sklearn.exceptions import ConvergenceWarning
from sklearn.mixture import GaussianMixture


def assign(
    vor_frame: pl.DataFrame,
    *,
    min_tiers: int = 3,
    max_tiers: int = 8,
    seed: int = 0,
) -> pl.DataFrame:
    """Add a 1-indexed `tier` column, 1 being the most valuable block.

    GMM is fit per position on VOR values only (players with null VOR are
    excluded from fitting and left with tier None, but never dropped from
    the returned frame). Tier count is chosen by BIC, bounded to
    `[min_tiers, max_tiers]`. A position with fewer non-null players than
    `min_tiers` fails soft -- each player gets its own tier (or all players
    share tier 1 if there is only one) -- rather than raising.
    """
    tier_by_uid: dict[str, int | None] = {}

    for position in vor_frame["position"].unique(maintain_order=True).to_list():
        pos_frame = vor_frame.filter(pl.col("position") == position)
        rated = pos_frame.filter(pl.col("vor").is_not_null())
        untiered = pos_frame.filter(pl.col("vor").is_null())

        for uid in untiered["player_uid"].to_list():
            tier_by_uid[uid] = None

        uids = rated["player_uid"].to_list()
        values = rated["vor"].to_numpy()
        n_players = len(uids)

        if n_players == 0:
            continue

        if n_players < min_tiers:
            # Fail soft: too few players to form min_tiers clusters. Rank
            # them individually by descending VOR rather than raising --
            # two kickers is a real state, not an error.
            order = np.argsort(-values)
            for rank, idx in enumerate(order, start=1):
                tier_by_uid[uids[idx]] = rank
            continue

        labels = _enforce_contiguity(
            _fit_best_tiers(values, min_tiers, max_tiers, seed), values
        )
        for uid, label in zip(uids, labels):
            tier_by_uid[uid] = int(label)

    tier_series = pl.Series(
        "tier",
        [tier_by_uid.get(uid) for uid in vor_frame["player_uid"].to_list()],
        dtype=pl.Int64,
    )
    return vor_frame.with_columns(tier_series)


def _enforce_contiguity(labels: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Make tier labels non-decreasing in descending-VOR order.

    Relabelling components by descending mean is necessary but NOT sufficient
    for contiguity, and this is the step that closes the gap. GMM components
    overlap: a tight component and a wide one can both cover a region of VOR
    space, and the wide one wins points on the far side of the tight one.
    MEASURED on the real 2026 QB board (see the fixture in
    tests/test_engine_tiers.py): components came out with means
    [-279.34, -17.79, -242.59] and variances [3.93, 1717.92, 2024.75]; the
    tight component (var 3.93) owned the bunched tail around -279, while the
    WIDE component (var 2024.75) claimed the two stragglers at -285.51/-289.46
    with responsibility 0.9997. Result: {1: 30, 2: 11, 3: 50} with the two
    WORST-VOR quarterbacks sitting in tier 2, above fifty tier-3 players.

    Sorting by mean cannot fix that -- overlapping components with unequal
    variances are inherently non-contiguous, so contiguity is a constraint the
    mixture does not know about rather than a property it guarantees. Imposing
    it here COMPLETES the model's output; it does not override its judgment.
    The GMM still decides how many cliffs there are (BIC) and where they fall.

    The repair only ever moves a player DOWN (to a worse, higher-numbered
    tier), never up: walking in descending-VOR order, each label is clamped to
    at least the running maximum. A player the mixture placed correctly keeps
    that placement, and no one is promoted to paper over a violation.
    """
    order = np.argsort(-values, kind="stable")
    out = labels.copy()
    running_max = 0
    for idx in order:
        running_max = max(running_max, int(labels[idx]))
        out[idx] = running_max
    return out


def _fit_best_tiers(
    values: np.ndarray, min_tiers: int, max_tiers: int, seed: int
) -> np.ndarray:
    """Fit GMM for each candidate component count, pick lowest BIC, then
    relabel components by descending mean VOR so tier 1 is the top block."""
    n_players = len(values)
    x = values.reshape(-1, 1)

    upper = min(max_tiers, n_players)
    lower = min(min_tiers, upper)

    best_bic = None
    best_model = None
    # A position whose VOR values are tightly bunched (kickers, deep bench)
    # has fewer distinct clusters than the candidate n_components, and sklearn
    # warns once per candidate. That is expected here -- BIC still selects
    # correctly and the output stays contiguous -- but unsuppressed it prints
    # sklearn internals to the operator's terminal on every board refresh.
    # Scoped to the fit loop so genuine warnings elsewhere still surface.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        for n_components in range(lower, upper + 1):
            model = GaussianMixture(
                n_components=n_components,
                random_state=seed,
                reg_covar=1e-6,
            )
            model.fit(x)
            bic = model.bic(x)
            if best_bic is None or bic < best_bic:
                best_bic = bic
                best_model = model

    raw_labels = best_model.predict(x)

    # Relabel by descending mean VOR: raw GMM component indices are
    # arbitrary, so component 0 is not necessarily the best cluster. Sort
    # components by their fitted mean, richest first, and map to 1..n.
    means = best_model.means_.reshape(-1)
    order = np.argsort(-means)  # component index, sorted richest-first
    component_to_tier = {int(comp): rank + 1 for rank, comp in enumerate(order)}

    return np.array([component_to_tier[int(c)] for c in raw_labels])
