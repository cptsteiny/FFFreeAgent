"""FantasyFootballCalculator ADP -- the project's THIRD ADP source, and the
only one that carries a STANDARD DEVIATION.

WHY THIS SOURCE EXISTS. `engine.survival` is specified (parent spec 5.2) as
"P(available at pick k) from ADP mean + stddev, logistic CDF". FantasyPros
and Sleeper both emit a bare point `adp` and nothing else, so the stddev half
of that specification had no data behind it. This source supplies it.

It is also the better substrate on its own terms: FFCalculator's numbers come
from REAL MOCK AND LIVE DRAFTS (`times_drafted` is the sample size behind each
row), where FantasyPros' ADP is an expert consensus. A survival curve models
what a ROOM will do, so a distribution measured from rooms is the right prior.

Verified live 2026-08-28: HTTP 200, 265 players for teams=12&year=2026, and
ALL 265 carried a non-null, non-zero `stdev` (min 0.6). Free, no
authentication, commercial use permitted.

ATTRIBUTION (requested by the provider): ADP data courtesy of
Fantasy Football Calculator -- https://fantasyfootballcalculator.com

POSITION CODES. Two of the six upstream codes are not the project's canonical
ones, and both are silent if got wrong -- the row simply never joins to the
registry:
  * team defenses arrive as `DEF`; `DST` is canonical.
  * kickers arrive as `PK`; `K` is canonical.
`normalize_position` already maps both, so it is the only thing that decides a
position here.

THE DST LOOKUP IS GATED ON THE POSITION CODE, DELIBERATELY. `lookup_dst`
resolves a BARE TEAM ABBREVIATION ("DET" -> Detroit Lions), which every row in
this payload has in its `team` field. Calling it unconditionally on `team`
therefore reclassifies EVERY SKILL PLAYER as that team's defense -- Jahmyr
Gibbs (team=DET) silently becomes "Detroit Lions"/DST, and the frame looks
entirely well-formed while containing 265 defenses and no players. The gate
(position code says defense) is what `sleeper.py` uses for the same reason;
see test_skill_players_are_not_swallowed_by_the_dst_lookup.
"""
from __future__ import annotations

import math

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

BASE = "https://fantasyfootballcalculator.com/api/v1/adp/ppr"

#: Mirrors `fantasypros.ADP_COLUMNS` in spirit, plus the three fields that are
#: the entire reason this source is ingested. `times_drafted` is the sample
#: size behind `adp_stdev` -- a stdev over 12 drafts is not the same claim as
#: one over 800, and `survival` is entitled to know which it has.
ADP_COLUMNS = [
    "ffcalculator_id", "display_name", "merge_name", "position", "team_abbr",
    "adp", "adp_stdev", "adp_high", "adp_low", "times_drafted",
]

#: Upstream position codes that mean "team defense". Matched before
#: normalization so the gate does not depend on normalize_position's mapping
#: staying put. Mirrors sleeper.py's set exactly.
_DEF_CODES = {"DEF", "DST", "D/ST"}


def fetch(
    client: httpx.Client,
    *,
    teams: int,
    year: int,
    limiter: RateLimiter,
    con=None,
) -> tuple[list, bytes]:
    """One request; the endpoint returns every position at once.

    `teams` and `year` are required and undefaulted: they select an entirely
    different draft population (a 10-team ADP is not a 12-team ADP), so a
    silently-wrong default would be wrong-but-unflagged data rather than an
    error anyone would notice.
    """
    resp = request_with_backoff(
        client, "GET", BASE, limiter=limiter, con=con, source="ffcalculator",
        params={"teams": teams, "year": year},
    )
    return resp.json(), resp.content


def _float_or_none(value: object) -> float | None:
    """NULL IS NOT ZERO. A 0.0 stdev claims perfect market consensus, which
    would make the survival curve a step function: certainly available right
    up to the ADP, then certainly gone. Absent means unknown.

    NON-FINITE IS ALSO NOT A MEASUREMENT, and it is the least visible form
    of this bug. `json.loads` accepts bare `NaN`/`Infinity` literals by
    default -- PHP's `json_encode` emits exactly that for a degenerate
    float -- and `float()` accepts them plus the strings "NaN"/"inf". A NaN
    that survives here passes EVERY null check downstream: `null_count()`
    stays 0, the CLI counts the row as having dispersion and suppresses its
    warning, and `survival` returns a NaN probability. NaN compares False
    against everything, so it never raises; it just sorts unpredictably in
    the recommendation ranking. Coerce to None so it is indistinguishable
    from "never measured", which is what it is.
    """
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _int_or_none(value: object) -> int | None:
    """The same rule for `times_drafted`, which is the SAMPLE SIZE behind
    `adp_stdev`. A 0 here would claim the dispersion was measured over zero
    drafts -- a far stronger statement than "we do not know how many".

    Non-finite is rejected here too, and `int()` raises OverflowError rather
    than ValueError on an infinity, which would abort the whole pull over
    one degenerate row.
    """
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    try:
        return int(out)
    except (TypeError, ValueError, OverflowError):
        return None


def to_adp(payload: object) -> pl.DataFrame:
    """ADP frame with the dispersion `survival` needs.

    Raises on an empty player list: an empty ADP frame is indistinguishable
    at a glance from a real one and would flatten every survival curve. The
    same check is applied AFTER parsing as well -- a payload of rows that are
    all unusable is the same outage wearing a non-empty list.
    """
    players = payload.get("players") if isinstance(payload, dict) else None
    if not players:
        raise ValueError(
            "ffcalculator returned no players -- refusing to emit an empty ADP"
            " frame. Check the `teams` and `year` parameters."
        )

    rows = []
    for p in players:
        if not isinstance(p, dict):
            continue
        name = p.get("name")
        if not name:
            continue
        team = p.get("team") or ""
        position = p.get("position") or ""

        # Gated on the position code -- see the module docstring for why an
        # ungated lookup_dst(team) would swallow every skill player.
        if position.strip().upper() in _DEF_CODES:
            dst = lookup_dst(name) or lookup_dst(team)
            display = dst.display_name if dst else name
            team_abbr = dst.team_abbr if dst else normalize_team(team)
            pos = "DST"
        else:
            display = name
            team_abbr = normalize_team(team)
            pos = normalize_position(position)

        rows.append(
            {
                "ffcalculator_id": str(p.get("player_id") or ""),
                "display_name": display,
                "merge_name": merge_name(display),
                "position": pos,
                "team_abbr": team_abbr,
                "adp": _float_or_none(p.get("adp")),
                "adp_stdev": _float_or_none(p.get("stdev")),
                "adp_high": _float_or_none(p.get("high")),
                "adp_low": _float_or_none(p.get("low")),
                "times_drafted": _int_or_none(p.get("times_drafted")),
            }
        )

    if not rows:
        raise ValueError(
            "ffcalculator returned no players usable as ADP rows (every entry"
            " was malformed or unnamed) -- refusing to emit an empty ADP frame."
        )

    return pl.DataFrame(rows, schema={
        "ffcalculator_id": pl.Utf8, "display_name": pl.Utf8,
        "merge_name": pl.Utf8, "position": pl.Utf8, "team_abbr": pl.Utf8,
        "adp": pl.Float64, "adp_stdev": pl.Float64, "adp_high": pl.Float64,
        "adp_low": pl.Float64, "times_drafted": pl.Int64,
    }).select(ADP_COLUMNS)
