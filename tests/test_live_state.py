"""Manual pick entry -- the module the human actually touches on draft day.

Manual entry is a FIRST-CLASS feature (parent spec 5.3), not a fallback:
with Yahoo blocked it is the only path that works during a live draft.
"""
import pytest

from ffdraft.engine import types
from ffdraft.live import state as live_state


@pytest.fixture
def session():
    roster_map = {
        "p1": ("Jahmyr Gibbs", "RB"),
        "p2": ("Bijan Robinson", "RB"),
        "p3": ("Justin Jefferson", "WR"),
        "p4": ("Jaylen Waddle", "WR"),
    }
    return live_state.DraftSession(
        teams=12, rounds=15, draft_slot=3, players=roster_map
    )


def test_a_partial_name_resolves(session):
    """You are typing under a 60-second clock. 'gibbs' must work."""
    assert session.mark_pick("gibbs") == "p1"
    assert session.state().picked == ("p1",)


def test_an_ambiguous_name_refuses_rather_than_guessing(session):
    """The failure that loses a draft. Two plausible matches must ASK, never
    pick one -- marking the wrong player corrupts every subsequent
    recommendation and is not obvious until much later.

    The query is 'j', not 'ja': 'Justin Jefferson' contains no 'ja' (it is
    'Ju'), so under the substring matcher 'ja' could never have produced the
    two-candidate message this test exists to pin.
    """
    with pytest.raises(live_state.AmbiguousPlayer) as exc:
        session.mark_pick("j")
    assert "Jahmyr Gibbs" in str(exc.value)
    assert "Justin Jefferson" in str(exc.value)
    assert session.state().picked == ()      # nothing was recorded


def test_an_unknown_name_refuses(session):
    with pytest.raises(live_state.UnknownPlayer):
        session.mark_pick("nobody at all")


def test_a_player_cannot_be_drafted_twice(session):
    session.mark_pick("gibbs")
    with pytest.raises(live_state.AlreadyDrafted):
        session.mark_pick("gibbs")


def test_undo_reverses_the_last_pick(session):
    """Mis-entry under time pressure is certain to happen at least once."""
    session.mark_pick("gibbs")
    session.mark_pick("bijan")
    assert session.undo() == "p2"
    assert session.state().picked == ("p1",)


def test_my_picks_are_tracked_separately(session):
    """From seat 3 the first pick is overall 3, so picks 1-2 are opponents'."""
    session.mark_pick("gibbs")        # pick 1, not mine
    session.mark_pick("bijan")        # pick 2, not mine
    session.mark_pick("jefferson")    # pick 3, MINE
    st = session.state()
    assert st.my_uids == ("p3",)
    assert len(st.picked) == 3


# --- coverage the brief's three-pick tests cannot provide --------------------

def _wide_session(picks: int):
    """A session with enough players to run a draft past round 1.

    The brief's four-player fixture cannot reach pick 22, so a snake defect
    that only shows up in round 2 is invisible to every test above.
    """
    players = {f"u{i}": (f"Player {i:03d}", "RB") for i in range(1, picks + 1)}
    return live_state.DraftSession(
        teams=12, rounds=15, draft_slot=3, players=players
    ), players


def test_my_picks_follow_the_snake_past_round_one():
    """Seat 3 of 12 owns overall picks 3, 22, 27, 46 -- NOT 3, 15, 27, 39.

    Round 1 alone cannot distinguish the snake from straight order: both put
    seat 3 at pick 3, and both put it at 27 in round 3. Only the EVEN rounds
    diverge, so this test must run through pick 46 to pin the rule at all.
    """
    session, _ = _wide_session(46)
    for i in range(1, 47):
        session.mark_pick(f"u{i}")
    st = session.state()
    assert st.my_uids == ("u3", "u22", "u27", "u46")


def test_is_my_pick_agrees_with_draft_state_pick_number():
    """The snake must have ONE spelling. A second copy is exactly how this
    project's key/logic seams have drifted apart before, so assert the
    session's notion of 'mine' against types.DraftState.pick_number, which
    is the frozen definition from Task 4.
    """
    session, _ = _wide_session(60)
    st = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=(), my_uids=()
    )
    expected = {st.pick_number(rnd) for rnd in range(1, 6)}
    actual = {n for n in range(1, 61) if session._is_my_pick(n)}
    assert actual == expected


def test_undo_untracks_a_pick_that_was_mine():
    """Undo must reverse MY pick too, not just the picked list -- otherwise a
    corrected mis-entry leaves a phantom player on my roster forever.
    """
    session, _ = _wide_session(4)
    session.mark_pick("u1")
    session.mark_pick("u2")
    session.mark_pick("u3")           # overall 3 == MINE
    assert session.state().my_uids == ("u3",)
    assert session.undo() == "u3"
    st = session.state()
    assert st.my_uids == ()
    assert st.picked == ("u1", "u2")


def test_undo_with_nothing_to_undo_refuses():
    """Fail closed: silently returning None would read as a successful undo."""
    session, _ = _wide_session(4)
    with pytest.raises(ValueError):
        session.undo()


def test_an_ambiguous_name_is_not_recorded_as_a_pick(session):
    """A refused entry must leave the board untouched, so the operator can
    retype without the clock having eaten a phantom pick.
    """
    with pytest.raises(live_state.AmbiguousPlayer):
        session.mark_pick("j")
    with pytest.raises(live_state.UnknownPlayer):
        session.mark_pick("nobody at all")
    st = session.state()
    assert st.picked == ()
    assert st.my_uids == ()
    assert st.overall_pick == 1


def test_an_exact_name_wins_over_a_substring_superset():
    """'Player 1' is a substring of 'Player 10', so a pure substring match
    would call the exact typed name ambiguous and refuse a valid entry.
    """
    players = {
        "a": ("Player 1", "RB"),
        "b": ("Player 10", "RB"),
    }
    session = live_state.DraftSession(
        teams=12, rounds=15, draft_slot=3, players=players
    )
    assert session.mark_pick("Player 1") == "a"


def test_a_uid_can_be_entered_directly(session):
    assert session.mark_pick("p4") == "p4"
    assert session.state().picked == ("p4",)


def test_an_empty_query_refuses(session):
    """A bare Enter under time pressure must not resolve to anything."""
    with pytest.raises(live_state.UnknownPlayer):
        session.mark_pick("   ")


def test_state_is_a_frozen_draft_state(session):
    """state() must hand back the frozen Task 4 contract, so the engine's
    survival/VONA inputs cannot be mutated behind the session's back.
    """
    session.mark_pick("gibbs")
    st = session.state()
    assert isinstance(st, types.DraftState)
    assert st.overall_pick == 2
    with pytest.raises(Exception):
        st.picked = ("nope",)
