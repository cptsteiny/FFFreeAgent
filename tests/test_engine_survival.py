import math

import polars as pl
import pytest

from ffdraft.engine import survival


def test_at_his_own_adp_a_player_is_a_coin_flip():
    """The definition of ADP. If this is not 0.5 the curve is not centered on
    the quantity it claims to be centered on."""
    assert survival.probability(adp=24.0, adp_stdev=6.0, pick=24) == pytest.approx(0.5)


def test_survival_decreases_monotonically_with_pick_number():
    """A player cannot become MORE likely to be available later. This is the
    property test the parent spec 7 names, and it is the one a sign error
    breaks."""
    probs = [survival.probability(adp=24.0, adp_stdev=6.0, pick=k)
             for k in range(1, 60)]
    assert probs == sorted(probs, reverse=True)
    assert all(0.0 <= p <= 1.0 for p in probs)


def test_a_tight_market_is_sharper_than_a_loose_one():
    """The whole reason this source was ingested. Two players with the SAME
    ADP but different market agreement must not get the same curve: the
    consensus pick is nearly gone 6 picks later, the contested one is a
    real gamble. A model ignoring stdev collapses these two cases."""
    tight = survival.probability(adp=24.0, adp_stdev=1.0, pick=30)
    loose = survival.probability(adp=24.0, adp_stdev=20.0, pick=30)
    assert tight < loose
    assert tight < 0.01      # consensus: he is gone
    assert loose > 0.30      # contested: a real chance


def test_the_sd_to_logistic_scale_conversion_is_pinned_to_an_exact_value():
    """THE ORDERING ASSERTIONS ABOVE CANNOT SEE A 1.8x SPREAD ERROR.

    A logistic distribution with scale `s` has standard deviation
    `s * pi / sqrt(3)`, so `s = adp_stdev * sqrt(3) / pi`. Dropping that
    conversion (`s = adp_stdev`) widens every curve by ~1.814x -- yet
    test_a_tight_market_is_sharper_than_a_loose_one STILL PASSES under that
    mutant, because both its bounds are loose enough to absorb the shift
    (tight 0.0000 -> 0.0025, still < 0.01; loose 0.3672 -> 0.4256, still
    > 0.30) and the ordering is unchanged. A test that cannot see the error
    it names is not pinning the model, so pin the magnitude directly at a
    point where the two hypotheses are far apart:

        correct  P(adp=24, sd=6, pick=30) = 0.140180
        mutant   P(adp=24, sd=6, pick=30) = 0.268941

    The expected value is recomputed here from the formula rather than
    copied, so the constant and the mathematics check each other rather than
    both being checked against one number someone typed once.
    """
    expected = 1.0 / (1.0 + math.exp((30.0 - 24.0) / (6.0 * math.sqrt(3.0) / math.pi)))
    assert expected == pytest.approx(0.140180, abs=1e-6)  # the literal, for the reader
    assert survival.probability(adp=24.0, adp_stdev=6.0, pick=30) == pytest.approx(
        expected, abs=1e-4
    )
    # And the constant itself, so a change that compensates elsewhere is still seen.
    assert survival._SCALE_FROM_SD == pytest.approx(math.sqrt(3.0) / math.pi)


def test_an_unknown_dispersion_is_not_treated_as_certainty():
    """NULL IS NOT ZERO. `adp_stdev=None` means the market spread was never
    measured; substituting 0.0 makes the curve a STEP FUNCTION -- available
    with probability 1 right up to the ADP, then 0. That is the most
    confident possible claim derived from the least information, which is
    exactly the inversion this project forbids."""
    with pytest.raises(ValueError, match="dispersion"):
        survival.probability(adp=24.0, adp_stdev=None, pick=30)


def test_a_non_finite_input_is_rejected_rather_than_silently_ranked():
    """NaN IS NOT A MEASUREMENT, and it is the least visible form of the
    null-is-not-zero bug: NaN is not None, so it passes every null check,
    and it compares False against everything, so it never raises -- it just
    sorts unpredictably in the recommendation ranking. Commit 5ea14fb fixed
    this at the FFCalculator boundary; `probability` is public and other ADP
    sources feed it, so it fails closed here too."""
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="dispersion"):
            survival.probability(adp=24.0, adp_stdev=bad, pick=30)
        with pytest.raises(ValueError, match="adp"):
            survival.probability(adp=bad, adp_stdev=6.0, pick=30)


def test_attach_falls_back_to_a_position_median_and_says_so():
    """A player with an ADP but no stdev must still be rankable. The fallback
    is the POSITION's median dispersion -- never 0.0 -- and the row is flagged
    so the substitution is visible rather than silent."""
    frame = pl.DataFrame({
        "player_uid": ["a", "b", "c"],
        "position": ["RB", "RB", "RB"],
        "adp": [10.0, 20.0, 30.0],
        "adp_stdev": [4.0, 6.0, None],
    })
    out = survival.attach(frame, pick=25)

    assert out.filter(pl.col("player_uid") == "c")["survival_estimated"][0] is True
    assert out.filter(pl.col("player_uid") == "a")["survival_estimated"][0] is False
    assert out["survival"].null_count() == 0


def test_the_fallback_median_is_the_positions_own_not_the_boards():
    """THE ALL-RB FIXTURE ABOVE CANNOT SEE THIS. With every row the same
    position, the position median and the board-wide median are THE SAME
    NUMBER, so an implementation that ignored `position` entirely would pass
    it unchanged. Positions genuinely differ in how much drafters agree, so
    the substitution must come from the player's own position.

    Here QB dispersion (stdev 2) is tight and WR dispersion (stdev 20) is
    loose. The WR with no stdev must inherit 20, not the board-wide median
    of [2, 2, 20, 20] == 11. Both hypotheses are computed at the same pick
    and asserted to differ before the result is compared to either, so this
    cannot rot into a fixture where the right answer is right by accident.
    """
    frame = pl.DataFrame({
        "player_uid": ["q1", "q2", "w1", "w2", "w3"],
        "position": ["QB", "QB", "WR", "WR", "WR"],
        "adp": [10.0, 12.0, 30.0, 32.0, 30.0],
        "adp_stdev": [2.0, 2.0, 20.0, 20.0, None],
    })
    out = survival.attach(frame, pick=36)
    got = out.filter(pl.col("player_uid") == "w3")["survival"][0]

    own_position = survival.probability(adp=30.0, adp_stdev=20.0, pick=36)
    board_wide = survival.probability(adp=30.0, adp_stdev=11.0, pick=36)
    assert own_position != pytest.approx(board_wide, abs=1e-3)  # fixture discriminates
    assert got == pytest.approx(own_position, abs=1e-9)
    assert got != pytest.approx(board_wide, abs=1e-3)


def test_attach_refuses_an_empty_frame():
    """FAIL CLOSED. An empty board is a degraded input, not a board on which
    nobody survives: returning an empty-but-valid frame would let a broken
    join reach the recommendation layer looking like a legitimate answer."""
    frame = pl.DataFrame(
        schema={"player_uid": pl.Utf8, "position": pl.Utf8,
                "adp": pl.Float64, "adp_stdev": pl.Float64}
    )
    with pytest.raises(ValueError, match="empty"):
        survival.attach(frame, pick=25)


def test_attach_refuses_to_invent_a_dispersion_for_a_position_with_none():
    """If NO player at a position has a measured dispersion there is no
    median to substitute. Fail closed rather than reach for the board-wide
    number or a default: the whole point of the per-position median is that
    positions differ, so borrowing across them is the same fabrication the
    null-is-not-zero rule forbids, one step removed."""
    frame = pl.DataFrame({
        "player_uid": ["q1", "te1"],
        "position": ["QB", "TE"],
        "adp": [10.0, 40.0],
        "adp_stdev": [2.0, None],
    })
    with pytest.raises(ValueError, match="TE"):
        survival.attach(frame, pick=25)


def test_attach_treats_a_non_finite_stdev_as_unmeasured_not_as_a_number():
    """A NaN that reaches `attach` must take the same path as a null: it is
    not a measurement. Polars keeps NaN distinct from null in a Float64
    column, so `is_not_null()` alone would let it into the median AND into
    the per-row curve, producing a NaN survival that sorts unpredictably and
    a `survival_estimated` of False claiming it was measured."""
    frame = pl.DataFrame({
        "player_uid": ["a", "b", "c"],
        "position": ["RB", "RB", "RB"],
        "adp": [10.0, 20.0, 30.0],
        "adp_stdev": [4.0, 6.0, float("nan")],
    })
    out = survival.attach(frame, pick=25)
    row = out.filter(pl.col("player_uid") == "c")
    assert row["survival_estimated"][0] is True
    assert not math.isnan(row["survival"][0])
    # The NaN must also stay out of the median it would otherwise poison.
    assert row["survival"][0] == pytest.approx(
        survival.probability(adp=30.0, adp_stdev=5.0, pick=25), abs=1e-9
    )


def test_attach_treats_a_never_ranked_player_as_outside_the_consensus_order():
    """A null ADP is not "certainly gone" -- it is "the market never ranked
    him", so an ADP-driven opponent will not take him. `survival = 0.0` with
    the estimated flag set records that it was not a measured curve."""
    frame = pl.DataFrame({
        "player_uid": ["a", "b"],
        "position": ["RB", "RB"],
        "adp": [10.0, None],
        "adp_stdev": [4.0, 4.0],
    })
    out = survival.attach(frame, pick=25)
    row = out.filter(pl.col("player_uid") == "b")
    assert row["survival"][0] == 0.0
    assert row["survival_estimated"][0] is True
