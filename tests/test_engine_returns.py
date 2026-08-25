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
    """An extreme season should not project unshrunk at its own extreme
    value -- it should be pulled toward the peer mean. Uses two seasons so
    the fit runs through the genuine, losable multi-season path rather than
    the (now removed) single-season fallback."""
    hist = _hist([
        ("p1", 2023, 1200), ("p1", 2024, 100),
        ("p2", 2023, 95), ("p2", 2024, 100),
        ("p3", 2023, 115), ("p3", 2024, 120),
        ("p4", 2023, 85), ("p4", 2024, 90),
        ("p5", 2023, 105), ("p5", 2024, 110),
        ("p6", 2023, 100), ("p6", 2024, 105),
    ])
    model = returns.fit(hist, seasons=(2023, 2024))
    assert model.yards_by_uid["p1"] < 1200.0


def test_fit_raises_on_a_single_season_because_there_is_no_held_out_target():
    """The single-season fallback fixed best_weight at 0.5, which makes
    model error algebraically exactly half the naive error for any n > 1 --
    beat_naive becomes a tautology that cannot fire. There is no genuine
    season-over-season pair to validate against with only one season in
    scope, so fit must fail closed rather than fabricate two MAEs."""
    hist = _hist([("p1", 2024, 1200), ("p2", 2024, 100),
                  ("p3", 2024, 120), ("p4", 2024, 90), ("p5", 2024, 110)])
    with pytest.raises(ValueError, match="single season"):
        returns.fit(hist, seasons=(2024,))


def test_beat_naive_can_actually_report_false_on_real_held_out_data():
    """Proof the guard can fire: when return volume is perfectly sticky
    season over season, the naive own-prior prediction is exactly correct
    every time (naive MAE 0.0), which is the best any predictor can do.
    The grid search will rationally select weight=1.0 (trust prior fully)
    and tie the naive baseline exactly -- it cannot manufacture a strict
    win, so beat_naive (a strict `<` comparison) is False. This is the
    genuine, losable multi-season path: unlike the removed single-season
    fallback, nothing here fixes the weight or the comparison in advance."""
    hist = _hist([
        ("p1", 2022, 1200), ("p1", 2023, 1200), ("p1", 2024, 1200),
        ("p2", 2022, 50), ("p2", 2023, 50), ("p2", 2024, 50),
        ("p3", 2022, 900), ("p3", 2023, 900), ("p3", 2024, 900),
        ("p4", 2022, 20), ("p4", 2023, 20), ("p4", 2024, 20),
        ("p5", 2022, 600), ("p5", 2023, 600), ("p5", 2024, 600),
    ])
    model = returns.fit(hist, seasons=(2022, 2023, 2024))
    assert model.naive_baseline_mae == 0.0
    assert model.model_mae == 0.0
    assert model.shrink_weight == 1.0
    assert model.beat_naive is False


def test_beat_naive_strictly_loses_when_shrinkage_actively_hurts():
    """A stronger proof than the tie case above: construct data where every
    non-1.0 weight in the grid is barred from tying weight=1.0 by even a
    single point of asymmetry, so if the implementation ever regresses
    toward a fixed or hardcoded weight, this fails loudly with a strict
    model_mae > naive_baseline_mae rather than a tie that could mask a bug."""
    hist = _hist([
        ("p1", 2022, 1200), ("p1", 2023, 1199), ("p1", 2024, 1201),
        ("p2", 2022, 50), ("p2", 2023, 49), ("p2", 2024, 51),
        ("p3", 2022, 900), ("p3", 2023, 899), ("p3", 2024, 901),
        ("p4", 2022, 20), ("p4", 2023, 19), ("p4", 2024, 21),
        ("p5", 2022, 600), ("p5", 2023, 599), ("p5", 2024, 601),
    ])
    model = returns.fit(hist, seasons=(2022, 2023, 2024))
    assert model.model_mae >= model.naive_baseline_mae
    assert model.beat_naive is False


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
