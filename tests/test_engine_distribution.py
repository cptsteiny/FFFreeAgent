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
