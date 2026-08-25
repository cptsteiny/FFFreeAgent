import polars as pl
import pytest

from ffdraft.engine import distribution


def test_a_single_source_player_gets_the_position_residual_not_zero_spread():
    """Null dispersion means unknown, not certain. A zero spread would claim
    a one-source projection is perfectly reliable."""
    disp = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                         "dispersion": [None], "source_count": [1]},
                        schema_overrides={"dispersion": pl.Float64})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    out = distribution.build(disp, resid, {("rushing", "RB"): 1.41})
    assert out["spread"][0] is not None
    assert out["spread"][0] > 0.0


def test_more_sources_disagreeing_widens_the_spread():
    disp = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "RB"],
                         "dispersion": [5.0, 50.0], "source_count": [3, 3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    out = distribution.build(disp, resid, {})
    got = {r["player_uid"]: r["spread"] for r in out.iter_rows(named=True)}
    assert got["b"] > got["a"]


def test_the_distribution_is_right_skewed():
    """Fantasy outcomes have a long right tail; a symmetric spread understates
    upside, which is exactly what late-round picks are bought for."""
    disp = pl.DataFrame({"player_uid": ["a"], "position": ["RB"],
                         "dispersion": [20.0], "source_count": [3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    out = distribution.build(disp, resid, {})
    assert out["skew"][0] > 0.0


def test_milestone_residual_widens_the_spread_for_affected_positions():
    disp = pl.DataFrame({"player_uid": ["a"], "position": ["RB"],
                         "dispersion": [20.0], "source_count": [3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    narrow = distribution.build(disp, resid, {})
    wide = distribution.build(disp, resid, {("rushing", "RB"): 25.0})
    assert wide["spread"][0] > narrow["spread"][0]


def test_position_residual_variance_is_computed_per_position():
    hist = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "WR"],
                         "actual": [200.0, 150.0]})
    proj = pl.DataFrame({"player_uid": ["a", "b"], "projected": [180.0, 190.0]})
    out = distribution.position_residual_variance(hist, proj)
    assert set(out["position"]) == {"RB", "WR"}
    assert (out["residual_sd"] >= 0).all()


def test_a_fit_shaped_ALL_key_widens_the_spread_just_like_a_real_position_key():
    """Regression test for the Critical defect: `milestone.fit` emits
    ('<group>', 'ALL') keys (the historical frame carries no position
    column), but `_milestone_component` used to match ONLY the real
    position code with no ALL fallback -- so an ALL-keyed milestone model
    silently contributed zero uncertainty forever, for every player.

    Controller's empirical proof, reproduced here as the pinning test:
        spread with fit-shaped key ('rushing','ALL') = 41.231056
        spread with EMPTY dict                        = 41.231056  (identical)
        spread with test-shaped key ('rushing','RB')  = 48.218254
    An ALL-keyed entry must behave like the RB-keyed entry, not like an
    empty dict.
    """
    disp = pl.DataFrame({"player_uid": ["a"], "position": ["RB"],
                         "dispersion": [10.0], "source_count": [3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})

    empty = distribution.build(disp, resid, {})
    all_keyed = distribution.build(disp, resid, {("rushing", "ALL"): 25.0})
    rb_keyed = distribution.build(disp, resid, {("rushing", "RB"): 25.0})

    assert empty["spread"][0] == pytest.approx(41.231056, abs=1e-3)
    assert rb_keyed["spread"][0] == pytest.approx(48.218254, abs=1e-3)

    # THE regression assertion: ALL-keyed must widen the spread exactly like
    # the position-specific key does, not sit identical to the empty dict.
    assert all_keyed["spread"][0] == pytest.approx(rb_keyed["spread"][0], abs=1e-6)
    assert all_keyed["spread"][0] > empty["spread"][0]


def test_position_specific_and_ALL_are_not_double_counted():
    """When BOTH a position-specific key and an ALL key exist for the same
    stat group, a player at that position must use ONLY the position-
    specific SD -- never sum both into the variance. Summing both would
    silently overstate uncertainty for every position with its own fit.
    """
    disp = pl.DataFrame({"player_uid": ["a"], "position": ["RB"],
                         "dispersion": [20.0], "source_count": [3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})

    position_only = distribution.build(disp, resid, {("rushing", "RB"): 25.0})
    both_present = distribution.build(
        disp, resid, {("rushing", "RB"): 25.0, ("rushing", "ALL"): 999.0}
    )

    assert both_present["spread"][0] == pytest.approx(position_only["spread"][0], abs=1e-6)


def test_ALL_key_only_applies_to_positions_without_their_own_fit():
    """A WR player with no ('rushing', 'WR') entry falls back to
    ('rushing', 'ALL'); an RB player with its own ('rushing', 'RB') entry
    must ignore the ALL entry entirely for that group."""
    disp = pl.DataFrame({"player_uid": ["rb", "wr"], "position": ["RB", "WR"],
                         "dispersion": [20.0, 20.0], "source_count": [3, 3]})
    resid = pl.DataFrame({"position": ["RB", "WR"], "residual_sd": [40.0, 40.0]})

    model = {("rushing", "RB"): 25.0, ("rushing", "ALL"): 10.0}
    out = distribution.build(disp, resid, model)
    got = {r["player_uid"]: r["spread"] for r in out.iter_rows(named=True)}

    rb_only_own = distribution.build(disp.filter(pl.col("player_uid") == "rb"), resid,
                                      {("rushing", "RB"): 25.0})
    wr_only_all = distribution.build(disp.filter(pl.col("player_uid") == "wr"), resid,
                                      {("rushing", "ALL"): 10.0})

    assert got["rb"] == pytest.approx(rb_only_own["spread"][0], abs=1e-6)
    assert got["wr"] == pytest.approx(wr_only_all["spread"][0], abs=1e-6)
