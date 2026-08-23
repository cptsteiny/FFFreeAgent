import json
from pathlib import Path

from ffdraft.projections import vocabulary
from ffdraft.projections.sources import sleeper_proj

FIXTURES = Path(__file__).parent / "fixtures"


def _payload(name="proj_sleeper_rb.json"):
    return json.loads((FIXTURES / name).read_text())


def test_to_records_emits_the_canonical_schema():
    df = sleeper_proj.to_records(_payload())
    assert df.columns == vocabulary.PROJECTION_COLUMNS
    assert df.height > 0


def test_source_and_id_are_sleeper_native():
    df = sleeper_proj.to_records(_payload())
    assert df["source"][0] == "sleeper"
    assert df["source_player_id"].null_count() == 0


def test_singular_native_names_map_to_plural_canonical_ones():
    """Sleeper says rush_yd, we say rush_yds. Mapping the wrong one yields a
    silently all-null column, so this asserts real values arrive."""
    df = sleeper_proj.to_records(_payload())
    assert df["rush_yds"].drop_nulls().len() > 0
    assert df["rec_yds"].drop_nulls().len() > 0


def test_two_point_conversions_are_summed_across_play_types():
    """Sleeper splits 2PT by pass/rush/rec; the canonical vocabulary has one."""
    payload = [{
        "player_id": "9999",
        "stats": {"rush_2pt": 1.0, "rec_2pt": 2.0},
    }]
    df = sleeper_proj.to_records(payload)
    assert df["two_pt"][0] == 3.0


def test_two_point_is_null_when_no_play_type_is_present():
    """Absent means unprojected, not zero."""
    payload = [{"player_id": "9999", "stats": {"rush_yd": 100.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["two_pt"][0] is None


def test_prescored_points_and_adp_are_not_carried():
    df = sleeper_proj.to_records(_payload())
    for banned in ("pts_ppr", "pts_half_ppr", "pts_std", "adp_ppr"):
        assert banned not in df.columns


def test_empty_payload_returns_the_empty_frame():
    df = sleeper_proj.to_records([])
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS


# --- Kicker distance tiers (addendum: Sleeper DOES project these) ---

def test_kicker_distance_tiers_map_to_canonical_fg_columns():
    df = sleeper_proj.to_records(_payload("proj_sleeper_k.json"))
    assert df["fg_40_49"].drop_nulls().len() > 0
    assert df["fg_50p"].drop_nulls().len() > 0
    assert df["xp_made"].drop_nulls().len() > 0
    assert df["xp_miss"].drop_nulls().len() > 0


def test_kicker_tiers_with_no_canonical_home_are_null():
    """fg_0_19/20_29/30_39 and all fg_miss_* have no Sleeper source data and
    Sleeper's fgmiss_40_49/50p have no canonical home (league only penalizes
    misses inside 40), so these must stay null, not be backfilled with 0."""
    df = sleeper_proj.to_records(_payload("proj_sleeper_k.json"))
    for col in (
        "fg_0_19", "fg_20_29", "fg_30_39",
        "fg_miss_0_19", "fg_miss_20_29", "fg_miss_30_39",
    ):
        assert df[col].null_count() == df.height


def test_kicker_payload_does_not_carry_dropped_fields():
    df = sleeper_proj.to_records(_payload("proj_sleeper_k.json"))
    for banned in ("fgm_yds", "gp", "pts_ppr", "adp_ppr"):
        assert banned not in df.columns


# --- Defense / special teams ---

def test_def_stats_map_to_canonical_columns():
    df = sleeper_proj.to_records(_payload("proj_sleeper_def.json"))
    assert df["def_sacks"].drop_nulls().len() > 0
    assert df["def_int"].drop_nulls().len() > 0
    assert df["def_fr"].drop_nulls().len() > 0
    assert df["def_block"].drop_nulls().len() > 0
    assert df["def_ret_td"].drop_nulls().len() > 0
    assert df["def_td"].drop_nulls().len() > 0


def test_def_pa_and_def_ya_are_null_not_game_counts():
    """pts_allow_0 / yds_allow_0_100 are bucket game-counts, not the
    points-allowed / yards-allowed averages def_pa/def_ya represent."""
    df = sleeper_proj.to_records(_payload("proj_sleeper_def.json"))
    assert df["def_pa"].null_count() == df.height
    assert df["def_ya"].null_count() == df.height


def test_def_source_player_id_is_team_code_string():
    df = sleeper_proj.to_records(_payload("proj_sleeper_def.json"))
    assert df["source_player_id"].null_count() == 0
    assert df["source_player_id"].dtype == vocabulary.SCHEMA["source_player_id"]


# --- pr_td / pass_int_td collisions (both now map, summed with peers) ---

def test_pr_td_alone_maps_to_def_ret_td():
    payload = [{"player_id": "HOU", "stats": {"pr_td": 1.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["def_ret_td"][0] == 1.0


def test_def_kr_td_and_pr_td_together_sum_into_def_ret_td():
    payload = [{"player_id": "LAR", "stats": {"def_kr_td": 1.0, "pr_td": 2.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["def_ret_td"][0] == 3.0


def test_def_ret_td_is_null_when_neither_return_td_present():
    payload = [{"player_id": "NE", "stats": {"def_sacks": 1.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["def_ret_td"][0] is None


def test_pass_int_td_alone_maps_to_def_td():
    payload = [{"player_id": "JAX", "stats": {"pass_int_td": 2.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["def_td"][0] == 2.0


def test_def_fum_td_and_pass_int_td_together_sum_into_def_td():
    payload = [{"player_id": "MIN", "stats": {"def_fum_td": 1.0, "pass_int_td": 1.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["def_td"][0] == 2.0


def test_def_td_is_null_when_neither_defensive_td_present():
    payload = [{"player_id": "SEA", "stats": {"def_sacks": 1.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["def_td"][0] is None
