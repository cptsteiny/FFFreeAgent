import polars as pl
import pytest

from ffdraft.engine import recommend, types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _board():
    """Two RBs of nearly equal value, one certain to be gone and one certain
    to last, plus a lone elite WR."""
    return pl.DataFrame({
        "player_uid": ["rb_gone", "rb_lasts", "wr_elite"],
        "display_name": ["Gone Back", "Lasting Back", "Elite Receiver"],
        "position": ["RB", "RB", "WR"],
        "vor": [200.0, 195.0, 210.0],
        "tier": [1, 1, 1],
        "adp": [5.0, 60.0, 4.0],
        "adp_stdev": [1.0, 3.0, 1.0],
    })


def test_scarcity_beats_raw_value(r):
    """THE POINT OF VONA. `rb_lasts` is nearly as good as `rb_gone` and will
    still be there next turn, so taking `rb_gone` now buys only 5 points --
    while the elite WR has no replacement at all and buys far more. A ranking
    on raw VOR would take the WR too (he is highest), so the discriminating
    case is the RB PAIR: `rb_gone` must NOT outrank `rb_lasts` by its raw
    5-point edge once survival is priced in.

    NOTE ON WHAT THIS TEST CAN AND CANNOT SEE. With only TWO backs, the
    leave-one-out expectation for each is the OTHER's raw VOR and the
    survival weight CANCELS (`s*v / s == v` for a one-element pool). So this
    assertion is sensitive to the leave-one-out exclusion and to the sign of
    the edge, but NOT to the survival weighting itself --
    `test_the_expectation_is_survival_weighted_not_a_plain_mean` is the test
    that pins that, on a pool deep enough to express it.
    """
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    recs = recommend.rank(_board(), state, r, positions={}, count=3)

    by_uid = {rec.player_uid: rec for rec in recs}
    # The back who will not last is worth more NOW than the one who will.
    assert by_uid["rb_gone"].vona > by_uid["rb_lasts"].vona
    # And every recommendation explains itself.
    assert all(rec.reason for rec in recs)


def test_the_scarcest_player_on_the_board_does_not_score_zero(r):
    """THE LEAVE-ONE-OUT RULING (user, 2026-08-27).

    `wr_elite` is the ONLY receiver on this board and he is certain to be
    gone (survival 1.76e-16). Under a SELF-INCLUSIVE expectation his pool is
    just himself, so `E[WR] = (s * 210) / s = 210.0` exactly -- the `s`
    cancels -- and his VONA is `210 - 210 == 0.00`. The scarcest player on
    the board would score ZERO and rank dead last.

    The `if total > 0` guard cannot catch this: the denominator is 1.76e-16,
    which is not zero. Excluding the player from his own expectation is what
    fixes it, and a position of ONE is the only fixture that can express the
    failure -- the RB pair masks it behind a deep-enough pool.
    """
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    recs = recommend.rank(_board(), state, r, positions={}, count=3)
    by_uid = {rec.player_uid: rec for rec in recs}

    # A lone player has NO replacement, so his whole value is at stake.
    assert by_uid["wr_elite"].vona == pytest.approx(210.0)
    # And he is therefore the top recommendation, not the bottom one.
    assert recs[0].player_uid == "wr_elite"


def test_a_player_is_excluded_from_his_own_expectation(r):
    """Leave-one-out, stated directly on a pool where the two formulations
    give different numbers.

    Three backs, all certain to last. Self-inclusive, every back is measured
    against a pool that INCLUDES him, which drags the bar toward his own
    value: `rb_top` would face E = (300+200+100)/3 = 200.0 for a VONA of
    100.0. Leave-one-out he faces the mean of the OTHERS, (200+100)/2 =
    150.0, for a VONA of 150.0. The gap is the whole ruling.
    """
    board = pl.DataFrame({
        "player_uid": ["rb_top", "rb_mid", "rb_low"],
        "display_name": ["Top Back", "Mid Back", "Low Back"],
        "position": ["RB", "RB", "RB"],
        "vor": [300.0, 200.0, 100.0],
        "tier": [1, 1, 1],
        # All three certain to survive to the next pick, so the survival
        # weights are equal and the arithmetic is unambiguous.
        "adp": [200.0, 200.0, 200.0],
        "adp_stdev": [1.0, 1.0, 1.0],
    })
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    recs = recommend.rank(board, state, r, positions={}, count=3)
    by_uid = {rec.player_uid: rec for rec in recs}

    # Leave-one-out: 300 - mean(200, 100) = 150.0.   Self-inclusive: 100.0.
    assert by_uid["rb_top"].vona == pytest.approx(150.0)
    # Leave-one-out: 200 - mean(300, 100) = 0.0.     Self-inclusive: 0.0 too,
    # so `rb_mid` is deliberately NOT the assertion that discriminates.
    assert by_uid["rb_low"].vona == pytest.approx(-150.0)


def test_the_expectation_is_survival_weighted_not_a_plain_mean(r):
    """The expectation must WEIGHT by survival, not merely average.

    `rb_gone` is measured against two other backs: `rb_lasts` (vor 195,
    certain to be there) and `rb_doomed` (vor 100, certain to be gone). Only
    the back who actually survives can replace him, so the bar is 195.0 and
    his VONA is 5.0. An UNWEIGHTED mean of the others would use
    (195 + 100) / 2 = 147.5 and report 52.5 -- ten times too much, and it
    would rank `rb_gone` above the lone elite WR.

    The three-player RB pool is required: with two backs the pool of "others"
    has one member and the survival weight cancels, which is why
    `test_scarcity_beats_raw_value` cannot see this.
    """
    board = pl.DataFrame({
        "player_uid": ["rb_gone", "rb_lasts", "rb_doomed"],
        "display_name": ["Gone Back", "Lasting Back", "Doomed Back"],
        "position": ["RB", "RB", "RB"],
        "vor": [200.0, 195.0, 100.0],
        "tier": [1, 1, 2],
        "adp": [5.0, 60.0, 3.0],
        "adp_stdev": [1.0, 3.0, 1.0],
    })
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    recs = recommend.rank(board, state, r, positions={}, count=3)
    by_uid = {rec.player_uid: rec for rec in recs}

    assert by_uid["rb_gone"].vona == pytest.approx(5.0, abs=1e-6)


def test_a_filled_position_is_discounted(r):
    """Roster need is applied, not just computed. With QB1 filled, a QB's
    VONA must fall even though his VOR has not changed."""
    board = pl.DataFrame({
        "player_uid": ["qb_a"], "display_name": ["A QB"], "position": ["QB"],
        "vor": [100.0], "tier": [1], "adp": [30.0], "adp_stdev": [5.0],
    })
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    filled = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("qb0",), my_uids=("qb0",)
    )
    a = recommend.rank(board, empty, r, positions={}, count=1)[0]
    b = recommend.rank(board, filled, r, positions={"qb0": "QB"}, count=1)[0]
    assert b.vona < a.vona


def test_positions_must_cover_every_drafted_uid(r):
    """Task 6 fails closed on a uid it has no position for, and `rank` must
    pass the mapping through rather than reintroducing the silent skip that
    overstated remaining need."""
    board = pl.DataFrame({
        "player_uid": ["qb_a"], "display_name": ["A QB"], "position": ["QB"],
        "vor": [100.0], "tier": [1], "adp": [30.0], "adp_stdev": [5.0],
    })
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("qb0",), my_uids=("qb0",)
    )
    with pytest.raises(ValueError, match="no position for drafted player"):
        recommend.rank(board, state, r, positions={}, count=1)


def test_already_drafted_players_are_never_recommended(r):
    """The single most embarrassing possible output."""
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("rb_gone",), my_uids=()
    )
    recs = recommend.rank(_board(), state, r, positions={}, count=5)
    assert all(rec.player_uid != "rb_gone" for rec in recs)


def test_a_drafted_player_does_not_prop_up_the_expectation(r):
    """The drafted filter must run BEFORE the expectation is computed.

    `rb_gone` is off the board, so the only back who can replace `rb_lasts`
    at the next pick is nobody -- `rb_lasts` is the lone remaining RB and his
    whole value is at stake. If the filter ran after the expectation, the
    already-drafted `rb_gone` would still be in the RB pool and would set a
    200.0 bar that no longer exists.
    """
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("rb_gone",), my_uids=()
    )
    recs = recommend.rank(_board(), state, r, positions={}, count=5)
    by_uid = {rec.player_uid: rec for rec in recs}
    assert by_uid["rb_lasts"].vona == pytest.approx(195.0)


def test_every_recommendation_carries_a_reason(r):
    """Parent spec 3.3. Under a 60-second clock an unexplained ranking is
    either followed blindly or ignored entirely, so an empty string is a
    defect, not a cosmetic gap."""
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    recs = recommend.rank(_board(), state, r, positions={}, count=3)
    assert recs
    for rec in recs:
        assert rec.reason, f"{rec.player_uid} carries no reason"
        assert rec.reason.strip() == rec.reason or rec.reason.strip()
        # The sentence must actually mention the position and the pick it is
        # reasoning about, or it explains nothing.
        assert rec.position in rec.reason


def test_an_empty_board_fails_closed(r):
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    empty = pl.DataFrame(schema={
        "player_uid": pl.Utf8, "display_name": pl.Utf8, "position": pl.Utf8,
        "vor": pl.Float64, "tier": pl.Int64, "adp": pl.Float64,
        "adp_stdev": pl.Float64,
    })
    with pytest.raises(ValueError, match="no available players"):
        recommend.rank(empty, state, r, positions={}, count=5)


def test_a_fully_drafted_board_also_fails_closed(r):
    """The empty-board raise must survive the drafted filter, not just an
    empty input frame: a board whose every player is already gone reads the
    same way to the caller."""
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1,
        picked=("rb_gone", "rb_lasts", "wr_elite"), my_uids=(),
    )
    with pytest.raises(ValueError, match="no available players"):
        recommend.rank(_board(), state, r, positions={}, count=5)
