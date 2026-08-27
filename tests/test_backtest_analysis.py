"""Task 15: the three decisions, read off `backtest_results`.

This module is NOT a valuation test. Every number it asserts on is a synthetic
`backtest_results` row inserted directly, so the expected winner is
unambiguous by construction and no board is ever built. What is under test is
the DECISION LOGIC -- which strategy is crowned, whether lambda survives its
out-of-sample guard, and what the ensemble question can honestly report.

Five of these tests are the plan's own, completed against the real signature.
None may be deleted.

THE GUARD IS MUTATION-TESTED, NOT ASSERTED. `evaluate_risk` is the one piece
of this phase that can quietly ship a liability: a guard that structurally
cannot say "disabled" looks exactly like a guard that examined the data and
approved it. So there are two symmetric tests -- one result set where lambda
genuinely wins out of sample and one where it does not -- and they must
disagree. This phase already shipped one guard that was algebraically
incapable of failing (0 losses in 300 trials); that is the failure mode these
two tests exist to make impossible.

NO NETWORK. Nothing here pulls, builds a board, or reads the repo database.
"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft.backtest import analysis
from ffdraft.data import db
from ffdraft.scoring import rules
from ffdraft.engine import types


RESULT_COLUMNS = (
    "run_id",
    "season",
    "draft_slot",
    "strategy",
    "lambda_early",
    "lambda_late",
    "roster_points",
    "seed",
    "ran_at",
)

SEASONS = (2022, 2023, 2024, 2025)
RAN_AT = datetime(2026, 8, 26, tzinfo=timezone.utc)

#: The base id every test writes under. Rows land at `{RUN}-s{seed}`, exactly
#: as `runner.run` writes them, so every test exercises the PREFIX scheme --
#: an analysis function that queried `run_id = ?` would read zero rows here
#: and, if it did not fail closed, report a confident answer about nothing.
RUN = "task15test"


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def _bulk_insert(con, rows):
    """ONE INSERT ... SELECT read_parquet(), never `con.executemany`.

    Same measurement as `runner._write_results`: DuckDB probes for pandas on
    every execute() and pandas is not installed -- 649x slower at 4,080 rows.
    Dtypes are INFERRED; declaring `ran_at` as pl.Datetime("us") silently
    drops the timezone.
    """
    if not rows:
        return
    frame = pl.DataFrame(rows, schema=list(RESULT_COLUMNS), orient="row")
    handle, tmp_path = tempfile.mkstemp(suffix=".parquet", prefix="ffdraft_t15_")
    os.close(handle)
    try:
        frame.write_parquet(tmp_path)
        cols = ", ".join(RESULT_COLUMNS)
        con.execute(
            f"INSERT INTO backtest_results ({cols})"
            f" SELECT {cols} FROM read_parquet(?)",
            [tmp_path],
        )
    finally:
        os.unlink(tmp_path)


def _rows(points_for, *, seasons=SEASONS, strategies=("worst_starter",),
          lambdas=((0.0, 0.0),), slots=range(1, 13), seeds=(1,), run=RUN):
    """Build a full `backtest_results` block from a scalar-valued callback.

    `points_for(season, strategy, lam, slot, seed) -> float`. Everything is
    dense: a missing cell in a backtest table is a strategy that did not run,
    which is not the same as one that scored badly, so the fixtures never
    leave holes.
    """
    out = []
    for season in seasons:
        for strategy in strategies:
            for lam in lambdas:
                for slot in slots:
                    for seed in seeds:
                        out.append([
                            f"{run}-s{seed}", int(season), int(slot), strategy,
                            float(lam[0]), float(lam[1]),
                            float(points_for(season, strategy, lam, slot, seed)),
                            int(seed), RAN_AT,
                        ])
    return out


# --------------------------------------------------------------------------
# The plan's five named tests, completed against the real signature.
# --------------------------------------------------------------------------


def test_risk_is_disabled_when_the_fit_does_not_beat_lambda_zero(cfg, con):
    """The ship-lambda=0 guard. With four seasons this fit can overfit, and an
    unvalidated tuning parameter is a liability, not a feature."""
    # Non-zero lambda is uniformly WORSE than lambda=0 in every season, so no
    # rotation of the fit can find a held-out season where it wins.
    def points(season, strategy, lam, slot, seed):
        return 100.0 if lam == (0.0, 0.0) else 90.0

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0), (-2.0, 2.0))))

    profile = analysis.evaluate_risk(con, RUN)

    assert isinstance(profile, types.RiskProfile)
    assert profile.enabled is False
    # A disabled profile must be algebraically inert, not merely flagged.
    assert profile.lambda_for_round(1) == 0.0
    assert profile.lambda_for_round(profile.rounds) == 0.0
    # Belt AND braces: the lambdas themselves are zero too, so a consumer that
    # reads the numbers while ignoring `enabled` still gets no adjustment
    # rather than a live lambda the backtest explicitly refused to ship.
    assert (profile.lambda_early, profile.lambda_late) == (0.0, 0.0)
    # And `rounds` is usable, not 0 -- `lambda_for_round` divides by
    # `rounds - 1`, so a zero here would be a latent crash in a profile that
    # is meant to be the safe outcome.
    assert profile.rounds > 1


def test_risk_is_enabled_when_it_beats_lambda_zero_out_of_sample(cfg, con):
    """The same guard, driven the other way. Two tests that cannot both pass
    unless `evaluate_risk` actually reads the data."""
    # (-1, 1) is uniformly BEST in every season, so whichever three seasons
    # are used to fit it, it also wins the held-out fourth.
    def points(season, strategy, lam, slot, seed):
        return {(0.0, 0.0): 100.0, (-1.0, 1.0): 120.0, (-2.0, 2.0): 95.0}[lam]

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0), (-2.0, 2.0))))

    profile = analysis.evaluate_risk(con, RUN)

    assert profile.enabled is True
    assert (profile.lambda_early, profile.lambda_late) == (-1.0, 1.0)
    assert profile.lambda_for_round(1) == pytest.approx(-1.0)


def test_select_baseline_picks_the_highest_mean_roster_points(cfg, con):
    """The baseline decision. `man_games` is built to win on the mean."""
    means = {"worst_starter": 100.0, "man_games": 130.0, "adp_cutoff": 110.0}

    def points(season, strategy, lam, slot, seed):
        return means[strategy]

    _bulk_insert(con, _rows(points, strategies=tuple(means)))

    winner, frame = analysis.select_baseline(con, RUN)

    assert winner == "man_games"
    assert isinstance(frame, pl.DataFrame)
    assert set(frame["strategy"]) == set(means)
    got = dict(zip(frame["strategy"], frame["mean_roster_points"]))
    assert got == pytest.approx(means)


def test_baseline_selection_reports_spread_not_just_the_mean(cfg, con):
    """A strategy that wins on average but is wildly variable across draft
    slots is not obviously better."""
    # Same mean (100) for both, wildly different spread across draft slots:
    # `steady` is flat, `swingy` alternates +-50.
    def points(season, strategy, lam, slot, seed):
        if strategy == "worst_starter":
            return 100.0
        return 150.0 if slot % 2 else 50.0

    _bulk_insert(con, _rows(points, strategies=("worst_starter", "man_games")))

    _winner, frame = analysis.select_baseline(con, RUN)

    assert "sd_roster_points" in frame.columns, (
        "the frame must report spread, not just the mean"
    )
    spread = dict(zip(frame["strategy"], frame["sd_roster_points"]))
    assert spread["worst_starter"] == pytest.approx(0.0)
    assert spread["man_games"] > 40.0
    # And the mean alone genuinely cannot separate them -- which is the point.
    means = dict(zip(frame["strategy"], frame["mean_roster_points"]))
    assert means["worst_starter"] == pytest.approx(means["man_games"])


def test_ensemble_vs_single_source_reports_every_source(cfg, con):
    """Parent spec open question 3. A negative result changes the design and
    must be reportable, not swallowed."""
    _bulk_insert(con, _rows(lambda *a: 100.0))
    # Two seasons of projections: one single-source, one multi-source. The
    # frame must name BOTH, and must say which can be compared.
    con.execute(
        "INSERT INTO player_projections"
        " (player_uid, source, season, as_of, stat, value)"
        " VALUES ('p1','fantasypros',2022,?, 'pass_yds', 1.0),"
        "        ('p1','fantasypros',2026,?, 'pass_yds', 1.0),"
        "        ('p1','sleeper',2026,?, 'pass_yds', 1.0),"
        "        ('p1','espn',2026,?, 'pass_yds', 1.0)",
        [RAN_AT] * 4,
    )
    # BOTH seasons get actuals, so the only thing separating them in the
    # result is the source count -- otherwise 2026 would come back
    # non-comparable for the wrong reason and the test would pass on a
    # coincidence.
    con.execute(
        "INSERT INTO historical_stats (player_uid, season, week, stat, value)"
        " VALUES ('p1',2022,1,'pass_yds',1.0), ('p1',2026,1,'pass_yds',1.0)"
    )

    frame = analysis.ensemble_vs_single_source(con, RUN)

    assert isinstance(frame, pl.DataFrame)
    assert set(frame["season"]) == {2022, 2026}
    counts = dict(zip(frame["season"], frame["source_count"]))
    assert counts[2022] == 1
    assert counts[2026] == 3
    # Every source is NAMED, not just counted -- "which sources exist per
    # season" is the finding, and a bare count cannot carry it.
    sources = dict(zip(frame["season"], frame["sources"]))
    assert "fantasypros" in sources[2022]
    for name in ("fantasypros", "sleeper", "espn"):
        assert name in sources[2026]
    # And the frame must state, per season, whether the comparison is
    # possible at all -- a single-source season's "ensemble" IS that source.
    comparable = dict(zip(frame["season"], frame["comparable"]))
    assert comparable[2022] is False
    assert comparable[2026] is True


# --------------------------------------------------------------------------
# Beyond the plan: fail-closed behaviour and the guard's mutation surface.
# --------------------------------------------------------------------------


def test_every_analysis_function_raises_on_a_run_id_that_matches_nothing(cfg, con):
    """Fail closed. An unknown run_id must RAISE, never return an
    empty-but-valid-looking frame -- an empty result here would read exactly
    like a real negative finding, which is the one thing this task must not
    manufacture."""
    _bulk_insert(con, _rows(lambda *a: 100.0))

    for fn in (analysis.select_baseline, analysis.evaluate_risk,
               analysis.ensemble_vs_single_source):
        with pytest.raises(ValueError, match="no backtest_results"):
            fn(con, "nosuchrun")


def test_evaluate_risk_requires_the_lambda_zero_baseline_to_be_present(cfg, con):
    """The guard compares against lambda=0. A sweep that never ran 0:0 has no
    baseline to beat, so "it beat lambda=0" would be vacuous -- raise instead
    of crowning the best of the non-zero points."""
    _bulk_insert(con, _rows(lambda *a: 100.0, lambdas=((-1.0, 1.0), (-2.0, 2.0))))

    with pytest.raises(ValueError, match="0:0|lambda=0|zero"):
        analysis.evaluate_risk(con, RUN)


def test_evaluate_risk_rotates_and_is_not_fooled_by_one_lucky_season(cfg, con):
    """The rotation is the whole guard. A lambda that wins hugely in ONE
    season and loses in the other three must NOT ship: on each of the three
    folds that hold out a losing season, the fit either does not pick it or
    picks it and loses out of sample.

    Without rotation -- i.e. fitting and evaluating on the same four seasons
    -- the pooled mean of (+300, -10, -10, -10) beats lambda=0 and this
    liability ships. That is precisely the overfit the plan names."""
    def points(season, strategy, lam, slot, seed):
        if lam == (0.0, 0.0):
            return 100.0
        return 400.0 if season == 2022 else 90.0

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0))))

    profile = analysis.evaluate_risk(con, RUN)

    assert profile.enabled is False, (
        "a lambda carried entirely by one season must not survive rotation"
    )


def test_select_baseline_pools_every_seed_and_slot_rather_than_one_draw(cfg, con):
    """A single (slot, seed) draw is noise. `worst_starter` is built to win
    that one cell decisively while losing the pooled mean, so a function that
    read one draw -- or that grouped by seed and took the first -- crowns the
    wrong strategy."""
    def points(season, strategy, lam, slot, seed):
        if strategy == "worst_starter":
            return 1000.0 if (slot, seed) == (1, 1) else 50.0
        return 100.0

    _bulk_insert(
        con,
        _rows(points, strategies=("worst_starter", "man_games"), seeds=(1, 2, 3)),
    )

    winner, frame = analysis.select_baseline(con, RUN)

    assert winner == "man_games"
    n = dict(zip(frame["strategy"], frame["n"]))
    # 4 seasons x 12 slots x 3 seeds x 1 lambda point.
    assert n["man_games"] == 144


def test_the_fit_is_rotated_out_of_sample_and_never_sees_its_held_out_season(cfg, con):
    """The rotation itself, pinned directly -- spec 5.6's actual mechanism.

    The two symmetric enable/disable tests above both pass under a POOLED fit
    (fit on all four seasons, evaluate on each), which is the leakage the spec
    forbids: a lambda evaluated on a season it was fit on is not out of sample.
    MEASURED -- replacing `train = [s for s in seasons if s != held_out]` with
    `train = list(seasons)` leaves all nine other tests in this module green.
    So this test exists to make that mutation fail.

    The fixture puts a lambda's entire edge in ONE season: `(-1, 1)` scores 300
    in 2022 and 90 elsewhere, while `(-2, 2)` scores a flat 110. Fitting
    WITHOUT the held-out season, the 2022 fold trains on 2023-25 where
    `(-1, 1)` is the worse point, so it correctly picks `(-2, 2)` and the 2022
    margin is +10. A pooled fit keeps 2022 in the training set, picks
    `(-1, 1)`, and then scores it ON 2022 for a margin of +200 -- twenty times
    larger, and entirely self-graded.

    Asserting on the margin rather than on `enabled` is deliberate: the mean
    out-of-sample margin is what the decision is computed from, so pinning it
    pins the leakage at the point where it would change the answer. On this
    fixture the rotated mean margin is -5.00 and the pooled one is +42.50 --
    opposite signs.
    """
    def points(season, strategy, lam, slot, seed):
        if lam == (0.0, 0.0):
            return 100.0
        if lam == (-1.0, 1.0):
            return 300.0 if season == 2022 else 90.0
        return 110.0

    _bulk_insert(
        con,
        _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0), (-2.0, 2.0))),
    )

    detail = analysis.risk_detail(con, RUN)
    row = detail.filter(pl.col("held_out_season") == 2022).to_dicts()[0]

    # The 2022 fold trained on 2023-25 only, so it must NOT have picked the
    # lambda whose entire value is the 2022 season it was told to hold out.
    assert (row["fitted_lambda_early"], row["fitted_lambda_late"]) == (-2.0, 2.0)
    assert row["margin"] == pytest.approx(10.0)

    # And the decision that margin feeds must come out negative overall.
    assert analysis.evaluate_risk(con, RUN).enabled is False


def test_a_majority_of_tiny_wins_does_not_outvote_one_large_loss(cfg, con):
    """The mean-margin half of the guard, pinned on its own.

    A lambda can win three folds by a point each and lose the fourth by forty.
    A bare majority rule ships it; the roster that actually results is forty
    points worse over four seasons. So the mean out-of-sample margin must ALSO
    be positive, and this fixture is built so the two conditions disagree:
    folds_won is 3 of 4 while the mean margin is -9.25.

    MEASURED -- dropping the `mean_margin <= 0.0` term leaves every other test
    in this module green, which is why this one exists.
    """
    def points(season, strategy, lam, slot, seed):
        if lam == (0.0, 0.0):
            return 100.0
        # Wins 2023/2024/2025 by 1, loses 2022 by 40.
        return 60.0 if season == 2022 else 101.0

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0))))

    detail = analysis.risk_detail(con, RUN)
    margins = list(detail["margin"])
    assert sum(1 for m in margins if m > 0) == 3, "three folds must genuinely win"
    assert sum(margins) / len(margins) < 0.0, "yet the mean must be negative"

    assert analysis.evaluate_risk(con, RUN).enabled is False


def test_a_fold_that_merely_ties_lambda_zero_is_not_a_fold_it_won(cfg, con):
    """`> 0`, never `>= 0`. A lambda that exactly matches lambda=0 on a season
    has demonstrated nothing there -- it is the identity by another name -- and
    counting the tie as a win is what lets an inert parameter reach a majority.

    Here the lambda ties in 2022 and 2023 and wins 2024 and 2025 by a point.
    Under a strict rule that is 2 of 4, not a strict majority, so it does not
    ship. Under `>= 0` it counts 4 of 4 and ships a parameter that moved
    nothing on half the evidence.

    MEASURED -- relaxing the comparison to `>= 0.0` leaves every other test in
    this module green.
    """
    def points(season, strategy, lam, slot, seed):
        if lam == (0.0, 0.0):
            return 100.0
        return 100.0 if season in (2022, 2023) else 101.0

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0))))

    margins = list(analysis.risk_detail(con, RUN)["margin"])
    assert sorted(margins) == pytest.approx([0.0, 0.0, 1.0, 1.0])
    # The mean margin is +0.5, i.e. POSITIVE -- so only the strict-majority
    # rule can reject this, and only if a tie is not counted as a win.
    assert sum(margins) / len(margins) > 0.0

    assert analysis.evaluate_risk(con, RUN).enabled is False


def test_the_profile_rounds_are_derived_from_league_toml_not_hardcoded(cfg, con):
    """`rounds` scales the whole lambda ramp, so it must come from the league.

    `RiskProfile.lambda_for_round` interpolates from `lambda_early` at round 1
    to `lambda_late` at round `rounds`. Hardcode that number and every lambda
    in between is applied at the wrong strength -- silently, because the
    endpoints still look right. It must equal `draft_pool_size() // teams`,
    the same expression `cli.backtest_run` used to build the profiles the
    sweep ran with, so the returned profile is interpolated over exactly the
    draft that was measured.

    Checked on BOTH branches, because the disabled profile is the one written
    into league.toml when the guard rejects lambda -- a placeholder `rounds`
    would be recorded there and read back by a later caller.
    """
    r = rules.load_rules("league.toml")
    expected = r.draft_pool_size() // r.teams

    def wins(season, strategy, lam, slot, seed):
        return 100.0 if lam == (0.0, 0.0) else 120.0

    def loses(season, strategy, lam, slot, seed):
        return 100.0 if lam == (0.0, 0.0) else 90.0

    _bulk_insert(con, _rows(wins, lambdas=((0.0, 0.0), (-1.0, 1.0))))
    enabled = analysis.evaluate_risk(con, RUN, r=r)
    assert enabled.enabled is True
    assert enabled.rounds == expected

    con.execute("DELETE FROM backtest_results")
    _bulk_insert(con, _rows(loses, lambdas=((0.0, 0.0), (-1.0, 1.0))))
    disabled = analysis.evaluate_risk(con, RUN, r=r)
    assert disabled.enabled is False
    assert disabled.rounds == expected

    # And it is a real interpolation over that many rounds, not two endpoints.
    assert enabled.lambda_for_round(1) == pytest.approx(-1.0)
    assert enabled.lambda_for_round(expected) == pytest.approx(1.0)
    assert enabled.lambda_for_round((1 + expected) // 2) == pytest.approx(
        -1.0 + 2.0 * (((1 + expected) // 2) - 1) / (expected - 1)
    )


def test_a_lambda_that_moved_nothing_at_all_is_reported_as_inapplicable(cfg, con):
    """The failure this sweep actually hit, and it must not be mistaken for a
    measurement.

    On all four backtest seasons `projection_ensemble.stddev` is NULL for
    every row -- correctly, because those seasons have a single source and
    one source cannot disagree with itself. `board.build` carries that null
    through to `dispersion`, and `adjusted_vor = vor + lambda(round) *
    dispersion` therefore equals `vor` at EVERY lambda. MEASURED on run
    d9df2bc58872: the mean roster points at 0:0, -0.5:0.5, -1:1, -2:2,
    -0.5:0, 0:0.5 and 0.5:-0.5 are identical to fourteen significant figures
    (1834.2429), and lambda changed the score in 0 of 432 cells.

    Both outcomes disable lambda, so `enabled` alone cannot tell them apart --
    but the REASONS are completely different and lead to different next
    steps. "We measured lambda and it did not help" is a finding about risk
    posture. "Lambda was never applied" is a finding about the DATA, and
    says nothing whatever about whether risk posture helps. Reporting the
    second as the first would be exactly the plausible-looking wrong number
    this phase keeps producing.

    So `risk_verdict` must distinguish them, and the CLI must print the
    distinction.
    """
    # Every lambda point scores IDENTICALLY -- the signature of an inert
    # parameter, not of one that was tried and lost.
    def points(season, strategy, lam, slot, seed):
        return 100.0 + season + slot

    _bulk_insert(
        con,
        _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0), (-2.0, 2.0))),
    )

    profile = analysis.evaluate_risk(con, RUN)
    assert profile.enabled is False

    verdict = analysis.risk_verdict(con, RUN)
    assert verdict == "inapplicable", (
        "a lambda grid that moved no score at all was never applied; calling"
        " that 'it did not beat lambda=0' misreports a data limitation as a"
        " measurement"
    )


def test_a_lambda_that_was_applied_and_lost_is_reported_as_measured(cfg, con):
    """The other side of the same distinction. Here lambda genuinely moved the
    scores and genuinely lost, which IS a measurement of risk posture."""
    def points(season, strategy, lam, slot, seed):
        return 100.0 if lam == (0.0, 0.0) else 90.0

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0))))

    assert analysis.evaluate_risk(con, RUN).enabled is False
    assert analysis.risk_verdict(con, RUN) == "rejected"


def test_a_lambda_that_was_applied_and_won_is_reported_as_accepted(cfg, con):
    def points(season, strategy, lam, slot, seed):
        return 100.0 if lam == (0.0, 0.0) else 120.0

    _bulk_insert(con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0))))

    assert analysis.evaluate_risk(con, RUN).enabled is True
    assert analysis.risk_verdict(con, RUN) == "accepted"


# --------------------------------------------------------------------------
# Review fixes: the guards and statistics that were unpinned.
#
# Every test below exists because a specific mutation of shipped code left the
# whole module green. The mutation is named in each docstring, and each was
# applied, run RED, and restored. A guard that cannot fail is worse than no
# guard -- this project has shipped nine defects past a green suite.
# --------------------------------------------------------------------------


def test_select_baseline_refuses_strategies_measured_over_different_cells(cfg, con):
    """I-1: the unbalanced-panel guard, which `select_baseline` did not have.

    `_folds` already refuses to compare folds computed over different lambda
    grids. `select_baseline` pooled whatever rows existed per strategy with no
    equivalent check, and the string it returns is transcribed into
    league.toml as the project default.

    MEASURED before the fix: 'aaa' over 48 cells at 100.0 and 'zzz' over ONE
    cell at 200.0 returned winner='zzz' -- a strategy crowned on n=1 over one
    measured on n=48, with nothing in the frame flagging it. Pooling compares
    like with like only if the panel IS balanced, so the balance must be
    asserted rather than assumed.
    """
    dense = _rows(lambda *a: 100.0, strategies=("aaa",), seasons=(2022,))
    # `zzz` is measured in exactly ONE cell, and wins it hugely.
    sparse = [
        [f"{RUN}-s1", 2022, 1, "zzz", 0.0, 0.0, 200.0, 1, RAN_AT],
    ]
    _bulk_insert(con, dense + sparse)

    with pytest.raises(ValueError, match="different|same|cell|unbalanced"):
        analysis.select_baseline(con, RUN)


def test_select_baseline_refuses_a_panel_with_the_same_n_but_different_cells(cfg, con):
    """The same guard, against the case an `n`-only check would miss.

    Two strategies can carry the SAME number of rows while having been measured
    on different seats: `aaa` on slots 1-6 and `zzz` on slots 7-12 both give
    n=24, and pooling them compares an average over the front of the draft
    against an average over the back. Equal counts are not a balanced panel, so
    the guard compares the CELL KEYS, not the totals.
    """
    def points(season, strategy, lam, slot, seed):
        return 100.0

    front = _rows(points, strategies=("aaa",), slots=range(1, 7))
    back = _rows(points, strategies=("zzz",), slots=range(7, 13))
    _bulk_insert(con, front + back)

    with pytest.raises(ValueError, match="different|same|cell|unbalanced"):
        analysis.select_baseline(con, RUN)


def test_select_baseline_reports_a_balanced_panel_normally(cfg, con):
    """The other side of I-1's guard: a balanced panel must still work.

    A guard that rejects everything is not a guard, it is an outage. The real
    sweep has all three strategies at n=1008 and must be unaffected, so this
    pins that the balanced case passes through.
    """
    means = {"worst_starter": 100.0, "man_games": 130.0}

    def points(season, strategy, lam, slot, seed):
        return means[strategy]

    _bulk_insert(con, _rows(points, strategies=tuple(means)))

    winner, frame = analysis.select_baseline(con, RUN)
    assert winner == "man_games"
    assert set(frame["n"]) == {48}


def test_select_baseline_ranks_on_the_mean_not_the_median(cfg, con):
    """I-2: the plan's named "highest MEAN" test did not pin the mean.

    MEASURED: mutating `statistics.fmean` -> `statistics.median` in `_mean_sd`
    left all 16 tests green, because every baseline fixture used
    constant-per-strategy or symmetric values, so mean and median coincided by
    construction. A test named for a statistic that any other statistic also
    passes has not pinned it.

    Here `man_games` is deliberately SKEWED: 11 of 12 slots score 100 and one
    scores 460, giving mean 130 and median 100. `worst_starter` is a flat 110,
    so mean and median DISAGREE about the winner -- mean says `man_games`
    (130 > 110), median says `worst_starter` (110 > 100).
    """
    def points(season, strategy, lam, slot, seed):
        if strategy == "worst_starter":
            return 110.0
        return 460.0 if slot == 12 else 100.0

    _bulk_insert(con, _rows(points, strategies=("worst_starter", "man_games")))

    winner, frame = analysis.select_baseline(con, RUN)

    got = dict(zip(frame["strategy"], frame["mean_roster_points"]))
    assert got["man_games"] == pytest.approx(130.0), "the MEAN, not the median"
    assert got["worst_starter"] == pytest.approx(110.0)
    # The median of man_games is 100.0, i.e. it would LOSE under a median.
    assert winner == "man_games"


def test_select_baseline_reports_the_true_min_and_max_not_swapped(cfg, con):
    """M-7: `min`/`max` were never asserted -- swapping them survived.

    MEASURED: exchanging `min(values)` and `max(values)` in `select_baseline`
    left every test green. The CLI prints both columns beside the mean, and a
    reversed range reads as a strategy whose worst draft beat its best.
    """
    def points(season, strategy, lam, slot, seed):
        return 50.0 + slot  # 51 .. 62

    _bulk_insert(con, _rows(points))

    _winner, frame = analysis.select_baseline(con, RUN)
    row = frame.to_dicts()[0]
    assert row["min_roster_points"] == pytest.approx(51.0)
    assert row["max_roster_points"] == pytest.approx(62.0)
    assert row["min_roster_points"] < row["max_roster_points"]


def test_the_sd_of_a_single_observation_is_null_never_zero(cfg, con):
    """M-6: the project's headline invariant, unpinned.

    MEASURED: `sd = ... if len(values) > 1 else 0.0` survived every test. A
    fabricated 0.0 reads as "perfectly consistent" for a strategy measured
    once, and the CLI prints it as `sd 0.00` beside genuinely-measured spreads.

    Pinned on `_mean_sd` directly rather than through `select_baseline`,
    because the balanced-panel guard added for I-1 makes a single-observation
    strategy unreachable through that path -- which is itself correct.
    """
    mean, sd = analysis._mean_sd([100.0])
    assert mean == pytest.approx(100.0)
    assert sd is None, "null is not zero -- one observation has NO spread"

    mean, sd = analysis._mean_sd([100.0, 120.0])
    assert mean == pytest.approx(110.0)
    assert sd is not None and sd > 0.0


def test_folds_raise_when_a_season_is_missing_a_lambda_point(cfg, con):
    """M-4a: the ragged-grid guard was unpinned.

    MEASURED: `missing = [lam for lam in grid if lam not in per_season[season]]`
    -> `missing = []` survived every test. If one season lacks a grid point the
    others have, that fold's mean is taken over a different set of lambdas than
    another's, and the rotation then compares unlike things while looking
    entirely healthy.
    """
    _bulk_insert(con, _rows(lambda *a: 100.0, lambdas=((0.0, 0.0), (-1.0, 1.0))))
    # 2022 alone gets a third grid point nobody else has.
    _bulk_insert(
        con,
        _rows(lambda *a: 100.0, seasons=(2022,), lambdas=((-2.0, 2.0),)),
    )

    with pytest.raises(ValueError, match="missing lambda point"):
        analysis.evaluate_risk(con, RUN)
    with pytest.raises(ValueError, match="missing lambda point"):
        analysis.risk_detail(con, RUN)


def test_folds_raise_when_fewer_than_two_seasons_were_swept(cfg, con):
    """M-4b: the rotation needs something to hold out, and that was unpinned.

    MEASURED: `if len(seasons) < 2:` -> `if False:` survived every test. With
    one season the "held-out" season IS the training season, so the fit grades
    its own homework and reports a margin of exactly zero -- which would then
    be read as "lambda was inert", the wrong finding entirely.
    """
    _bulk_insert(
        con,
        _rows(
            lambda *a: 100.0, seasons=(2022,), lambdas=((0.0, 0.0), (-1.0, 1.0))
        ),
    )

    with pytest.raises(ValueError, match="at least 2 seasons"):
        analysis.evaluate_risk(con, RUN)
    with pytest.raises(ValueError, match="at least 2 seasons"):
        analysis.risk_detail(con, RUN)


def test_the_shipped_lambda_is_the_one_most_folds_chose_not_the_smallest(cfg, con):
    """M-5: the fold-vote tie-break was unpinned.

    MEASURED: replacing `key=lambda lam: (-tally[lam], lam)` with
    `key=lambda lam: lam` survived every test, because every enabled-branch
    fixture had all four folds picking the SAME lambda -- so "the lambda the
    folds most often chose" was never distinguished from "the lexicographically
    smallest candidate". The comment at the decision explicitly claims the vote
    is what matters: the fitted point is a property of the FIT, so shipping a
    point the rotation never voted for ships a number it never validated.

    This fixture makes the folds genuinely DISAGREE, and makes the majority
    pick the one that sorts LAST. `(-1, 1)` scores 500 in 2022 and 120
    elsewhere; `(-2, 2)` is a flat 130. The three folds holding out
    2023/2024/2025 keep 2022 in training, so `(-1, 1)` has a training mean of
    (500+120+120)/3 = 246.67 there and they pick it; the fold holding out 2022
    trains on 120s only and picks `(-2, 2)`. The vote is 3-1 for `(-1, 1)`.

    As TUPLES, `(-2.0, 2.0) < (-1.0, 1.0)`, so a tie-break that ignored the
    tally ships `(-2, 2)` -- the point exactly ONE fold chose. Both candidates
    beat lambda=0 in every held-out season (mean margin +22.5, 4 of 4 folds
    won), so the profile ships either way and the ONLY thing under test is
    which lambda it ships.
    """
    def points(season, strategy, lam, slot, seed):
        if lam == (0.0, 0.0):
            return 100.0
        if lam == (-1.0, 1.0):
            return 500.0 if season == 2022 else 120.0
        return 130.0

    _bulk_insert(
        con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0), (-2.0, 2.0)))
    )

    detail = analysis.risk_detail(con, RUN)
    picks = [
        (r["fitted_lambda_early"], r["fitted_lambda_late"])
        for r in detail.to_dicts()
    ]
    assert picks.count((-1.0, 1.0)) == 3, "three folds must pick (-1, 1)"
    assert picks.count((-2.0, 2.0)) == 1, "and exactly one must pick (-2, 2)"

    profile = analysis.evaluate_risk(con, RUN)
    assert profile.enabled is True
    assert (profile.lambda_early, profile.lambda_late) == (-1.0, 1.0), (
        "the shipped lambda is the one the folds most often chose, NOT the"
        " lexicographically smallest candidate -- (-2, 2) sorts first and only"
        " one fold picked it"
    )


def test_the_fold_vote_ties_break_lexicographically_when_the_tally_ties(cfg, con):
    """The other half of the same key: `(-tally[lam], lam)`, both terms.

    When the vote is genuinely SPLIT the tie must still resolve the same way on
    every machine, or the recorded default depends on dict insertion order and
    a decision this project writes into league.toml stops being replayable.

    Here `(-1, 1)` and `(-2, 2)` each win two folds: `(-1, 1)` is huge in 2022
    and 2023, `(-2, 2)` huge in 2024 and 2025, so each fold picks whichever
    point's big seasons survive in its training set. 2-2, and the lexicographic
    term decides: `(-2.0, 2.0) < (-1.0, 1.0)` as tuples.
    """
    def points(season, strategy, lam, slot, seed):
        if lam == (0.0, 0.0):
            return 100.0
        early = season in (2022, 2023)
        if lam == (-1.0, 1.0):
            return 500.0 if early else 120.0
        return 120.0 if early else 500.0

    _bulk_insert(
        con, _rows(points, lambdas=((0.0, 0.0), (-1.0, 1.0), (-2.0, 2.0)))
    )

    picks = [
        (r["fitted_lambda_early"], r["fitted_lambda_late"])
        for r in analysis.risk_detail(con, RUN).to_dicts()
    ]
    assert picks.count((-1.0, 1.0)) == 2, "the vote must genuinely be split"
    assert picks.count((-2.0, 2.0)) == 2

    profile = analysis.evaluate_risk(con, RUN)
    assert profile.enabled is True
    assert (profile.lambda_early, profile.lambda_late) == (-2.0, 2.0)


def test_multiple_sources_without_actuals_is_not_comparable(cfg, con):
    """I-3: the `has_actuals` half of `comparable` was untested.

    MEASURED: `comparable = len(sources) > 1 and has_actuals` ->
    `comparable = len(sources) > 1` left every test green, because the plan's
    named test gives BOTH its seasons actuals to isolate source_count. Under
    that mutation the real CLI printed a self-contradicting row for 2026:
    `sources 3  actuals no  comparable YES`, whose own `reason` said there was
    nothing to score a comparison against. The headline "NOT ANSWERABLE"
    survived only because cli.py redundantly re-checks
    `comparable & has_actuals` -- load-bearing by accident.

    2026 with three sources and no actuals is EXACTLY the real row, and this is
    half the basis of Decision 3, which Task 16 consumes.
    """
    _bulk_insert(con, _rows(lambda *a: 100.0))
    con.execute(
        "INSERT INTO player_projections"
        " (player_uid, source, season, as_of, stat, value)"
        " VALUES ('p1','fantasypros',2026,?, 'pass_yds', 1.0),"
        "        ('p1','sleeper',2026,?, 'pass_yds', 1.0),"
        "        ('p1','espn',2026,?, 'pass_yds', 1.0)",
        [RAN_AT] * 3,
    )
    # NO historical_stats for 2026 -- the real situation.

    frame = analysis.ensemble_vs_single_source(con, RUN)
    row = frame.filter(pl.col("season") == 2026).to_dicts()[0]

    assert row["source_count"] == 3
    assert row["has_actuals"] is False
    assert row["comparable"] is False, (
        "three sources with nothing to score them against is not a comparison"
    )
    assert "historical_stats" in row["reason"]


def test_baseline_per_slot_reports_the_seat_by_seat_breakdown(cfg, con):
    """The per-slot argument that ACTUALLY justifies the shipped default.

    "man_games beat worst_starter in 11 of 12 draft slots" is the strongest
    evidence for the recorded default, and it was computed by hand for the
    report -- no shipped function produced it, so Task 16 could not reproduce
    the justification without redoing the arithmetic. You draft from one seat,
    not from the average of twelve, so the seat-by-seat picture is the claim
    being made and it must come from shipped code.

    `select_baseline`'s published signature is unchanged; this is a separate
    function.
    """
    def points(season, strategy, lam, slot, seed):
        if strategy == "worst_starter":
            return 100.0
        # man_games wins every slot but slot 4.
        return 90.0 if slot == 4 else 110.0

    _bulk_insert(con, _rows(points, strategies=("worst_starter", "man_games")))

    frame = analysis.baseline_per_slot(con, RUN)

    assert isinstance(frame, pl.DataFrame)
    assert set(frame["draft_slot"]) == set(range(1, 13))
    # One row per (slot, strategy), each pooled over seasons/seeds/lambdas.
    assert frame.height == 24

    best = {
        r["draft_slot"]: r["strategy"]
        for r in frame.filter(pl.col("is_slot_best")).to_dicts()
    }
    assert best[4] == "worst_starter"
    assert sum(1 for s in best.values() if s == "man_games") == 11

    row = frame.filter(
        (pl.col("draft_slot") == 4) & (pl.col("strategy") == "man_games")
    ).to_dicts()[0]
    assert row["mean_roster_points"] == pytest.approx(90.0)
    assert row["n"] == 4  # 4 seasons x 1 seed x 1 lambda point


def test_baseline_per_slot_marks_exactly_one_winner_per_slot(cfg, con):
    """`is_slot_best` is a per-SLOT flag, not a global one.

    A flag computed against the pooled maximum would mark the overall winner in
    the slots it happens to win and leave every other slot with no winner at
    all -- and the "11 of 12" claim is a COUNT over slots, so a slot with zero
    or two flags silently changes the number that justifies the default.
    """
    def points(season, strategy, lam, slot, seed):
        # Strategy `aaa` is far better everywhere except slot 1, where it is
        # far worse -- so a global comparison and a per-slot one disagree.
        if strategy == "aaa":
            return 10.0 if slot == 1 else 900.0
        return 20.0

    _bulk_insert(con, _rows(points, strategies=("aaa", "zzz")))

    frame = analysis.baseline_per_slot(con, RUN)
    flagged = frame.filter(pl.col("is_slot_best")).to_dicts()
    assert len(flagged) == 12, "exactly one winner per slot, no more and no less"
    by_slot = {r["draft_slot"]: r["strategy"] for r in flagged}
    assert by_slot[1] == "zzz"
    assert all(by_slot[s] == "aaa" for s in range(2, 13))


def test_baseline_per_slot_fails_closed_on_an_unknown_run_id(cfg, con):
    """Same fail-closed posture as every other analysis entry point: an empty
    per-slot frame would read as "no seat preferred either strategy", which is
    a real finding this project would act on."""
    _bulk_insert(con, _rows(lambda *a: 100.0))
    with pytest.raises(ValueError, match="no backtest_results"):
        analysis.baseline_per_slot(con, "nosuchrun")
