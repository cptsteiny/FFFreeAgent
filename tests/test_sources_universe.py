import json

import polars as pl

from ffdraft.data.sources import espn, nflverse, sleeper

SEED_COLUMNS = [
    "source_player_id", "display_name", "merge_name", "position", "team_abbr",
    "birthdate", "gsis_id", "mfl_id", "yahoo_id", "sleeper_id", "espn_id", "fantasypros_id",
]

_BAD_ID_STRINGS = {"", "None", "nan", "NaN", "null"}


def _assert_no_bad_id_strings(out: pl.DataFrame) -> None:
    for col in ("source_player_id", "yahoo_id", "sleeper_id", "espn_id"):
        vals = [v for v in out[col].to_list() if v is not None]
        for v in vals:
            assert v not in _BAD_ID_STRINGS, f"{col} has junk string {v!r}"
            assert not v.endswith(".0"), f"{col} has float-artifact string {v!r}"


def test_sleeper_to_records_shape(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    out = sleeper.to_records(payload)
    assert out.columns == SEED_COLUMNS
    assert out.height > 0
    assert out["source_player_id"].null_count() == 0


def test_sleeper_normalizes_position_and_team(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    out = sleeper.to_records(payload)
    assert set(out["position"].unique()) <= {
        "QB", "RB", "WR", "TE", "K", "DST", "LB", "DB", "DL", "OL", "", "NA",
    }


def test_sleeper_maps_defense_entries_to_dst():
    payload = {"BUF": {"player_id": "BUF", "position": "DEF", "team": "BUF",
                       "first_name": "Buffalo", "last_name": "Bills"}}
    out = sleeper.to_records(payload)
    assert out["position"][0] == "DST"
    assert out["team_abbr"][0] == "BUF"


def test_sleeper_all_32_dsts_resolve(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    out = sleeper.to_records(payload)
    dsts = out.filter(pl.col("position") == "DST")
    assert dsts.height == 32
    assert dsts["team_abbr"].null_count() == 0
    assert dsts["team_abbr"].n_unique() == 32


def test_sleeper_def_rows_resolve_despite_null_full_name(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    raw_def = payload["HOU"]
    assert raw_def.get("full_name") is None
    out = sleeper.to_records(payload)
    row = out.filter(pl.col("source_player_id") == "HOU")
    assert row.height == 1
    assert row["team_abbr"][0] == "HOU"
    assert row["position"][0] == "DST"
    assert row["display_name"][0]


def test_sleeper_no_bad_id_strings(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    out = sleeper.to_records(payload)
    _assert_no_bad_id_strings(out)


def test_espn_to_records_shape(fixtures_dir):
    payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
    out = espn.to_records(payload, teams)
    assert out.columns == SEED_COLUMNS
    assert out.height > 0


def test_espn_team_resolution_works(fixtures_dir):
    payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
    out = espn.to_records(payload, teams)
    # Not all-empty: real abbreviations show up.
    assert "KC" in out["team_abbr"].to_list() or "IND" in out["team_abbr"].to_list()
    assert out["team_abbr"].null_count() == 0


def test_espn_pro_team_id_zero_maps_to_fa():
    payload = [{"defaultPositionId": 3, "fullName": "Free Agent Guy", "firstName": "Free",
                "lastName": "Agent", "id": 999999, "proTeamId": 0}]
    teams = {"0": "FA"}
    out = espn.to_records(payload, teams)
    assert out["team_abbr"][0] == "FA"


def test_espn_numeric_positions_map_correctly():
    teams = {"1": "ATL"}
    cases = [(1, "QB"), (2, "RB"), (3, "WR"), (4, "TE"), (5, "K"), (16, "DST")]
    payload = [
        {"defaultPositionId": pid, "fullName": f"Player {pid}", "firstName": "Player",
         "lastName": str(pid), "id": 1000 + pid, "proTeamId": 1}
        for pid, _ in cases
    ]
    out = espn.to_records(payload, teams)
    got = dict(zip(out["source_player_id"].to_list(), out["position"].to_list()))
    for pid, expected in cases:
        assert got[str(1000 + pid)] == expected


def test_espn_all_32_dsts_resolve_to_canonical_team(fixtures_dir):
    payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
    out = espn.to_records(payload, teams)
    dsts = out.filter(pl.col("position") == "DST")
    assert dsts.height == 32
    assert dsts["team_abbr"].null_count() == 0
    assert dsts["team_abbr"].n_unique() == 32


def test_espn_no_bad_id_strings(fixtures_dir):
    payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())
    out = espn.to_records(payload, teams)
    _assert_no_bad_id_strings(out)


def test_sleeper_and_espn_schemas_match_nflverse(fixtures_dir):
    sleeper_payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    espn_payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())

    raw = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")
    nflverse_out = nflverse.to_records(raw)

    sleeper_out = sleeper.to_records(sleeper_payload)
    espn_out = espn.to_records(espn_payload, teams)

    assert sleeper_out.schema == nflverse_out.schema
    assert espn_out.schema == nflverse_out.schema
    assert sleeper_out.schema == espn_out.schema
