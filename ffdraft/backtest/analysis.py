"""The three decisions Phase 2 exists to answer, read off `backtest_results`.

This module builds NOTHING. It computes no valuation, prices no player and
simulates no draft -- every number it touches was written by `runner.run`.
What it does is DECIDE, and this is the first point in the project at which a
default legitimately exists (spec 6.1): until it reports, there is no default
strategy and no default lambda anywhere, enforced by required arguments in
`board.build`, `uncertainty.apply_risk` and `runner.run`.

Three things about this module are load-bearing rather than stylistic.

THE run_id IS A PREFIX, NOT A ROW KEY
    `backtest_results`' primary key is (run_id, season, draft_slot, strategy,
    lambda_early, lambda_late) -- `seed` is NOT in it and `db.py` is frozen,
    so `runner.run` writes each seed's rows under `{base}-s{seed}` and returns
    the BASE id. Every query here therefore selects `run_id LIKE ? || '%'`. A
    function that queried `run_id = ?` would match zero rows for every real
    sweep and then report a confident answer about nothing -- which is the
    exact failure mode this task must not produce.

FAIL CLOSED ON AN EMPTY SELECTION
    A run_id matching no rows RAISES. It must not return an empty frame or a
    disabled profile, because an empty result here is indistinguishable from
    a real negative finding, and a real negative finding is a design decision
    this project acts on.

THE LAMBDA GUARD IS ROTATED, NOT POOLED
    Spec 5.6: fit lambda on three seasons, evaluate on the held-out fourth,
    rotated. Fitting and evaluating on the same seasons would let a lambda
    carried entirely by one good season ship -- with four seasons that is the
    likely outcome, not a corner case, which is why the plan calls the fit
    overfit-prone in the same breath as the guard. If the rotated fit does not
    beat lambda=0 out of sample, `enabled=False` ships and the board goes out
    unadjusted. A tuning parameter that cannot demonstrate value is a
    liability.

`.pl()` on a duckdb result is unavailable here (no pyarrow), so every frame is
built from `fetchall()`.
"""
from __future__ import annotations

import statistics

import duckdb
import polars as pl

from ffdraft.config import load_config
from ffdraft.engine import types
from ffdraft.scoring.rules import ScoringRules, load_rules

#: The lambda grid point that means "no risk adjustment". It is the baseline
#: the guard compares against, and `evaluate_risk` refuses to run without it.
ZERO_LAMBDA: tuple[float, float] = (0.0, 0.0)


def _require_rows(
    con: duckdb.DuckDBPyConnection, run_id: str
) -> list[tuple]:
    """Every row of one sweep, or a raise.

    The prefix match is the whole point -- see the module docstring. The
    ORDER BY is not cosmetic either: it makes the fold arithmetic below
    deterministic, so a tie between two lambda points resolves the same way on
    every machine and a recorded decision can actually be replayed.
    """
    rows = con.execute(
        "SELECT season, draft_slot, strategy, lambda_early, lambda_late,"
        " roster_points, seed"
        " FROM backtest_results WHERE run_id LIKE ? || '%'"
        " ORDER BY season, strategy, lambda_early, lambda_late, draft_slot, seed",
        [run_id],
    ).fetchall()
    if not rows:
        raise ValueError(
            f"no backtest_results rows for run_id prefix {run_id!r} -- refusing"
            f" to report a decision about nothing. Note the run_id is a PREFIX:"
            f" rows are keyed '{run_id}-s<seed>'. Run"
            f" `ffdraft backtest run ...` and pass the run_id it prints."
        )
    return rows


def _mean_sd(values: list[float]) -> tuple[float, float | None]:
    """Mean and sample SD. SD of a single observation is None, never 0.0 --
    null is not zero anywhere in this project, and a fabricated 0.0 spread
    would read as "perfectly consistent" for a strategy measured once."""
    mean = statistics.fmean(values)
    sd = statistics.stdev(values) if len(values) > 1 else None
    return mean, sd


def _require_balanced_panel(cells: dict[str, set[tuple]]) -> None:
    """Every strategy must have been measured over THE SAME cells, or raise.

    This is the same posture `_folds` already takes when a season is missing a
    lambda point the others have, applied to the baseline question -- and it
    was missing, which is a live hazard rather than a theoretical one. Pooling
    "compares like with like" ONLY if the panel is balanced; if it is not,
    `select_baseline` happily crowns whichever strategy happened to be measured
    on the easier cells, and the string it returns is transcribed into
    league.toml as the project default.

    MEASURED before this guard existed: a strategy present in ONE cell scoring
    200.0 beat a strategy present in 48 cells scoring 100.0, and the returned
    frame carried n=1 beside n=48 with nothing marking the result as
    incomparable. `runner.run` writes densely, so a hole here means a
    partially-written or hand-edited table -- report it, do not average over it.

    The check is on the CELL KEYS `(season, slot, seed, lambda_early,
    lambda_late)`, not on the counts: two strategies swept over disjoint halves
    of the draft board carry identical `n` while being measured on completely
    different seats, and an `n`-only check would wave that through.
    """
    if len(cells) < 2:
        return
    reference = sorted(cells)[0]
    expected = cells[reference]
    for strategy in sorted(cells):
        if cells[strategy] != expected:
            only_here = len(cells[strategy] - expected)
            only_there = len(expected - cells[strategy])
            raise ValueError(
                f"strategies were measured over different cells -- refusing to"
                f" pool them: {strategy!r} has {len(cells[strategy])} cell(s)"
                f" and {reference!r} has {len(expected)}"
                f" ({only_here} unique to {strategy!r},"
                f" {only_there} unique to {reference!r}). A mean over a"
                f" different (season, draft_slot, seed, lambda) set is not"
                f" comparable to another, and the winner here is recorded as"
                f" the project default. Re-run the sweep so every strategy"
                f" covers the whole grid."
            )


def select_baseline(
    con: duckdb.DuckDBPyConnection, run_id: str
) -> tuple[str, pl.DataFrame]:
    """Decision 1: which replacement-level strategy ships as the default.

    Returns the winning strategy and a per-strategy frame carrying
    `mean_roster_points`, `sd_roster_points`, `min`/`max`, and `n`.

    THE SPREAD IS NOT OPTIONAL. A strategy that wins on the mean while
    swinging wildly across draft slots is not obviously better -- from seat 11
    you draft one roster, not the average of twelve -- so the frame reports
    dispersion beside the mean and Task 16 can say when a margin sits inside
    it. The plan has a named test for exactly this.

    POOLED OVER EVERY SEASON, SLOT, SEED AND LAMBDA POINT. Each of those is a
    draw, and a single draw is noise; the whole grid is present for every
    strategy by construction (`runner.run` sweeps it densely), so pooling
    compares like with like. Ranking on one seat or one seed would crown
    whichever strategy got the lucky board.

    Ties are broken by name so the recorded default is reproducible rather
    than dependent on dict ordering.

    THE PANEL MUST BE BALANCED, and that is now ASSERTED rather than assumed --
    see `_require_balanced_panel`.
    """
    rows = _require_rows(con, run_id)

    by_strategy: dict[str, list[float]] = {}
    cells: dict[str, set[tuple]] = {}
    for season, slot, strategy, le, ll, points, seed in rows:
        by_strategy.setdefault(strategy, []).append(float(points))
        cells.setdefault(strategy, set()).add(
            (int(season), int(slot), int(seed), float(le), float(ll))
        )
    _require_balanced_panel(cells)

    records = []
    for strategy in sorted(by_strategy):
        values = by_strategy[strategy]
        mean, sd = _mean_sd(values)
        records.append({
            "strategy": strategy,
            "mean_roster_points": mean,
            "sd_roster_points": sd,
            "min_roster_points": min(values),
            "max_roster_points": max(values),
            "n": len(values),
        })

    frame = pl.DataFrame(
        records,
        schema={
            "strategy": pl.Utf8,
            "mean_roster_points": pl.Float64,
            "sd_roster_points": pl.Float64,
            "min_roster_points": pl.Float64,
            "max_roster_points": pl.Float64,
            "n": pl.Int64,
        },
    ).sort("mean_roster_points", descending=True)

    # Explicit deterministic tie-break: highest mean, then lexicographic.
    top = max(rec["mean_roster_points"] for rec in records)
    best = sorted(
        (rec for rec in records if rec["mean_roster_points"] == top),
        key=lambda rec: rec["strategy"],
    )[0]

    return best["strategy"], frame


def baseline_per_slot(
    con: duckdb.DuckDBPyConnection, run_id: str
) -> pl.DataFrame:
    """Decision 1's REAL justification: the same comparison, seat by seat.

    *** THIS IS THE ARGUMENT THAT ACTUALLY CARRIED THE SHIPPED DEFAULT. ***

    On the real sweep the pooled margin between `man_games` and
    `worst_starter` is 27.36 points against a spread of 358.41 -- 0.076x the
    winner's own dispersion, i.e. WELL inside the noise. What separates them is
    consistency across draft position: `man_games` beat `worst_starter` in 11
    of 12 draft slots. You draft from ONE seat, not from the average of twelve,
    so the seat-by-seat picture is the claim being made about the default.

    That claim was computed by hand for the Task 15 report and lived nowhere in
    shipped code, which meant a later task could not reproduce the justification
    for the default it inherited without redoing the arithmetic. It is a
    separate function rather than an extra column on `select_baseline` because
    that signature is published in the plan and consumed elsewhere; a decision
    function and its supporting evidence should not be forced through one
    return type.

    One row per (draft_slot, strategy), pooled over seasons, seeds and lambda
    points -- the same pooling `select_baseline` does, minus the slot axis.
    `is_slot_best` is per SLOT, not global: the count over that column IS the
    "11 of 12" claim, so a flag computed against the pooled maximum would
    quietly change the number that justifies the default.

    Ties within a slot go to the lexicographically first strategy, matching
    `select_baseline`, so the count is reproducible.

    `sd_roster_points` is null, never 0.0, for a slot measured once.
    """
    rows = _require_rows(con, run_id)

    by_cell: dict[tuple[int, str], list[float]] = {}
    for _season, slot, strategy, _le, _ll, points, _seed in rows:
        by_cell.setdefault((int(slot), strategy), []).append(float(points))

    # Per slot, the winning MEAN -- computed before the records are built so
    # `is_slot_best` is decided against the other strategies AT THAT SEAT.
    means = {key: statistics.fmean(vals) for key, vals in by_cell.items()}
    best_at: dict[int, tuple[float, str]] = {}
    for (slot, strategy), mean in means.items():
        current = best_at.get(slot)
        if current is None or (-mean, strategy) < (-current[0], current[1]):
            best_at[slot] = (mean, strategy)

    records = []
    for slot, strategy in sorted(by_cell):
        values = by_cell[(slot, strategy)]
        mean, sd = _mean_sd(values)
        records.append({
            "draft_slot": slot,
            "strategy": strategy,
            "mean_roster_points": mean,
            "sd_roster_points": sd,
            "n": len(values),
            "is_slot_best": best_at[slot][1] == strategy,
        })

    return pl.DataFrame(
        records,
        schema={
            "draft_slot": pl.Int64,
            "strategy": pl.Utf8,
            "mean_roster_points": pl.Float64,
            "sd_roster_points": pl.Float64,
            "n": pl.Int64,
            "is_slot_best": pl.Boolean,
        },
    ).sort(["draft_slot", "mean_roster_points"], descending=[False, True])


def _lambda_means(
    rows: list[tuple],
) -> dict[int, dict[tuple[float, float], float]]:
    """season -> lambda point -> mean roster_points, pooled over slots, seeds
    and strategies.

    Pooled over STRATEGIES deliberately: the lambda question is separable from
    the baseline question -- lambda enters the board at exactly one place
    (`uncertainty.apply_risk`) and is applied identically whichever baseline
    produced the `vor` it adjusts. Fitting lambda inside the winning strategy
    alone would answer it on a quarter of the evidence, and the whole reason
    this guard exists is that four seasons is already thin.
    """
    acc: dict[int, dict[tuple[float, float], list[float]]] = {}
    for season, _slot, _strategy, le, ll, points, _seed in rows:
        acc.setdefault(int(season), {}).setdefault(
            (float(le), float(ll)), []
        ).append(float(points))
    return {
        season: {lam: statistics.fmean(vals) for lam, vals in per_lambda.items()}
        for season, per_lambda in acc.items()
    }


def _folds(
    con: duckdb.DuckDBPyConnection, run_id: str
) -> list[dict]:
    """The rotated out-of-sample folds -- THE ONE PLACE the rotation lives.

    Spec 5.6's mechanism, computed once and consumed by BOTH `evaluate_risk`
    (which reduces it to a ship/no-ship decision) and `risk_detail` (which
    reports it season by season). They shared no code in the first draft and
    that was a live drift hazard, not a style point: a mutation that turned
    the rotation into a pooled fit inside `evaluate_risk` left `risk_detail`
    -- and therefore the test asserting on the rotation -- entirely green.
    MEASURED: `train = list(seasons)` in one copy passed all ten tests. One
    definition means the decision and the evidence for it cannot disagree.

    For each held-out season: fit on the OTHER seasons only (the best mean
    over the training seasons among the non-zero grid points), then score that
    fitted point on the held-out season against lambda=0 there. Ties break
    lexicographically on the lambda pair so a fold's pick is reproducible.

    Returns [] when the sweep has no non-zero lambda point -- there is then
    nothing to validate, which is a decision, not an error. Raises on the
    conditions that would make a fold meaningless: fewer than two seasons, no
    lambda=0 baseline, or a season missing grid points the others have.
    """
    rows = _require_rows(con, run_id)
    per_season = _lambda_means(rows)

    seasons = sorted(per_season)
    if len(seasons) < 2:
        raise ValueError(
            f"the rotated out-of-sample guard needs at least 2 seasons, got"
            f" {seasons!r} -- a fit evaluated on the season it was fit on is"
            f" not out of sample. Sweep every backtest season."
        )

    grid = sorted({lam for per in per_season.values() for lam in per})
    if ZERO_LAMBDA not in grid:
        raise ValueError(
            "the sweep contains no lambda=0:0 point, so there is no baseline"
            " for the guard to beat and 'lambda beat lambda=0' would be"
            " vacuous. Re-run the sweep including `--lambda 0:0`."
        )

    # Every season must carry every grid point, or a fold's mean would be
    # taken over a different set of lambdas than another's and the comparison
    # would be between unlike things. `runner.run` writes densely, so a hole
    # here means a partially-written table -- report it, do not average over it.
    for season in seasons:
        missing = [lam for lam in grid if lam not in per_season[season]]
        if missing:
            raise ValueError(
                f"season {season} is missing lambda point(s) {missing!r} that"
                f" other seasons have -- refusing to compare folds computed"
                f" over different grids."
            )

    candidates = [lam for lam in grid if lam != ZERO_LAMBDA]
    if not candidates:
        return []

    folds = []
    for held_out in seasons:
        # THE ROTATION. The held-out season is excluded from the fit; a lambda
        # scored on a season it was fit on is not out of sample, and with four
        # seasons that leakage is enough on its own to ship a liability.
        train = [s for s in seasons if s != held_out]
        fitted = min(
            candidates,
            key=lambda lam: (
                -statistics.fmean([per_season[s][lam] for s in train]),
                lam,
            ),
        )
        folds.append({
            "held_out_season": held_out,
            "fitted_lambda_early": fitted[0],
            "fitted_lambda_late": fitted[1],
            "train_mean": statistics.fmean([per_season[s][fitted] for s in train]),
            "held_out_fitted": per_season[held_out][fitted],
            "held_out_zero": per_season[held_out][ZERO_LAMBDA],
            "margin": (
                per_season[held_out][fitted] - per_season[held_out][ZERO_LAMBDA]
            ),
        })
    return folds


def evaluate_risk(
    con: duckdb.DuckDBPyConnection, run_id: str, *, r: ScoringRules | None = None
) -> types.RiskProfile:
    """Decision 2: does the lambda risk posture ship at all -- THE GUARD.

    Spec 5.6, non-negotiable: fit lambda on three seasons, evaluate on the
    held-out fourth, ROTATED. For each fold the winning lambda is the one with
    the best mean over the three training seasons; it is then scored on the
    held-out season against lambda=0 on that same season. The fitted lambda
    ships only if it beats lambda=0 out of sample -- strictly, and on the
    aggregate of the folds.

    Returns `RiskProfile(..., enabled=False)` when it does not. That is not a
    failure to compute: it is the decision that the board ships unadjusted,
    and `RiskProfile.lambda_for_round` then returns 0.0 for every round, so a
    disabled profile is algebraically inert rather than merely flagged.

    TWO CONDITIONS, BOTH NECESSARY -- see the comment at the decision itself
    for the measured reason each one exists. The mean out-of-sample margin
    must be positive, AND a strict majority of folds must individually beat
    lambda=0.

    Raises when the sweep contains no lambda=0 point (there is then no
    baseline to beat, so "it beat lambda=0" would be vacuous), and when fewer
    than two seasons were swept (a rotation needs something to hold out).
    """
    folds = _folds(con, run_id)
    if not folds:
        # A sweep of nothing but 0:0 cannot demonstrate lambda's value; the
        # honest answer is the disabled profile, not an invented lambda.
        return _disabled(r)

    margins = [fold["margin"] for fold in folds]
    picks = [
        (fold["fitted_lambda_early"], fold["fitted_lambda_late"]) for fold in folds
    ]

    # TWO CONDITIONS, AND BOTH ARE NECESSARY -- either alone ships a
    # liability, in opposite directions.
    #
    # The MEAN MARGIN is the decision in the units the decision is about
    # (roster points): "over the seasons we did not fit on, would this lambda
    # have helped?". A 3-of-4 majority of one-point wins against a
    # forty-point loss passes a vote and loses points, so a bare majority
    # rule is not enough.
    #
    # The MAJORITY is what stops the opposite failure, and it is the overfit
    # the plan names. With four seasons, one anomalous season can carry the
    # mean on its own: MEASURED on the fixture in
    # test_evaluate_risk_rotates_and_is_not_fooled_by_one_lucky_season, a
    # lambda worth +300 in 2022 and -10 in each of 2023/2024/2025 has a mean
    # out-of-sample margin of +67.5 and would ship on the mean alone -- while
    # losing on three seasons out of four. That is not a risk posture that
    # works, it is one season memorised. A strict majority of folds must win.
    #
    # STRICT inequalities throughout: a lambda that merely TIES lambda=0 has
    # demonstrated nothing, and the whole premise of the guard is that an
    # undemonstrated tuning parameter is a liability.
    mean_margin = statistics.fmean(margins)
    folds_won = sum(1 for m in margins if m > 0.0)
    if mean_margin <= 0.0 or folds_won * 2 <= len(margins):
        return _disabled(r)

    # It shipped. Which lambda? The one the folds most often chose -- the
    # fitted point is a property of the fit, so crowning the point with the
    # best FULL-SAMPLE mean here would ship a number the rotation never
    # validated. Ties break on the pair, deterministically.
    tally: dict[tuple[float, float], int] = {}
    for lam in picks:
        tally[lam] = tally.get(lam, 0) + 1
    chosen = sorted(tally, key=lambda lam: (-tally[lam], lam))[0]

    return types.RiskProfile(
        lambda_early=chosen[0],
        lambda_late=chosen[1],
        rounds=_rounds(r),
        enabled=True,
    )


def _rounds(r: ScoringRules | None) -> int:
    """Draft length, needed by `RiskProfile` to interpolate lambda by round.

    DERIVED from league.toml, never a literal. `lambda_for_round` walks round
    1 to `rounds`, so a wrong value here silently rescales the whole lambda
    ramp -- an early-round lambda applied over 15 rounds is a different
    posture than the same number over 12, and nothing downstream would flag
    it. `draft_pool_size() // teams` is the SAME expression
    `cli.backtest_run` uses to build the profiles the sweep ran with, so the
    profile this module returns is interpolated over exactly the draft the
    sweep measured.

    It matters even when `enabled` is False: `league.toml` records the number
    and `RiskProfile` is frozen, so a later reader of the recorded profile
    must find a real draft length rather than a placeholder.

    `r` is optional ONLY so the plan's published signature
    `evaluate_risk(con, run_id)` stays exactly as specified; when it is
    omitted the rules are loaded from the ambient `league.toml`, which is a
    PATH default, never a valuation one.
    """
    if r is None:
        r = load_rules(load_config().league_toml)
    return r.draft_pool_size() // r.teams


def _disabled(r: ScoringRules | None) -> types.RiskProfile:
    """The ship-lambda=0 outcome, as a real recorded decision.

    lambda_early / lambda_late are 0.0 AND `enabled` is False -- belt and
    braces, so a consumer that ignores the flag still gets an inert profile
    rather than a live lambda it was never meant to apply.
    """
    return types.RiskProfile(
        lambda_early=0.0, lambda_late=0.0, rounds=_rounds(r), enabled=False
    )


def risk_verdict(
    con: duckdb.DuckDBPyConnection, run_id: str, *, r: ScoringRules | None = None
) -> str:
    """WHY lambda ended up where it did: "accepted", "rejected" or
    "inapplicable".

    `evaluate_risk` returns a `RiskProfile`, and `RiskProfile` is frozen in
    `types.py` so it cannot carry a reason. But `enabled=False` conflates two
    completely different findings, and this task exists to tell them apart:

    "rejected"      lambda genuinely moved the rosters and genuinely lost out
                    of sample. That is a measurement of risk posture.

    "inapplicable"  lambda moved NOTHING -- every grid point scored
                    identically, so the parameter was never actually applied
                    and the sweep measured nothing about it. That is a finding
                    about the DATA, not about risk posture.

    The second is what run d9df2bc58872 hit, and the cause is the same
    single-source limitation that makes exit criterion 3 unanswerable:
    `projection_ensemble.stddev` is NULL on every 2022-2025 row (one source
    cannot disagree with itself), `board.build` carries the null into
    `dispersion`, and `adjusted_vor = vor + lambda(round) * dispersion` is
    therefore `vor` at every lambda. MEASURED: identical means to fourteen
    significant figures across all seven grid points, and lambda changed the
    score in 0 of 432 cells.

    Reporting that as "lambda did not beat lambda=0" would be true in the
    letter and badly misleading in substance -- it would read as evidence
    against risk posture when it is no evidence either way. The distinction
    is drawn from the ROSTER POINTS rather than from `dispersion` on purpose:
    it catches any reason lambda failed to bite, including ones nobody has
    thought of yet, rather than only the one diagnosed today.
    """
    rows = _require_rows(con, run_id)

    # Per (season, slot, seed, strategy) cell, did ANY lambda point produce a
    # different score? Comparing whole cells rather than pooled means is what
    # makes this robust: two grid points could coincidentally share a mean
    # while differing player by player, and that would still be a lambda that
    # bit.
    cells: dict[tuple, set[float]] = {}
    for season, slot, strategy, le, ll, points, seed in rows:
        cells.setdefault((season, slot, strategy, seed), set()).add(float(points))
    if all(len(scores) == 1 for scores in cells.values()):
        return "inapplicable"

    return "accepted" if evaluate_risk(con, run_id, r=r).enabled else "rejected"


def risk_detail(
    con: duckdb.DuckDBPyConnection, run_id: str
) -> pl.DataFrame:
    """The fold-by-fold working behind `evaluate_risk`, for the report.

    Not one of the plan's three signatures, and deliberately separate from
    `evaluate_risk`: the decision returns a `RiskProfile` (frozen in
    `types.py`, which cannot grow a diagnostics field), but a reviewer must be
    able to challenge the decision season by season rather than take one
    boolean on faith.

    It shares `_folds` with the decision, so what it prints is BY CONSTRUCTION
    the arithmetic the decision was made from -- see `_folds` for why that is
    a correctness property and not tidiness.
    """
    return pl.DataFrame(
        _folds(con, run_id),
        schema={
            "held_out_season": pl.Int64,
            "fitted_lambda_early": pl.Float64,
            "fitted_lambda_late": pl.Float64,
            "train_mean": pl.Float64,
            "held_out_fitted": pl.Float64,
            "held_out_zero": pl.Float64,
            "margin": pl.Float64,
        },
    )


def ensemble_vs_single_source(
    con: duckdb.DuckDBPyConnection, run_id: str
) -> pl.DataFrame:
    """Decision 3: does the multi-source ensemble beat the best single source?

    *** READ THIS BEFORE CHANGING ANYTHING HERE ***

    On the seasons this project can backtest, THE QUESTION IS NOT ANSWERABLE,
    and that is the finding -- not a bug and not a computation that failed.
    FantasyPros is the only source with historical projections; Sleeper and
    ESPN publish only the current season. So every backtest season has
    `source_count = 1`, which means the "ensemble" on those seasons IS
    FantasyPros, byte for byte. Comparing them would compare a thing to
    itself, and any margin it reported would be an artifact.

    Only 2026 carries three sources, and 2026 has no actuals to score
    against, so it cannot be backtested at all.

    Therefore this returns a frame that REPORTS the limitation rather than
    fabricating a per-source comparison or -- worse -- returning an empty
    frame that reads like a real negative result. One row per season with
    projections, naming the sources present, their count, whether the season
    has actuals, and an explicit `comparable` flag with the reason.

    `run_id` is still validated against `backtest_results` (fail closed on a
    bogus run) even though the per-source evidence comes from
    `player_projections` -- the answer is about the seasons a sweep COULD
    have covered, so a caller passing a run that does not exist must find
    out, not receive a plausible frame.
    """
    _require_rows(con, run_id)

    rows = con.execute(
        "SELECT season, source, count(*) FROM player_projections"
        " GROUP BY season, source ORDER BY season, source"
    ).fetchall()
    if not rows:
        raise ValueError(
            "player_projections is empty -- cannot report which sources exist"
            " per season. Run `ffdraft projections pull`."
        )

    with_actuals = {
        int(row[0])
        for row in con.execute(
            "SELECT DISTINCT season FROM historical_stats"
        ).fetchall()
    }

    per_season: dict[int, list[tuple[str, int]]] = {}
    for season, source, n in rows:
        per_season.setdefault(int(season), []).append((source, int(n)))

    records = []
    for season in sorted(per_season):
        sources = sorted(name for name, _ in per_season[season])
        has_actuals = season in with_actuals
        # BOTH conditions are required, and for different reasons: one source
        # means the ensemble is that source (nothing to compare), no actuals
        # means there is nothing to score either arm of the comparison
        # against.
        comparable = len(sources) > 1 and has_actuals
        if len(sources) <= 1:
            reason = (
                f"only {sources[0]!r} has projections for {season}; the"
                f" ensemble IS that source, so there is no comparison to make"
            )
        elif not has_actuals:
            reason = (
                f"{len(sources)} sources, but season {season} has no"
                f" historical_stats to score a comparison against"
            )
        else:
            reason = f"{len(sources)} sources and actuals present"
        records.append({
            "season": season,
            "sources": ", ".join(sources),
            "source_count": len(sources),
            "projection_rows": sum(n for _, n in per_season[season]),
            "has_actuals": has_actuals,
            "comparable": comparable,
            "reason": reason,
        })

    return pl.DataFrame(
        records,
        schema={
            "season": pl.Int64,
            "sources": pl.Utf8,
            "source_count": pl.Int64,
            "projection_rows": pl.Int64,
            "has_actuals": pl.Boolean,
            "comparable": pl.Boolean,
            "reason": pl.Utf8,
        },
    )
