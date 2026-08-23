import json
from pathlib import Path

import polars as pl
import pytest

from ffdraft.projections import vocabulary
from ffdraft.projections.sources import fantasypros_proj

FIXTURES = Path(__file__).parent / "fixtures"


def _payload(name):
    return json.loads((FIXTURES / f"proj_fantasypros_{name}.json").read_text())


def test_to_records_emits_the_canonical_schema():
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df.columns == vocabulary.PROJECTION_COLUMNS
    assert df.height > 0


def test_source_player_id_is_the_fantasypros_id():
    """player_xref stores source='fantasypros' keyed on fpid, so the adapter
    must emit fpid -- not mflid -- or the join to Phase 0 identities misses."""
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["source"][0] == "fantasypros"
    assert df["source_player_id"].null_count() == 0


def test_player_uid_is_left_null_for_the_pipeline_to_fill():
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["player_uid"].null_count() == df.height


def test_receptions_map_from_rec_rec_to_rec():
    """The vocabulary seam: FantasyPros says rec_rec, we say rec."""
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["rec"].drop_nulls().len() > 0


def test_fantasy_points_columns_are_not_carried():
    """Parent spec 3.2: store stat lines, never fantasy points -- theirs are
    scored under someone else's rules."""
    df = fantasypros_proj.to_records(_payload("rb"))
    for banned in ("points", "points_ppr", "points_half"):
        assert banned not in df.columns


def test_kicker_distance_tiers_are_null_not_invented():
    """FantasyPros emits aggregate fg only. Distributing it across tiers would
    invent data, so every tier stays None."""
    df = fantasypros_proj.to_records(_payload("k"))
    for tier in ("fg_0_19", "fg_20_29", "fg_30_39", "fg_40_49", "fg_50p"):
        assert df[tier].null_count() == df.height


def test_a_stat_the_source_omits_is_null_not_zero():
    """RBs have no passing stats. That must read as None (no projection),
    never 0.0 (a projection of zero)."""
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["pass_yds"].null_count() == df.height


def test_empty_payload_returns_the_empty_frame():
    df = fantasypros_proj.to_records({"players": []})
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS
