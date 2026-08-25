import polars as pl
import pytest

from ffdraft.engine import baseline, types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _points(spec):
    uids, poss, pts = [], [], []
    for pos, values in spec.items():
        for i, v in enumerate(values):
            uids.append(f"{pos}{i}"); poss.append(pos); pts.append(float(v))
    return pl.DataFrame({"player_uid": uids, "position": poss, "points": pts})


def test_strategy_is_required_and_validated(r):
    """Fail closed: an unvalidated strategy must never silently produce a board."""
    with pytest.raises(ValueError, match="nonsense"):
        baseline.compute(_points({"RB": [100, 90]}), strategy="nonsense", r=r)


def test_flex_slots_go_to_the_position_with_the_most_value_at_the_margin(r):
    """This league has 24 flex slots and only ONE dedicated RB slot. If WRs
    are deeper at the margin they should win more flex slots."""
    pts = _points({"RB": [200 - i for i in range(60)],
                   "WR": [300 - i for i in range(60)],
                   "TE": [80 - i for i in range(30)]})
    alloc = baseline.allocate_flex(pts, r)
    assert sum(alloc.values()) == 24
    assert alloc["WR"] > alloc["TE"]


def test_worst_starter_baseline_is_the_nth_best_at_the_position(r):
    pts = _points({"RB": list(range(100, 40, -1))})
    b = baseline.compute(pts, strategy="worst_starter", r=r)
    assert b.strategy == "worst_starter"
    assert b.by_position["RB"] > 0


def test_man_games_baseline_is_deeper_than_worst_starter(r):
    """Byes and injuries mean you start more players than nominal slots, so
    replacement level sits further down the board."""
    pts = _points({"RB": list(range(200, 100, -1)), "WR": list(range(200, 100, -1)),
                   "TE": list(range(120, 60, -1))})
    ws = baseline.compute(pts, strategy="worst_starter", r=r)
    mg = baseline.compute(pts, strategy="man_games", r=r)
    assert mg.by_position["RB"] <= ws.by_position["RB"]


def test_adp_cutoff_requires_adp_and_raises_without_it(r):
    with pytest.raises(ValueError, match="adp"):
        baseline.compute(_points({"RB": [100, 90]}), strategy="adp_cutoff", r=r)


def test_baselines_record_the_strategy_that_produced_them(r):
    pts = _points({"RB": list(range(100, 40, -1))})
    b = baseline.compute(pts, strategy="worst_starter", r=r)
    assert b.strategy == "worst_starter"
    assert sum(b.flex_allocation.values()) == 24


def test_a_position_with_too_few_players_gets_a_null_baseline_not_zero(r):
    """Absence of a replacement-level player is not a replacement level of 0."""
    b = baseline.compute(_points({"RB": [100.0]}), strategy="worst_starter", r=r)
    assert b.by_position.get("RB") is None
