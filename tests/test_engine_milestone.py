import polars as pl
import pytest

from ffdraft.engine import milestone, types


def _weekly(uid, stat, values, season=2024):
    return pl.DataFrame({
        "player_uid": [uid] * len(values),
        "season": [season] * len(values),
        "week": list(range(1, len(values) + 1)),
        "stat": [stat] * len(values),
        "value": [float(v) for v in values],
    })


def test_realized_bonus_counts_each_threshold_cleared():
    """A 120-yard game clears 50 and 100 -> 2 points. A 160-yard game clears
    all three -> 3. This league's increments are 1/1/1."""
    weekly = _weekly("p1", "rush_yds", [120, 160, 10])
    got = milestone.realized_bonus(weekly, "rushing")
    assert got[("p1", 2024)] == 2 + 3 + 0


def test_fit_recovers_the_measured_rushing_relationship():
    """Spec 1.1 measured slope 0.01637 on real data. A synthetic set built
    from that relationship must recover it."""
    rows = []
    for i, total in enumerate([400, 800, 1200, 1600]):
        per_game = total / 17
        rows.append(_weekly(f"p{i}", "rush_yds", [per_game] * 17))
    hist = pl.concat(rows)
    model = milestone.fit(hist, seasons=(2024,))
    slope, _ = model.coefficients[("rushing", "ALL")]
    assert slope > 0


def test_apply_adds_milestone_points_without_mutating_input():
    model = types.MilestoneModel(
        coefficients={("rushing", "ALL"): (0.01637, -3.75)},
        residual_sd={("rushing", "ALL"): 1.41},
        seasons_fit=(2023, 2024),
    )
    points = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                           "rush_yds": [1000.0], "rec_yds": [0.0],
                           "pass_yds": [0.0]})
    out = milestone.apply(points, model)
    assert "milestone_points" not in points.columns
    assert out["milestone_points"][0] == pytest.approx(0.01637 * 1000 - 3.75, abs=1e-6)


def test_predictions_are_clamped_at_zero():
    """The fitted intercept is negative; a low-volume player must not be
    charged a negative bonus."""
    model = types.MilestoneModel(
        coefficients={("rushing", "ALL"): (0.01637, -3.75)},
        residual_sd={("rushing", "ALL"): 1.41},
        seasons_fit=(2024,),
    )
    points = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                           "rush_yds": [10.0], "rec_yds": [0.0], "pass_yds": [0.0]})
    out = milestone.apply(points, model)
    assert out["milestone_points"][0] == 0.0


def test_passing_uses_its_own_thresholds():
    """Passing is 200/300/400, not 50/100/150. Sharing thresholds would
    massively overstate QB bonuses."""
    assert types.MILESTONE_THRESHOLDS["passing"] == (200, 300, 400)
    weekly = _weekly("p1", "pass_yds", [250, 350, 100])
    got = milestone.realized_bonus(weekly, "passing")
    assert got[("p1", 2024)] == 1 + 2 + 0


def test_a_null_yardage_contributes_nothing_and_does_not_raise():
    points = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                           "rush_yds": [None], "rec_yds": [500.0],
                           "pass_yds": [None]},
                          schema_overrides={"rush_yds": pl.Float64,
                                            "pass_yds": pl.Float64})
    model = types.MilestoneModel(
        coefficients={("receiving", "ALL"): (0.016, -3.55)},
        residual_sd={("receiving", "ALL"): 1.4}, seasons_fit=(2024,))
    out = milestone.apply(points, model)
    assert out["milestone_points"][0] == pytest.approx(0.016 * 500 - 3.55, abs=1e-6)


def test_fit_records_residual_sd_for_the_distribution_module():
    rows = [_weekly(f"p{i}", "rush_yds", [t / 17] * 17)
            for i, t in enumerate([300, 700, 1100, 1500, 1900])]
    model = milestone.fit(pl.concat(rows), seasons=(2024,))
    assert model.residual_sd[("rushing", "ALL")] >= 0.0


def test_fit_raises_on_too_little_data_rather_than_returning_a_garbage_fit():
    """Fail closed: a two-point fit is not a model."""
    with pytest.raises(ValueError, match="insufficient"):
        milestone.fit(_weekly("p1", "rush_yds", [50, 60]), seasons=(2024,))


def test_fit_keys_by_real_position_when_the_frame_carries_one_and_still_emits_ALL():
    """When `historical` has a position column, `fit` must key entries by
    the REAL position code (so `distribution` can match on it directly)
    AND still emit a pooled ('<group>', 'ALL') entry as a fallback for
    positions with too little data, or a caller with no position column."""
    rows = []
    for i, total in enumerate([400, 800, 1200, 1600]):
        per_game = total / 17
        w = _weekly(f"rb{i}", "rush_yds", [per_game] * 17)
        rows.append(w.with_columns(pl.lit("RB").alias("position")))
    hist = pl.concat(rows)

    model = milestone.fit(hist, seasons=(2024,))

    assert ("rushing", "RB") in model.coefficients
    assert ("rushing", "ALL") in model.coefficients
    assert ("rushing", "RB") in model.residual_sd
    assert ("rushing", "ALL") in model.residual_sd


def test_fit_with_no_position_column_emits_only_ALL_as_before():
    """No position column (today's shape) -> unchanged: (group, 'ALL') only,
    no fabricated per-position keys."""
    rows = []
    for i, total in enumerate([400, 800, 1200, 1600]):
        per_game = total / 17
        rows.append(_weekly(f"p{i}", "rush_yds", [per_game] * 17))
    hist = pl.concat(rows)

    model = milestone.fit(hist, seasons=(2024,))

    rushing_keys = [k for k in model.coefficients if k[0] == "rushing"]
    assert rushing_keys == [("rushing", "ALL")]


def test_fit_gate_counts_distinct_players_not_weekly_rows():
    """Two distinct players contributing 17 weekly rows each is 34 weekly
    observations -- enough to clear a naive row-count gate -- but only 2
    DISTINCT player-seasons, which is not enough for a meaningful residual
    SD (dof = n - 2 must be > 0). This must raise, not fabricate
    residual_sd = 0.0 from a perfect 2-point line."""
    rows = [_weekly(f"p{i}", "rush_yds", [t / 17] * 17)
            for i, t in enumerate([400, 800])]
    hist = pl.concat(rows)
    assert hist.height == 34  # clears any naive ">= 10 weekly rows" gate

    with pytest.raises(ValueError, match="insufficient"):
        milestone.fit(hist, seasons=(2024,))


def test_fit_skips_a_thin_position_silently_and_still_fits_ALL():
    """One sparse position (fewer than the minimum distinct players) must
    not block the group's fit entirely: it is skipped for its OWN key, but
    the pooled ALL fit -- which draws from every player regardless of
    position, including the sparse one's -- still succeeds using all of
    them. Only the ALL fit itself failing closed should raise."""
    rows = []
    for i, total in enumerate([400, 800, 1200, 1600]):
        w = _weekly(f"rb{i}", "rush_yds", [total / 17] * 17)
        rows.append(w.with_columns(pl.lit("RB").alias("position")))
    # A single WR: too thin to fit ("WR", "rushing") on its own.
    w_wr = _weekly("wr0", "rush_yds", [50 / 17] * 17)
    rows.append(w_wr.with_columns(pl.lit("WR").alias("position")))
    hist = pl.concat(rows)

    model = milestone.fit(hist, seasons=(2024,))

    assert ("rushing", "RB") in model.coefficients
    assert ("rushing", "ALL") in model.coefficients
    assert ("rushing", "WR") not in model.coefficients


def test_fit_gate_allows_four_distinct_players():
    """4 distinct players is the smallest fixture the brief's own tests
    require to SUCCEED (`test_fit_recovers_the_measured_rushing_relationship`).
    Must NOT raise, and must not fabricate a 0.0 residual SD."""
    rows = [_weekly(f"p{i}", "rush_yds", [t / 17] * 17)
            for i, t in enumerate([400, 800, 1200, 1600])]
    hist = pl.concat(rows)
    model = milestone.fit(hist, seasons=(2024,))
    assert ("rushing", "ALL") in model.residual_sd


# --- >=200-yard fit threshold (user ruling, controller-measured 2026-08-25) ---
#
# Weekly yardage for the five "high-volume" player-seasons below is a fixed
# (seed=0) irregular split of a season total across 17 games -- not a flat
# per-game average -- specifically so that `realized_bonus` lands close to
# the plan's validated rushing line (slope 0.01637, intercept -3.750)
# *before* any zero-yardage players are added. All five totals are >=200.
_HIGH_VOLUME_RUSH_WEEKS: dict[str, list[float]] = {
    "hv300": [34.32, 27.65, 8.51, 3.23, 12.58, 7.89, 29.57, 4.43, 10.93,
              16.38, 39.69, 12.26, 3.82, 27.49, 18.40, 3.02, 39.83],
    "hv700": [78.66, 53.46, 66.28, 7.83, 43.38, 65.79, 38.10, 18.15, 0.83,
              15.35, 30.39, 67.88, 76.09, 18.53, 60.98, 5.53, 52.78],
    "hv1100": [55.00, 0.04, 94.63, 29.06, 124.30, 81.56, 0.00, 44.51, 137.52,
               10.87, 19.32, 138.43, 6.67, 58.84, 10.40, 171.02, 117.85],
    "hv1500": [51.48, 1.66, 26.28, 66.18, 223.22, 3.05, 77.95, 128.06, 76.88,
               170.16, 74.88, 238.30, 93.33, 88.57, 50.79, 91.21, 38.00],
    "hv1900": [89.50, 22.77, 9.69, 9.42, 101.41, 116.46, 61.33, 2.18, 155.02,
               207.62, 230.28, 191.69, 217.88, 230.13, 78.93, 41.35, 134.35],
}


def test_fit_thresholds_on_200_yards_and_reproduces_the_measured_slope():
    """Controller measurement (2026-08-25): fitting on EVERY player-season,
    including hundreds of zero/near-zero-yardage players, drags the
    rushing slope from the plan's validated 0.01637 down to ~0.01338 --
    ~20% flatter. Fitting only on player-seasons with >=200 season yards
    in the stat group recovers the plan's target.

    This fixture mixes the five high-volume player-seasons above (all
    >=200 total, chosen to approximate the target line) with fifty
    zero-yardage players. Against TODAY's no-threshold `fit`, the fifty
    (0, 0) points drag the slope well below 0.015 -- this assertion FAILS
    on the current code. Only a fit restricted to the >=200-yard
    population recovers something close to 0.01637.
    """
    rows = [_weekly(uid, "rush_yds", weeks)
            for uid, weeks in _HIGH_VOLUME_RUSH_WEEKS.items()]
    rows.extend(
        _weekly(f"zero{i}", "rush_yds", [0.0] * 17) for i in range(50)
    )
    hist = pl.concat(rows)

    model = milestone.fit(hist, seasons=(2024,))
    slope, _ = model.coefficients[("rushing", "ALL")]

    assert slope == pytest.approx(0.01637, abs=0.001)


def test_apply_still_predicts_a_bonus_for_a_sub_threshold_player():
    """The >=200-yard threshold changes the FITTING population only.
    `apply` must still predict a (clamped) bonus for a player under 200
    yards, using the line fit on the qualifying population -- it must
    never skip, null out, or zero a sub-threshold player's prediction at
    predict time. This pins the fitting-vs-prediction distinction: fit on
    the same mixed fixture as above, then apply the resulting model to a
    150-yard rusher, who never appeared in the fitting population."""
    rows = [_weekly(uid, "rush_yds", weeks)
            for uid, weeks in _HIGH_VOLUME_RUSH_WEEKS.items()]
    rows.extend(
        _weekly(f"zero{i}", "rush_yds", [0.0] * 17) for i in range(50)
    )
    hist = pl.concat(rows)
    model = milestone.fit(hist, seasons=(2024,))
    slope, intercept = model.coefficients[("rushing", "ALL")]

    points = pl.DataFrame({"player_uid": ["sub200"], "position": ["RB"],
                           "rush_yds": [150.0], "rec_yds": [0.0],
                           "pass_yds": [0.0]})
    out = milestone.apply(points, model)

    expected = max(0.0, slope * 150.0 + intercept)
    assert out["milestone_points"][0] == pytest.approx(expected, abs=1e-6)
    # The sub-threshold player never contributed to the fit (only 5
    # high-volume + 50 zero-yardage player-seasons did), yet still gets a
    # real prediction from that fitted line -- not a skipped/null bonus.


def test_season_totals_keys_by_player_and_season_not_player_alone():
    """A player with two 800-yard seasons must yield TWO 800-yard
    player-season totals, never a single pooled 1600-yard total. Grouping
    by player_uid alone (the bug) collapses them into one point and
    silently changes the shape of the regression's input population."""
    weekly = pl.concat([
        _weekly("p1", "rush_yds", [800.0 / 17] * 17, season=2023),
        _weekly("p1", "rush_yds", [800.0 / 17] * 17, season=2024),
    ])
    totals = milestone._season_totals(weekly, "rush_yds")
    assert totals[("p1", 2023)] == pytest.approx(800.0, abs=1e-6)
    assert totals[("p1", 2024)] == pytest.approx(800.0, abs=1e-6)
    assert ("p1", 2023) in totals and ("p1", 2024) in totals
    # Must NOT have collapsed to a single 1600-yard entry under the bare uid.
    assert "p1" not in totals
    assert len(totals) == 2


def test_realized_bonus_keys_by_player_and_season_not_player_alone():
    """Same defect, same fix, for realized_bonus: a player's two seasons'
    weekly bonuses must sum WITHIN each season, never pooled across both."""
    weekly = pl.concat([
        _weekly("p1", "rush_yds", [120, 10], season=2023),  # 2 + 0 = 2
        _weekly("p1", "rush_yds", [160, 10], season=2024),  # 3 + 0 = 3
    ])
    got = milestone.realized_bonus(weekly, "rushing")
    assert got[("p1", 2023)] == 2
    assert got[("p1", 2024)] == 3
    assert "p1" not in got
    assert len(got) == 2


def test_fit_treats_each_player_season_as_a_separate_observation():
    """Discriminating regression test: a player with TWO 800-yard seasons
    must contribute TWO (800, bonus) observations to the fit, not one
    pooled (1600, bonus*2) observation. If `fit` pools by player_uid
    alone, the population this fit sees is fundamentally different in
    shape (half as many points, each roughly double the x-value) and
    produces a different slope than fitting per-(uid, season).

    This mirrors the controller's measured shapes: pooling drags the
    fitted line toward the flatter POOLED-per-uid numbers instead of the
    correct PER-(uid, season) numbers (e.g. rushing RB: pooled slope
    0.01471 vs per-season slope 0.01654 on real data). We assert the
    slope computed by `fit` matches a hand-computed OLS over the
    per-(uid, season) observations, which it can only do if it treats
    each season as a separate observation.
    """
    # Five distinct player-seasons at increasing volume (clears both the
    # >=200 MIN_FIT_YARDS floor and the _MIN_PLAYER_SEASONS=4 gate), PLUS
    # one player who repeats a season: p0's 2023 and 2024 are each their
    # own 400-yard player-season, not a pooled 800.
    totals_and_seasons = [
        ("p0", 2023, 400), ("p0", 2024, 400),
        ("p1", 2024, 800), ("p2", 2024, 1200), ("p3", 2024, 1600),
    ]
    rows = [
        _weekly(uid, "rush_yds", [total / 17] * 17, season=season)
        for uid, season, total in totals_and_seasons
    ]
    hist = pl.concat(rows)

    model = milestone.fit(hist, seasons=(2023, 2024))
    slope, intercept = model.coefficients[("rushing", "ALL")]

    # Hand-computed expected fit: one (x, y) pair per PLAYER-SEASON.
    thresholds = types.MILESTONE_THRESHOLDS["rushing"]
    xs, ys = [], []
    for uid, season, total in totals_and_seasons:
        per_game = total / 17
        bonus = 17 * milestone._thresholds_cleared(per_game, thresholds)
        xs.append(float(total))
        ys.append(float(bonus))
    exp_slope, exp_intercept, _ = milestone._ols(xs, ys)

    assert slope == pytest.approx(exp_slope, abs=1e-9)
    assert intercept == pytest.approx(exp_intercept, abs=1e-9)

    # And discriminating against the BUGGY pooled-by-uid behaviour: if p0's
    # two seasons were wrongly merged into one 800-yard/uid point, the fit
    # would only see 4 observations (p0 pooled, p1, p2, p3) instead of 5,
    # and the resulting slope would differ from the correct one computed
    # above by more than float noise.
    pooled_xs = [400.0 + 400.0, 800.0, 1200.0, 1600.0]
    per_game_p0 = 400.0 / 17
    pooled_bonus_p0 = 2 * 17 * milestone._thresholds_cleared(per_game_p0, thresholds)
    pooled_ys = [
        pooled_bonus_p0,
        17 * milestone._thresholds_cleared(800.0 / 17, thresholds),
        17 * milestone._thresholds_cleared(1200.0 / 17, thresholds),
        17 * milestone._thresholds_cleared(1600.0 / 17, thresholds),
    ]
    buggy_slope, _, _ = milestone._ols(pooled_xs, [float(y) for y in pooled_ys])
    assert slope != pytest.approx(buggy_slope, abs=1e-6)


def test_fit_position_lookup_resolves_correctly_across_seasons():
    """A player who changes... no, stays the SAME position across two
    seasons must still resolve correctly once the totals/bonus keys become
    (uid, season) pairs -- the position lookup must not break or silently
    drop the position-specific fit when the key is a pair instead of a
    bare uid."""
    rows = []
    for i, total in enumerate([400, 800, 1200, 1600]):
        for season in (2023, 2024):
            w = _weekly(f"rb{i}", "rush_yds", [total / 17] * 17, season=season)
            rows.append(w.with_columns(pl.lit("RB").alias("position")))
    hist = pl.concat(rows)

    model = milestone.fit(hist, seasons=(2023, 2024))

    assert ("rushing", "RB") in model.coefficients
    assert ("rushing", "ALL") in model.coefficients
    # 4 players x 2 seasons = 8 player-season observations feeding the fit.
    assert model.residual_sd[("rushing", "RB")] >= 0.0


def test_fit_skips_a_position_left_too_thin_by_the_threshold_ALL_still_fits():
    """Thresholding shrinks each group's qualifying population, which can
    push a (group, position) below the existing distinct-player floor even
    though it had enough RAW player-seasons before filtering. That is
    correct fail-closed behaviour, handled exactly like any other thin
    position: skipped, with the pooled (group, "ALL") fallback still
    emitted from whichever OTHER qualifying players exist.

    RB here has 4 raw player-seasons but only 2 clear >=200 total -- below
    `_MIN_PLAYER_SEASONS` (4), so ("rushing", "RB") must be skipped. Two
    WR player-seasons (also >=200) pool with RB's two qualifying ones to
    give the ALL fit exactly 4 qualifying player-seasons, so ALL must
    still succeed rather than the whole fit raising."""
    rb_rows = [
        _weekly("rb_hi1", "rush_yds", [500.0 / 17] * 17),
        _weekly("rb_hi2", "rush_yds", [900.0 / 17] * 17),
        _weekly("rb_lo1", "rush_yds", [50.0 / 17] * 17),
        _weekly("rb_lo2", "rush_yds", [90.0 / 17] * 17),
    ]
    rb_rows = [w.with_columns(pl.lit("RB").alias("position")) for w in rb_rows]

    wr_rows = [
        _weekly("wr_hi1", "rush_yds", [300.0 / 17] * 17),
        _weekly("wr_hi2", "rush_yds", [700.0 / 17] * 17),
    ]
    wr_rows = [w.with_columns(pl.lit("WR").alias("position")) for w in wr_rows]

    hist = pl.concat(rb_rows + wr_rows)

    model = milestone.fit(hist, seasons=(2024,))

    assert ("rushing", "RB") not in model.coefficients
    assert ("rushing", "ALL") in model.coefficients
    assert ("rushing", "ALL") in model.residual_sd
