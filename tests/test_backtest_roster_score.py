import polars as pl
import pytest

from ffdraft.backtest import roster_score
from ffdraft.engine import types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _actuals(rows, season=2024):
    return pl.DataFrame({
        "player_uid": [x[0] for x in rows], "season": [season] * len(rows),
        "week": [x[1] for x in rows], "stat": [x[2] for x in rows],
        "value": [float(x[3]) for x in rows]})


def test_only_starters_score(r):
    """A bench player's points do not count; a roster is worth its lineup.

    FIXTURE AMENDED (user ruling 2026-08-26): the plan wrote this with 300
    pass_yds, which CONTRADICTS its own Task 4. A 300-yard GAME clears the
    passing ladder's 200 and 300 thresholds, so under the per-game milestone
    rule that `test_milestone_bonuses_are_computed_from_real_per_game_rows`
    mandates -- and that Task 4's `[250, 350, 100] -> 1 + 2 + 0` already
    settled -- it is worth 12.0 + 2.0 = 14.0, not 12.0. The two tests differ
    only in which stat they use, so no reading satisfies both.

    The slip was in the fixture, not the rule: this test exists to prove the
    BENCH player's 400 yards are excluded, and 300 was chosen without noticing
    it trips the ladder. Dropped to 150 -- below the 200-yard first threshold
    -- so bench exclusion is tested without colliding with milestones, which
    stay covered by the test below and by the per-game tests further down.
    """
    roster = types.Roster(slots={"QB": ("qb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("qb1", 1, "pass_yds", 150), ("bench", 1, "pass_yds", 400)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(150 * 0.04)


def test_milestone_bonuses_are_computed_from_real_per_game_rows(r):
    """The backtest knows the past exactly -- it must not use the regression."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 120)])
    got = roster_score.score(roster, actuals, r)
    # 120 yds * 0.1 = 12.0, plus 1 (>=50) + 1 (>=100) = 2 bonus
    assert got == pytest.approx(12.0 + 2.0)


def test_return_yards_score_at_the_league_rate(r):
    roster = types.Roster(slots={"WR": ("wr1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("wr1", 1, "ret_yds", 100)])
    assert roster_score.score(roster, actuals, r) == pytest.approx(5.0)


def test_a_lost_fumble_costs_three_because_the_penalties_stack(r):
    """Confirmed intentional in this league -- do not 'fix' it."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "fumbles", 1), ("rb1", 1, "fumbles_lost", 1)])
    assert roster_score.score(roster, actuals, r) == pytest.approx(-3.0)


def test_a_player_with_no_actuals_scores_zero_rather_than_raising(r):
    """A drafted player who never played is a real outcome -- and a real cost."""
    roster = types.Roster(slots={"RB": ("ghost",)}, draft_slot=1, season=2024)
    assert roster_score.score(roster, _actuals([]), r) == pytest.approx(0.0)


def test_only_the_requested_season_is_scored(r):
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = pl.concat([_actuals([("rb1", 1, "rush_yds", 100)], season=2024),
                         _actuals([("rb1", 1, "rush_yds", 999)], season=2023)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(10.0 + 2.0)


# ---------------------------------------------------------------------------
# Beyond the brief's six: the two rules it states but does not pin down --
# per-GAME milestone accrual, and best-legal-lineup-each-week.
# ---------------------------------------------------------------------------


def test_the_same_threshold_pays_again_in_every_week_it_is_cleared(r):
    """Per-GAME thresholds accrue per game: 60 rushing yards in each of two
    weeks earns the 50-yard bonus TWICE."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 60), ("rb1", 2, "rush_yds", 60)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(120 * 0.1 + 1.0 + 1.0)


def test_per_game_accrual_is_not_a_season_total_thresholded_once(r):
    """FOUR 60-yard weeks pay 4 x 1pt = 4.0 under per-game accrual. A
    season-total implementation sees 240 yards, clears 50/100/150, and caps
    at three tiers = 3.0. The two answers differ, so this test can only pass
    if the accrual is genuinely per week."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    weeks = [("rb1", w, "rush_yds", 60) for w in range(1, 5)]
    got = roster_score.score(roster, _actuals(weeks), r)
    assert got == pytest.approx(240 * 0.1 + 4.0)
    assert got != pytest.approx(240 * 0.1 + 3.0)


def test_a_week_below_every_threshold_earns_no_bonus(r):
    """49 rushing yards is not 50. Fail closed on the boundary."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    got = roster_score.score(roster, _actuals([("rb1", 1, "rush_yds", 49)]), r)
    assert got == pytest.approx(4.9)


def test_the_threshold_is_inclusive_at_exactly_fifty(r):
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    got = roster_score.score(roster, _actuals([("rb1", 1, "rush_yds", 50)]), r)
    assert got == pytest.approx(5.0 + 1.0)


def test_passing_milestones_use_the_two_hundred_yard_ladder(r):
    """Passing thresholds are 200/300/400, not rushing's 50/100/150. A
    150-yard passing week earns nothing; the wrong ladder pays three points."""
    roster = types.Roster(slots={"QB": ("qb1",)}, draft_slot=1, season=2024)
    got = roster_score.score(roster, _actuals([("qb1", 1, "pass_yds", 150)]), r)
    assert got == pytest.approx(6.0)


def test_rushing_and_receiving_milestones_accrue_independently(r):
    """A 60/60 rush/receive week clears 50 in BOTH groups -- two bonuses. A
    pooled 120-yard yardage total would also pay 2, so the assertion below
    pins the linear points too, which a pooled implementation gets right;
    the discriminating case is the 40/40 split that follows."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 60), ("rb1", 1, "rec_yds", 60)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(6.0 + 6.0 + 1.0 + 1.0)


def test_yardage_is_not_pooled_across_milestone_groups(r):
    """40 rushing + 40 receiving clears NOTHING: neither group reaches 50.
    Pooling them into an 80-yard total would wrongly pay 1 point."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 40), ("rb1", 1, "rec_yds", 40)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(8.0)


def test_a_roster_with_more_startable_players_than_slots_starts_the_best(r):
    """League roster is QB1/RB1/WR2/TE1/FLEX2/K1/DEF1. Three QBs means
    exactly one starts each week, and it must be the best one."""
    roster = types.Roster(
        slots={"QB": ("good", "mid", "bad")}, draft_slot=1, season=2024)
    actuals = _actuals([
        ("good", 1, "pass_tds", 4), ("mid", 1, "pass_tds", 2),
        ("bad", 1, "pass_tds", 1)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(16.0)


def test_the_best_lineup_is_chosen_week_by_week_not_once_for_the_season(r):
    """Two QBs who alternate good weeks must BOTH start, in their own weeks.
    Choosing one starter for the whole season scores 24, not 48."""
    roster = types.Roster(slots={"QB": ("a", "b")}, draft_slot=1, season=2024)
    actuals = _actuals([
        ("a", 1, "pass_tds", 6), ("b", 1, "pass_tds", 0),
        ("a", 2, "pass_tds", 0), ("b", 2, "pass_tds", 6)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(48.0)


def test_flex_starts_the_best_leftovers_among_rb_wr_te(r):
    """One RB, three WRs, one TE. WR x2 take the top two WRs, RB and TE fill
    their own slots, and the two FLEX slots take what is left -- here only
    wr3 is still eligible."""
    roster = types.Roster(
        slots={"RB": ("rb1",), "WR": ("wr1", "wr2", "wr3"), "TE": ("te1",)},
        draft_slot=1, season=2024)
    actuals = _actuals([
        ("rb1", 1, "rush_tds", 1),   # 6
        ("wr1", 1, "rec_tds", 3),    # 18
        ("wr2", 1, "rec_tds", 2),    # 12
        ("wr3", 1, "rec_tds", 1),    # 6
        ("te1", 1, "rec_tds", 2),    # 12
    ])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(18.0 + 12.0 + 6.0 + 12.0 + 6.0)


def test_the_flex_takes_the_best_leftover_not_the_first_one(r):
    """Four RBs and one FLEX-competing leftover set: RB1 fills the RB slot,
    and the two FLEX slots must take the NEXT two best, not an arbitrary
    two. Ordering rb tuple worst-first makes a naive take-in-order
    implementation score 6 + 12 + 18 = 36 instead of 6 + 30 + 24 = 60."""
    roster = types.Roster(
        slots={"RB": ("rb_worst", "rb_bad", "rb_good", "rb_best")},
        draft_slot=1, season=2024)
    actuals = _actuals([
        ("rb_worst", 1, "rush_tds", 1),  # 6
        ("rb_bad", 1, "rush_tds", 2),    # 12
        ("rb_good", 1, "rush_tds", 4),   # 24
        ("rb_best", 1, "rush_tds", 5),   # 30
    ])
    # RB slot: rb_best 30. FLEX x2: rb_good 24 and rb_bad 12. rb_worst benched.
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(30.0 + 24.0 + 12.0)


def test_a_second_te_competes_for_flex_and_can_be_benched(r):
    """TE1 is dedicated so the best TE always starts. A second TE competes
    for flex against spare RB/WRs and loses when it is worse."""
    roster = types.Roster(
        slots={"TE": ("te1", "te2"), "RB": ("rb1", "rb2"),
               "WR": ("wr1", "wr2", "wr3")},
        draft_slot=1, season=2024)
    actuals = _actuals([
        ("te1", 1, "rec_tds", 3),   # 18 -> TE slot
        ("te2", 1, "rec_tds", 1),   # 6  -> benched
        ("rb1", 1, "rush_tds", 3),  # 18 -> RB slot
        ("rb2", 1, "rush_tds", 2),  # 12 -> FLEX
        ("wr1", 1, "rec_tds", 3),   # 18 -> WR slot
        ("wr2", 1, "rec_tds", 2),   # 12 -> WR slot
        ("wr3", 1, "rec_tds", 2),   # 12 -> FLEX
    ])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(18.0 + 18.0 + 18.0 + 12.0 + 12.0 + 12.0)


def test_a_deep_bench_really_is_left_out(r):
    """Six WRs, two WR slots plus two flex slots: the two worst never score."""
    roster = types.Roster(
        slots={"WR": tuple(f"wr{i}" for i in range(1, 7))},
        draft_slot=1, season=2024)
    actuals = _actuals([(f"wr{i}", 1, "rec_tds", 7 - i) for i in range(1, 7)])
    # wr1 36, wr2 30, wr3 24, wr4 18, wr5 12, wr6 6. Four starters -> 108.
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(108.0)


def test_a_negative_starter_still_starts_when_no_alternative_exists(r):
    """Fail closed, not clamp: a roster of one bad QB is genuinely negative."""
    roster = types.Roster(slots={"QB": ("qb1",)}, draft_slot=1, season=2024)
    got = roster_score.score(roster, _actuals([("qb1", 1, "pass_ints", 2)]), r)
    assert got == pytest.approx(-6.0)


def test_a_bench_player_with_a_huge_week_cannot_leak_into_the_total(r):
    """One QB slot, two QBs: the backup's 400-yard week must not appear.
    Summing everyone would give 24 + 3 + 16 + 2 = 45.0 here."""
    roster = types.Roster(slots={"QB": ("starter", "backup")},
                          draft_slot=1, season=2024)
    actuals = _actuals([("starter", 1, "pass_yds", 600),
                        ("backup", 1, "pass_yds", 400)])
    # starter: 24.0 linear + 3 milestone tiers (200/300/400) = 27.0.
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(27.0)


def test_kickers_are_never_flex_eligible(r):
    """A second K has no slot to fill: FLEX is W/R/T only."""
    roster = types.Roster(slots={"K": ("k1", "k2")}, draft_slot=1, season=2024)
    actuals = _actuals([("k1", 1, "fg_50p", 2), ("k2", 1, "fg_50p", 2)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(10.0)


def test_defenses_are_never_flex_eligible(r):
    roster = types.Roster(slots={"DEF": ("d1", "d2")}, draft_slot=1, season=2024)
    actuals = _actuals([("d1", 1, "def_sacks", 3), ("d2", 1, "def_sacks", 3)])
    assert roster_score.score(roster, actuals, r) == pytest.approx(3.0)


def test_a_defense_scores_through_the_tiered_tables(r):
    roster = types.Roster(slots={"DEF": ("def1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("def1", 1, "def_sacks", 3), ("def1", 1, "def_pa", 0)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(3.0 + 10.0)


def test_an_absent_def_pa_is_not_read_as_a_shutout(r):
    """Null is never zero. A week with no def_pa row must not collect +10."""
    roster = types.Roster(slots={"DEF": ("def1",)}, draft_slot=1, season=2024)
    got = roster_score.score(roster, _actuals([("def1", 1, "def_sacks", 3)]), r)
    assert got == pytest.approx(3.0)


def test_a_null_stat_value_contributes_nothing_rather_than_zero(r):
    """Null is never zero -- and for def_pa the difference is +10 points."""
    roster = types.Roster(slots={"DEF": ("def1",)}, draft_slot=1, season=2024)
    actuals = pl.DataFrame({
        "player_uid": ["def1", "def1"], "season": [2024, 2024],
        "week": [1, 1], "stat": ["def_sacks", "def_pa"],
        "value": [3.0, None]})
    assert roster_score.score(roster, actuals, r) == pytest.approx(3.0)


def test_an_empty_roster_scores_zero(r):
    roster = types.Roster(slots={}, draft_slot=1, season=2024)
    got = roster_score.score(roster, _actuals([("x", 1, "rush_yds", 100)]), r)
    assert got == pytest.approx(0.0)


def test_actuals_for_players_outside_the_roster_are_ignored_entirely(r):
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 100),
                        ("someone_else", 1, "rush_yds", 5000)])
    assert roster_score.score(roster, actuals, r) == pytest.approx(12.0)


def test_the_result_is_always_a_float(r):
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    assert isinstance(roster_score.score(roster, _actuals([]), r), float)


def test_scoring_does_not_mutate_the_actuals_frame(r):
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 100)])
    before = actuals.height
    roster_score.score(roster, actuals, r)
    assert actuals.height == before
    assert actuals.columns == ["player_uid", "season", "week", "stat", "value"]


def test_the_module_does_not_depend_on_the_milestone_regression(r):
    """The backtest knows the past exactly. Importing the predictive model
    here would silently swap measured bonuses for fitted ones."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(roster_score))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imported.add(mod)
            imported.update(f"{mod}.{a.name}" for a in node.names)
    assert not any("milestone" in name for name in imported), sorted(imported)
