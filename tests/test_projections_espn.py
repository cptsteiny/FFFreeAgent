import json
from pathlib import Path

from ffdraft.projections import vocabulary
from ffdraft.projections.sources import espn_proj

FIXTURES = Path(__file__).parent / "fixtures"


def _payload():
    return json.loads((FIXTURES / "proj_espn_players.json").read_text())


def test_to_records_emits_the_canonical_schema():
    df = espn_proj.to_records(_payload(), 2026)
    assert df.columns == vocabulary.PROJECTION_COLUMNS


def test_source_and_id_are_espn_native():
    df = espn_proj.to_records(_payload(), 2026)
    if df.height:
        assert df["source"][0] == "espn"
        assert df["source_player_id"].null_count() == 0


def test_numeric_stat_ids_are_translated_to_canonical_names():
    """ESPN keys stats by number: 24=rush_yds, 53=rec. A player with a known
    projection must surface real values under the canonical names."""
    payload = {"players": [{
        "id": 4362238,
        "player": {"id": 4362238, "fullName": "Test Back", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"24": 1153.1, "25": 10.8, "42": 566.6, "53": 60.3}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 1
    assert df["rush_yds"][0] == 1153.1
    assert df["rec"][0] == 60.3


def test_a_projection_from_the_wrong_season_is_never_used():
    """THE TRAP: a season-total projection row can carry a different seasonId.
    Taking it would silently price the board off last year's projection."""
    payload = {"players": [{
        "id": 1,
        "player": {"id": 1, "fullName": "Stale Guy", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2025,
             "stats": {"24": 999.0}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 0


def test_actuals_are_not_mistaken_for_projections():
    """statSourceId 0 is actual production, not a projection."""
    payload = {"players": [{
        "id": 2,
        "player": {"id": 2, "fullName": "Actual Guy", "stats": [
            {"statSourceId": 0, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"24": 500.0}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 0


def test_weekly_splits_are_not_mistaken_for_season_totals():
    """statSplitTypeId 1 is per-week; the board needs season totals."""
    payload = {"players": [{
        "id": 3,
        "player": {"id": 3, "fullName": "Weekly Guy", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 1, "seasonId": 2026,
             "scoringPeriodId": 13, "stats": {"24": 80.0}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 0


def test_empty_payload_returns_the_empty_frame():
    df = espn_proj.to_records({"players": []}, 2026)
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS


def test_kicker_tier_mapping_populates_50p_and_40_49_but_not_under_40():
    """74->fg_50p and 77->fg_40_49 are real ESPN fields; ESPN's id 80 is one
    combined under-40 bucket, so fg_0_19/fg_20_29/fg_30_39 must stay null
    rather than have the aggregate invented into three tiers."""
    payload = {"players": [{
        "id": 99,
        "player": {"id": 99, "fullName": "Test Kicker", "defaultPositionId": 5,
                    "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"74": 7.0, "77": 9.2, "80": 19.2, "86": 46.0, "88": 0.9}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 1
    assert df["fg_50p"][0] == 7.0
    assert df["fg_40_49"][0] == 9.2
    assert df["xp_made"][0] == 46.0
    assert df["xp_miss"][0] == 0.9
    assert df["fg_0_19"][0] is None
    assert df["fg_20_29"][0] is None
    assert df["fg_30_39"][0] is None
    assert df["fg_miss_0_19"][0] is None
    assert df["fg_miss_20_29"][0] is None
    assert df["fg_miss_30_39"][0] is None


def test_def_ya_comes_from_per_game_id_137_not_season_total_id_127():
    """id 137 is the per-game yards-allowed average; id 127 is the 5,452-yard
    season total. Feeding 127 would park every defense in the bottom tier."""
    payload = {"players": [{
        "id": 100,
        "player": {"id": 100, "fullName": "Test DST", "defaultPositionId": 16,
                    "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"137": 320.75, "127": 5452.77}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 1
    assert df["def_ya"][0] == 320.75


def test_fumbles_stay_null_from_espn():
    """ESPN's fumble ids (68/72/73) could not be confidently identified and
    are deliberately omitted from the mapping -- fumbles must stay null even
    when those ids are present in the payload."""
    payload = {"players": [{
        "id": 101,
        "player": {"id": 101, "fullName": "Test Runner", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"24": 900.0, "68": 2.63, "72": 1.26, "73": 1.26}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 1
    assert df["fumbles"][0] is None
    assert df["fumbles_lost"][0] is None


def test_fixture_players_include_kicker_and_dst_rows():
    """The committed fixture must actually exercise the K and DST mappings,
    not just offense -- captured at limit=40 to reach past the top of the
    ownership sort into these positions."""
    df = espn_proj.to_records(_payload(), 2026)
    assert (df["fg_50p"].drop_nulls().len() > 0) or (df["xp_made"].drop_nulls().len() > 0)
    assert df["def_ya"].drop_nulls().len() > 0
