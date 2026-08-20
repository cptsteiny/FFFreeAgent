import json

import httpx
import polars as pl
import pytest
import respx

from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources import fantasypros as fp
from ffdraft.data.sources.nflverse import SEED_COLUMNS

_BAD_ID_STRINGS = {"", "None", "nan", "NaN", "null"}


def _assert_no_bad_id_strings(out: pl.DataFrame) -> None:
    for col in ("source_player_id", "yahoo_id", "sleeper_id", "espn_id", "fantasypros_id"):
        vals = [v for v in out[col].to_list() if v is not None]
        for v in vals:
            assert v not in _BAD_ID_STRINGS, f"{col} has junk string {v!r}"
            assert not v.endswith(".0"), f"{col} has float-artifact string {v!r}"


@pytest.fixture
def limiter():
    return RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000, sleep=lambda s: None)


@respx.mock
def test_fetch_players_sends_api_key_header(limiter):
    route = respx.get(f"{fp.BASE}/nfl/players").mock(
        return_value=httpx.Response(200, json={"players": []})
    )
    with httpx.Client() as client:
        fp.fetch_players(client, "KEY", limiter=limiter)
    assert "x-api-key" in route.calls[0].request.headers


@respx.mock
def test_fetch_players_goes_through_limiter():
    calls = {"n": 0}

    class SpyLimiter(RateLimiter):
        def acquire(self):
            calls["n"] += 1
            super().acquire()

    limiter = SpyLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000, sleep=lambda s: None)
    respx.get(f"{fp.BASE}/nfl/players").mock(
        return_value=httpx.Response(200, json={"players": []})
    )
    with httpx.Client() as client:
        fp.fetch_players(client, "KEY", limiter=limiter)
    assert calls["n"] == 1


@respx.mock
def test_fetch_consensus_rankings_sends_api_key_header(limiter):
    route = respx.get(f"{fp.BASE}/nfl/2026/consensus-rankings").mock(
        return_value=httpx.Response(200, json={"players": []})
    )
    with httpx.Client() as client:
        fp.fetch_consensus_rankings(client, "KEY", 2026, limiter=limiter)
    assert "x-api-key" in route.calls[0].request.headers
    sent_params = route.calls[0].request.url.params
    assert sent_params["position"] == "ALL"
    assert sent_params["scoring"] == "PPR"
    assert sent_params["type"] == "draft"


def test_players_to_records_emits_exactly_seed_columns(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.players_to_records(payload)
    assert out.columns == SEED_COLUMNS
    assert out.height > 0


def test_players_to_records_dtypes_match_nflverse(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.players_to_records(payload)
    assert all(dt == pl.Utf8 for dt in out.dtypes)


def test_players_to_records_no_bad_id_artifacts(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.players_to_records(payload)
    _assert_no_bad_id_strings(out)


def test_players_to_records_merge_name_is_rederived(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.players_to_records(payload)
    row = out.filter(pl.col("display_name") == "Jahmyr Gibbs")
    assert row.height == 1
    assert row["merge_name"][0] == "jahmyrgibbs"


def test_players_to_records_all_32_dsts_resolve(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.players_to_records(payload)
    dsts = out.filter(pl.col("position") == "DST")
    assert dsts.height == 32
    assert dsts["team_abbr"].null_count() == 0
    assert dsts["team_abbr"].n_unique() == 32


def test_rankings_to_adp_requires_players_payload(fixtures_dir):
    """Binding decision: adp is joined in from /nfl/players' rank_adp_ppr,
    since consensus-rankings carries no adp field at all. The players
    payload is therefore a required argument, not optional (Task 8 precedent:
    an optional lookup that silently defaults produces wrong-but-unflagged data)."""
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    with pytest.raises(TypeError):
        fp.rankings_to_adp(rankings_payload)


def test_rankings_to_adp_emits_expected_columns(fixtures_dir):
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.rankings_to_adp(rankings_payload, players_payload)
    assert out.columns == [
        "fantasypros_id", "display_name", "merge_name", "position", "team_abbr",
        "adp", "ecr", "tier",
    ]
    assert out.height > 0


def test_rankings_to_adp_adp_is_rank_adp_ppr_not_ecr(fixtures_dir):
    """adp must come from rank_adp_ppr (players payload), not be an alias of
    ecr (rank_ecr, rankings payload) -- they are different metrics."""
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.rankings_to_adp(rankings_payload, players_payload)

    # Ja'Marr Chase, player_id 19788: rank_ecr=1 in rankings fixture.
    row = out.filter(pl.col("fantasypros_id") == "19788")
    assert row.height == 1
    adp_val = row["adp"][0]
    ecr_val = row["ecr"][0]
    assert adp_val is not None
    assert adp_val != ecr_val

    expected_adp = next(
        p["rank_adp_ppr"] for p in players_payload["players"] if p["player_id"] == 19788
    )
    assert adp_val == float(expected_adp)


def test_rankings_to_adp_missing_join_row_gets_null_adp(fixtures_dir):
    """A ranking row whose player_id is absent from the players payload is
    kept (not silently dropped -- that would corrupt draft-relevance counts
    with no signal) but its adp is null, never invented. K/DST-always-included
    downstream still functions off ecr fallback logic if needed; see report."""
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())

    rank_ids = {p["player_id"] for p in rankings_payload["players"]}
    player_ids = {p["player_id"] for p in players_payload["players"]}
    missing_ids = rank_ids - player_ids
    assert missing_ids, "fixture must contain at least one non-overlapping id to test this path"

    out = fp.rankings_to_adp(rankings_payload, players_payload)
    missing_id = next(iter(missing_ids))
    row = out.filter(pl.col("fantasypros_id") == str(missing_id))
    assert row.height == 1
    assert row["adp"][0] is None


def test_rankings_to_adp_tier_and_ecr_populated(fixtures_dir):
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.rankings_to_adp(rankings_payload, players_payload)
    assert out["ecr"].null_count() < out.height
    assert out["tier"].null_count() < out.height


def test_draft_relevant_takes_top_n_by_adp():
    adp = pl.DataFrame(
        {
            "fantasypros_id": ["a", "b", "c", "d"],
            "adp": [1.0, 2.0, 3.0, 4.0],
            "position": ["RB", "WR", "QB", "TE"],
        }
    )
    assert fp.draft_relevant_ids(adp, n=2) == {"a", "b"}


def test_draft_relevant_always_includes_k_and_dst():
    """Exit criterion 3 requires every K and DST regardless of ADP."""
    adp = pl.DataFrame(
        {
            "fantasypros_id": ["a", "b", "kk", "dd"],
            "adp": [1.0, 2.0, 300.0, 400.0],
            "position": ["RB", "WR", "K", "DST"],
        }
    )
    assert fp.draft_relevant_ids(adp, n=2) == {"a", "b", "kk", "dd"}


def test_null_adp_sorts_last():
    adp = pl.DataFrame(
        {"fantasypros_id": ["a", "b"], "adp": [None, 5.0], "position": ["RB", "WR"]}
    )
    assert fp.draft_relevant_ids(adp, n=1) == {"b"}


def test_draft_relevant_ids_returns_exactly_n_and_is_deterministic():
    adp = pl.DataFrame(
        {
            "fantasypros_id": [str(i) for i in range(10)],
            "adp": [float(i) for i in range(10)],
            "position": ["WR"] * 10,
        }
    )
    first = fp.draft_relevant_ids(adp, n=5)
    second = fp.draft_relevant_ids(adp, n=5)
    assert len(first) == 5
    assert first == second
    assert first == {"0", "1", "2", "3", "4"}


def test_draft_relevant_ids_real_fixture_smoke(fixtures_dir):
    rankings_payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    players_payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    adp = fp.rankings_to_adp(rankings_payload, players_payload)
    ids = fp.draft_relevant_ids(adp, n=50)
    assert len(ids) >= 50
    kdst_ids = set(adp.filter(pl.col("position").is_in(["K", "DST"]))["fantasypros_id"].to_list())
    assert kdst_ids.issubset(ids)
