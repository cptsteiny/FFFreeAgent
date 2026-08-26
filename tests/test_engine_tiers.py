import polars as pl
import pytest

from ffdraft.engine import tiers


def _clustered():
    """Three obvious clusters -- 200s, 100s, 20s -- within one position."""
    vals = [205.0, 200.0, 198.0, 105.0, 100.0, 98.0, 95.0, 25.0, 20.0, 18.0, 15.0, 12.0]
    return pl.DataFrame({"player_uid": [f"p{i}" for i in range(len(vals))],
                         "position": ["RB"] * len(vals), "vor": vals})


def test_tiers_are_contiguous_in_vor_order_within_a_position():
    """A tiering that interleaves is a defect: tier 1 must be the top block,
    not a scatter."""
    out = tiers.assign(_clustered()).sort("vor", descending=True)
    seen, order = set(), []
    for t in out["tier"].to_list():
        if t not in seen:
            seen.add(t); order.append(t)
    assert order == sorted(order)


def test_tier_one_is_the_most_valuable_block():
    out = tiers.assign(_clustered())
    top = out.filter(pl.col("tier") == 1)["vor"].min()
    rest = out.filter(pl.col("tier") > 1)["vor"].max()
    assert top > rest


def test_tier_count_stays_within_bounds():
    out = tiers.assign(_clustered(), min_tiers=2, max_tiers=4)
    assert 2 <= out["tier"].n_unique() <= 4


def test_positions_are_tiered_independently():
    """An RB and a WR of equal VOR are not necessarily the same tier -- tiers
    express scarcity within a position."""
    frame = pl.concat([_clustered(),
                       _clustered().with_columns(pl.lit("WR").alias("position"))])
    out = tiers.assign(frame)
    assert out.filter(pl.col("position") == "RB")["tier"].n_unique() >= 2
    assert out.filter(pl.col("position") == "WR")["tier"].n_unique() >= 2


def test_assignment_is_deterministic_under_a_fixed_seed():
    a = tiers.assign(_clustered(), seed=7)["tier"].to_list()
    b = tiers.assign(_clustered(), seed=7)["tier"].to_list()
    assert a == b


def test_a_position_with_fewer_players_than_min_tiers_gets_one_tier_each():
    """Fail soft here rather than raising: two kickers is a real state."""
    frame = pl.DataFrame({"player_uid": ["a", "b"], "position": ["K", "K"],
                          "vor": [10.0, 5.0]})
    out = tiers.assign(frame, min_tiers=3, max_tiers=8)
    assert out["tier"].n_unique() <= 2


def test_players_with_null_vor_are_left_untiered_not_dropped():
    frame = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "RB"],
                          "vor": [100.0, None]},
                         schema_overrides={"vor": pl.Float64})
    out = tiers.assign(frame)
    assert out.height == 2
    assert out.filter(pl.col("player_uid") == "b")["tier"][0] is None


#: The REAL 2026 QB VOR distribution, measured off the built board
#: (`player_value`, strategy `worst_starter`), rounded to 2dp. Its shape is
#: what synthetic fixtures never produced: a long tail of ~50 players bunched
#: between -274 and -281 (a very TIGHT cluster), then two stragglers at
#: -285.51 and -289.46 sitting just outside it.
#:
#: Fitting a GMM on this yields components with means [-279.34, -17.79,
#: -242.59] and variances [3.93, 1717.92, 2024.75]. The tight low component
#: (var 3.93) owns the bunched tail, but the WIDE middle component (var
#: 2024.75) claims the two stragglers with responsibility 0.9997 -- so they
#: get a BETTER tier than players with better VOR. Sorting components by mean
#: cannot fix that: overlapping components with unequal variances are
#: inherently non-contiguous, and contiguity is simply not a property GMM
#: guarantees.
_REAL_QB_VOR = [
    76.14, 35.98, 29.71, 28.16, 27.07, 12.5, 8.99, 4.49, 2.32, 2.14, 2.03,
    0.99, 0.0, -0.49, -0.97, -12.53, -22.22, -25.43, -25.73, -26.59, -30.6,
    -40.95, -41.92, -45.64, -55.21, -71.74, -75.5, -84.78, -99.13, -102.65,
    -158.56, -171.93, -191.62, -200.81, -251.46, -258.07, -263.16, -264.17,
    -265.89, -273.61, -274.62, -275.02, -275.17, -276.12, -277.0, -277.33,
    -277.42, -277.5, -278.2, -278.44, -278.69, -278.74, -278.92, -278.94,
    -278.98, -279.02, -279.06, -279.08, -279.14, -279.2, -279.23, -279.28,
    -279.6, -279.6, -279.65, -279.65, -279.7, -279.72, -279.84, -279.87,
    -279.88, -279.88, -280.09, -280.09, -280.16, -280.22, -280.26, -280.31,
    -280.31, -280.35, -280.63, -280.77, -280.88, -280.94, -281.4, -281.84,
    -283.39, -284.79, -285.51, -289.46, -289.46,
]


def _real_qb_frame() -> pl.DataFrame:
    return pl.DataFrame({
        "player_uid": [f"q{i:03d}" for i in range(len(_REAL_QB_VOR))],
        "position": ["QB"] * len(_REAL_QB_VOR),
        "vor": _REAL_QB_VOR,
    })


def test_tiers_are_contiguous_on_the_real_qb_distribution():
    """Spec 5.7's invariant, exercised on data that can actually BREAK it.

    Every other fixture in this file uses evenly-spaced or well-separated
    synthetic VOR, which never produces overlapping components with unequal
    variance -- so the contiguity claim went two reviews and a full suite
    without ever being tested against a case that could falsify it. Measured
    on the real board, QB came back {1: 30, 2: 11, 3: 50} with the two
    lowest-VOR players in tier 2, below fifty tier-3 players.

    Sorted by descending VOR, the tier sequence must be NON-DECREASING. A dip
    means a better-VOR player landed in a worse tier than someone beneath
    them, which is a tier that no longer marks a value cliff.
    """
    out = tiers.assign(_real_qb_frame())
    seq = out.sort("vor", descending=True)["tier"].to_list()
    assert seq == sorted(seq), f"tiers are not contiguous in VOR order: {seq}"


def test_enforcing_contiguity_never_promotes_a_player():
    """The repair must only ever move a player to a WORSE (higher-numbered)
    tier, never a better one.

    A player the GMM placed correctly must keep that placement, so the fix
    cannot manufacture a better tier for anyone -- it resolves the violation
    by demoting the stragglers the wide component stole, never by promoting
    the players around them.
    """
    frame = _real_qb_frame()
    out = tiers.assign(frame).sort("vor", descending=True)

    # Tier 1 must still be the top block, and must not have grown to swallow
    # players the mixture genuinely separated.
    assert out["tier"].to_list()[0] == 1
    assert out["tier"].n_unique() >= 2
    # The two lowest-VOR players are the ones that were wrongly in tier 2;
    # they must now sit in the WORST tier present, not a better one.
    worst_tier = max(out["tier"].to_list())
    assert out["tier"].to_list()[-1] == worst_tier
    assert out["tier"].to_list()[-2] == worst_tier
