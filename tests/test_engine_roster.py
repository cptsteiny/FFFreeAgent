import pytest

from ffdraft.engine import roster, types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _state(picked):
    return types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=tuple(picked), my_uids=tuple(picked)
    )


def test_a_filled_dedicated_slot_stops_being_urgent(r):
    """The point of the module. With QB1 already filled, a second QB competes
    only for a bench spot, so it must not carry the same urgency as the first
    -- this league starts ONE quarterback."""
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    assert roster.open_slots(empty, r)["QB"] == 1

    have_qb = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("qb1",), my_uids=("qb1",)
    )
    # `open_slots` needs positions; the state carries uids, so the caller
    # supplies the mapping.
    assert roster.open_slots(have_qb, r, positions={"qb1": "QB"})["QB"] == 0

    assert roster.marginal_multiplier(
        have_qb, r, "QB", positions={"qb1": "QB"}
    ) < roster.marginal_multiplier(empty, r, "QB", positions={})


def test_flex_keeps_rb_wr_te_valuable_after_their_dedicated_slots_fill(r):
    """This league is RB1/WR2/TE1 plus TWO flex. A third WR is not worthless
    -- he is a flex starter. Treating dedicated slots as the whole demand
    would push every flex-eligible position to bench value two rounds early."""
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1,
        picked=("wr1", "wr2"), my_uids=("wr1", "wr2"),
    )
    positions = {"wr1": "WR", "wr2": "WR"}
    assert roster.open_slots(state, r, positions=positions)["WR"] == 0
    # Still wanted, because FLEX is open.
    assert roster.marginal_multiplier(state, r, "WR", positions=positions) > 0.5


def test_a_position_with_nothing_left_to_fill_is_bench_value_only(r):
    """Every starting slot a position can fill is full, so the next one is a
    backup. It must be worth SOMETHING (injuries, bye weeks) but clearly less
    than a starter -- a 0.0 would drop him off the board entirely, which is
    wrong for a 6-slot bench."""
    picked = ("k1",)
    positions = {"k1": "K"}
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=picked, my_uids=picked
    )
    m = roster.marginal_multiplier(state, r, "K", positions=positions)
    assert 0.0 < m < 0.5


def test_dst_uses_the_canonical_code_after_task_1(r):
    """Regression on the seam that caused four defects. `league.toml` says
    DEF; after Task 1 `r.roster` says DST, and this module must agree."""
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    slots = roster.open_slots(empty, r)
    assert slots["DST"] == 1
    assert "DEF" not in slots


# --- The K fixture above cannot reach the flex branch -------------------
#
# `K` is not in `types.FLEX_POSITIONS`, so `marginal_multiplier` short-
# circuits on the eligibility check and returns BENCH_VALUE without ever
# consulting `_flex_open`. That test therefore passes IDENTICALLY whether the
# flex branch exists, is inverted, or is deleted -- a fixture that cannot
# express the failure it claims to pin. The tests below reach the branch with
# a FLEX-ELIGIBLE position, which is the case a real drafter hits when he
# takes a fourth WR.


def test_a_flex_eligible_position_drops_to_bench_only_once_flex_is_also_full(r):
    """THE FOURTH WR. WR2 + FLEX2 means four WRs are startable; the FIFTH is a
    bench player. This is the step the K fixture cannot see, because K is not
    flex-eligible and so never evaluates the flex branch at all."""
    positions = {f"wr{i}": "WR" for i in range(1, 5)}
    state = _state(tuple(positions))

    # Dedicated WR slots are gone and so are both flex slots.
    assert roster.open_slots(state, r, positions=positions)["WR"] == 0
    assert roster._flex_open(state, r, positions) == 0

    m = roster.marginal_multiplier(state, r, "WR", positions=positions)
    assert m == roster.BENCH_VALUE
    assert 0.0 < m < 0.5


def test_the_third_wr_is_a_flex_starter_and_the_fifth_is_not(r):
    """The ladder itself, walked one pick at a time on a flex-eligible
    position: two dedicated WRs, then two flex WRs, then bench. A module that
    ignored the flex branch would flatten picks 3 and 4 onto pick 5."""
    ladder = []
    for n in range(0, 6):
        positions = {f"wr{i}": "WR" for i in range(1, n + 1)}
        state = _state(tuple(positions))
        ladder.append(roster.marginal_multiplier(state, r, "WR", positions=positions))

    assert ladder == [
        roster.DEDICATED_VALUE,  # 0 WRs -> WR1 open
        roster.DEDICATED_VALUE,  # 1 WR  -> WR2 open
        roster.FLEX_VALUE,       # 2 WRs -> dedicated full, flex open
        roster.FLEX_VALUE,       # 3 WRs -> one flex left
        roster.BENCH_VALUE,      # 4 WRs -> everything startable is full
        roster.BENCH_VALUE,      # 5 WRs -> still bench, not negative-flex
    ]


def test_overflowing_the_flex_pool_never_reports_open_flex_or_goes_negative(r):
    """`_flex_open` subtracts overflow from the flex pool. Five WRs in a
    WR2+FLEX2 league overflow by three against a pool of two: the arithmetic
    must clamp at 0 rather than returning -1, which would be falsy-but-wrong
    here and could go on to read as 'open' under any `!= 0` test."""
    positions = {f"wr{i}": "WR" for i in range(1, 6)}
    state = _state(tuple(positions))

    assert roster.open_slots(state, r, positions=positions)["WR"] == 0
    flex = roster._flex_open(state, r, positions)
    assert flex == 0
    assert flex >= 0


def test_flex_is_shared_across_positions_not_granted_per_position(r):
    """TWO flex slots, leaguewide -- not two per position. An RB and a WR who
    have each overflowed their dedicated slots consume BOTH, so a TE that then
    overflows is a bench player."""
    positions = {
        "rb1": "RB", "rb2": "RB",               # RB1 dedicated, rb2 -> flex
        "wr1": "WR", "wr2": "WR", "wr3": "WR",  # WR2 dedicated, wr3 -> flex
        "te1": "TE",                            # TE1 dedicated
    }
    state = _state(tuple(positions))

    assert roster._flex_open(state, r, positions) == 0
    assert roster.marginal_multiplier(state, r, "TE", positions=positions) == (
        roster.BENCH_VALUE
    )
    # ...while a position with a dedicated slot still open is unaffected.
    assert roster.marginal_multiplier(state, r, "QB", positions=positions) == (
        roster.DEDICATED_VALUE
    )


def test_open_slots_decrements_only_for_players_actually_on_my_roster(r):
    """`picked` is the whole draft; `my_uids` is mine. Counting other teams'
    picks against my roster would mark my slots filled by players I do not
    have."""
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1,
        picked=("qb1", "qb2"), my_uids=("qb2",),
    )
    positions = {"qb1": "QB", "qb2": "QB"}
    # One QB is mine, so exactly one decrement -- not two.
    assert roster.open_slots(state, r, positions=positions)["QB"] == 0

    theirs = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("qb1",), my_uids=(),
    )
    assert roster.open_slots(theirs, r, positions=positions)["QB"] == 1


def test_flex_and_bench_are_not_reported_as_open_positions(r):
    """FLEX and BN are SLOTS, not positions. Leaking them into `open_slots`
    would let a caller ask for the marginal value of a 'FLEX' player."""
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    slots = roster.open_slots(empty, r)
    for slot in types.NON_POSITION_SLOTS:
        assert slot not in slots


def test_the_multiplier_ladder_is_ordered_and_bench_is_never_zero(r):
    """The constants are JUDGMENT, not measurement (a Phase 5 Monte Carlo is
    meant to replace them), so what is pinned is their ORDER and the floor:
    a 0.0 bench value would drop a position off the board entirely, which is
    wrong in a 15-round league with a 6-slot bench where injuries and byes
    are real."""
    assert roster.DEDICATED_VALUE > roster.FLEX_VALUE > roster.BENCH_VALUE > 0.0
    assert roster.DEDICATED_VALUE == 1.0


def test_a_degraded_positions_mapping_fails_closed(r):
    """Null is not zero. A uid on my roster with no known position means the
    caller handed us a degraded mapping; silently skipping it returns an
    empty-but-valid-looking slot count that overstates my remaining need."""
    state = _state(("wr1", "mystery"))
    with pytest.raises(ValueError, match="mystery"):
        roster.open_slots(state, r, positions={"wr1": "WR"})
