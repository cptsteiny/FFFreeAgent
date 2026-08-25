import polars as pl
import pytest

from ffdraft.engine import tiers


def _clustered():
    """Three obvious clusters -- 200s, 100s, 20s -- within one position."""
    vals = [205.0, 200.0, 198.0, 105.0, 100.0, 98.0, 95.0, 25.0, 20.0, 18.0, 15.0, 12.0]
    return pl.DataFrame({"player_uid": [f"p{i}" for i in range(len(vals))],
                         "position": ["RB"] * len(vals), "vor": vals})


def test_tiers_are_contiguous_in_vor_order_within_a_position():
    """A tiering that interleaves is a defect: tier 1 must be the top block,
    not a scatter."""
    out = tiers.assign(_clustered()).sort("vor", descending=True)
    seen, order = set(), []
    for t in out["tier"].to_list():
        if t not in seen:
            seen.add(t); order.append(t)
    assert order == sorted(order)


def test_tier_one_is_the_most_valuable_block():
    out = tiers.assign(_clustered())
    top = out.filter(pl.col("tier") == 1)["vor"].min()
    rest = out.filter(pl.col("tier") > 1)["vor"].max()
    assert top > rest


def test_tier_count_stays_within_bounds():
    out = tiers.assign(_clustered(), min_tiers=2, max_tiers=4)
    assert 2 <= out["tier"].n_unique() <= 4


def test_positions_are_tiered_independently():
    """An RB and a WR of equal VOR are not necessarily the same tier -- tiers
    express scarcity within a position."""
    frame = pl.concat([_clustered(),
                       _clustered().with_columns(pl.lit("WR").alias("position"))])
    out = tiers.assign(frame)
    assert out.filter(pl.col("position") == "RB")["tier"].n_unique() >= 2
    assert out.filter(pl.col("position") == "WR")["tier"].n_unique() >= 2


def test_assignment_is_deterministic_under_a_fixed_seed():
    a = tiers.assign(_clustered(), seed=7)["tier"].to_list()
    b = tiers.assign(_clustered(), seed=7)["tier"].to_list()
    assert a == b


def test_a_position_with_fewer_players_than_min_tiers_gets_one_tier_each():
    """Fail soft here rather than raising: two kickers is a real state."""
    frame = pl.DataFrame({"player_uid": ["a", "b"], "position": ["K", "K"],
                          "vor": [10.0, 5.0]})
    out = tiers.assign(frame, min_tiers=3, max_tiers=8)
    assert out["tier"].n_unique() <= 2


def test_players_with_null_vor_are_left_untiered_not_dropped():
    frame = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "RB"],
                          "vor": [100.0, None]},
                         schema_overrides={"vor": pl.Float64})
    out = tiers.assign(frame)
    assert out.height == 2
    assert out.filter(pl.col("player_uid") == "b")["tier"][0] is None
