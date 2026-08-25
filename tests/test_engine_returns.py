import polars as pl
import pytest

from ffdraft.engine import returns, types


def _hist(rows):
    return pl.DataFrame(
        {"player_uid": [r[0] for r in rows], "season": [r[1] for r in rows],
         "week": [1] * len(rows), "stat": ["ret_yds"] * len(rows),
         "value": [float(r[2]) for r in rows]})


def test_a_player_with_no_return_history_projects_null_not_zero():
    """Absence of a return role is not a projection of zero yards."""
    model = types.ReturnsModel(yards_by_uid={"p1": 800.0}, shrink_weight=0.5,
                               seasons_fit=(2024,), naive_baseline_mae=100.0,
                               model_mae=90.0)
    out = returns.project(model, ["p1", "p_unknown"])
    got = {r["player_uid"]: r["ret_yds"] for r in out.iter_rows(named=True)}
    assert got["p1"] is not None
    assert got["p_unknown"] is None


def test_fit_records_both_maes_so_the_guard_is_checkable():
    hist = _hist([("p1", 2023, 800), ("p1", 2024, 700),
                  ("p2", 2023, 100), ("p2", 2024, 150),
                  ("p3", 2023, 500), ("p3", 2024, 450)])
    model = returns.fit(hist, seasons=(2023, 2024))
    assert model.naive_baseline_mae >= 0.0
    assert model.model_mae >= 0.0
    assert isinstance(model.beat_naive, bool)


def test_beat_naive_is_false_when_the_model_is_worse():
    m = types.ReturnsModel(yards_by_uid={}, shrink_weight=0.5, seasons_fit=(2024,),
                           naive_baseline_mae=50.0, model_mae=60.0)
    assert m.beat_naive is False


def test_shrinkage_pulls_an_extreme_season_toward_the_mean():
    """A single 1200-yard season should not project 1200 again unshrunk."""
    hist = _hist([("p1", 2024, 1200), ("p2", 2024, 100),
                  ("p3", 2024, 120), ("p4", 2024, 90), ("p5", 2024, 110)])
    model = returns.fit(hist, seasons=(2024,))
    assert model.yards_by_uid["p1"] < 1200.0


def test_fit_raises_when_there_is_no_return_history_at_all():
    """Fail closed rather than returning an empty model that projects nothing
    while looking successful."""
    empty = pl.DataFrame({"player_uid": [], "season": [], "week": [],
                          "stat": [], "value": []},
                         schema={"player_uid": pl.Utf8, "season": pl.Int64,
                                 "week": pl.Int64, "stat": pl.Utf8,
                                 "value": pl.Float64})
    with pytest.raises(ValueError, match="no return"):
        returns.fit(empty, seasons=(2024,))
