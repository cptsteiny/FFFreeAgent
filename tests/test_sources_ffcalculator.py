"""FantasyFootballCalculator ADP adapter tests. NO NETWORK: the live payload is
a committed fixture (`ffcalculator_adp_ppr_12_2026.json`, captured 2026-08-28)
and the one `fetch` test goes through respx.

The single most important assertion in this file is that `adp_stdev` survives
`to_adp` and is NULL-not-zero when absent. This source exists ONLY because it
carries a dispersion; `engine.survival` reads a 0.0 dispersion as a step
function -- the most confident possible claim from the least information.
"""
import json
from pathlib import Path

import httpx
import polars as pl
import pytest
import respx

from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources import ffcalculator

FIXTURES = Path(__file__).parent / "fixtures"

#: The captured live payload. 265 players, teams=12, year=2026.
LIVE_FIXTURE = "ffcalculator_adp_ppr_12_2026.json"


def _live_payload():
    return json.loads((FIXTURES / LIVE_FIXTURE).read_text(encoding="utf-8"))


def _payload():
    """Shaped exactly like the live response, verified 2026-08-27.

    Deliberately carries the edge cases the tests below claim to cover -- a
    row with a null `stdev` among them -- because this project has shipped
    fixtures that could not express the failure their test named. See
    test_a_missing_stdev_is_null_never_zero.
    """
    return {
        "status": "Success",
        "players": [
            {"player_id": 4321, "name": "Jahmyr Gibbs", "position": "RB",
             "team": "DET", "adp": 1.5, "stdev": 0.7, "high": 1, "low": 4,
             "times_drafted": 812, "bye": 5},
            {"player_id": 9876, "name": "Bijan Robinson", "position": "RB",
             "team": "ATL", "adp": 2.2, "stdev": 0.6, "high": 1, "low": 5,
             "times_drafted": 790, "bye": 12},
            # A team defense: the position code is DEF upstream, DST canonical.
            {"player_id": 5555, "name": "Denver Broncos", "position": "DEF",
             "team": "DEN", "adp": 120.4, "stdev": 14.2, "high": 96, "low": 168,
             "times_drafted": 310, "bye": 14},
            # A row whose dispersion is genuinely absent. The fixture MUST
            # contain one or the null-stdev test cannot fail for the right
            # reason.
            {"player_id": 7777, "name": "Nostdev Player", "position": "WR",
             "team": "LAR", "adp": 44.0, "stdev": None, "high": 30, "low": 60,
             "times_drafted": 12, "bye": 6},
        ],
    }


def test_to_adp_carries_the_stdev_survival_needs():
    """The ONLY reason this source exists.

    FantasyPros and Sleeper both emit a bare point `adp`; `survival` is
    specified on ADP mean AND stddev. A frame that silently dropped `stdev`
    would look complete and leave the curve unfittable.
    """
    frame = ffcalculator.to_adp(_payload())

    assert "adp_stdev" in frame.columns
    gibbs = frame.filter(pl.col("merge_name") == "jahmyrgibbs").to_dicts()[0]
    assert gibbs["adp"] == pytest.approx(1.5)
    assert gibbs["adp_stdev"] == pytest.approx(0.7)
    assert gibbs["times_drafted"] == 812


def test_team_defenses_get_the_canonical_dst_code():
    """Upstream says DEF; DST is canonical. This seam has caused four defects."""
    frame = ffcalculator.to_adp(_payload())
    den = frame.filter(pl.col("team_abbr") == "DEN").to_dicts()[0]
    assert den["position"] == "DST"


def test_a_missing_stdev_is_null_never_zero():
    """Null is not zero. A 0.0 stdev is a claim of PERFECT market consensus --
    the survival curve would become a step function and report a player as
    certainly available right up to their ADP, then certainly gone."""
    payload = _payload()
    payload["players"][0]["stdev"] = None
    frame = ffcalculator.to_adp(payload)
    gibbs = frame.filter(pl.col("merge_name") == "jahmyrgibbs").to_dicts()[0]
    assert gibbs["adp_stdev"] is None


def test_the_null_stdev_row_in_the_fixture_survives_as_null():
    """The fixture's own null-stdev row, unmutated -- proof the fixture can
    express the failure, not just that a mutated copy can."""
    frame = ffcalculator.to_adp(_payload())
    row = frame.filter(pl.col("merge_name") == "nostdevplayer").to_dicts()[0]
    assert row["adp_stdev"] is None
    assert row["adp_stdev"] != 0.0
    # The rest of the row is intact -- a null dispersion does not drop a player.
    assert row["adp"] == pytest.approx(44.0)


def test_an_empty_player_list_fails_closed():
    """An empty ADP frame is indistinguishable at a glance from a real one,
    and would silently make every survival curve flat."""
    with pytest.raises(ValueError, match="no players"):
        ffcalculator.to_adp({"status": "Success", "players": []})


def test_a_missing_players_key_fails_closed():
    """A shape change upstream must raise, not emit an empty-but-valid frame."""
    with pytest.raises(ValueError, match="no players"):
        ffcalculator.to_adp({"status": "Success"})


def test_a_payload_of_only_unusable_rows_fails_closed():
    """Non-empty upstream, zero usable rows. Returning an empty frame here
    would pass every "did it raise" check while flattening every survival
    curve exactly as an empty payload would."""
    with pytest.raises(ValueError, match="no players"):
        ffcalculator.to_adp({"status": "Success", "players": [{"name": ""}, {}]})


def test_an_unparseable_stdev_is_null_never_zero():
    """Garbage in the dispersion field is unknown, not certain."""
    payload = _payload()
    payload["players"][1]["stdev"] = "n/a"
    frame = ffcalculator.to_adp(payload)
    row = frame.filter(pl.col("merge_name") == "bijanrobinson").to_dicts()[0]
    assert row["adp_stdev"] is None
    assert row["adp_stdev"] != 0.0


def test_a_missing_adp_is_null_never_zero():
    """Same rule as the stdev, at the same seam: absence of an ADP is not
    pick zero. FantasyPros' `0` sentinel taught this the expensive way --
    a stored 0.0 sorts ahead of the #1 overall pick."""
    payload = _payload()
    payload["players"][1]["adp"] = None
    frame = ffcalculator.to_adp(payload)
    row = frame.filter(pl.col("merge_name") == "bijanrobinson").to_dicts()[0]
    assert row["adp"] is None
    assert row["adp"] != 0.0


def test_a_missing_times_drafted_is_null_never_zero():
    """`times_drafted` is the SAMPLE SIZE behind `adp_stdev`. A zero would
    claim the dispersion was measured over zero drafts -- a different and
    much stronger statement than "we do not know"."""
    payload = _payload()
    del payload["players"][1]["times_drafted"]
    frame = ffcalculator.to_adp(payload)
    row = frame.filter(pl.col("merge_name") == "bijanrobinson").to_dicts()[0]
    assert row["times_drafted"] is None


def test_skill_players_are_not_swallowed_by_the_dst_lookup():
    """`lookup_dst` matches a BARE TEAM ABBREVIATION, so calling it on every
    row's `team` reclassifies every skill player as that team's defense.
    Gibbs (team=DET) would silently become "Detroit Lions"/DST. The DST
    branch must be gated on the POSITION CODE, exactly as sleeper.py gates
    it."""
    frame = ffcalculator.to_adp(_payload())
    gibbs = frame.filter(pl.col("merge_name") == "jahmyrgibbs").to_dicts()[0]
    assert gibbs["position"] == "RB"
    assert gibbs["display_name"] == "Jahmyr Gibbs"
    assert gibbs["team_abbr"] == "DET"
    # And exactly one row in this payload is a DST.
    assert frame.filter(pl.col("position") == "DST").height == 1


def test_the_live_fixture_parses_and_keeps_its_dispersion():
    """Against the real captured payload, not a hand-built one."""
    frame = ffcalculator.to_adp(_live_payload())
    assert frame.height == 265
    assert frame.columns == ffcalculator.ADP_COLUMNS
    # Every live row carried a stdev (measured at capture: 265 of 265).
    assert frame["adp_stdev"].null_count() == 0
    assert frame["adp"].null_count() == 0
    # None of them is zero -- a zero would be a step-function survival curve.
    assert frame.filter(pl.col("adp_stdev") == 0.0).height == 0


def test_the_live_fixture_normalizes_kickers_and_defenses():
    """FFCalculator's kicker code is `PK`, not `K`, and its defense code is
    `DEF`. Both must land on the project's canonical codes or they will never
    join to the registry."""
    frame = ffcalculator.to_adp(_live_payload())
    positions = set(frame["position"].to_list())
    assert positions == {"QB", "RB", "WR", "TE", "K", "DST"}
    assert frame.filter(pl.col("position") == "K").height == 23
    assert frame.filter(pl.col("position") == "DST").height == 25
    # "Seattle Defense" must arrive under the registry's canonical name.
    sea = frame.filter(pl.col("team_abbr") == "SEA").filter(
        pl.col("position") == "DST"
    ).to_dicts()[0]
    assert sea["display_name"] == "Seattle Seahawks"


def test_the_frame_schema_is_stable():
    frame = ffcalculator.to_adp(_payload())
    assert frame.columns == ffcalculator.ADP_COLUMNS
    assert frame.schema["adp"] == pl.Float64
    assert frame.schema["adp_stdev"] == pl.Float64
    assert frame.schema["times_drafted"] == pl.Int64
    assert frame.schema["ffcalculator_id"] == pl.Utf8


@respx.mock
def test_fetch_hits_the_documented_endpoint_with_the_right_params():
    """NO NETWORK. The endpoint and its query string are part of the
    contract: `teams` and `year` select an entirely different draft
    population, so a silently-wrong default is wrong-but-unflagged data."""
    route = respx.get("https://fantasyfootballcalculator.com/api/v1/adp/ppr").mock(
        return_value=httpx.Response(200, json=_payload())
    )
    with httpx.Client() as client:
        payload, raw = ffcalculator.fetch(
            client, teams=12, year=2026, limiter=RateLimiter()
        )
    assert route.called
    request = route.calls[0].request
    assert request.url.params["teams"] == "12"
    assert request.url.params["year"] == "2026"
    assert payload["players"][0]["name"] == "Jahmyr Gibbs"
    assert isinstance(raw, bytes)


def test_a_nan_dispersion_is_null_not_a_number():
    """NaN IS NOT A MEASUREMENT, and it defeats every null check.

    `json.loads` accepts bare `NaN`/`Infinity` literals by default (PHP's
    `json_encode` emits exactly that for a degenerate float), and
    `float("nan")` succeeds, so a NaN sails through as a real value:
    `null_count()` stays 0, the CLI's non-null tally counts the row as
    HAVING dispersion and suppresses its warning, and `survival` then
    computes a NaN probability. NaN compares False against everything, so a
    NaN survival does not raise -- it silently sorts unpredictably in the
    recommendation ranking.

    This is the null-is-not-zero rule in its least visible form: the value
    is not 0.0, it is worse, because it claims to be measured.
    """
    payload = {
        "players": [
            {
                "player_id": "1", "name": "Nan Guy", "position": "RB",
                "team": "DET", "adp": 10.0, "stdev": float("nan"),
                "high": 5, "low": 15, "times_drafted": 100,
            },
            {
                "player_id": "2", "name": "Inf Guy", "position": "RB",
                "team": "ATL", "adp": 11.0, "stdev": float("inf"),
                "high": 6, "low": 16, "times_drafted": float("inf"),
            },
            {
                "player_id": "3", "name": "Real Guy", "position": "RB",
                "team": "LAR", "adp": 12.0, "stdev": 1.0,
                "high": 7, "low": 17, "times_drafted": 100,
            },
        ]
    }
    frame = ffcalculator.to_adp(payload)

    # The non-finite rows are NULL -- indistinguishable from "never measured".
    assert frame["adp_stdev"].null_count() == 2
    assert not frame["adp_stdev"].is_nan().any()
    # An infinite times_drafted must null out, not raise OverflowError.
    assert frame["times_drafted"].null_count() == 1
    # The real measurement is untouched.
    real = frame.filter(pl.col("display_name") == "Real Guy")
    assert real["adp_stdev"][0] == 1.0
    assert real["times_drafted"][0] == 100
