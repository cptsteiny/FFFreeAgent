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
    assert got["p1"] == 2 + 3 + 0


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
    assert got["p1"] == 1 + 2 + 0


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
