"""The backtest sweep runner -- seasons x 12 draft slots x strategies x lambda
grid x seeds, written to `backtest_results`.

Task 14 builds NO new valuation machinery. It wires `board.build`,
`draft_sim.simulate` and `roster_score.score` together and records the answer,
so the tests here pin the WIRING rather than the valuation: that every draft
slot is actually swept, that the row carries the run identity that makes it
replayable, and that a replay reproduces the number exactly.

Three of these tests are the plan's own, completed against the real signature.
None may be deleted.

NO NETWORK. One small synthetic season is seeded directly into the isolated
`cfg` fixture's DuckDB, with a registry written through the public save/load
surface and an ADP snapshot written through `snapshot.write_snapshot`. Nothing
here calls `Registry.get_or_assign` and nothing pulls.
"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft.backtest import runner
from ffdraft.data import db, snapshot
from ffdraft.engine import board, types
from ffdraft.identity.registry import Registry, RegistryEntry
from ffdraft.scoring import rules


#: One synthetic backtest season. `SEASON` is what the sweep drafts for and
#: scores against; `HIST_SEASONS` are the two CONSECUTIVE prior seasons
#: `returns.fit` and `milestone.fit` need (one season leaves no held-out
#: "next season" to validate the naive return baseline against).
SEASON = 2025
HIST_SEASONS = (2023, 2024)
AS_OF = datetime(2025, 8, 20, tzinfo=timezone.utc)


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def _bulk_insert(con, table, columns, rows):
    """One INSERT ... SELECT read_parquet(), never con.executemany over tuples.

    Same measurement as tests/test_engine_board.py and
    `board._write_player_value`: DuckDB probes for `pandas` on every execute()
    and pandas is NOT installed, so each probe walks the whole import path and
    fails -- 649x slower at 4,080 rows.

    DTYPES ARE INFERRED, never declared. Declaring `as_of` as
    `pl.Datetime("us")` silently DROPS the timezone and the resulting naive
    timestamp then fails to match the tz-aware `AS_OF` every query uses.
    Declaring the tz is not an option either: polars needs `tzdata` and this
    project does not install it.
    """
    if not rows:
        return
    frame = pl.DataFrame(rows, schema=columns, orient="row")
    handle, tmp_path = tempfile.mkstemp(suffix=".parquet", prefix="ffdraft_test_")
    os.close(handle)
    try:
        frame.write_parquet(tmp_path)
        con.execute(
            f"INSERT INTO {table} ({', '.join(columns)})"
            f" SELECT {', '.join(columns)} FROM read_parquet(?)",
            [tmp_path],
        )
    finally:
        os.unlink(tmp_path)


def _seed_one_season(con, cfg, *, n_per_pos=40):
    """Seed ONE synthetic backtest season deep enough to run a real draft.

    The league is 12 teams x 15 rounds = 180 picks, and `draft_sim.simulate`
    RAISES rather than short-drafting when the board-and-ADP intersection is
    smaller than that -- so the fixture must clear 180 players who have BOTH a
    board row and an ADP.

    HEADROOM IS REQUIRED, not just 180 bodies. `draft_sim` is need-constrained:
    our pick must fit an unfilled slot, and once a position's dedicated, FLEX
    and bench capacity is full, its remaining players are undraftable BY US
    even though the opponents keep consuming the pool. MEASURED at 30 per
    position (180 exactly): the draft raised at overall pick 168 of 180. 40
    per position (240) clears it with margin.

    Also seeds:
      * two consecutive historical seasons of weekly actuals (the milestone
        and returns fits), and
      * `SEASON`'s own weekly actuals, which are what `roster_score` scores the
        drafted roster against. Without these every roster scores 0.0 and the
        sweep looks like it ran while measuring nothing.

    Returns the list of uids.
    """
    entries: list[RegistryEntry] = []
    ensemble_rows: list[list] = []
    weekly_rows: list[list] = []
    adp_rows: list[list] = []
    xref_rows: list[list] = []
    uids: list[str] = []

    # Every one of the six roster positions, K and DST included: a board with
    # no kickers leaves the K slot unfillable and `simulate` raises.
    layout = (("QB", n_per_pos), ("RB", n_per_pos), ("WR", n_per_pos),
              ("TE", n_per_pos), ("K", n_per_pos), ("DST", n_per_pos))

    adp_counter = 0
    for pos_i, (position, count) in enumerate(layout):
        for i in range(count):
            uid = f"p{pos_i}{i:03d}"
            uids.append(uid)
            entries.append(
                RegistryEntry(uid, "PLAYER", f"{position} Player {i}",
                              position=position, team_abbr="KC")
            )
            # Descending volume within the position so a replacement level
            # exists and the board has a real ordering to draft from.
            scale = float(count - i)

            def ens(stat, mean, stddev, source_count=3):
                ensemble_rows.append(
                    [uid, SEASON, AS_OF, stat, mean, stddev, source_count]
                )

            def wk(season, week, stat, value):
                weekly_rows.append([uid, season, week, stat, value])

            # THE RELATIVE VALUE ACROSS POSITIONS IS LOAD-BEARING, not decoration.
            # `draft_sim` takes the highest `adjusted_vor` that fits ANY open
            # slot, bench included, and never reserves capacity for a position
            # it still has to fill. So a fixture where one position's VOR
            # dominates makes the drafter spend all six bench picks there while
            # the opponents drain QB and RB, and the draft then RAISES with
            # capacity open and no eligible player left.
            #
            # MEASURED with WR and TE given identical projections: TE VOR is
            # inflated (12 TE starting slots against 24 WR, so replacement
            # level sits much higher for TE), the drafter took six TEs onto the
            # bench, and every one of the 12 slots failed at pick 169 -
            # draft_slot with QB and RB capacity still open and only K/DST
            # left. TE is therefore made genuinely weaker than WR and QB/RB
            # strengthened, which is also what real projections look like.
            if position == "QB":
                ens("pass_yds", 260.0 * scale, 20.0)
                ens("pass_tds", 1.6 * scale, 0.1)
            elif position == "RB":
                ens("rush_yds", 120.0 * scale, 8.0)
                ens("rec", 2.5 * scale, 0.5)
            elif position == "WR":
                ens("rec_yds", 95.0 * scale, 9.0)
                ens("rec", 3.0 * scale, 0.6)
            elif position == "TE":
                ens("rec_yds", 40.0 * scale, 9.0)
                ens("rec", 1.2 * scale, 0.6)
            elif position == "K":
                ens("fg_made", 1.2 * scale / count * 10, 0.4)
            else:  # DST
                ens("def_sacks", 0.3 * scale, 0.1)

            # Historical seasons for the fits, and SEASON itself for scoring.
            for season in (*HIST_SEASONS, SEASON):
                for week in range(1, 18):
                    if position == "QB":
                        wk(season, week, "pass_yds", 15.0 * scale)
                    elif position == "RB":
                        wk(season, week, "rush_yds", 7.0 * scale)
                    elif position == "WR":
                        wk(season, week, "rec_yds", 5.5 * scale)
                    elif position == "TE":
                        wk(season, week, "rec_yds", 2.4 * scale)
                    elif position == "K":
                        wk(season, week, "fg_made", 1.0)
                    else:
                        wk(season, week, "def_sacks", 2.0)
                    if position in ("RB", "WR") and i < 5:
                        wk(season, week, "ret_yds", 20.0)

            # ADP, and the fantasypros xref row it is resolved through.
            #
            # ADP MUST INTERLEAVE THE POSITIONS, not run in per-position
            # blocks. The opponents draft purely by ADP, so a block ordering
            # (every QB at ADP 1-40, every RB at 41-80, ...) has the room take
            # all 40 quarterbacks inside the first four rounds. Our own drafter
            # picks by VOR and does not reserve capacity, so it never competes
            # for one -- and by the last round it holds an empty QB slot with
            # the entire QB pool gone. MEASURED: every one of the 12 slots
            # raised "no draftable player fits the roster", at pick 169 through
            # 180 respectively, with `remaining` showing QB=1 and `avail`
            # showing no QB at all.
            #
            # Interleaving by rank-within-position reproduces what a real ADP
            # board looks like -- the best of each position goes early -- so
            # the room drains the positions at comparable rates.
            adp_counter += 1
            fp_id = f"fp{adp_counter:04d}"
            adp_value = float(i * len(layout) + pos_i + 1)
            adp_rows.append([fp_id, adp_value])
            xref_rows.append([
                uid, "fantasypros", fp_id, 1.0, "test_fixture", AS_OF, AS_OF,
            ])

    _bulk_insert(
        con, "projection_ensemble",
        ["player_uid", "season", "as_of", "stat", "mean", "stddev",
         "source_count"],
        ensemble_rows,
    )
    _bulk_insert(
        con, "historical_stats",
        ["player_uid", "season", "week", "stat", "value"],
        weekly_rows,
    )
    _bulk_insert(
        con, "player_xref",
        ["player_uid", "source", "source_player_id", "confidence", "method",
         "first_seen_at", "last_seen_at"],
        xref_rows,
    )
    Registry(entries).save(cfg)

    # The season-scoped ADP snapshot the board and the draft both read. Written
    # under `pipeline.backtest_adp_entity(SEASON)` -- the SAME helper the
    # runner resolves it through, so the test cannot pass by agreeing with a
    # hardcoded entity name the production path does not use.
    from ffdraft import pipeline

    adp_frame = pl.DataFrame(
        {"fantasypros_id": [x[0] for x in adp_rows],
         "adp": [x[1] for x in adp_rows]},
        schema={"fantasypros_id": pl.Utf8, "adp": pl.Float64},
    )
    snapshot.write_snapshot(
        cfg, con, "fantasypros", pipeline.backtest_adp_entity(SEASON),
        adp_frame, retention_class="reference",
    )
    return uids


#: A two-point lambda grid: the ship-lambda=0 posture and one live posture.
#: Both are passed IN -- there is no default lambda anywhere in this project.
LAMBDA_GRID = (
    types.RiskProfile(0.0, 0.0, 15, enabled=False),
    types.RiskProfile(-0.5, 0.5, 15, enabled=True),
)


# ---------------------------------------------------------------------------
# The plan's three verbatim tests, completed against the real signature.
# DO NOT DELETE ANY OF THE THREE.
# ---------------------------------------------------------------------------


def test_run_sweeps_every_draft_slot(cfg, con, r):
    """A single-slot result is noise: baselines interact with draft position.

    A board that looks brilliant from slot 1 (where the elite tier is
    reachable) can be worthless from slot 12, and a sweep that quietly ran one
    slot would report the former as the strategy's value. `count(DISTINCT
    draft_slot)` must be the full 12 -- every seat at the table.
    """
    _seed_one_season(con, cfg)

    runner.run(
        con, r, seasons=(SEASON,), strategies=("worst_starter",),
        profiles=LAMBDA_GRID[:1], seeds=(7,), cfg=cfg,
    )

    slots = con.execute(
        "SELECT count(DISTINCT draft_slot) FROM backtest_results"
    ).fetchone()[0]
    assert slots == 12

    # And every slot 1..12 exactly, not twelve arbitrary integers.
    got = [
        row[0] for row in con.execute(
            "SELECT DISTINCT draft_slot FROM backtest_results ORDER BY 1"
        ).fetchall()
    ]
    assert got == list(range(1, 13))


def test_results_are_written_with_the_run_id_and_seed(cfg, con, r):
    """A row that cannot say which run and which seed produced it cannot be
    replayed, and an unreplayable backtest cannot be debugged.

    `run()` returns the BASE run_id. Because `backtest_results`' primary key
    excludes `seed`, each seed is written under `{base}-s{seed}` -- see the
    runner's module docstring. Both facts are asserted here: the base id is a
    prefix of every row's `run_id`, and the `seed` column carries the real
    seed rather than a null or a placeholder.
    """
    _seed_one_season(con, cfg)

    run_id = runner.run(
        con, r, seasons=(SEASON,), strategies=("worst_starter",),
        profiles=LAMBDA_GRID[:1], seeds=(11, 23), cfg=cfg,
    )

    rows = con.execute(
        "SELECT run_id, seed, season, strategy, lambda_early, lambda_late,"
        " roster_points, ran_at FROM backtest_results"
    ).fetchall()
    assert rows, "the sweep wrote no rows at all"

    for row_id, seed, season, strategy, l_early, l_late, points, ran_at in rows:
        assert row_id.startswith(run_id), (
            f"row run_id {row_id!r} does not carry the returned base"
            f" run_id {run_id!r}"
        )
        assert seed in (11, 23), f"row carries seed {seed!r}, not a swept seed"
        # The seed is recoverable from the run_id too, so a row is
        # self-describing even read alone.
        assert row_id == f"{run_id}-s{seed}"
        assert season == SEASON
        assert strategy == "worst_starter"
        assert ran_at is not None
        # NULL IS NOT ZERO: a roster that scored nothing must say 0.0, and a
        # roster that was never scored must not reach the table at all.
        assert points is not None

    # Both seeds are present -- the PK workaround must not have silently
    # dropped one.
    seeds = sorted({row[1] for row in rows})
    assert seeds == [11, 23]


def test_rerunning_with_the_same_seed_reproduces_the_same_results(cfg, con, r):
    """A backtest that cannot be replayed cannot be debugged.

    Determinism is the whole reason `draft_sim` takes an explicit seed and
    never touches global RNG state. If two runs at the same seed disagree, no
    strategy comparison Task 15 draws from this table means anything.
    """
    _seed_one_season(con, cfg)

    first_id = runner.run(
        con, r, seasons=(SEASON,), strategies=("worst_starter",),
        profiles=LAMBDA_GRID, seeds=(99,), cfg=cfg,
    )
    first = con.execute(
        "SELECT season, draft_slot, strategy, lambda_early, lambda_late,"
        " roster_points FROM backtest_results WHERE run_id LIKE ?"
        " ORDER BY season, draft_slot, strategy, lambda_early, lambda_late",
        [f"{first_id}%"],
    ).fetchall()

    second_id = runner.run(
        con, r, seasons=(SEASON,), strategies=("worst_starter",),
        profiles=LAMBDA_GRID, seeds=(99,), cfg=cfg,
    )
    second = con.execute(
        "SELECT season, draft_slot, strategy, lambda_early, lambda_late,"
        " roster_points FROM backtest_results WHERE run_id LIKE ?"
        " ORDER BY season, draft_slot, strategy, lambda_early, lambda_late",
        [f"{second_id}%"],
    ).fetchall()

    assert first_id != second_id, (
        "two separate runs must get distinct run_ids or the second silently"
        " overwrites the first"
    )
    assert first == second

    # Not vacuous: the sweep really did produce rows, and the roster_points
    # really do vary across the sweep rather than being a constant that any
    # implementation would reproduce.
    assert len(first) == 12 * len(LAMBDA_GRID)
    assert len({row[-1] for row in first}) > 1, (
        "every roster scored identically -- the fixture cannot distinguish a"
        " reproducible sweep from a broken one"
    )


# ---------------------------------------------------------------------------
# Beyond the brief: the two properties the plan states but does not pin down.
# ---------------------------------------------------------------------------


def test_the_board_cache_reproduces_an_uncached_rebuild_exactly(cfg, con, r):
    """THE PERFORMANCE FIX MUST BE A PURE OPTIMIZATION.

    A board build costs 3-6 s and a naive sweep rebuilds one per (season,
    strategy, lambda point). The runner instead builds ONE board per (season,
    strategy) and re-applies `uncertainty.apply_risk` per lambda point. That is
    only legitimate if it is byte-identical to the rebuild it replaces -- and a
    cache that silently diverges is exactly the class of defect that survives a
    green suite, because every number stays present and plausible.

    So: run the sweep at a NON-ZERO lambda through the cached path, then build
    the board from scratch at that same profile and drive the same draft and
    score by hand. The two `roster_points` must be equal.

    THE LAMBDA MUST BE BIG ENOUGH TO CHANGE THE DRAFTED ROSTER, not merely to
    change `adjusted_vor`. This is the difference between a test that can fail
    and one that cannot, and it was MEASURED rather than assumed:

        lambda = +/- 0.5   max |delta adjusted_vor| 1.18, our preference order
                           first diverges at index 146 -- far below the 15
                           players a single seat actually drafts, so the roster
                           and its score are IDENTICAL to lambda=0. A `_reprice`
                           that ignored the profile entirely would still pass.
        lambda = +/- 40    max |delta adjusted_vor| 94.29, order first diverges
                           at index 12, and slot 7's score moves 2051.56 ->
                           2080.12.

    So +/- 40 is used here. It is not a realistic risk posture -- it is a probe
    chosen to make the cache's correctness observable at the only place this
    test can see it, the `roster_points` the sweep actually writes.
    """
    from ffdraft.backtest import draft_sim, roster_score

    _seed_one_season(con, cfg)
    profile = types.RiskProfile(-40.0, 40.0, 15, enabled=True)
    draft_slot = 7
    seed = 4242

    # THE GRID MUST HOLD MORE THAN ONE POINT, and `profile` must NOT be the
    # first. `run` builds its one cached board at `profiles[0]` and re-prices
    # the rest, so a single-point grid has `board.build` called at the very
    # profile under test and `_reprice` reduced to a no-op -- the test would
    # then pass no matter what `_reprice` did. MEASURED: with a single-point
    # grid, a mutant `_reprice` that ignored the profile and returned the
    # cached frame unchanged passed all six tests in this file.
    flat = types.RiskProfile(0.0, 0.0, 15, enabled=False)
    run_id = runner.run(
        con, r, seasons=(SEASON,), strategies=("worst_starter",),
        profiles=(flat, profile), seeds=(seed,), cfg=cfg,
    )
    cached_points = con.execute(
        "SELECT roster_points FROM backtest_results"
        " WHERE run_id = ? AND season = ? AND draft_slot = ?"
        " AND strategy = ? AND lambda_early = ? AND lambda_late = ?",
        [f"{run_id}-s{seed}", SEASON, draft_slot, "worst_starter",
         profile.lambda_early, profile.lambda_late],
    ).fetchone()
    assert cached_points is not None, "the cached sweep wrote no matching row"

    # A genuinely uncached rebuild at the SAME profile.
    fresh = board.build(
        con, r, season=SEASON, as_of=runner.resolve_as_of(con, SEASON),
        strategy="worst_starter", profile=profile, cfg=cfg,
    )
    adp = runner.adp_for_season(cfg, con, SEASON)
    sim = draft_sim.simulate(
        fresh.select(["player_uid", "position", "adjusted_vor"]), adp,
        draft_slot=draft_slot, r=r, seed=seed,
        adp_noise_sd=runner.ADP_NOISE_SD,
    )
    roster = types.Roster(slots=sim.slots, draft_slot=sim.draft_slot,
                          season=SEASON)
    actuals = runner.actuals_for_season(con, SEASON)
    expected = roster_score.score(roster, actuals, r)

    assert cached_points[0] == pytest.approx(expected), (
        "the cached board diverged from a fresh rebuild -- the optimization is"
        " changing the answer, not just the runtime"
    )

    # PRECONDITION, and the reason this test can fail at all: the profile must
    # move the SCORE, not merely `adjusted_vor`. If lambda changed the board
    # only below the 15 players a seat drafts, the roster would be identical to
    # lambda=0 and a `_reprice` that ignored the profile entirely would sail
    # through the assertion above.
    unadjusted = board.build(
        con, r, season=SEASON, as_of=runner.resolve_as_of(con, SEASON),
        strategy="worst_starter",
        profile=types.RiskProfile(0.0, 0.0, 15, enabled=False), cfg=cfg,
    )
    assert (
        fresh.sort("player_uid")["adjusted_vor"].to_list()
        != unadjusted.sort("player_uid")["adjusted_vor"].to_list()
    ), "precondition failed: the chosen profile does not move adjusted_vor"

    flat_sim = draft_sim.simulate(
        unadjusted.select(["player_uid", "position", "adjusted_vor"]), adp,
        draft_slot=draft_slot, r=r, seed=seed,
        adp_noise_sd=runner.ADP_NOISE_SD,
    )
    flat_points = roster_score.score(
        types.Roster(slots=flat_sim.slots, draft_slot=draft_slot, season=SEASON),
        actuals, r,
    )
    assert flat_points != pytest.approx(expected), (
        "precondition failed: this lambda does not change the drafted roster's"
        " score, so the assertion above cannot distinguish a correct cache"
        " from one that ignores the profile"
    )


def test_repricing_a_cached_board_matches_a_fresh_build_column_for_column(
    cfg, con, r
):
    """The cache checked at the COLUMN level, not through `roster_points`.

    `test_the_board_cache_reproduces_an_uncached_rebuild_exactly` compares the
    number the sweep writes, which is the number that matters -- but a draft
    only ever reads the top ~15 players per seat, so a divergence further down
    the board is invisible to it. This test compares every one of the three
    columns `apply_risk` produces, across every row.

    IT CAUGHT A REAL DIVERGENCE. `apply_risk` ranks on `vor` with
    `method="ordinal"`, which breaks ties by INPUT ROW ORDER -- and the cached
    frame arrives in `board._rank` order while a fresh build's arrives in
    `player_uid` order. MEASURED before `_reprice` sorted: 4 rows got a
    different `round` and 1 a different `adjusted_vor` (max delta 1.71) than
    the rebuild the cache claims to replace. This fixture ties 40 kickers at
    vor = 0.0, which is what makes the tie path reachable at all; real 2022
    data happened to have no ties, which is why a probe there reported
    byte-identity.
    """
    _seed_one_season(con, cfg)
    as_of = runner.resolve_as_of(con, SEASON)
    profile = types.RiskProfile(-40.0, 40.0, 15, enabled=True)

    # Built at a DIFFERENT profile, then re-priced -- which is exactly what
    # `run` does for every lambda point after the first.
    cached = board.build(
        con, r, season=SEASON, as_of=as_of, strategy="worst_starter",
        profile=types.RiskProfile(0.0, 0.0, 15, enabled=False), cfg=cfg,
    )
    repriced = runner._reprice(cached, profile, teams=r.teams).sort("player_uid")

    fresh = board.build(
        con, r, season=SEASON, as_of=as_of, strategy="worst_starter",
        profile=profile, cfg=cfg,
    ).sort("player_uid")

    # Precondition: the tie that makes this test discriminating really exists.
    vors = cached["vor"].to_list()
    assert len(set(vors)) < len(vors), (
        "precondition failed: no two players tie on vor, so the ordinal-rank"
        " tiebreak this test exists to pin is unreachable"
    )

    for column in ("adjusted_vor", "round", "risk_unadjusted"):
        assert repriced[column].to_list() == fresh[column].to_list(), (
            f"re-priced {column} diverges from a fresh build at the same"
            f" profile"
        )


def test_every_swept_combination_gets_its_own_row(cfg, con, r):
    """The sweep is a CROSS PRODUCT, and a collapsed axis is invisible.

    seasons x 12 slots x strategies x lambda grid x seeds. If any axis were
    silently collapsed -- one lambda point overwriting another, one strategy
    shadowing the next -- the table would still look full and Task 15 would
    compare a strategy against itself. Counting the rows is what catches it,
    and the count must be the product, not merely "more than one".
    """
    _seed_one_season(con, cfg)

    strategies = ("worst_starter", "man_games")
    seeds = (3, 5)

    run_id = runner.run(
        con, r, seasons=(SEASON,), strategies=strategies,
        profiles=LAMBDA_GRID, seeds=seeds, cfg=cfg,
    )

    expected = 1 * 12 * len(strategies) * len(LAMBDA_GRID) * len(seeds)
    got = con.execute(
        "SELECT count(*) FROM backtest_results WHERE run_id LIKE ?",
        [f"{run_id}%"],
    ).fetchone()[0]
    assert got == expected

    # And the cross product is COMPLETE, not merely the right size: every
    # (strategy, lambda_early, seed) triple must appear.
    combos = con.execute(
        "SELECT DISTINCT strategy, lambda_early, seed FROM backtest_results"
        " WHERE run_id LIKE ? ORDER BY 1, 2, 3",
        [f"{run_id}%"],
    ).fetchall()
    assert len(combos) == len(strategies) * len(LAMBDA_GRID) * len(seeds)


def test_a_null_vor_player_survives_repricing_rather_than_being_dropped(r):
    """A null `vor` is CORRECT fail-closed output, not a broken row.

    `baseline.compute` returns None for a position with too few players to
    reach replacement level, so that player's `vor` is null -- and
    `apply_risk` ranks ON `vor`, where polars leaves a null row's rank null,
    `round` null, and `RiskProfile.lambda_for_round(None)` then raises a bare
    TypeError. `board.build` handles this by splitting those rows out, giving
    them null `round` / null `adjusted_vor` / `risk_unadjusted = True`, and
    concatenating them back. `_reprice` re-runs that step so it must do the
    same.

    THIS TEST EXISTS BECAUSE THE SWEPT FIXTURE CANNOT REACH THE BRANCH.
    MEASURED: the seeded season produces 0 null-`vor` rows of 240, so deleting
    the whole unrated branch from `_reprice` left all eight other tests in this
    file green. Other seasons -- and other baseline strategies -- will differ,
    which is precisely why the branch must not be allowed to rot untested.

    Driven directly rather than through `run`, because seeding a season whose
    board legitimately has a null VOR means seeding a position too thin to
    reach replacement level, which would also make the draft unrunnable.
    """
    cached = pl.DataFrame(
        {
            "player_uid": ["rated_a", "rated_b", "unrated"],
            "position": ["WR", "WR", "K"],
            "vor": [100.0, 50.0, None],
            "dispersion": [5.0, None, 2.0],
            # The three columns `apply_risk` writes, as a prior build left them.
            "adjusted_vor": [100.0, 50.0, None],
            "risk_unadjusted": [False, True, True],
            "round": [1, 1, None],
        },
        schema={
            "player_uid": pl.Utf8, "position": pl.Utf8, "vor": pl.Float64,
            "dispersion": pl.Float64, "adjusted_vor": pl.Float64,
            "risk_unadjusted": pl.Boolean, "round": pl.Int64,
        },
    )

    out = runner._reprice(
        cached, types.RiskProfile(-2.0, 2.0, 15, enabled=True), teams=r.teams
    ).sort("player_uid")

    # NOT DROPPED. A silently missing player is far harder to notice than a
    # null-valued one, and dropping him would also shrink the draft pool.
    assert out.height == 3
    assert out["player_uid"].to_list() == ["rated_a", "rated_b", "unrated"]

    rows = {row["player_uid"]: row for row in out.iter_rows(named=True)}

    # NULL IS NOT ZERO, and no magnitude is fabricated: he received no risk
    # adjustment, so he carries no adjusted value and no round.
    assert rows["unrated"]["adjusted_vor"] is None
    assert rows["unrated"]["round"] is None
    assert rows["unrated"]["risk_unadjusted"] is True

    # The measured rated player really was adjusted, so the test is not
    # passing because `_reprice` did nothing at all.
    assert rows["rated_a"]["adjusted_vor"] != pytest.approx(100.0)
    assert rows["rated_a"]["risk_unadjusted"] is False
    # And the rated player whose dispersion was never measured keeps his own
    # `vor` exactly -- the `risk_unadjusted` ruling, inherited from `build`.
    assert rows["rated_b"]["adjusted_vor"] == pytest.approx(50.0)
    assert rows["rated_b"]["risk_unadjusted"] is True


def test_two_profiles_sharing_a_lambda_pair_are_refused(cfg, con, r):
    """`backtest_results`' primary key carries `lambda_early` and
    `lambda_late` but NOT `rounds` or `enabled`, so two profiles differing
    only in those are indistinguishable to the table and collide.

    Caught up front with a message naming the cause, rather than surfacing as
    a raw DuckDB ConstraintException from the bulk insert after the whole
    sweep has already been computed. `db.py` is frozen, so this is a real
    limitation being reported -- not one that can be designed away here.
    """
    _seed_one_season(con, cfg)

    with pytest.raises(ValueError, match="lambda"):
        runner.run(
            con, r, seasons=(SEASON,), strategies=("worst_starter",),
            profiles=(
                types.RiskProfile(0.0, 0.0, 15, enabled=False),
                types.RiskProfile(0.0, 0.0, 15, enabled=True),
            ),
            seeds=(1,), cfg=cfg,
        )

    assert con.execute(
        "SELECT count(*) FROM backtest_results"
    ).fetchone()[0] == 0


def test_a_duplicated_seed_is_refused(cfg, con, r):
    """Same primary-key reasoning: the same seed twice writes the same
    `{base}-s{seed}` run_id twice and collides. Named up front rather than
    discovered as a constraint violation."""
    _seed_one_season(con, cfg)

    with pytest.raises(ValueError, match="duplicate"):
        runner.run(
            con, r, seasons=(SEASON,), strategies=("worst_starter",),
            profiles=LAMBDA_GRID[:1], seeds=(4, 4), cfg=cfg,
        )


@pytest.mark.parametrize(
    "axis,dupe",
    [
        ("seasons", (SEASON, SEASON)),
        ("strategies", ("worst_starter", "worst_starter")),
        ("seeds", (4, 4)),
    ],
)
def test_a_duplicated_sweep_axis_is_refused(cfg, con, r, axis, dupe):
    """EVERY primary-key axis is duplicate-checked, not just `seeds`.

    `backtest_results`' primary key is (run_id, season, draft_slot, strategy,
    lambda_early, lambda_late). `seasons` and `strategies` are both in it, so
    passing either one twice collides exactly as a duplicated seed does --
    `--season 2025 --season 2025` is plausible operator error.

    MEASURED before the guard covered them: `seasons=(2025, 2025)` computed the
    ENTIRE sweep, then raised a raw `duckdb.ConstraintException` ("duplicate
    key ... violates primary key") from the bulk insert at the very end, having
    already persisted a full 240-row board to `player_value` on the way. Worse,
    the CLI handler at `ffdraft/cli.py` catches only `ValueError`, so it
    escaped the command as an unhandled traceback rather than the readable
    "Cannot run the backtest:" message every other fail-closed condition gets.

    So it must raise UP FRONT, as a `ValueError`, before any board is built --
    which is also what leaves `player_value` clean.
    """
    _seed_one_season(con, cfg)
    kwargs = {
        "seasons": (SEASON,),
        "strategies": ("worst_starter",),
        "profiles": LAMBDA_GRID[:1],
        "seeds": (1,),
    }
    kwargs[axis] = dupe

    with pytest.raises(ValueError, match="duplicate"):
        runner.run(con, r, cfg=cfg, **kwargs)

    # Nothing was written and nothing was even priced -- the raise beat the
    # first `board.build`, so no half-finished board is left on disk.
    assert con.execute(
        "SELECT count(*) FROM backtest_results"
    ).fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM player_value").fetchone()[0] == 0, (
        "a doomed sweep priced and persisted a board before discovering the"
        " duplicate axis it could never write"
    )


@pytest.mark.parametrize(
    "axis",
    ["seasons", "strategies", "profiles", "seeds"],
)
def test_an_empty_sweep_axis_is_refused(cfg, con, r, axis):
    """An empty axis is not "a sweep of nothing" -- it is a caller who thinks
    they swept something.

    Left unguarded the cross product is empty, `run` returns a perfectly
    ordinary `run_id`, and `backtest_results` gains no rows. Task 15 selecting
    on that id then reads zero rows, which is indistinguishable from a strategy
    that genuinely scored nothing. Fail closed and name the empty axis.
    """
    _seed_one_season(con, cfg)
    kwargs = {
        "seasons": (SEASON,),
        "strategies": ("worst_starter",),
        "profiles": LAMBDA_GRID[:1],
        "seeds": (1,),
    }
    kwargs[axis] = ()

    with pytest.raises(ValueError, match=axis):
        runner.run(con, r, cfg=cfg, **kwargs)

    assert con.execute(
        "SELECT count(*) FROM backtest_results"
    ).fetchone()[0] == 0


def test_an_unknown_strategy_fails_closed_before_any_row_is_written(cfg, con, r):
    """Fail closed. A sweep that wrote half its rows and then raised leaves a
    table that looks like a completed run with a missing strategy -- and Task
    15 would read it as "that strategy scored nothing"."""
    _seed_one_season(con, cfg)

    with pytest.raises(ValueError, match="nonsense"):
        runner.run(
            con, r, seasons=(SEASON,), strategies=("nonsense",),
            profiles=LAMBDA_GRID[:1], seeds=(1,), cfg=cfg,
        )

    written = con.execute("SELECT count(*) FROM backtest_results").fetchone()[0]
    assert written == 0


def test_a_bad_strategy_late_in_the_list_is_caught_before_any_board_is_built(
    cfg, con, r
):
    """EVERY strategy is validated up front, not lazily as the sweep reaches it.

    `board.build` validates its own `strategy`, so a doomed sweep raises either
    way and `backtest_results` stays empty either way -- which is why the test
    above cannot tell the two apart. The difference is the SIDE EFFECT:
    `board.build` also WRITES `player_value`, so validating lazily means every
    strategy before the bad one has already priced and persisted a full board
    by the time the run dies.

    MEASURED with the up-front validation removed: a sweep of
    ("worst_starter", "nonsense") raised as expected, wrote 0
    `backtest_results` rows -- and left 240 `player_value` rows behind from the
    first strategy. With the guard in place, 0 and 0.

    That matters because `player_value` is what `ffdraft board show` reads. A
    half-finished sweep would leave a board on disk that no completed run
    stands behind.
    """
    _seed_one_season(con, cfg)

    with pytest.raises(ValueError, match="nonsense"):
        runner.run(
            con, r, seasons=(SEASON,),
            strategies=("worst_starter", "nonsense"),
            profiles=LAMBDA_GRID[:1], seeds=(1,), cfg=cfg,
        )

    assert con.execute(
        "SELECT count(*) FROM backtest_results"
    ).fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM player_value").fetchone()[0] == 0, (
        "a doomed sweep priced and persisted a board before discovering the"
        " strategy it could never run"
    )


def test_each_swept_strategy_prices_off_its_own_board(cfg, con, r):
    """THE SWEPT `strategy` MUST REACH `board.build`, and nothing else here
    could tell you if it did not.

    The sweep's whole purpose is to let Task 15 choose a baseline by comparing
    strategies. If the runner recorded each row's own `strategy` label but
    priced every one of them off a SINGLE board -- e.g. `board.build(...,
    strategy="worst_starter")` with the loop variable dropped -- the table
    would come back full, plausible, correctly shaped, and every strategy would
    tie. Task 15 would then "discover" that the choice of baseline does not
    matter. That is the worst available failure: a believable wrong answer.

    MEASURED, and this is why the assertion below is on `player_value` rather
    than on `roster_points`. On this fixture the two strategies' boards really
    do diverge -- `man_games` and `worst_starter` disagree on preference order
    from index 12 -- but the drafted ROSTERS come back identical at every one
    of the 12 slots, because the divergence is a reordering among players who
    all get taken anyway. So `roster_points` is equal by strategy here no
    matter what the runner does, and any assertion phrased on the score would
    be algebraically incapable of failing. (At lambda = +/-40 exactly one cell,
    slot 1, swaps one TE -- far too thin a thread to hang a guard on.)

    `board.build` WRITES `player_value`, keyed by `(player_uid, season, as_of,
    baseline_strategy)` and delete-then-inserted per strategy, so the set of
    `baseline_strategy` values left behind is a direct, durable record of which
    strategies were actually priced. That is the observable this test uses.

    MUTATION-PROVEN: replacing `strategy=strategy` with a hardcoded
    `strategy="worst_starter"` at the runner's `board.build` call leaves every
    other test in this file green and fails only this one.
    """
    _seed_one_season(con, cfg)

    strategies = ("worst_starter", "man_games")
    runner.run(
        con, r, seasons=(SEASON,), strategies=strategies,
        profiles=LAMBDA_GRID[:1], seeds=(7,), cfg=cfg,
    )

    priced = [
        row[0] for row in con.execute(
            "SELECT DISTINCT baseline_strategy FROM player_value"
            " WHERE season = ? ORDER BY 1",
            [SEASON],
        ).fetchall()
    ]
    assert priced == sorted(strategies), (
        f"the sweep priced boards for {priced!r} but swept {list(strategies)!r}"
        f" -- a strategy that never reached board.build was still recorded as"
        f" its own row in backtest_results"
    )

    # NOT VACUOUS. The guard above is only meaningful if the two boards are
    # genuinely different objects; if `worst_starter` and `man_games` happened
    # to price identically on this fixture, the sweep would be comparing a
    # strategy against itself and the row count would still be right.
    values = {
        strategy: con.execute(
            "SELECT player_uid, vor FROM player_value"
            " WHERE season = ? AND baseline_strategy = ? ORDER BY player_uid",
            [SEASON, strategy],
        ).fetchall()
        for strategy in strategies
    }
    assert values["worst_starter"] != values["man_games"], (
        "precondition failed: the two swept strategies priced identically, so"
        " this test cannot distinguish one board from two"
    )


def test_adp_noise_sd_is_a_measured_value_not_a_placeholder():
    """Spec 5.8 requires this be FIT from how far real drafts deviate from
    ADP. It shipped through Phase 2 as an unfit placeholder (DEFERRED 10.2)
    because no ingested source carried a dispersion. FFCalculator does.

    Pins the VALUE so a future edit is deliberate, and pins that the constant
    is documented -- an undocumented magic number here is indistinguishable
    from the placeholder it replaced.
    """
    import inspect

    from ffdraft.backtest import runner

    assert runner.ADP_NOISE_SD > 0
    # The VALUE, pinned. The provenance grep below is satisfied by a comment
    # alone, so on its own it would still pass if a future edit reverted the
    # constant to the 6.0 placeholder and left the measurement text in place
    # (verified by mutation: that mutant survived the grep). This assertion
    # is what actually kills it. 12.2 = the median `adp_stdev` over the
    # drafted pool (adp <= 180, n=259) of the newest `adp_ffcalculator`
    # snapshot; see the constant's comment for the full query.
    assert runner.ADP_NOISE_SD == 12.2, (
        "ADP_NOISE_SD is a MEASURED value (median adp_stdev over the drafted"
        " pool). Changing it must be a deliberate re-measurement, not a"
        " revert to the 6.0 placeholder -- update this test with the new"
        " measurement and re-run the backtest sweep, because the shipped"
        " baseline winner was chosen under a specific noise scale."
    )
    src = inspect.getsource(runner)
    marker = src[: src.index("ADP_NOISE_SD")]
    assert "measured" in marker.lower() or "ffcalculator" in marker.lower(), (
        "ADP_NOISE_SD must carry its provenance in a comment above it"
    )
