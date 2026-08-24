import dataclasses

import pytest

from ffdraft.engine import types


def test_every_contract_is_frozen():
    """These are contracts read concurrently by parallel implementers. A
    mutable contract invites a module to mutate a shared model in place."""
    for name in ("MilestoneModel", "ReturnsModel", "Baselines", "Roster"):
        cls = getattr(types, name)
        assert dataclasses.fields(cls) is not None
        assert cls.__dataclass_params__.frozen, f"{name} must be frozen"


def test_baseline_strategies_are_the_three_the_spec_names():
    assert types.BASELINE_STRATEGIES == ("worst_starter", "man_games", "adp_cutoff")


def test_milestone_model_exposes_residual_sd_per_group():
    """distribution consumes this; it is why the two can be built in parallel."""
    m = types.MilestoneModel(
        coefficients={("rushing", "RB"): (0.01637, -3.75)},
        residual_sd={("rushing", "RB"): 1.41},
        seasons_fit=(2023, 2024),
    )
    assert m.residual_sd[("rushing", "RB")] == pytest.approx(1.41)


def test_baselines_records_which_strategy_produced_it():
    """A board must never carry a replacement level whose origin is unknown."""
    b = types.Baselines(strategy="man_games", by_position={"RB": 120.0},
                        flex_allocation={"RB": 8, "WR": 14, "TE": 2})
    assert b.strategy == "man_games"


def test_a_baseline_may_be_null_for_a_thin_position():
    """A position with too few players has NO replacement level. That is
    null, not zero -- a 0.0 baseline would make every player at that
    position look replacement-level-good."""
    b = types.Baselines(strategy="worst_starter",
                        by_position={"RB": None},
                        flex_allocation={})
    assert b.by_position["RB"] is None


def test_unknown_strategy_is_rejected():
    """Fail closed: a typo'd strategy would otherwise silently produce a board."""
    with pytest.raises(ValueError, match="nonsense"):
        types.validate_strategy("nonsense")


def test_roster_slots_come_from_the_league_not_a_constant():
    """This league is QB1/WR2/RB1/TE1/FLEX2/K1/DEF1 -- one RB, two flex. A
    hardcoded 2RB/2WR/1FLEX shape would misprice the whole board."""
    from ffdraft.scoring import rules
    r = rules.load_rules("league.toml")
    slots = types.starter_slots(r)
    assert slots["RB"] == 12          # 1 per team x 12
    assert slots["WR"] == 24
    assert slots["FLEX"] == 24
    assert sum(slots.values()) == 12 * 9
