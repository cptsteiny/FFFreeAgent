"""Sleeper ADP adapter tests. No network: every payload is a committed fixture.

The single most important assertion in this file is the 999 sentinel one --
Sleeper marks "undrafted" with a literal 999.0 in `adp_ppr` (58% of all rows,
measured live 2026-08-23), and storing that as a real ADP would corrupt any
average against a second source.
"""
import json
from pathlib import Path

import polars as pl

from ffdraft.data.sources import sleeper
from ffdraft.data.sources.fantasypros import ADP_COLUMNS

FIXTURES = Path(__file__).parent / "fixtures"

#: The shared ADP schema, with fantasypros' id column swapped for sleeper's.
SLEEPER_ADP_COLUMNS = ["sleeper_id"] + ADP_COLUMNS[1:]


def _payload(name="sleeper_adp_wr.json"):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _by_id(df: pl.DataFrame, sleeper_id: str) -> dict:
    return df.filter(pl.col("sleeper_id") == sleeper_id).to_dicts()[0]


def test_the_999_sentinel_maps_to_none_not_a_late_adp():
    """999 means UNDRAFTED, not "drafted 999th". Averaging a stored 999
    against a real 229 yields a meaningless ~614. Absence of an ADP is not a
    very-late ADP -- it is null, and it is never 0.0 either."""
    df = sleeper.projections_to_adp(_payload())
    sentinel_row = _by_id(df, "9759")  # adp_ppr == 999.0 in the fixture
    assert sentinel_row["adp"] is None
    assert sentinel_row["adp"] != 999.0
    assert sentinel_row["adp"] != 0.0
    # And nothing anywhere in the frame smuggled the sentinel through.
    assert df.filter(pl.col("adp") == 999.0).height == 0
    assert df.filter(pl.col("adp") == 0.0).height == 0


def test_a_genuine_adp_value_is_carried_through():
    df = sleeper.projections_to_adp(_payload())
    assert _by_id(df, "7564")["adp"] == 3.5
    assert _by_id(df, "9493")["adp"] == 4.9


def test_an_absent_adp_ppr_maps_to_none():
    payload = [{"player_id": "9999", "stats": {"gp": 18.0},
                "player": {"first_name": "No", "last_name": "Adp",
                           "position": "WR", "team": "DET"}}]
    df = sleeper.projections_to_adp(payload)
    assert df["adp"][0] is None


def test_a_missing_stats_block_maps_to_none():
    payload = [{"player_id": "9999",
                "player": {"first_name": "No", "last_name": "Stats",
                           "position": "WR", "team": "DET"}}]
    df = sleeper.projections_to_adp(payload)
    assert df["adp"][0] is None


def test_frame_matches_the_shared_adp_column_schema():
    df = sleeper.projections_to_adp(_payload())
    assert df.columns == SLEEPER_ADP_COLUMNS
    assert df.schema["adp"] == pl.Float64
    assert df.schema["sleeper_id"] == pl.Utf8
    assert df.height > 0


def test_ids_and_names_are_native_sleeper_values():
    df = sleeper.projections_to_adp(_payload())
    row = _by_id(df, "7564")
    assert row["display_name"] == "Ja'Marr Chase"
    assert row["position"] == "WR"
    assert row["team_abbr"] == "CIN"
    assert row["merge_name"]
    assert df["sleeper_id"].null_count() == 0
    assert df["sleeper_id"].dtype == pl.Utf8


def test_dst_rows_resolve_to_team_identity():
    """DEF rows key off the team abbreviation (player_id == 'LAR'), carry no
    last_name, and must land as position DST with a canonical team."""
    df = sleeper.projections_to_adp(_payload("proj_sleeper_def.json"))
    row = _by_id(df, "LAR")
    assert row["position"] == "DST"
    assert row["team_abbr"] == "LAR"
    assert row["adp"] == 89.0
    assert df.filter(pl.col("position") != "DST").height == 0


def test_empty_payload_returns_an_empty_frame_with_the_schema():
    df = sleeper.projections_to_adp([])
    assert df.height == 0
    assert df.columns == SLEEPER_ADP_COLUMNS


def test_rows_without_a_player_id_are_dropped():
    payload = [{"stats": {"adp_ppr": 12.0},
                "player": {"first_name": "No", "last_name": "Id",
                           "position": "WR", "team": "DET"}}]
    assert sleeper.projections_to_adp(payload).height == 0


def test_player_id_is_stringified_uniformly():
    payload = [{"player_id": 1875, "stats": {"adp_ppr": 12.0},
                "player": {"first_name": "Num", "last_name": "Id",
                           "position": "WR", "team": "DET"}}]
    df = sleeper.projections_to_adp(payload)
    assert df["sleeper_id"][0] == "1875"


def test_kicker_fixture_carries_real_adp():
    df = sleeper.projections_to_adp(_payload("proj_sleeper_k.json"))
    assert df["adp"].null_count() == 0
    assert df.filter(pl.col("position") != "K").height == 0
