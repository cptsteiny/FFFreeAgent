"""FantasyPros adapter. Provides crosswalk ids AND the only ADP source in Phase 0.

Two endpoints, two different id key names and no shared `adp` field between
them:

`/nfl/players` player records: player_id (int), player_name, short_name,
first_name, last_name, reverse_name, position_id (str), positions (list),
team_id (str), filename, sportsdata_player_id, rank_ecr, rank_adp,
rank_ecr_ppr, rank_adp_ppr, rank_ecr_half, birthdate, birthdatetime.

`/nfl/{season}/consensus-rankings` player records: player_id (int),
player_name, sportsdata_id, player_team_id (str), player_position_id,
player_positions, player_short_name, player_eligibility,
player_yahoo_positions, player_page_url, player_filename, player_yahoo_id,
cbs_player_id, player_bye_week, player_owned_avg, player_owned_espn,
player_owned_yahoo, player_ecr_delta, rank_ecr, rank_min, rank_max, rank_ave,
rank_std, pos_rank, tier.

Note the field-name differences: `team_id` vs `player_team_id`, `position_id`
vs `player_position_id`. The two payloads are never assumed to line up.

`/nfl/players` is not season-scoped in its PATH and defaults to the CURRENT
season; pass `year=<season>` (via `fetch_players(..., season=...)`) to get a
historical player universe. Without it, joining this payload to a historical
`/nfl/{season}/consensus-rankings` attaches today's ADP to a years-old
ranking -- look-ahead bias. Note the parameter is `year`, not `season`:
`season=` is accepted and silently ignored. See `fetch_players` for the live
measurements.

BINDING DECISION (project owner): the consensus-rankings payload carries no
`adp` field at all. `rankings_to_adp` joins `rank_adp_ppr` in from the
`/nfl/players` payload on `player_id` (cast to string, as every other
adapter does), keeping the plan's output column names verbatim -- `adp` is
never an alias of `rank_ecr` (a different metric). Following the Task 8
`espn.to_records(payload, pro_teams)` precedent, the players payload is a
REQUIRED second argument to `rankings_to_adp`, not optional: an optional
lookup that silently defaults produces wrong-but-unflagged data.

THE 0 SENTINEL (verified live 2026-08-23). FantasyPros writes a literal `0`
into `rank_adp_ppr` to mean "undrafted" -- 48 of 513 players in the live
snapshot, every one of them deep bench (ECR 309-418). It is a sentinel, not
pick zero, and it MUST become None: `draft_relevant_ids` sorts ADP
ASCENDING, so a stored 0.0 sorts ahead of the #1 overall pick and all 48
undrafted players took the first 48 slots of the "top 180 by ADP", pushing
48 genuinely draftable players out of the pool. This is the project's
"null is not zero" rule at a source boundary, and the same rule as Sleeper's
999 sentinel wearing a different value. A valid ADP is strictly positive;
any non-positive or unparseable value is None for the same reason.
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.data.sources.nflverse import SEED_COLUMNS
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

BASE = "https://api.fantasypros.com/public/v2/json"

ADP_COLUMNS = [
    "fantasypros_id", "display_name", "merge_name", "position", "team_abbr",
    "adp", "ecr", "tier",
]


def _get(client, url, api_key, *, limiter, con, params=None) -> httpx.Response:
    return request_with_backoff(
        client, "GET", url, limiter=limiter, con=con, source="fantasypros",
        headers={"x-api-key": api_key}, params=params or {},
    )


def fetch_players(
    client: httpx.Client, api_key: str, *, limiter: RateLimiter, con=None,
    season: int | None = None,
) -> tuple[dict, bytes]:
    """Fetch the (non-season-scoped by default) player universe.

    `season` sends `year=<season>`, which is what makes HISTORICAL ADP possible
    -- MEASURED LIVE 2026-08-25, do not remove it without re-measuring.

    `/nfl/players` is not season-scoped in its PATH and defaults to the current
    season, so pairing a historical `/nfl/{season}/consensus-rankings` payload
    with an unscoped players payload attaches TODAY's `rank_adp_ppr` to a
    years-old ranking -- look-ahead bias, and a backtest drafting against ADP
    that did not exist at the time is confidently wrong rather than merely
    wrong. The consensus-rankings payload carries NO adp-shaped field of its
    own (verified: the union of every key across all 575 rows of the 2022
    payload contains no key matching /adp/i), so the join is the only route to
    ADP and scoping it is the only route to an unbiased one.

    `year=` is a real data change, not a relabel. Against 2022 rankings:
    unscoped gives corr(ECR, ADP) = 0.496 and only 10 of the top-24-by-ECR have
    an ADP inside the top 50; `year=2022` gives corr = 0.920 and 24/24. Spot
    check, 2022: McCaffrey ADP 2 (unscoped 5), Ekeler 3 (unscoped 593), Kupp 4
    (unscoped 195), Cook 7 (unscoped 434). Same repair in 2023/2024/2025; for
    the CURRENT season it is a no-op (byte-identical payload), so the live
    board is unaffected.

    Note the parameter name: the API accepts `year`, NOT `season` -- passing
    `season=2022` returns the CURRENT season's data with a 2026 envelope, i.e.
    it silently does nothing. Keyword-only and defaulted to None so every
    existing caller keeps the unscoped behavior it already has.
    """
    params = {"year": str(season)} if season is not None else None
    resp = _get(
        client, f"{BASE}/nfl/players", api_key, limiter=limiter, con=con,
        params=params,
    )
    return resp.json(), resp.content


def fetch_consensus_rankings(
    client: httpx.Client,
    api_key: str,
    season: int,
    *,
    limiter: RateLimiter,
    con=None,
    position: str = "ALL",
    scoring: str = "PPR",
) -> tuple[dict, bytes]:
    resp = _get(
        client, f"{BASE}/nfl/{season}/consensus-rankings", api_key,
        limiter=limiter, con=con,
        params={"position": position, "scoring": scoring, "type": "draft"},
    )
    return resp.json(), resp.content


def _entries(payload) -> list[dict]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    if isinstance(payload, dict):
        value = payload.get("players")
        if isinstance(value, list):
            return [p for p in value if isinstance(p, dict)]
    return []


def _id_str(v) -> str | None:
    """Stringify an id, avoiding float-artifact strings like '12345.0'."""
    if v is None or v == "":
        return None
    if isinstance(v, float):
        v = int(v)
    s = str(v).strip()
    return s or None


def players_to_records(payload) -> pl.DataFrame:
    rows = []
    for p in _entries(payload):
        pid = p.get("player_id")
        name = p.get("player_name") or ""
        if pid is None or not name:
            continue

        position = normalize_position(str(p.get("position_id") or ""))
        team_abbr = normalize_team(str(p.get("team_id") or ""))

        display_name = name
        if position == "DST":
            dst = lookup_dst(team_abbr) or lookup_dst(name)
            if dst is not None:
                display_name = dst.display_name
                team_abbr = dst.team_abbr

        rows.append(
            {
                "source_player_id": str(pid),
                "display_name": display_name,
                "merge_name": merge_name(display_name),
                "position": position,
                "team_abbr": team_abbr,
                "birthdate": p.get("birthdate") or None,
                "gsis_id": None,
                "mfl_id": None,
                "yahoo_id": _id_str(p.get("yahoo_id")),
                "sleeper_id": _id_str(p.get("sleeper_id")),
                "espn_id": _id_str(p.get("espn_id")),
                "fantasypros_id": str(pid),
            }
        )

    schema = {c: pl.Utf8 for c in SEED_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(SEED_COLUMNS)


def _adp_value(v) -> float | None:
    """`rank_adp_ppr` as a real draft position, or None.

    FantasyPros writes a literal `0` into `rank_adp_ppr` to mean "undrafted"
    -- see the module docstring. A valid ADP is strictly positive, so 0 (and
    any other non-positive or unparseable value) becomes None here and
    nowhere else, so there is a single place this rule can be got wrong.
    """
    value = _as_float(v)
    if value is None or value <= 0.0:
        return None
    return value


def _adp_by_player_id(players_payload) -> dict[str, float | None]:
    """{player_id (str) -> rank_adp_ppr (float or None)} from /nfl/players.

    A 0 in the payload is FantasyPros' undrafted sentinel and arrives here as
    None, never as 0.0 -- see `_adp_value`.
    """
    lookup: dict[str, float | None] = {}
    for p in _entries(players_payload):
        pid = p.get("player_id")
        if pid is None:
            continue
        lookup[str(pid)] = _adp_value(p.get("rank_adp_ppr"))
    return lookup


def rankings_to_adp(rankings_payload, players_payload) -> pl.DataFrame:
    """Extract ADP-relevant fields from consensus-rankings, joining `adp` in
    from the players payload's `rank_adp_ppr` on player_id (str-cast).

    `players_payload` is required, not optional -- see module docstring.
    A ranking row whose player_id has no match in the players payload is
    KEPT with a null `adp` rather than dropped or defaulted: dropping would
    silently shrink draft-relevance counts with no signal, and inventing a
    value would violate the project's fail-closed stance on missing joins.
    A row whose `rank_adp_ppr` is FantasyPros' `0` "undrafted" sentinel is
    kept on the same terms -- present, with a null `adp`, never 0.0.
    """
    adp_lookup = _adp_by_player_id(players_payload)

    rows = []
    for p in _entries(rankings_payload):
        pid = p.get("player_id")
        name = p.get("player_name") or ""
        if pid is None or not name:
            continue

        pid_str = str(pid)
        position = normalize_position(str(p.get("player_position_id") or ""))
        team_abbr = normalize_team(str(p.get("player_team_id") or ""))

        display_name = name
        if position == "DST":
            dst = lookup_dst(team_abbr) or lookup_dst(name)
            if dst is not None:
                display_name = dst.display_name
                team_abbr = dst.team_abbr

        rows.append(
            {
                "fantasypros_id": pid_str,
                "display_name": display_name,
                "merge_name": merge_name(display_name),
                "position": position,
                "team_abbr": team_abbr,
                "adp": adp_lookup.get(pid_str),
                "ecr": _as_float(p.get("rank_ecr")),
                "tier": _as_float(p.get("tier")),
            }
        )

    schema = {c: (pl.Float64 if c in {"adp", "ecr", "tier"} else pl.Utf8) for c in ADP_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(ADP_COLUMNS)


def _as_float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def draft_relevant_ids(adp: pl.DataFrame, n: int) -> set[str]:
    """Top n by ADP (nulls sort last), plus every K and DST regardless of
    ADP (exit criterion 3: FantasyPros is Phase 0's only ADP source, so this
    is what makes that criterion computable)."""
    ranked = adp.filter(pl.col("adp").is_not_null()).sort("adp").head(n)
    ids = set(ranked["fantasypros_id"].to_list())
    kdst = adp.filter(pl.col("position").is_in(["K", "DST"]))
    ids |= set(kdst["fantasypros_id"].to_list())
    return ids
