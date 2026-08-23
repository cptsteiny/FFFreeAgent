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


# --------------------------------------------------------------------------
# DST. Six canonical stats previously had ZERO test coverage -- only RB and K
# fixtures existed -- and they are the silent-swap class: a wrong or swapped
# mapping yields confidently wrong numbers with no failure anywhere. The
# all-null outcome is especially quiet for DSTs because def_pa/def_ya are
# LEGITIMATELY null from this source, so a reviewer eyeballing a DST row sees
# mostly nulls either way.
#
# Two singular/plural traps live in this very table and are both easy to
# "correct" wrongly: native `def_sack` (singular) -> canonical `def_sacks`
# (plural), and native `def_retd` (no underscore) -> canonical `def_ret_td`
# (with one).
#
# The fixture is a real captured DST response (12 teams). Every expected value
# below is read from it, so a swapped mapping fails rather than being masked by
# two stats that happen to share a magnitude.
# --------------------------------------------------------------------------

#: The Houston row, first in the fixture. Native key -> value, straight from
#: the captured payload. Deliberately spelled out rather than re-read from the
#: fixture inside the test: an assertion that derives its expectation from the
#: same mapping it is testing cannot fail.
_HOU_NATIVE = {
    "def_sack": 49.47,
    "def_int": 14.44,
    "def_td": 2.81,
    "def_safety": 1.0,
    "def_fr": 11.61,
    "def_retd": 1.0,
    "def_ff": 18.33,
}


def _hou(df):
    """The Houston Texans row (fpid 8120) as a dict."""
    return df.filter(pl.col("source_player_id") == "8120").to_dicts()[0]


def test_dst_maps_every_one_of_the_six_canonical_stats():
    """All six DST mappings carry REAL values, each pinned to its own distinct
    number so a swap between any two of them fails."""
    row = _hou(fantasypros_proj.to_records(_payload("dst")))

    assert row["def_sacks"] == pytest.approx(_HOU_NATIVE["def_sack"])
    assert row["def_int"] == pytest.approx(_HOU_NATIVE["def_int"])
    assert row["def_fr"] == pytest.approx(_HOU_NATIVE["def_fr"])
    assert row["def_td"] == pytest.approx(_HOU_NATIVE["def_td"])
    assert row["def_safety"] == pytest.approx(_HOU_NATIVE["def_safety"])
    assert row["def_ret_td"] == pytest.approx(_HOU_NATIVE["def_retd"])


def test_dst_sack_mapping_survives_the_singular_plural_trap():
    """Native `def_sack` is SINGULAR; canonical `def_sacks` is PLURAL.
    'Fixing' either spelling to match the other silently nulls the column."""
    df = fantasypros_proj.to_records(_payload("dst"))
    assert "def_sacks" in df.columns
    # Non-null for every team in the fixture, not just one.
    assert df["def_sacks"].null_count() == 0
    assert df["def_sacks"].min() > 0


def test_dst_return_td_mapping_survives_the_underscore_trap():
    """Native `def_retd` (no underscore before td) -> canonical `def_ret_td`
    (with one). Also distinct from the OFFENSIVE `ret_tds`, which is scored
    separately and must not be written from a DST payload."""
    df = fantasypros_proj.to_records(_payload("dst"))
    row = _hou(df)
    assert row["def_ret_td"] == pytest.approx(_HOU_NATIVE["def_retd"])
    # The offensive return-TD column is a DIFFERENT canonical stat; FantasyPros
    # sends no `ret_tds` key on a DST payload, so it must stay null.
    assert df["ret_tds"].null_count() == df.height


def test_dst_forced_fumbles_never_leak_into_fumble_recoveries():
    """`def_ff` (forced fumbles) is deliberately NOT mapped: it is a different
    stat from `def_fr` (fumble recoveries) and has no canonical entry. In the
    fixture Houston shows def_ff=18.33 against def_fr=11.61, so mapping the
    wrong one would overstate the recovery column by half."""
    df = fantasypros_proj.to_records(_payload("dst"))
    row = _hou(df)

    assert row["def_fr"] == pytest.approx(_HOU_NATIVE["def_fr"])
    assert row["def_fr"] != pytest.approx(_HOU_NATIVE["def_ff"])
    # And it must not have been smuggled in under any column name.
    assert "def_ff" not in df.columns
    for value in row.values():
        if isinstance(value, float):
            assert value != pytest.approx(_HOU_NATIVE["def_ff"])


def test_dst_unprojected_stats_stay_null_not_zero():
    """def_pa_a..g are structurally present for all 32 teams but are literally
    0 in every case -- semantically empty. Mapping them would write a
    FABRICATED ZERO into a scoring-relevant field. def_ya/def_block/
    def_4th_stop/def_xp_ret have no FantasyPros field at all."""
    df = fantasypros_proj.to_records(_payload("dst"))
    for stat in ("def_pa", "def_ya", "def_block", "def_4th_stop", "def_xp_ret"):
        assert df[stat].null_count() == df.height, stat


def test_dst_payload_carries_no_fantasy_points():
    """The DST payload ships points/points_ppr/points_half like every other
    position; they are dropped at the adapter boundary."""
    df = fantasypros_proj.to_records(_payload("dst"))
    for banned in ("points", "points_ppr", "points_half"):
        assert banned not in df.columns


def test_dst_offensive_stats_are_null_not_zero():
    """A DST projects no passing or rushing. That must read as None (no
    projection), never 0.0 (a projection of zero)."""
    df = fantasypros_proj.to_records(_payload("dst"))
    for stat in ("pass_yds", "rush_yds", "rec_yds", "rec", "xp_made"):
        assert df[stat].null_count() == df.height, stat


def test_dst_source_player_id_is_the_fpid():
    """Same xref-join requirement as every other position: fpid, not mflid.
    Houston is fpid 8120 / mflid 532 in the fixture."""
    df = fantasypros_proj.to_records(_payload("dst"))
    assert "8120" in set(df["source_player_id"])
    assert "532" not in set(df["source_player_id"])
