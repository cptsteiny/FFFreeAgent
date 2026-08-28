"""The backtest sweep: seasons x 12 draft slots x strategies x lambda grid x seeds.

END OF WAVE D. This module builds NO new valuation machinery. Every number it
records was computed by a module Phase 2 already validated -- `board.build`
prices the players, `draft_sim.simulate` runs the counterfactual draft,
`roster_score.score` scores the resulting roster against real actuals. What
lives here is the WIRING, and the wiring is where the composition-only failures
are. Four of them are load-bearing enough to state up front:

THE ROSTER MUST BE RE-STAMPED WITH ITS SEASON
    `draft_sim.simulate` has no season parameter and returns a `Roster` with
    `season=0`; `engine/types.py` is frozen so it cannot grow one. But
    `roster_score.score` READS `roster.season` to select the actuals it scores
    against. Handing `simulate`'s roster straight to `score` therefore filters
    `historical_stats` to season 0 -- which matches nothing -- and every
    strategy in the sweep scores exactly 0.0. A sweep of zeros is not an
    obviously broken artifact: it is a full table where every strategy ties.
    `_score_one` rebuilds the Roster with the real season before scoring.

THE BOARD IS CACHED PER (season, strategy), NOT PER LAMBDA POINT
    Cost here is dominated by board builds, not drafts: one build is 3-6 s
    while simulating AND scoring all 12 slots is ~0.1 s. A naive sweep rebuilds
    a board per (season, strategy, lambda point), so the lambda grid multiplies
    the expensive axis by the cheap one's cardinality.

    Lambda enters the board in exactly one place -- `uncertainty.apply_risk`,
    which reads `vor` and `spread` and writes `adjusted_vor`, `round` and
    `risk_unadjusted`. Nothing upstream of it depends on the profile. So the
    board is built ONCE per (season, strategy) and `apply_risk` is re-applied
    per lambda point, which is 0.001 s. `_reprice` does that, and
    `test_the_board_cache_reproduces_an_uncached_rebuild_exactly` proves it
    equals a genuine rebuild at a NON-ZERO lambda -- non-zero because at
    lambda=0 `apply_risk` is the identity and a cache that ignored the profile
    entirely would still pass.

    Two details in `_reprice` are subtle and neither is stylistic:

    * The column fed to `apply_risk` as `spread` is the board's `dispersion` --
      the RAW, NULLABLE cross-source dispersion -- and NOT `distribution.build`'s
      composite spread. The composite is never null by construction (it
      substitutes the position residual SD), so feeding it would make
      `risk_unadjusted` false on every row and render the standing
      `risk_unadjusted` user ruling structurally incapable of firing. This is
      the same distinction `board.build` documents at its risk-adjustment
      block; we are re-running that step, so we inherit it.

    * Rows with a null `vor` are split out and re-attached exactly as `build`
      does. `apply_risk` ranks on `vor`, polars leaves a null row's rank null,
      and `RiskProfile.lambda_for_round(None)` then raises a bare TypeError. A
      null `vor` is CORRECT fail-closed output from `baseline.compute` for a
      position with too few players to reach replacement level, so the sweep
      must carry such a player, not crash on them. On some seasons there are
      zero such rows -- the branch still has to exist.

SEED IS FOLDED INTO THE run_id, BECAUSE THE PRIMARY KEY EXCLUDES IT
    `backtest_results`' PK is (run_id, season, draft_slot, strategy,
    lambda_early, lambda_late) -- `seed` is NOT a key column, and `db.py` is
    frozen so it cannot become one. Two rows differing only in `seed` therefore
    collide, and DuckDB raises `ConstraintException` (it fails closed rather
    than overwriting, which is the good outcome, but it means a multi-seed
    sweep cannot be written under one `run_id`).

    Resolution: each seed is written under `{base_run_id}-s{seed}`. The `seed`
    column is still populated with the real seed, so a consumer can select on
    it directly; `run()` returns the BASE id, and Task 15 selects a whole sweep
    with `run_id LIKE '{base}%'` or groups by the `seed` column. This is a real
    DDL constraint being worked around, not a naming preference.

FAIL CLOSED, AND BEFORE ANYTHING IS WRITTEN
    Every strategy is validated and every season's `as_of` and ADP resolved
    BEFORE the first row is written. A sweep that wrote half its rows and then
    raised would leave a table indistinguishable from a completed run with one
    strategy missing -- which Task 15 would read as "that strategy scored
    nothing". Rows are accumulated in memory and written in ONE bulk insert at
    the end.
"""
from __future__ import annotations

import os
import tempfile
import uuid
from datetime import datetime, timezone

import duckdb
import polars as pl

from ffdraft.backtest import draft_sim, roster_score
from ffdraft.config import Config, load_config
from ffdraft.data import snapshot
from ffdraft.engine import board, types, uncertainty
from ffdraft.scoring.rules import ScoringRules

#: Draft-day noise on the opponents' consensus queue, in ADP positions. A
#: deterministic seed makes the DRAW reproducible; this constant makes its
#: SCALE a single documented number rather than a magic literal repeated at
#: every call site. It is a property of the simulated room, not of any
#: strategy under test, so it is held fixed across the whole sweep -- varying
#: it per cell would confound the comparison the sweep exists to make.
#:
#: MEASURED, not assumed (2026-08-28, Task 3; spec 5.8 required this be fit
#: from how far real drafts deviate from ADP, and until FFCalculator was
#: ingested no source carried a dispersion -- it shipped through Phase 2 as
#: the unfit placeholder 6.0, DEFERRED 10.2). Source: the newest
#: `adp_ffcalculator` snapshot's `adp_stdev` column, which is the standard
#: deviation of a player's pick position across the real drafts FFCalculator
#: aggregates. Query:
#:
#:   SELECT path FROM snapshot_log WHERE entity='adp_ffcalculator'
#:     ORDER BY pulled_at DESC LIMIT 1
#:   -- then, over that snapshot's data.parquet, rows with adp_stdev NOT NULL:
#:   n=265, mean 13.20, median 12.40, p25 7.40, p75 18.10
#:   -- restricted to the drafted pool (adp <= 180): n=259, mean 13.08,
#:      MEDIAN 12.20  <- this value
#:
#: The median over the drafted pool is the estimator: the simulator only ever
#: consumes players inside that pool, and the mean is dragged upward by
#: late-round players with enormous variance who are never taken.
#:
#: CAVEAT -- THIS QUANTITY IS NOT CONSTANT. The dispersion is strongly
#: heteroscedastic, rising 7.5x across the draft (median adp_stdev by ADP
#: band): 0-24 -> 2.25 (n=24); 24-60 -> 4.90 (n=36); 60-120 -> 9.70 (n=64);
#: 120-180 -> 16.80 (n=135). 12.2 is a POOLED median over that distribution,
#: so it UNDERSTATES how tightly real rooms agree in the early rounds and
#: OVERSTATES their agreement late. `draft_sim` applies one scalar to every
#: player (`adp + N(0, adp_noise_sd)`), so a single number is all the current
#: model can accept; a pick-dependent noise model -- sd as a function of ADP
#: rather than a constant -- is the natural successor.
ADP_NOISE_SD: float = 12.2

#: Columns of `backtest_results`, declared once so the frame and the INSERT
#: cannot drift apart.
RESULT_COLUMNS: tuple[str, ...] = (
    "run_id",
    "season",
    "draft_slot",
    "strategy",
    "lambda_early",
    "lambda_late",
    "roster_points",
    "seed",
    "ran_at",
)


def resolve_as_of(con: duckdb.DuckDBPyConnection, season: int) -> datetime:
    """The projection snapshot a season's board is built from.

    QUERIED, never hardcoded. `projection_ensemble` carries one `as_of` per
    backtest season and those timestamps move whenever the data is re-pulled;
    a literal in this module would silently price a season off a snapshot that
    no longer exists (an empty board, which `board.build` then correctly
    refuses) or -- worse, once several as_ofs exist for a season -- off the
    wrong one.

    The NEWEST as_of for the season is chosen, matching the convention
    `pipeline` uses everywhere else. Raises when the season has no ensemble at
    all rather than returning a sentinel: a backtest season with no
    projections is not a season that scored zero, it is a season that was
    never loaded.
    """
    row = con.execute(
        "SELECT max(as_of) FROM projection_ensemble WHERE season = ?",
        [season],
    ).fetchone()
    if row is None or row[0] is None:
        raise ValueError(
            f"no projection_ensemble rows for season {season} -- refusing to"
            f" backtest a season with no projections. Run `ffdraft backtest"
            f" pull --season {season}` then `ffdraft projections ensemble"
            f" --season {season}`."
        )
    return row[0]


def adp_for_season(
    cfg: Config, con: duckdb.DuckDBPyConnection, season: int
) -> pl.DataFrame:
    """player_uid -> `adp` for one backtest season, for the opponents' queue.

    `draft_sim.simulate` needs this frame as well as the board: a player the
    market never ranked has no place in the room's consensus order, and one
    with no board row has no value to us.

    THE SEASON SCOPING RULE IS REUSED, NOT REIMPLEMENTED. The entity comes from
    `pipeline.backtest_adp_entity(season)` and the newest-'ok'-snapshot
    tiebreak from `pipeline.newest_snapshot_path` -- the same two helpers
    `board._adp_frame` calls. Those are the load-bearing parts: `adp_backtest_
    2022` and the live `adp` entity are deliberately separate lineages, and
    confusing them prices a draft off the wrong year's market.

    WHY THIS DOES NOT SIMPLY CALL `board._adp_frame`. `snapshot_log.path` is
    stored ROOT-RELATIVE (`write_snapshot` logs `rel.as_posix()`), and the
    project's canonical way to resolve it is `Path(cfg.root) / path`, as
    `pipeline._read_seed_frame` does. `board._adp_frame` instead reads the
    logged path directly (`pl.read_parquet(f"{path}/data.parquet")`), which
    resolves against the PROCESS CWD. Those agree in production only because
    the CWD happens to be `cfg.root` there; under any Config rooted elsewhere
    -- every isolated test Config, for instance -- it raises FileNotFoundError.
    MEASURED: a snapshot written under a tmp-rooted Config is found at
    `cfg.root/path` and absent at `cwd/path`.

    That is a pre-existing defect in `board._adp_frame`, reachable today by
    the `adp_cutoff` strategy under a relocated root. It is reported rather
    than fixed here: `board.py` is outside Task 14's committed file scope and
    this task builds no valuation machinery. This function joins the root
    correctly so the sweep does not inherit the bug.

    Fails closed with a message naming the remedy, and drops FantasyPros' null
    "undrafted" ADP rather than crowning those players at pick 0 -- an
    undrafted player is not "ADP 0", i.e. the first overall pick.
    """
    from pathlib import Path

    from ffdraft import pipeline

    entity = pipeline.backtest_adp_entity(season)
    path = pipeline.newest_snapshot_path(con, "fantasypros", entity)
    if path is None:
        raise ValueError(
            f"no ADP snapshot for backtest season {season} (entity"
            f" {entity!r}) -- refusing to simulate a draft with no market to"
            f" draft against. Run `ffdraft backtest pull --season {season}`."
        )

    adp = snapshot.read_snapshot(Path(cfg.root) / path / "data.parquet")

    xref = dict(
        con.execute(
            "SELECT source_player_id, player_uid FROM player_xref"
            " WHERE source = 'fantasypros'"
        ).fetchall()
    )

    uids: list[str] = []
    values: list[float] = []
    for fp_id, value in zip(adp["fantasypros_id"], adp["adp"]):
        # NULL IS NOT ZERO. A null `adp` is FantasyPros' "undrafted" state,
        # kept null upstream on purpose (fantasypros.rankings_to_adp).
        if value is None:
            continue
        player_uid = xref.get(str(fp_id))
        if player_uid is None:
            continue
        uids.append(player_uid)
        values.append(float(value))

    if not uids:
        raise ValueError(
            f"the ADP snapshot for season {season} resolved no player_uid at"
            f" all -- refusing to simulate a draft against an empty market."
            f" Re-run `ffdraft identity resolve`."
        )

    return pl.DataFrame(
        {"player_uid": uids, "adp": values},
        schema={"player_uid": pl.Utf8, "adp": pl.Float64},
    )


def actuals_for_season(
    con: duckdb.DuckDBPyConnection, season: int
) -> pl.DataFrame:
    """The long-format `historical_stats` rows `roster_score` scores against.

    Filtered to `season` here rather than handing `score` the whole table:
    `score` filters again by `roster.season` so the result is identical, but
    the sweep scores 12 slots x |strategies| x |lambda grid| x |seeds| rosters
    per season and each of those would otherwise re-scan every season's rows.

    `.pl()` on a duckdb result is unavailable in this environment (no
    pyarrow), so the frame is built from `fetchall()`.

    Raises when the season has no actuals. A backtest season with nothing to
    score against would give every strategy exactly 0.0 -- a full table in
    which every strategy ties, which is not distinguishable at a glance from a
    real result.
    """
    rows = con.execute(
        "SELECT player_uid, season, week, stat, value FROM historical_stats"
        " WHERE season = ?",
        [season],
    ).fetchall()
    if not rows:
        raise ValueError(
            f"no historical_stats rows for season {season} -- refusing to"
            f" score a backtest season against nothing (every strategy would"
            f" tie at 0.0). Run `ffdraft history pull`."
        )
    return pl.DataFrame(
        {
            "player_uid": [row[0] for row in rows],
            "season": [int(row[1]) for row in rows],
            "week": [int(row[2]) for row in rows],
            "stat": [row[3] for row in rows],
            "value": [None if row[4] is None else float(row[4]) for row in rows],
        },
        schema={
            "player_uid": pl.Utf8,
            "season": pl.Int64,
            "week": pl.Int64,
            "stat": pl.Utf8,
            "value": pl.Float64,
        },
    )


def _reprice(cached: pl.DataFrame, profile: types.RiskProfile, *, teams: int) -> pl.DataFrame:
    """Re-apply `apply_risk` to a cached board at a new lambda point.

    The pure-optimization half of this module. See the module docstring for why
    `dispersion` (raw, nullable) is what becomes `spread`, and why null-`vor`
    rows are split out rather than passed through.

    Returns a frame carrying at least `player_uid, position, adjusted_vor` --
    which is what `draft_sim.simulate` consumes -- with `adjusted_vor` recomputed
    at `profile`.
    """
    # The three columns `apply_risk` WRITES are dropped first: it adds them
    # back, and polars raises on a duplicate column name. `dispersion` is
    # renamed to `spread` because that is the name `apply_risk` reads, and the
    # value it must receive is exactly this raw nullable column.
    stale = ["adjusted_vor", "risk_unadjusted", "round"]

    rated = cached.filter(pl.col("vor").is_not_null())
    unrated = cached.filter(pl.col("vor").is_null())

    if rated.height:
        # SORTED BY player_uid, AND THAT IS NOT COSMETIC. `apply_risk` ranks on
        # `vor` with `method="ordinal"`, which breaks ties BY INPUT ROW ORDER --
        # so two players tied on `vor` get different `round`s, hence different
        # lambdas, hence different `adjusted_vor`, purely from the order they
        # arrive in.
        #
        # A fresh `board.build` feeds `apply_risk` the frame in `player_uid`
        # order (`engine.score_board` builds it from an `ORDER BY player_uid`
        # query and nothing reorders it before the risk step). The CACHED frame
        # is what `build` RETURNED, i.e. already through `board._rank` -- a
        # different order. Re-pricing it as-is therefore diverges from the
        # rebuild it claims to replace, and only on tied rows, which is exactly
        # the kind of difference that hides.
        #
        # MEASURED on the synthetic season in tests/test_backtest_runner.py,
        # which ties 40 kickers at vor = 0.0: without this sort, 4 rows got a
        # different `round` and 1 row a different `adjusted_vor` (max delta
        # 1.71) than a fresh build at the same profile. Proven minimally, too:
        # `apply_risk` on three players all at vor=0.0 returns rounds 1/2/3 for
        # one row order and 3/2/1 for the reverse.
        #
        # Real 2022 data happened to have no `vor` ties, which is why a probe
        # there reported byte-identity. Do not rely on that.
        source = rated.drop(stale).rename({"dispersion": "spread"}).sort("player_uid")
        repriced = uncertainty.apply_risk(
            source, profile, picks_per_round=teams
        ).rename({"spread": "dispersion"})
    else:
        repriced = rated.drop(stale).with_columns(
            pl.lit(None, dtype=pl.Int64).alias("round"),
            pl.lit(None, dtype=pl.Float64).alias("adjusted_vor"),
            pl.lit(True).alias("risk_unadjusted"),
        )

    if unrated.height:
        # Identical treatment to `board.build`'s own unrated branch: no round,
        # no adjusted value, and flagged as having received no risk adjustment
        # -- which is precisely what happened. Assigning them round 1 would
        # price them at the early-round lambda, a number nothing measured.
        unrated = unrated.drop(stale).with_columns(
            pl.lit(None, dtype=pl.Int64).alias("round"),
            pl.lit(None, dtype=pl.Float64).alias("adjusted_vor"),
            pl.lit(True).alias("risk_unadjusted"),
        )
        return pl.concat([repriced, unrated.select(repriced.columns)])
    return repriced


def _score_one(
    priced: pl.DataFrame,
    adp: pl.DataFrame,
    actuals: pl.DataFrame,
    r: ScoringRules,
    *,
    season: int,
    draft_slot: int,
    seed: int,
) -> float:
    """Simulate one draft from one seat and score the roster it produced.

    THE SEASON RE-STAMP LIVES HERE. `simulate` returns `season=0` (its
    signature has no season and `types.py` is frozen) while `score` READS
    `roster.season` to choose the actuals -- so passing `simulate`'s roster
    straight through scores it against season 0, which matches nothing, and
    every cell of the sweep comes back 0.0. See the module docstring.
    """
    sim = draft_sim.simulate(
        priced.select(["player_uid", "position", "adjusted_vor"]),
        adp,
        draft_slot=draft_slot,
        r=r,
        seed=seed,
        adp_noise_sd=ADP_NOISE_SD,
    )
    roster = types.Roster(
        slots=sim.slots, draft_slot=sim.draft_slot, season=season
    )
    return roster_score.score(roster, actuals, r)


def run(
    con: duckdb.DuckDBPyConnection,
    r: ScoringRules,
    *,
    seasons: tuple[int, ...],
    strategies: tuple[str, ...],
    profiles: tuple[types.RiskProfile, ...],
    seeds: tuple[int, ...],
    cfg: Config | None = None,
) -> str:
    """Sweep seasons x 12 draft slots x strategies x lambda grid x seeds.

    Writes one `backtest_results` row per combination and returns the BASE
    `run_id`. Each seed's rows carry `{base}-s{seed}` as their `run_id` --
    see the module docstring for the primary-key constraint that forces it.

    `seasons`, `strategies`, `profiles` and `seeds` are ALL required with no
    default. There is no default strategy and no default lambda anywhere in
    this project before Task 15 reports (spec 6.1), and a sweep that silently
    supplied either would be the unvalidated choice this rule exists to
    prevent -- arriving, ironically, in the very run meant to validate it.

    `cfg` locates the registry (positions) and the ADP snapshots. It defaults
    to `load_config()` -- a PATH default, never a valuation one.

    Deterministic: given the same inputs and the same database, every
    `roster_points` is reproducible, because every random draw goes through
    `draft_sim`'s explicitly seeded generator and nothing here touches global
    RNG state.

    Raises before writing anything on: an unknown strategy, an empty sweep
    axis, a duplicated `seasons` / `strategies` / `seeds` entry, two profiles
    sharing a lambda pair, a season with no projections, a season with no
    actuals, and a season with no ADP snapshot.
    """
    if cfg is None:
        cfg = load_config()

    # ---- validate the whole sweep BEFORE writing anything ------------------
    # An empty axis is not "a sweep of nothing", it is a caller who thinks
    # they swept something. Zero rows written under a returned run_id would
    # read downstream as a strategy that scored nothing.
    for name, axis in (
        ("seasons", seasons),
        ("strategies", strategies),
        ("profiles", profiles),
        ("seeds", seeds),
    ):
        if not axis:
            raise ValueError(
                f"{name} is empty -- refusing to run a sweep with no {name}."
            )

    for strategy in strategies:
        types.validate_strategy(strategy)

    # EVERY axis that lands in a primary-key column is duplicate-checked, and
    # for one reason: `backtest_results`' PK is (run_id, season, draft_slot,
    # strategy, lambda_early, lambda_late). `season` and `strategy` are both in
    # it, and `seed` reaches it through the `{base}-s{seed}` run_id -- so a
    # repeat on ANY of the three emits two rows with the same key.
    #
    # Left unguarded the collision is not caught until `_write_results`, i.e.
    # after the ENTIRE sweep has been computed. MEASURED with `seasons=(2025,
    # 2025)`: a raw `duckdb.ConstraintException` out of the bulk insert, with a
    # full 240-row board already persisted to `player_value` -- and `cli.py`'s
    # handler catches only `ValueError`, so it escaped the command as an
    # unhandled traceback. `--season 2025 --season 2025` is plausible operator
    # error, so it fails closed here, up front, with the axis named.
    for name, axis in (("seasons", seasons), ("strategies", strategies),
                       ("seeds", seeds)):
        if len(set(axis)) != len(axis):
            raise ValueError(f"{name} contains duplicates: {axis!r}")

    lambda_points = [(p.lambda_early, p.lambda_late) for p in profiles]
    if len(set(lambda_points)) != len(lambda_points):
        # Same reason: (lambda_early, lambda_late) are primary-key columns, so
        # two profiles sharing a lambda pair collide even if they differ in
        # `rounds` or `enabled`. That is a real limitation of the frozen DDL
        # and it must be reported, not discovered as a constraint violation.
        raise ValueError(
            f"two profiles share a (lambda_early, lambda_late) pair:"
            f" {lambda_points!r} -- backtest_results' primary key cannot"
            f" distinguish them."
        )

    # Resolving every season's inputs up front is also fail-closed: a season
    # whose ADP or actuals are missing raises before any other season's rows
    # are written.
    season_inputs = {
        season: (
            resolve_as_of(con, season),
            adp_for_season(cfg, con, season),
            actuals_for_season(con, season),
        )
        for season in seasons
    }

    base_run_id = uuid.uuid4().hex[:12]
    ran_at = datetime.now(timezone.utc)
    rows: list[list] = []

    for season in seasons:
        as_of, adp, actuals = season_inputs[season]
        for strategy in strategies:
            # ONE build per (season, strategy). Everything downstream of
            # `apply_risk` in `board.build` is lambda-independent, so the
            # lambda grid re-prices this frame instead of rebuilding it.
            cached = board.build(
                con, r, season=season, as_of=as_of, strategy=strategy,
                profile=profiles[0], cfg=cfg,
            )
            for profile in profiles:
                priced = _reprice(cached, profile, teams=r.teams)
                for draft_slot in range(1, r.teams + 1):
                    for seed in seeds:
                        points = _score_one(
                            priced, adp, actuals, r,
                            season=season, draft_slot=draft_slot, seed=seed,
                        )
                        rows.append([
                            f"{base_run_id}-s{seed}",
                            int(season),
                            int(draft_slot),
                            strategy,
                            float(profile.lambda_early),
                            float(profile.lambda_late),
                            float(points),
                            int(seed),
                            ran_at,
                        ])

    _write_results(con, rows)
    return base_run_id


def _write_results(con: duckdb.DuckDBPyConnection, rows: list[list]) -> None:
    """ONE bulk INSERT ... SELECT read_parquet(), never `con.executemany`.

    The lesson docs/DEFERRED.md 8.2 and `board._write_player_value` already
    paid for: DuckDB probes for `pandas` on every `execute()`, pandas is NOT
    installed, and each probe walks the whole import path and fails. MEASURED
    at 649x slower over 4,080 rows -- and a full four-season sweep is far more
    rows than that. DuckDB reads Parquet natively so this needs no pyarrow;
    `con.register()` and replacement scans DO require it and are deliberately
    unused.

    No delete-then-insert scoping here, unlike `player_value`: the run_id is
    freshly generated per call, so a re-run never targets an existing key and
    a collision would mean a genuine uuid clash -- which must raise, not be
    silently replaced. The whole point of the table is that Task 15 can
    compare runs, so no run may quietly destroy another.

    DTYPES ARE INFERRED, never declared. Declaring `ran_at` as
    `pl.Datetime("us")` silently drops the timezone; declaring the tz needs
    `tzdata`, which this project does not install.
    """
    if not rows:
        return
    frame = pl.DataFrame(rows, schema=list(RESULT_COLUMNS), orient="row")
    columns = ", ".join(RESULT_COLUMNS)
    # Written under the OS temp dir, never the repo, and always removed --
    # including on an exception, so a failed write leaves no stray file.
    handle, tmp_path = tempfile.mkstemp(suffix=".parquet", prefix="ffdraft_bt_")
    os.close(handle)
    try:
        frame.write_parquet(tmp_path)
        con.execute(
            f"INSERT INTO backtest_results ({columns})"
            f" SELECT {columns} FROM read_parquet(?)",
            [tmp_path],
        )
    finally:
        os.unlink(tmp_path)
