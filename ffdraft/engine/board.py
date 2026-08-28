"""Board assembly: the composition of Tasks 4-9 into one valued draft board.

This module is the end of Wave C. Every valuation module upstream is correct
in isolation and none of them can see the board a human actually drafts from;
this is where they meet, and it is therefore where the composition-only
failures live. Six properties are load-bearing here and nowhere else:

NO DEFAULT STRATEGY, NO DEFAULT LAMBDA (spec 6.1)
    `strategy` and `profile` are required keyword arguments with no default,
    so a caller who omits either gets a `TypeError` from Python itself rather
    than an unvalidated choice silently becoming the shipped board. Task 15
    writes the first legitimate default, with the `run_id` that produced it.

THE SKILL-POSITION FILTER IS THIS MODULE'S PRECONDITION
    `historical_stats` carries CB/DT/DE/S rows: hundreds of `pass_yds` values
    of exactly 0.0 from fumble-recovery laterals. Their season-total standard
    deviation is exactly 0.0 and `milestone._ols` correctly RAISES
    "insufficient variance in season totals to fit a slope". That is the
    fail-closed guard working as intended, and `milestone.py` documents the
    filter as the CALLER's job. `_skill_historical` is that filter. Do not
    move it into `milestone.py`.

`ret_yds` SHIPS NAIVE AND IS LABELLED MODELED
    Fit on all four seasons of real `ret_yds` (68,521 rows), the grid search
    chose `shrink_weight = 1.000` -- which IS the naive prior-season baseline
    -- so `model_mae == naive_baseline_mae` and `ReturnsModel.beat_naive` is
    False. Per spec 5.3 the naive version ships (recorded in DEFERRED 8.3).
    False is the EXPECTED state of that flag, not a defect. The resulting
    points are a MODEL's output, not any source's projection, so every row
    carries `ret_yds_source = "modeled"` -- never "projected". A drafter who
    read them as projected would believe a source stood behind a number no
    source ever emitted.

`risk_unadjusted` IS CONSUMED, NOT CARRIED (user ruling 2026-08-24)
    `uncertainty.apply_risk` leaves `adjusted_vor == vor` for a player whose
    spread is null, and that is correct at that layer: lambda's sign flips by
    round, so no magnitude can be fabricated for the missing spread without
    inventing a number the backtest never validated. But the equality is
    invisible at the SORT layer, which is what a draft-time recommender acts
    on. In early rounds lambda is NEGATIVE, so a measured peer is penalised
    DOWN while the unmeasured player does not move:

        known    vor 200.0 -> adjusted 190.0, risk_unadjusted = false
        unknown  vor 200.0 -> adjusted 200.0, risk_unadjusted = TRUE

    and the unknown player passively outranks the measured one. `_rank` orders
    the board on `vor` FIRST -- the unadjusted value, which is the footing on
    which the two are "equally valued" -- and breaks that tie on
    `risk_unadjusted`, so the MEASURED player leads. `adjusted_vor` is the
    third key, spent between measured players the first two leave tied. See
    `_rank` for why no `adjusted_vor`-first ordering can satisfy the ruling:
    the pair is not tied on that column at all, it is a full lambda*spread
    apart, so no tiebreak on it ever fires.

    The flag also ships on every returned row so the gap stays visible to a
    drafter who re-sorts the board in a spreadsheet, where the ordering this
    module chose is destroyed. No magnitude is fabricated: `adjusted_vor` is
    left exactly as `apply_risk` produced it, in the frame and in the DB.

    That distinction has one more consequence, and it is the subtle one: the
    frame fed to `apply_risk` carries the MEASURED cross-source dispersion as
    its `spread`, NOT `distribution.build`'s composite spread. The composite
    is never null by construction (it substitutes the position residual SD),
    so feeding it would make `risk_unadjusted` false on every row and the
    ruling unenforceable. See the risk-adjustment block in `build`.

POSITIONS COME FROM THE REGISTRY, WHICH IS READ-ONLY HERE
    `engine.score_board` returns no `position` column, and the `player_registry`
    DB *table* is vestigial (0 rows) -- joining it would silently drop every
    player. Positions come from `Registry.load(cfg).entries`. Only
    `load()` / `.entries` / `.by_uid` are used; nothing here assigns a uid.

FAIL CLOSED
    An empty snapshot raises rather than returning an empty-but-valid frame; a
    strategy needing ADP with no ADP snapshot raises rather than falling back
    to another strategy. A zero-row board is indistinguishable at a glance
    from a real one and the failure would be discovered at the draft table.
"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime

import duckdb
import polars as pl
from pathlib import Path

from ffdraft.config import Config, load_config
from ffdraft.engine import (
    baseline,
    distribution,
    milestone,
    returns,
    tiers,
    types,
    uncertainty,
    vor,
)
from ffdraft.identity.registry import Registry
from ffdraft.scoring import engine
from ffdraft.scoring.rules import ScoringRules

#: Positions the milestone model may be FIT on. Non-skill positions carry
#: fumble-lateral `pass_yds` rows of exactly 0.0 whose season-total SD is 0.0,
#: which `milestone._ols` correctly refuses to fit. See the module docstring.
SKILL_POSITIONS: tuple[str, ...] = ("QB", "RB", "WR", "TE")

#: The label every row's return-yardage points carry. MODELED, never
#: "projected": these points come from `returns`' own naive prior-season
#: model, not from any projection source. Spec 5.3 / DEFERRED 8.3.
RET_YDS_MODELED = "modeled"

#: The stat whose per-unit rate turns projected return YARDS into POINTS.
_RET_YDS_STAT = "ret_yds"

#: Yardage stats `milestone.apply` reads off the projection frame, one per
#: stat group. Mirrors `milestone._GROUP_STAT`'s values rather than
#: re-deriving the mapping, so the two cannot disagree about which column
#: feeds which group.
_MILESTONE_STATS: tuple[str, ...] = ("rush_yds", "rec_yds", "pass_yds")

#: Columns of the returned frame, declared once so the DB write and the
#: returned frame cannot drift apart.
BOARD_COLUMNS: tuple[str, ...] = (
    "player_uid",
    "position",
    "points",
    "milestone_points",
    "ret_yds",
    "ret_yds_points",
    "ret_yds_source",
    "vor",
    "dispersion",
    "adjusted_vor",
    "risk_unadjusted",
    "tier",
    "uncertainty",
    "source_count",
    "round",
)


def _positions(cfg: Config) -> dict[str, str]:
    """player_uid -> position, from the Phase 0 registry. READ-ONLY.

    The `player_registry` DB table is vestigial (0 rows); joining it would
    silently drop every player, which is the "join against a table empty by
    design" defect this phase has already shipped once.
    """
    reg = Registry.load(cfg)
    return {e.player_uid: e.position for e in reg.entries if e.position}


def _projection_stats(
    con: duckdb.DuckDBPyConnection, *, season: int, as_of: datetime
) -> dict[str, dict[str, float]]:
    """player_uid -> {stat: mean} for one ensemble snapshot.

    `.pl()` on a duckdb result is unavailable in this environment (no
    pyarrow), so this fetches rows and builds the mapping itself.
    """
    rows = con.execute(
        "SELECT player_uid, stat, mean FROM projection_ensemble"
        " WHERE season = ? AND as_of = ? AND mean IS NOT NULL",
        [season, as_of],
    ).fetchall()
    out: dict[str, dict[str, float]] = {}
    for player_uid, stat, mean in rows:
        out.setdefault(player_uid, {})[stat] = float(mean)
    return out


def _source_counts(
    con: duckdb.DuckDBPyConnection, *, season: int, as_of: datetime
) -> dict[str, int]:
    """player_uid -> distinct projection SOURCES behind them.

    `max(source_count)` over the player's ensemble rows, matching
    `scoring.export`'s rule and for the same reason: a player is backed by
    three sources if three sources projected them at all, and taking the min
    would misreport a well-covered player as single-source because of one
    thin stat. This is NOT `score_board`'s `stat_source_count`, which counts
    ensembled STAT ROWS -- a different number entirely.
    """
    rows = con.execute(
        "SELECT player_uid, max(source_count) FROM projection_ensemble"
        " WHERE season = ? AND as_of = ? AND source_count IS NOT NULL"
        " GROUP BY player_uid",
        [season, as_of],
    ).fetchall()
    return {player_uid: int(count) for player_uid, count in rows}


def _points_dispersion(
    con: duckdb.DuckDBPyConnection, r: ScoringRules, *, season: int, as_of: datetime
) -> dict[str, float]:
    """player_uid -> points-level cross-source dispersion, or ABSENT if none.

    `sum(|rate_s * stddev_s|)` over scored, non-tiered stats with a non-null
    stddev -- the same CONSERVATIVE (perfectly-correlated) upper bound
    `scoring.export` documents at length. Independence would understate the
    real spread, and it would understate it most for the correlated-upside
    players where the number matters most.

    A player with no such stat is ABSENT from the returned mapping rather
    than present with 0.0: null dispersion is unknown, and a 0.0 would mark
    the thinnest projections on the board as the most certain.
    """
    tiered = frozenset(engine.TIERED_STATS)
    rows = con.execute(
        "SELECT player_uid, stat, stddev FROM projection_ensemble"
        " WHERE season = ? AND as_of = ? AND stddev IS NOT NULL",
        [season, as_of],
    ).fetchall()
    out: dict[str, float] = {}
    for player_uid, stat, stddev in rows:
        if stat in tiered:
            continue
        rate = r.points_per_unit.get(stat)
        if rate is None:
            # Projected but unscored in this league (e.g. pass_att). Its
            # dispersion is real but worth zero points here.
            continue
        out[player_uid] = out.get(player_uid, 0.0) + abs(float(stddev) * rate)
    return out


def _rank_disagreement(
    con: duckdb.DuckDBPyConnection,
    r: ScoringRules,
    player_uids: list[str],
    *,
    season: int,
    as_of: datetime,
) -> pl.DataFrame:
    """player_uid -> `rank_stddev`: how much the sources disagree on RANK.

    Each source's own stat lines are scored under this league's real rules
    and ranked within that source; the sample standard deviation of a
    player's rank across sources is the disagreement. A player only one
    source ranked gets 0.0 -- that is the shape `uncertainty.score`
    documents for this input specifically (unlike a null `spread`, which it
    treats as maximally uncertain): with one source there is no disagreement
    to measure, and the thinness of that player is already carried by
    `source_count` and by the null-dispersion fallback inside
    `distribution.build`.

    Ranked on POINTS under this league's rules rather than on any source's
    own published ranking: sources rank for their own scoring settings, and
    this league is full-PPR with -3 interceptions and stacking fumble
    penalties. A borrowed rank would measure disagreement about a different
    game.
    """
    rows = con.execute(
        "SELECT source, player_uid, stat, value FROM player_projections"
        " WHERE season = ? AND as_of = ? AND value IS NOT NULL",
        [season, as_of],
    ).fetchall()

    by_source: dict[str, dict[str, dict[str, float]]] = {}
    for source, player_uid, stat, value in rows:
        by_source.setdefault(source, {}).setdefault(player_uid, {})[stat] = float(value)

    # uid -> list of its rank in each source that ranked it.
    ranks: dict[str, list[int]] = {}
    for source_lines in by_source.values():
        scored = sorted(
            (
                (engine.score_stat_line(line, r), player_uid)
                for player_uid, line in source_lines.items()
            ),
            key=lambda pair: (-pair[0], pair[1]),
        )
        for rank, (_points, player_uid) in enumerate(scored, start=1):
            ranks.setdefault(player_uid, []).append(rank)

    stddevs: list[float] = []
    for player_uid in player_uids:
        observed = ranks.get(player_uid, [])
        if len(observed) < 2:
            # One source (or none) ranked this player: there is no
            # disagreement to measure. See the docstring for why this is 0.0
            # here and NOT the null-is-maximally-uncertain rule.
            stddevs.append(0.0)
            continue
        mean = sum(observed) / len(observed)
        variance = sum((x - mean) ** 2 for x in observed) / (len(observed) - 1)
        stddevs.append(variance**0.5)

    return pl.DataFrame(
        {"player_uid": player_uids, "rank_stddev": stddevs},
        schema={"player_uid": pl.Utf8, "rank_stddev": pl.Float64},
    )


def _historical_long(
    con: duckdb.DuckDBPyConnection, positions: dict[str, str]
) -> pl.DataFrame:
    """All of `historical_stats` in the long shape the engine modules want,
    carrying a `position` column joined from the registry.

    A uid the registry does not know is DROPPED here rather than carried with
    a null position: `milestone.fit` keys its per-position fits on that
    column and `distribution.build` fails closed on an unknown position, so a
    null would either poison a fit or raise far from its cause. The registry
    is the audited canonical identity source; a uid absent from it is a
    resolution gap, not a position.
    """
    rows = con.execute(
        "SELECT player_uid, season, week, stat, value FROM historical_stats"
        " WHERE value IS NOT NULL"
    ).fetchall()
    kept = [row for row in rows if row[0] in positions]
    return pl.DataFrame(
        {
            "player_uid": [row[0] for row in kept],
            "season": [int(row[1]) for row in kept],
            "week": [int(row[2]) for row in kept],
            "stat": [row[3] for row in kept],
            "value": [float(row[4]) for row in kept],
            "position": [positions[row[0]] for row in kept],
        },
        schema={
            "player_uid": pl.Utf8,
            "season": pl.Int64,
            "week": pl.Int64,
            "stat": pl.Utf8,
            "value": pl.Float64,
            "position": pl.Utf8,
        },
    )


def _skill_historical(historical: pl.DataFrame) -> pl.DataFrame:
    """Restrict to QB/RB/WR/TE before the milestone fit. THIS MODULE'S JOB.

    See the module docstring: non-skill positions carry `pass_yds` rows of
    exactly 0.0 whose season-total SD is exactly 0.0, and `milestone._ols`
    correctly raises on them. Filtering here is the documented caller
    precondition, not a bug to fix one layer down.
    """
    return historical.filter(pl.col("position").is_in(list(SKILL_POSITIONS)))


def _historical_residuals(
    historical: pl.DataFrame,
    projections: dict[str, dict[str, float]],
    r: ScoringRules,
    positions: dict[str, str],
) -> pl.DataFrame:
    """Position-level residual SD between historical actuals and projections.

    Season-total POINTS on both sides, joined on player_uid, exactly as
    `distribution.position_residual_variance` wants. Actuals are the
    player's weekly stat lines summed to a season total and then scored under
    THIS league's rules -- not some source's published fantasy points, which
    would be scored for a different league.

    The MOST RECENT season with both sides available is used, rather than
    pooling every season: pooling would merge a player's several seasons into
    one observation per uid on the projection side (there is only one
    projection frame), silently averaging four years of error into a single
    residual and understating the spread.
    """
    if historical.height == 0:
        return pl.DataFrame(
            {"position": [], "residual_sd": []},
            schema={"position": pl.Utf8, "residual_sd": pl.Float64},
        )

    projected_uids = set(projections)
    seasons = sorted(historical["season"].unique().to_list(), reverse=True)

    for season in seasons:
        season_rows = historical.filter(pl.col("season") == season)
        totals = (
            season_rows.group_by(["player_uid", "stat"])
            .agg(pl.col("value").sum().alias("total"))
        )
        lines: dict[str, dict[str, float]] = {}
        for player_uid, stat, total in zip(
            totals["player_uid"], totals["stat"], totals["total"]
        ):
            if player_uid in projected_uids:
                lines.setdefault(player_uid, {})[stat] = float(total)
        if not lines:
            continue

        actual_frame = pl.DataFrame(
            {
                "player_uid": list(lines),
                "position": [positions[u] for u in lines],
                "actual": [engine.score_stat_line(lines[u], r) for u in lines],
            },
            schema={
                "player_uid": pl.Utf8,
                "position": pl.Utf8,
                "actual": pl.Float64,
            },
        )
        projected_frame = pl.DataFrame(
            {
                "player_uid": list(lines),
                "projected": [
                    engine.score_stat_line(projections[u], r) for u in lines
                ],
            },
            schema={"player_uid": pl.Utf8, "projected": pl.Float64},
        )
        return distribution.position_residual_variance(actual_frame, projected_frame)

    return pl.DataFrame(
        {"position": [], "residual_sd": []},
        schema={"position": pl.Utf8, "residual_sd": pl.Float64},
    )


def _adp_frame(cfg: Config, con: duckdb.DuckDBPyConnection, season: int) -> pl.DataFrame:
    """player_uid -> `adp`, from the newest FantasyPros ADP snapshot.

    THE SNAPSHOT IS SEASON-SCOPED BY THE PROJECTION SNAPSHOT IT PRICES, not
    by "newest on disk". The season-scoped `adp_backtest_<season>` entity is
    preferred when present, and the live `adp` entity is only consulted for
    the newest season in `player_projections` -- i.e. the board actually being
    drafted.

    This is defence in depth, and the measurement behind it is worth stating
    precisely rather than overclaiming. On the real DB, four ADP boards for
    HISTORICAL seasons (2022-2025) are logged under the LIVE `adp` entity with
    a `pulled_at` NEWER than the live 2026 board's -- `ffdraft backtest pull`
    was expected to write them under `adp_backtest_<season>`, and no such
    entity exists in `snapshot_log` at all. What currently prevents them from
    shadowing the live board is that all four carry `status = 'superseded'`,
    and `newest_snapshot_path` filters on `status = 'ok'`. So the season guard
    here is NOT today's only protection -- but it is the one that does not
    depend on a retention side effect happening to have marked the right rows,
    and pricing a 2026 draft off a 2022 ADP board is the kind of error that
    looks entirely plausible on the artifact. See the Task 10 report.

    Fails closed with a message naming the remedy. Guessing an ADP -- or
    quietly falling back to another baseline strategy -- would ship a board
    whose replacement level came from a rule the caller did not choose.
    """
    from ffdraft import pipeline

    entity = pipeline.backtest_adp_entity(season)
    path = pipeline.newest_snapshot_path(con, "fantasypros", entity)

    if path is None:
        newest_season = con.execute(
            "SELECT max(season) FROM player_projections"
        ).fetchone()
        if newest_season is not None and newest_season[0] == season:
            path = pipeline.newest_snapshot_path(con, "fantasypros", "adp")

    if path is None:
        raise ValueError(
            f"the adp_cutoff strategy needs an adp snapshot for season "
            f"{season} and none is on disk. Run `ffdraft players pull` for "
            f"the live board, or `ffdraft backtest pull --season {season}` "
            f"for a historical one."
        )

    # ROOT-RELATIVE, RESOLVED AGAINST cfg.root -- not against the process CWD.
    # `snapshot_log.path` is stored relative to the repo root
    # (`snapshot.write_snapshot` writes `rel.as_posix()`), so an f-string here
    # only worked because the CWD happened to equal `cfg.root`. Run the CLI
    # from any other directory -- or hand this an isolated test Config -- and
    # `adp_cutoff`, the SHIPPED DEFAULT strategy, raised FileNotFoundError.
    # Reproduced from a non-root CWD before this was fixed. `pipeline`'s own
    # `_read_seed_frame` is the canonical form of this read.
    adp = pl.read_parquet(Path(cfg.root) / path / "data.parquet")

    xref = dict(
        con.execute(
            "SELECT source_player_id, player_uid FROM player_xref"
            " WHERE source = 'fantasypros'"
        ).fetchall()
    )

    uids: list[str] = []
    values: list[float] = []
    for fp_id, value in zip(adp["fantasypros_id"], adp["adp"]):
        # A null `adp` is FantasyPros' "undrafted" state, kept upstream as
        # null rather than 0.0 (see fantasypros.rankings_to_adp). An
        # undrafted player is not "ADP 0", i.e. the first pick -- drop them
        # from the cutoff pool rather than crown them.
        if value is None:
            continue
        player_uid = xref.get(str(fp_id))
        if player_uid is None:
            continue
        uids.append(player_uid)
        values.append(float(value))

    if not uids:
        raise ValueError(
            f"the adp snapshot for season {season} resolved no player_uid at "
            f"all -- refusing to compute an adp_cutoff baseline from an empty "
            f"draft pool. Re-run `ffdraft identity resolve`."
        )

    return pl.DataFrame(
        {"player_uid": uids, "adp": values},
        schema={"player_uid": pl.Utf8, "adp": pl.Float64},
    )


def _rank(frame: pl.DataFrame) -> pl.DataFrame:
    """The board's shipped order -- where the `risk_unadjusted` ruling is
    SPENT rather than merely recorded.

    THE PROBLEM (user ruling 2026-08-24). `apply_risk` leaves
    `adjusted_vor == vor` for a player whose dispersion was never measured,
    deliberately: lambda's sign flips by round, so any fabricated magnitude
    would be a number the backtest never validated. But in early rounds
    lambda is NEGATIVE, so every measured peer is penalised DOWN while the
    unmeasured player does not move:

        known    vor 200.0 -> adjusted 190.0, risk_unadjusted = false
        unknown  vor 200.0 -> adjusted 200.0, risk_unadjusted = TRUE

    Sorted on `adjusted_vor` alone the UNKNOWN player leads the board -- and
    he leads it *because* nobody could measure him. That is the "unknown looks
    safer than known" inversion this project forbids, and it is not a tie: the
    gap is a full lambda*spread wide, so a tiebreak on exact equality would
    almost never fire.

    THE RULE, and why it is keyed on `vor` rather than on `adjusted_vor`.
    Sort keys, in order:

      1. `vor` DESCENDING -- the UNADJUSTED value. This is the footing on
         which two players are "equally valued": in the ruling's own example
         both players are at vor 200.0, and it is only the adjustment that
         separates them.
      2. `risk_unadjusted` ASCENDING -- False (MEASURED) before True
         (unmeasured). THIS IS THE RULING. Among equally-valued players the
         measured one leads, so the absence of a measurement can never be
         what puts a player on top.
      3. `adjusted_vor` DESCENDING -- the risk posture, spent where it is
         meaningful: between players the first two keys leave tied, i.e.
         measured players at the same VOR, ordered by how the round's lambda
         treated their measured spreads.

    Keying value on `vor` is the load-bearing choice, and a sort on
    `adjusted_vor` first CANNOT satisfy the ruling -- that was measured, not
    assumed. The gap between the pair is a full lambda*spread wide (200.0 vs
    190.0), so no tiebreak on `adjusted_vor` equality ever fires: the two rows
    are not tied on that column, and the unmeasured player wins outright.
    Nor can any other pure value key rescue it, because at equal VOR under a
    negative lambda the measured player has genuinely been pushed BELOW the
    unmeasured one on every adjusted quantity. The comparison has to happen
    before the adjustment for the flag to be able to break it.

    NO MAGNITUDE IS FABRICATED. `adjusted_vor` is left exactly as `apply_risk`
    produced it, ships unchanged on the row and in `player_value`, and is
    still a sort key in its own right at key 3. What changed is only the
    ORDER OF COMPARISON -- an unmeasured player no longer collects the
    benefit of an adjustment his measured peers paid for.

    IT IS DIRECTIONALLY HONEST IN BOTH REGIMES. Late-round lambda is positive
    (chase upside), so measured peers are lifted UP and no inversion exists to
    correct; key 2 still places the measured player first at equal VOR, which
    is the same direction, not the opposite one. In neither regime does the
    absence of a measurement become an advantage, and in neither is a measured
    player penalised for having been measured.

    A genuinely better unmeasured player still leads: he wins on key 1, where
    the flag never gets consulted. The ruling demotes the unknown only against
    an EQUALLY VALUED peer, never against a worse one.

    `risk_unadjusted` also ships on every returned row so the gap survives a
    drafter re-sorting the board in a spreadsheet, where this ordering does
    not. `player_uid` is the final key so the order is total and a re-run of
    the same board is byte-identical.
    """
    return frame.sort(
        ["vor", "risk_unadjusted", "adjusted_vor", "player_uid"],
        descending=[True, False, True, False],
        nulls_last=True,
    )


def build(
    con: duckdb.DuckDBPyConnection,
    r: ScoringRules,
    *,
    season: int,
    as_of: datetime,
    strategy: str,
    profile: types.RiskProfile,
    cfg: Config | None = None,
) -> pl.DataFrame:
    """Assemble the valued draft board for one snapshot. Writes `player_value`.

    `strategy` and `profile` are REQUIRED and have NO DEFAULT (spec 6.1): a
    caller who omits either gets a `TypeError` from Python itself. Task 15
    writes the first legitimate default, with the `run_id` that produced it.
    That is what stops an unvalidated choice from silently becoming the board.

    `cfg` locates the registry (positions) and the ADP snapshots. It defaults
    to `load_config()` -- the repo root -- which is a PATH default, not a
    valuation default: it selects where to read from, never what a player is
    worth. Tests pass an isolated one.

    Returns the ranked frame; see `_rank` for the ordering and why
    `risk_unadjusted` is one of its keys.

    Raises `ValueError` on an unknown strategy, on an empty snapshot, and on
    a missing ADP snapshot when the strategy needs one. All three fail closed:
    an empty-but-valid board is indistinguishable at a glance from a real one.
    """
    types.validate_strategy(strategy)
    if cfg is None:
        cfg = load_config()

    scored = engine.score_board(con, r, season=season, as_of=as_of)
    if scored.height == 0:
        raise ValueError(
            f"no scored players for season={season} as_of={as_of.isoformat()}"
            " -- refusing to build an empty board. Run `ffdraft projections"
            " pull` then `ffdraft projections ensemble` first."
        )

    positions = _positions(cfg)
    missing = [
        uid for uid in scored["player_uid"].to_list() if uid not in positions
    ]
    if missing:
        raise ValueError(
            f"{len(missing)} scored player_uid(s) have no position in the"
            f" registry (e.g. {', '.join(sorted(missing)[:5])}) -- refusing to"
            " price a player whose position, and therefore whose replacement"
            " level, is unknown. Re-run `ffdraft identity resolve`."
        )

    frame = scored.with_columns(
        pl.Series(
            "position",
            [positions[uid] for uid in scored["player_uid"].to_list()],
            dtype=pl.Utf8,
        )
    )
    uids = frame["player_uid"].to_list()

    # ---- milestone bonuses -------------------------------------------------
    # The per-game yardage bonuses league.toml marks [unmodeled] and Phase 1's
    # board could not represent. FIT ON SKILL POSITIONS ONLY -- see
    # `_skill_historical`.
    historical = _historical_long(con, positions)
    projections = _projection_stats(con, season=season, as_of=as_of)

    milestone_model = milestone.fit(
        _skill_historical(historical),
        seasons=tuple(sorted(historical["season"].unique().to_list())),
    )

    # `milestone.apply` reads the per-group yardage stat columns off the
    # frame; without them it silently contributes nothing, so they are
    # attached explicitly rather than assumed present. A stat no source
    # projected stays NULL and contributes nothing -- never 0.0.
    for stat in _MILESTONE_STATS:
        frame = frame.with_columns(
            pl.Series(
                stat,
                [projections.get(uid, {}).get(stat) for uid in uids],
                dtype=pl.Float64,
            )
        )
    frame = milestone.apply(frame, milestone_model)

    # ---- return yardage ----------------------------------------------------
    # MODELED, never projected: the grid search chose shrink weight 1.000 (the
    # naive baseline), so `beat_naive` is False and the naive version ships
    # per spec 5.3. That is the settled expected state.
    returns_model = returns.fit(
        historical,
        seasons=tuple(sorted(historical["season"].unique().to_list())),
    )
    ret = returns.project(returns_model, uids)
    ret_rate = r.points_per_unit.get(_RET_YDS_STAT, 0.0)
    frame = frame.join(ret, on="player_uid", how="left").with_columns(
        # A null `ret_yds` (no return history) contributes NOTHING to the
        # total, which is 0.0 points -- but the `ret_yds` column itself stays
        # null, so "we never saw this player return a kick" stays
        # distinguishable from "we measured zero return yards".
        (pl.col("ret_yds").fill_null(0.0) * ret_rate).alias("ret_yds_points"),
        pl.lit(RET_YDS_MODELED).alias("ret_yds_source"),
    )

    # Total points = base scoring + the two contributions Phase 1 declared
    # missing on every exported row.
    frame = frame.with_columns(
        (
            pl.col("points")
            + pl.col("milestone_points")
            + pl.col("ret_yds_points")
        ).alias("points")
    )

    # ---- baselines and VOR -------------------------------------------------
    adp = _adp_frame(cfg, con, season) if strategy == "adp_cutoff" else None
    baselines = baseline.compute(frame, strategy=strategy, r=r, adp=adp)
    frame = vor.compute(frame, baselines)

    # ---- outcome distribution ---------------------------------------------
    dispersion_by_uid = _points_dispersion(con, r, season=season, as_of=as_of)
    source_counts = _source_counts(con, season=season, as_of=as_of)
    residuals = _historical_residuals(historical, projections, r, positions)

    # `distribution.build` FAILS CLOSED on a position absent from
    # `historical_residuals`, so every position on the board must be
    # represented. A position with no measured residual gets one explicitly
    # rather than being silently dropped from the board -- but it is the
    # BOARD-WIDE residual SD, not 0.0: no history for this position means we
    # do not know its wobble, not that it has none.
    board_positions = set(frame["position"].to_list())
    known = set(residuals["position"].to_list())
    unknown_positions = sorted(board_positions - known)
    if unknown_positions:
        measured = residuals["residual_sd"].to_list()
        if not measured:
            # FAIL CLOSED rather than fall back to 0.0. The comment above
            # promises the fallback is the board-wide residual SD and
            # explicitly "not 0.0" -- but with NOTHING measured there is no
            # board-wide SD to fall back to, and 0.0 would flow through
            # `distribution.build` as spread = 0.0, i.e. PERFECT CERTAINTY,
            # for every player on the board. That is the "null is not zero"
            # rule inverted in the one branch the comment says it is not.
            # Reachable only when no position has any measured residual, which
            # means the historical join produced nothing -- a degraded input,
            # not a board worth shipping.
            raise ValueError(
                "no position has a measured historical residual, so there is"
                " no board-wide residual SD to substitute for"
                f" {', '.join(unknown_positions)} -- refusing to price"
                " uncertainty as 0.0, which would report every player as"
                " perfectly certain. Run `ffdraft history pull` first."
            )
        fallback = float(sum(measured) / len(measured))
        residuals = pl.concat(
            [
                residuals,
                pl.DataFrame(
                    {
                        "position": unknown_positions,
                        "residual_sd": [fallback] * len(unknown_positions),
                    },
                    schema={"position": pl.Utf8, "residual_sd": pl.Float64},
                ),
            ]
        )

    ensemble_dispersion = pl.DataFrame(
        {
            "player_uid": uids,
            "position": frame["position"].to_list(),
            # ABSENT, not 0.0: a player no two sources disagreed about has an
            # UNKNOWN dispersion, and `distribution.build` resolves that with
            # the position's historical residual SD.
            "dispersion": [dispersion_by_uid.get(uid) for uid in uids],
            "source_count": [source_counts.get(uid, 0) for uid in uids],
        },
        schema={
            "player_uid": pl.Utf8,
            "position": pl.Utf8,
            "dispersion": pl.Float64,
            "source_count": pl.Int64,
        },
    )
    spread = distribution.build(
        ensemble_dispersion, residuals, milestone_model.residual_sd
    )

    scores = uncertainty.score(
        spread, _rank_disagreement(con, r, uids, season=season, as_of=as_of)
    )

    # ---- risk adjustment ---------------------------------------------------
    # THE `spread` FED TO `apply_risk` IS THE MEASURED CROSS-SOURCE
    # DISPERSION, NOT `distribution.build`'s composite spread. This is the
    # difference between the `risk_unadjusted` ruling working and being dead
    # code, and it is not obvious, so:
    #
    # Spec 5.6 is `adjusted_vor = vor + lambda(round) * DISPERSION`, and
    # dispersion is nullable -- null for the single-source players who have
    # no cross-source disagreement to measure (150 of the 703 players on the
    # live 2026 board). `distribution.build`'s `spread` is a different
    # quantity: it deliberately SUBSTITUTES the position's historical
    # residual SD wherever dispersion is null, precisely so no player is left
    # without a spread, and it raises rather than ever emitting one. So
    # `spread` is never null by construction -- and feeding it here would
    # make `pl.col("spread").is_null()` inside `apply_risk` false on every
    # row, `risk_unadjusted` false on every row, and the user ruling this
    # module exists to honour structurally incapable of firing. Every one of
    # those 150 unmeasured players would have been silently reported as
    # risk-adjusted.
    #
    # `spread` is still what `uncertainty.score` consumes above: for the
    # DESCRIPTIVE uncertainty number the substitution is correct, because
    # there an unknown player must never look safer than a known one. The two
    # differ on purpose, and `uncertainty.py`'s module docstring is explicit
    # about why. This is the point where that distinction is spent.
    frame = frame.with_columns(
        pl.Series(
            "spread",
            [dispersion_by_uid.get(uid) for uid in frame["player_uid"].to_list()],
            dtype=pl.Float64,
        )
    )

    # A player whose POSITION has no replacement level has a null `vor`, and
    # `apply_risk` ranks on `vor` -- polars' rank leaves a null row's rank
    # null, so `round` comes out null and `RiskProfile.lambda_for_round` then
    # raises `TypeError: unsupported operand type(s) for -: 'NoneType'`. That
    # is a real composition failure: `baseline.compute` returning None for a
    # position with too few players to reach replacement level is CORRECT
    # fail-closed behaviour (null is not zero), so `build` must be able to
    # carry such a player rather than crash on them. They are separated out,
    # left with a null `adjusted_vor` and a null `round`, and marked
    # `risk_unadjusted = True` -- no risk adjustment was applied to them,
    # which is exactly what that flag means. Assigning them round 1 instead
    # would price them at the early-round lambda, a number nothing measured.
    rated = frame.filter(pl.col("vor").is_not_null())
    unrated = frame.filter(pl.col("vor").is_null())

    if rated.height:
        rated = uncertainty.apply_risk(rated, profile, picks_per_round=r.teams)
    else:
        rated = rated.with_columns(
            pl.lit(None, dtype=pl.Int64).alias("round"),
            pl.lit(None, dtype=pl.Float64).alias("adjusted_vor"),
            pl.lit(True).alias("risk_unadjusted"),
        )
    if unrated.height:
        unrated = unrated.with_columns(
            pl.lit(None, dtype=pl.Int64).alias("round"),
            pl.lit(None, dtype=pl.Float64).alias("adjusted_vor"),
            pl.lit(True).alias("risk_unadjusted"),
        )
        frame = pl.concat([rated, unrated.select(rated.columns)])
    else:
        frame = rated

    frame = frame.join(scores, on="player_uid", how="left")

    # ---- tiers -------------------------------------------------------------
    frame = tiers.assign(frame)

    # `dispersion` on the shipped row is the POINTS-level cross-source
    # dispersion, absent (null) where no two sources disagreed -- the same
    # honest-thinness signal `scoring.export` writes. It is NOT `spread`,
    # which already folds in the position fallback and would therefore make
    # an unmeasured player look measured.
    #
    # Built from THIS frame's own `player_uid` column, not from the `uids`
    # list captured before the risk step: the unrated-player split above
    # reorders rows, so a positional Series built from the original order
    # would silently attach one player's dispersion to another's row. That is
    # exactly the class of defect a green suite does not catch -- every number
    # is present and plausible, just on the wrong player.
    frame_uids = frame["player_uid"].to_list()
    frame = frame.with_columns(
        pl.Series(
            "dispersion",
            [dispersion_by_uid.get(uid) for uid in frame_uids],
            dtype=pl.Float64,
        ),
        pl.Series(
            "source_count",
            [source_counts.get(uid) for uid in frame_uids],
            dtype=pl.Int64,
        ),
    )

    ranked = _rank(frame.select(BOARD_COLUMNS))
    _write_player_value(con, ranked, season=season, as_of=as_of, strategy=strategy)
    return ranked


def _write_player_value(
    con: duckdb.DuckDBPyConnection,
    ranked: pl.DataFrame,
    *,
    season: int,
    as_of: datetime,
    strategy: str,
) -> None:
    """Delete-then-insert scoped to (season, as_of, baseline_strategy).

    The same convention `ensemble.aggregate` and `pipeline._load_projections`
    use for their own keys. Without it a bare INSERT raises a raw DuckDB
    ConstraintException on the second call, so an interrupted-then-retried
    build could not simply be re-run. The DELETE is scoped to the exact key
    rather than clearing the table, so rebuilding one strategy's board never
    destroys another strategy's -- which is the whole point of Task 15
    comparing them.
    """
    con.execute(
        "DELETE FROM player_value WHERE season = ? AND as_of = ?"
        " AND baseline_strategy = ?",
        [season, as_of, strategy],
    )
    # ONE bulk INSERT ... SELECT read_parquet(), never con.executemany over row
    # tuples. This is the lesson docs/DEFERRED.md 8.2 already paid for once in
    # pipeline._load_historical, and it applies here for a reason that is not
    # about row count: DuckDB probes for `pandas` on every execute(), and pandas
    # is NOT installed, so each probe walks the whole import path and fails.
    # MEASURED on the real 703-row 2026 board: the executemany version made
    # 17,978 failed pandas imports and 108,048 filesystem stat calls, costing
    # 13.2s of an 18.1s build -- and it scaled per row, so every board test paid
    # 30-75s. DuckDB reads Parquet natively, so this needs no pyarrow;
    # con.register()/replacement scans DO require it and are deliberately unused.
    payload = ranked.select(
        pl.col("player_uid"),
        pl.lit(season, dtype=pl.Int32).alias("season"),
        pl.lit(as_of).alias("as_of"),
        pl.lit(strategy, dtype=pl.Utf8).alias("baseline_strategy"),
        pl.col("points").cast(pl.Float64),
        pl.col("milestone_points").cast(pl.Float64),
        pl.col("ret_yds_points").cast(pl.Float64),
        pl.col("vor").cast(pl.Float64),
        pl.col("dispersion").cast(pl.Float64),
        pl.col("adjusted_vor").cast(pl.Float64),
        pl.col("tier").cast(pl.Int32),
        pl.col("uncertainty").cast(pl.Float64),
        pl.col("source_count").cast(pl.Int32),
    )

    # Written under the OS temp dir, never the repo, and always removed --
    # including on an exception, so a failed write cannot leave a stray file.
    handle, tmp_path = tempfile.mkstemp(suffix=".parquet", prefix="ffdraft_value_")
    os.close(handle)
    try:
        payload.write_parquet(tmp_path)
        con.execute(
            "INSERT INTO player_value (player_uid, season, as_of,"
            " baseline_strategy, points, milestone_points, ret_yds_points,"
            " vor, dispersion, adjusted_vor, tier, uncertainty, source_count)"
            " SELECT player_uid, season, as_of, baseline_strategy, points,"
            " milestone_points, ret_yds_points, vor, dispersion, adjusted_vor,"
            " tier, uncertainty, source_count FROM read_parquet(?)",
            [tmp_path],
        )
    finally:
        os.unlink(tmp_path)
