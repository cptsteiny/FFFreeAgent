import json

import httpx
import polars as pl
import pytest
import respx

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


def test_espn_to_records_requires_the_pro_teams_lookup(fixtures_dir):
    """A forgotten lookup must raise, not silently yield empty teams.

    The ESPN payload has no proTeamAbbreviation field, so team_abbr comes
    entirely from the proTeamId lookup. When pro_teams defaulted to {}, calling
    to_records(payload) returned all 170 skill players with team_abbr="" and no
    error -- reintroducing the exact bug the lookup exists to fix, one call site
    downstream.
    """
    payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    with pytest.raises(TypeError):
        espn.to_records(payload)


def test_sleeper_dst_resolves_without_full_name_or_team():
    """Sleeper DEF rows carry no full_name; this row also drops `team`.

    Against the captured fixture the ordinary normalize path already produces the
    right answer, because real DEF rows have a clean `team` field -- so nothing
    exercised the lookup_dst fallback that the adapter relies on. Stripping
    `team` isolates that branch: only lookup_dst can recover HOU from "Texans".
    """
    payload = {
        "HOU": {
            "player_id": "HOU", "full_name": None, "first_name": None,
            "last_name": "Texans", "position": "DEF", "team": None,
        }
    }
    out = sleeper.to_records(payload)
    assert out.height == 1
    row = out.row(0, named=True)
    assert row["team_abbr"] == "HOU"
    assert row["position"] == "DST"
    assert "Texans" in row["display_name"]


def test_fetch_pro_teams_parses_real_site_api_shape(fixtures_dir):
    """The live site API nests teams under sports[0].leagues[0].teams as
    {"team": {"id", "abbreviation", ...}} -- not the old settings.proTeams shape.

    The captured fixture is a trimmed real response (see task-1a report for
    provenance); the derived mapping must equal the committed
    espn_pro_teams.json fixture exactly, including the "0": "FA" sentinel that
    the site API itself does not provide.
    """
    payload = json.loads((fixtures_dir / "espn_site_teams.json").read_text())
    expected = json.loads((fixtures_dir / "espn_pro_teams.json").read_text())

    with respx.mock:
        respx.get(espn.PRO_TEAMS_URL).mock(return_value=httpx.Response(200, json=payload))
        with httpx.Client() as client:
            out = espn.fetch_pro_teams(client, 2026)

    assert out == expected


def test_fetch_pro_teams_raises_on_the_broken_settings_shape():
    """Regression test: this is the literal live 2026 response shape that caused
    the bug. The old endpoint returns a bare season object -- no `settings` key
    at all -- so the old parse silently produced {}. It must now raise instead
    of returning an unusably small (empty) lookup.
    """
    broken_payload = {
        "abbrev": "ffl",
        "active": True,
        "currentScoringPeriod": {"id": 1},
        "display": "Fantasy Football",
        "displayOrder": 1,
        "endDate": "2027-01-01T08:00Z",
        "gameId": 1,
        "id": 2026,
        "name": "Football",
        "startDate": "2026-08-01T08:00Z",
    }

    with respx.mock:
        respx.get(espn.PRO_TEAMS_URL).mock(return_value=httpx.Response(200, json=broken_payload))
        with httpx.Client() as client:
            with pytest.raises(ValueError):
                espn.fetch_pro_teams(client, 2026)


def test_fetch_pro_teams_raises_on_a_short_lookup():
    """A well-formed payload that only carries a handful of teams (e.g. an ESPN
    partial response) must raise rather than returning a partial dict that would
    silently corrupt team_abbr resolution downstream.
    """
    short_payload = {
        "sports": [
            {
                "leagues": [
                    {
                        "teams": [
                            {"team": {"id": "22", "abbreviation": "ARI"}},
                            {"team": {"id": "1", "abbreviation": "ATL"}},
                        ]
                    }
                ]
            }
        ]
    }

    with respx.mock:
        respx.get(espn.PRO_TEAMS_URL).mock(return_value=httpx.Response(200, json=short_payload))
        with httpx.Client() as client:
            with pytest.raises(ValueError):
                espn.fetch_pro_teams(client, 2026)
