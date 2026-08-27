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
