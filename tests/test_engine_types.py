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


def test_starter_slots_uses_the_canonical_dst_key_not_leagues_def():
    """THE DEF/DST SEAM, FOURTH INSTANCE -- and the one that mispriced a whole
    position.

    `league.toml` names the defense slot `DEF`; `identity.normalize` maps
    DEF/D-ST to `DST`, which is what the registry, every board, and every
    `player_value` row carry. `draft_sim._open_slots` and
    `roster_score._starting_slots` both normalize the roster keys and both
    document why. `starter_slots` did not.

    The consequence is not cosmetic. `baseline.compute` does
    `slots.get("DST", 0)`, so an un-normalized dict returns 0 and
    `_nth_best(points, "DST", 0)` takes the BEST defense as replacement level
    instead of the 12th. Measured on the real 2026 board before the fix: under
    `worst_starter` and `man_games` the top DST had `vor` exactly 0.00 (it was
    its own baseline) and 31 of 32 defenses went negative. `man_games` came out
    bit-identical to `worst_starter` for DST because `ceil(0 * 1.15) == 0` --
    its inflation multiplied a zero index.

    Asserting on the SUM cannot catch this: a wrong KEY leaves
    `sum(slots.values())` unchanged, which is why the existing roster-shape
    test passed throughout.
    """
    from ffdraft.scoring import rules
    r = rules.load_rules("league.toml")
    slots = types.starter_slots(r)

    assert "DST" in slots, (
        "starter_slots must emit the canonical DST code; baseline.compute"
        f" looks up 'DST' and got keys {sorted(slots)}"
    )
    assert "DEF" not in slots, "the league's DEF spelling must not survive"
    assert slots["DST"] == 12          # 1 per team x 12 teams

    # The non-defense keys are untouched, and FLEX is NOT a position -- it must
    # pass through unnormalized or flex allocation loses its slot count.
    assert slots["FLEX"] == 24
    assert slots["QB"] == 12
    assert sum(slots.values()) == r.teams * sum(r.roster.values())


def test_draft_state_knows_whose_pick_it_is_in_a_snake():
    """Snake order is the whole reason `my_next_picks` is not arithmetic the
    caller can do inline: in a 12-team snake from seat 3 the gaps alternate
    (3, 22, 27, 46...), and a tool that got this wrong would compute survival
    against the wrong pick number -- the single most load-bearing input to
    every recommendation it makes.
    """
    from ffdraft.engine import types

    state = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=(), my_uids=()
    )
    assert state.overall_pick == 1
    assert state.my_next_picks(count=4) == (3, 22, 27, 46)

    after_two_rounds = types.DraftState(
        teams=12, rounds=15, draft_slot=3,
        picked=tuple(f"p{i:05d}" for i in range(1, 25)), my_uids=("p00003",),
    )
    assert after_two_rounds.overall_pick == 25
    assert after_two_rounds.my_next_picks(count=2) == (27, 46)


def test_a_recommendation_carries_its_reason():
    """Parent spec 3.3: 'explainable in one sentence per recommendation'. A
    ranked list with no reason cannot be sanity-checked under a 60-second
    clock, which is the only condition it is ever read in."""
    from ffdraft.engine import types

    rec = types.Recommendation(
        player_uid="p00001", display_name="Jahmyr Gibbs", position="RB",
        vor=315.43, vona=42.1, survival_next=0.02, tier=1,
        reason="RB1 in tier 1; 2% chance he lasts to your next pick",
    )
    assert rec.reason
    assert 0.0 <= rec.survival_next <= 1.0
