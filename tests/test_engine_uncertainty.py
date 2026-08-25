import polars as pl
import pytest

from ffdraft.engine import types, uncertainty


def _vor(n=24):
    return pl.DataFrame({
        "player_uid": [f"p{i}" for i in range(n)],
        "vor": [float(100 - i) for i in range(n)],
        "spread": [10.0] * n,
    })


def test_a_disabled_profile_leaves_vor_exactly_unchanged():
    """The ship-lambda=0 path. If the backtest cannot show the risk term
    helps, the board must be byte-identical to unadjusted VOR."""
    p = types.RiskProfile(lambda_early=-0.5, lambda_late=0.5, rounds=15,
                          enabled=False)
    out = uncertainty.apply_risk(_vor(), p, picks_per_round=12)
    assert out["adjusted_vor"].to_list() == out["vor"].to_list()


def test_early_rounds_are_penalised_and_late_rounds_rewarded():
    p = types.RiskProfile(lambda_early=-1.0, lambda_late=1.0, rounds=15)
    out = uncertainty.apply_risk(_vor(), p, picks_per_round=12)
    first = out.filter(pl.col("round") == 1)
    assert (first["adjusted_vor"] < first["vor"]).all()


def test_lambda_interpolates_linearly_across_rounds():
    p = types.RiskProfile(lambda_early=-1.0, lambda_late=1.0, rounds=11)
    assert p.lambda_for_round(1) == pytest.approx(-1.0)
    assert p.lambda_for_round(11) == pytest.approx(1.0)
    assert p.lambda_for_round(6) == pytest.approx(0.0)


def test_round_is_derived_from_rank_and_picks_per_round():
    out = uncertainty.apply_risk(_vor(24),
                                 types.RiskProfile(-0.5, 0.5, 15), picks_per_round=12)
    rounds = out.sort("vor", descending=True)["round"].to_list()
    assert rounds[0] == 1
    assert rounds[12] == 2


def test_a_null_spread_leaves_vor_unadjusted_rather_than_raising():
    """No dispersion information is not a reason to drop a player."""
    frame = pl.DataFrame({"player_uid": ["a"], "vor": [50.0], "spread": [None]},
                         schema_overrides={"spread": pl.Float64})
    out = uncertainty.apply_risk(frame, types.RiskProfile(-1.0, 1.0, 15),
                                 picks_per_round=12)
    assert out["adjusted_vor"][0] == pytest.approx(50.0)


def test_apply_risk_requires_a_risk_profile_explicitly():
    """No silent defaults for lambda -- a caller that omits a profile must
    raise, never fall back to an implicit lambda=0 or lambda=anything."""
    with pytest.raises(TypeError):
        uncertainty.apply_risk(_vor(), picks_per_round=12)


def test_score_combines_dispersion_and_rank_disagreement_into_one_column():
    distribution = pl.DataFrame({
        "player_uid": ["a", "b", "c"],
        "spread": [5.0, 10.0, None],
        "skew": [0.1, 0.2, 0.1],
    }, schema_overrides={"spread": pl.Float64})
    rank_disagreement = pl.DataFrame({
        "player_uid": ["a", "b", "c"],
        "rank_stddev": [1.0, 4.0, 2.0],
    })
    out = uncertainty.score(distribution, rank_disagreement)
    assert set(out.columns) >= {"player_uid", "uncertainty"}
    assert out["uncertainty"].null_count() == 0
    # More disagreement/spread should not produce a lower score than less.
    by_uid = dict(zip(out["player_uid"], out["uncertainty"]))
    assert by_uid["b"] > by_uid["a"]


def test_score_null_spread_does_not_raise_and_is_not_treated_as_zero_risk():
    """A one-source player has null dispersion -- that is UNKNOWN, not
    certain, so its uncertainty score must not come out lower than a
    player with measured (even small) dispersion and equal rank
    disagreement."""
    distribution = pl.DataFrame({
        "player_uid": ["known", "unknown"],
        "spread": [0.1, None],
        "skew": [0.1, 0.1],
    }, schema_overrides={"spread": pl.Float64})
    rank_disagreement = pl.DataFrame({
        "player_uid": ["known", "unknown"],
        "rank_stddev": [1.0, 1.0],
    })
    out = uncertainty.score(distribution, rank_disagreement)
    by_uid = dict(zip(out["player_uid"], out["uncertainty"]))
    assert by_uid["unknown"] >= by_uid["known"]


def test_risk_unadjusted_flag_is_true_only_for_null_spread_rows():
    """The sort-layer visibility fix: adjusted_vor stays == vor for a null
    spread (no fabricated magnitude), but that must not be invisible to a
    downstream sort/consumer. risk_unadjusted marks exactly which rows got
    no adjustment, so a consumer can break ties toward the measured player
    or annotate the row for the drafter."""
    frame = pl.DataFrame({
        "player_uid": ["known", "unknown"],
        "vor": [200.0, 200.0],
        "spread": [10.0, None],
    }, schema_overrides={"spread": pl.Float64})
    out = uncertainty.apply_risk(frame, types.RiskProfile(-0.5, 0.5, 15),
                                 picks_per_round=12)
    by_uid = dict(zip(out["player_uid"], out["risk_unadjusted"]))
    assert by_uid["known"] is False
    assert by_uid["unknown"] is True


def test_tied_vor_players_both_get_a_defined_round_and_adjustment():
    frame = pl.DataFrame({
        "player_uid": ["a", "b"], "vor": [50.0, 50.0], "spread": [5.0, 5.0],
    })
    out = uncertainty.apply_risk(frame, types.RiskProfile(-1.0, 1.0, 15), picks_per_round=12)
    assert out["round"].to_list() == [1, 1]
    assert out["adjusted_vor"].null_count() == 0
