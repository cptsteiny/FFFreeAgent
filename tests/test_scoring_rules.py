import pytest

from ffdraft.scoring import rules


def test_loads_the_real_league_file(tmp_path):
    r = rules.load_rules("league.toml")
    assert r.teams == 12
    assert r.points_per_unit["rec"] == 1.0          # full PPR, not Yahoo's 0.5
    assert r.points_per_unit["pass_ints"] == -3.0   # not Yahoo's -1


def test_fumble_penalties_both_load_because_they_stack():
    """A lost fumble costs -3 in this league: -1 fumbles AND -2 fumbles_lost."""
    r = rules.load_rules("league.toml")
    assert r.points_per_unit["fumbles"] == -1.0
    assert r.points_per_unit["fumbles_lost"] == -2.0


def test_draft_pool_size_is_derived_from_the_roster_not_hardcoded():
    """12 teams x (9 starters + 6 bench) = 180. Phase 0 used a hardcoded 300."""
    r = rules.load_rules("league.toml")
    assert r.draft_pool_size() == 180


def test_tiered_tables_select_the_highest_bound_at_or_below_the_value():
    r = rules.load_rules("league.toml")
    assert r.dst_points_allowed_value(0) == 10.0
    assert r.dst_points_allowed_value(10) == 3.0     # falls in the 7-13 tier
    assert r.dst_points_allowed_value(99) == -3.0    # 35+ tier
    assert r.dst_yards_allowed_value(250) == 1.0


def test_an_unknown_stat_name_in_the_file_is_rejected(tmp_path):
    """Fail closed: a typo'd stat would silently score nothing forever."""
    bad = tmp_path / "bad.toml"
    bad.write_text(
        '[league]\nleague_id="x"\nname="x"\nteams=12\nbench_slots=6\n'
        '[roster]\nQB=1\n'
        '[scoring]\nrush_ydz=0.1\n'
    )
    with pytest.raises(ValueError, match="rush_ydz"):
        rules.load_rules(bad)
