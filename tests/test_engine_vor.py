import polars as pl
import pytest

from ffdraft.engine import types, vor


def test_vor_is_points_above_the_position_baseline():
    pts = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "WR"],
                        "points": [200.0, 150.0]})
    b = types.Baselines(strategy="worst_starter",
                        by_position={"RB": 120.0, "WR": 100.0},
                        flex_allocation={"RB": 8, "WR": 14, "TE": 2})
    out = vor.compute(pts, b)
    got = {r["player_uid"]: r["vor"] for r in out.iter_rows(named=True)}
    assert got["a"] == pytest.approx(80.0)
    assert got["b"] == pytest.approx(50.0)


def test_a_position_with_a_null_baseline_yields_null_vor_not_the_raw_points():
    pts = pl.DataFrame({"player_uid": ["a"], "position": ["K"], "points": [120.0]})
    b = types.Baselines(strategy="worst_starter", by_position={"K": None},
                        flex_allocation={})
    out = vor.compute(pts, b)
    assert out["vor"][0] is None


def test_vor_can_be_negative_for_a_below_replacement_player():
    """A bench player is genuinely worth less than replacement; clamping at
    zero would hide that."""
    pts = pl.DataFrame({"player_uid": ["a"], "position": ["RB"], "points": [80.0]})
    b = types.Baselines(strategy="worst_starter", by_position={"RB": 120.0},
                        flex_allocation={})
    out = vor.compute(pts, b)
    assert out["vor"][0] == pytest.approx(-40.0)
