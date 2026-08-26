Continue Phase 2 of FFFreeAgent — baselines, VOR, tiers, and uncertainty. Tasks 1–13 are
complete, reviewed, and **validated end to end against real data**. **Resume at Task 14.**

Read these first, in this order:
  1. `.superpowers/sdd/progress.md` — **THE LEDGER. Read it before anything else.** It carries
     every decision, every measured number, and every user ruling from three prior sessions.
     It is gitignored, so it exists ONLY on disk — it is not recoverable from git.
  2. `docs/superpowers/plans/2026-08-23-phase-2-baselines-vor-tiers.md` — THE PLAN. Tasks 14–16
     remain.
  3. `docs/DEFERRED.md` §8 — Phase 2 findings: 8.1 crash safety, 8.2 the load performance fix,
     8.3 the returns-model negative result.
  4. `docs/superpowers/specs/2026-08-23-phase-2-baselines-vor-tiers-design.md` — §5.6 (risk
     posture and the λ guard), §5.8 (backtest), §6.1 (build order), §7 (exit criteria).

Use the `superpowers:subagent-driven-development` skill — one fresh subagent per task, review
between them.

## State of play

**Branch `master`, HEAD `a9cf0ec`. 620 tests passing, 1 expected warning, suite ~120s.**
Working tree clean except `board.csv` (generated, intentionally untracked — never commit it).

**The task order was CHANGED by user ruling: Task 11 ran BEFORE Task 10.** The plan's ordering
was wrong — `distribution.build` fails closed without historical projections, which only Task 11
pulls. Everything through Task 13 is now done.

```
Tasks 1-9    engine modules            DONE, validated on real data
Task 11      backtest data ingestion   DONE (ran before Task 10, by ruling)
Task 10      board assembly + CLI      DONE
Task 12      draft simulator           DONE
Task 13      roster scorer             DONE
Task 14      backtest sweep            <-- NEXT
Task 15      analysis + 3 decisions    <-- USER CHECKPOINT
Task 16      final board + invariants  <-- USER CHECKPOINT
```

## The pipeline already runs end to end on real data

Controller-measured, board → `draft_sim` → `roster_score`, 12 draft slots per season:

| season | mean | min | max | spread |
|---|---|---|---|---|
| 2022 | 2106.9 | 1551.8 | 2325.6 | 773.8 |
| 2023 | 2115.0 | 1891.7 | 2412.7 | 521.1 |
| 2024 | 2022.0 | 1666.9 | 2344.2 | 677.2 |
| 2025 | 1826.6 | 1638.6 | 1981.2 | 342.6 |

Plausible season totals, and the spread across draft slots confirms draft position matters —
the effect the backtest exists to measure. **Task 14 is orchestration, not new machinery.**

## Task 14 — backtest sweep (START HERE)

Brief is Task 14 in the plan:
`awk '/^## Task 14/,/^## Task 15/' docs/superpowers/plans/2026-08-23-phase-2-baselines-vor-tiers.md`

Produces `runner.run(con, r, *, seasons, strategies, profiles, seeds) -> str` (the `run_id`),
writing `backtest_results`, plus `ffdraft backtest run`. Sweeps seasons × 12 slots × strategies ×
λ grid × seeds. Three plan tests, none deletable.

**PERFORMANCE — the one thing that will bite you.** Measured:
- one board build: **~6–7 s**
- one season+strategy, 12 slots simulated AND scored: **~0.1 s**

So cost is dominated by **board builds**, not drafts. 12 boards (4 seasons × 3 strategies) is
~86 s. But `uncertainty.apply_risk` changes `adjusted_vor`, which changes the draft order — so a
naive implementation rebuilds a board per (season, strategy, **λ point**). With a 5-point grid
that is 60 boards, ~7 minutes, for no reason. **Cache the pre-risk board per (season, strategy)
and re-apply `uncertainty.apply_risk` per λ point.** Verify the caching actually reproduces an
uncached run before trusting it.

`backtest_results` DDL already exists in `db.py` — do not modify it:
```sql
backtest_results (run_id, season, draft_slot, strategy, lambda_early, lambda_late,
                  roster_points, seed, ran_at,
                  PRIMARY KEY (run_id, season, draft_slot, strategy, lambda_early, lambda_late))
```
Note the PK does NOT include `seed`: two seeds under one `run_id` collide. Either fold seed into
`run_id`, or sweep one seed per run, or report the conflict rather than silently overwriting.

## Wiring notes Task 14 needs (all controller-verified)

- `board.build(con, r, *, season, as_of, strategy, profile)` — `strategy` and `profile` are
  REQUIRED, no defaults. Returns the ranked frame AND writes `player_value`.
- `board.build`'s frame has **no `position` column** — attach it from the registry:
  `{e.player_uid: e.position for e in Registry.load(cfg).entries}`. **READ-ONLY**; never call
  `Registry.get_or_assign`.
- `draft_sim.simulate(board, adp, *, draft_slot, r, seed, adp_noise_sd)` needs
  `board(player_uid, position, adjusted_vor)` and `adp(player_uid, adp)`.
- `roster_score.score(roster, actuals, r)` — `actuals` is long-format `historical_stats`, and it
  reads `roster.season`, so **construct `types.Roster(slots=..., draft_slot=..., season=season)`**.
  `simulate` returns `season=0` (its signature has no season; types.py is frozen).
- Historical ADP lives in season-scoped snapshots. `board.build` already resolves this via
  `pipeline.backtest_adp_entity(season)`; reuse that rather than reading `snapshot_log` yourself.

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start
  with `export PATH="$HOME/.local/bin:$PATH"`.
- Console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing accented player names, or you
  get a spurious `UnicodeEncodeError` that is **not** a real failure.
- The suite takes ~120 s. Do NOT let a 2-minute timeout convince you it hung — allow 8 minutes.
- **`.pl()` on a duckdb result FAILS — pyarrow is not installed.** Use `fetchall()` and build the
  polars frame yourself. Do NOT add pyarrow.
- **NEVER `con.executemany` over row tuples for bulk inserts.** DuckDB probes for `pandas` on
  every `execute()`; pandas is not installed, so each probe walks the whole import path and
  fails. Measured **649×** slower at 4,080 rows, and 17,978 failed imports in one `board.build`.
  Use `INSERT ... SELECT read_parquet()` via a temp file (`_write_player_value` is the pattern).
- **When building a polars frame for that parquet handoff, INFER dtypes — never declare
  `pl.Datetime("us")`.** It silently drops the timezone, and the naive timestamp then fails to
  match the tz-aware `as_of` every query uses. Declaring the tz is not an option either: polars
  needs `tzdata`, which this project does not install.
- **Strict TDD.** Failing test, RUN it, confirm the failure reason, then implement.
- **NO NETWORK IN ANY TEST.** The repo has a real `.env` with a live `FANTASYPROS_API_KEY`. Live
  pulls are *operator actions*, never tests. **Do not re-run any pull** — all data is loaded.
- **Null is not zero, anywhere.** Absent stat, absent baseline, absent dispersion are all `None`.
- **NO SILENT DEFAULTS for `strategy` or `λ`** until Task 15 reports.
- **Fail closed.** A degraded input raises; never an empty-but-valid-looking result.
- **The registry is APPEND-ONLY and this phase READS it.** `Registry.load()` / `.entries` /
  `.by_uid` only. The `player_registry` DB *table* is vestigial (0 rows) — do not join it.
- **`DST` is the canonical position code**, not `DEF`. `league.toml`'s roster key says `DEF`;
  `identity.normalize.normalize_position` maps `DEF`/`D/ST` → `DST`. Normalise BOTH sides of any
  position comparison. This already caused one defect (see below).
- Do not modify `ffdraft/engine/types.py` (frozen), `vocabulary.py`, the three projection
  adapters, `ensemble.py`, `scoring/rules.py`, `scoring/engine.py`, `db.py`, or `league.toml`
  (except Task 15 Step 5, which adds the validated `[valuation]` section).
- Do not write under `ffdraft/auth/` or `ffdraft/league/`.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never commit
  `board.csv`.** Commit after each task, then `git show --stat HEAD` to confirm scope.

## Checkpoints — stop and ask the user

1. **After Task 15**, report before proceeding: the winning baseline and its margin, whether λ
   shipped or was disabled, and the ensemble-versus-best-single-source answer. **If the ensemble
   loses, say so** — a negative result changes the design. Do not reframe it.
2. **After Task 16 Step 4**, report the expert-consensus correlation. Phase 1 measured
   **0.804 overall / 0.970 within-position** on the raw-points board. The VOR board should be
   **better overall**. **If it is worse, the baseline is wrong — investigate before reporting
   success.**

## *** CARRY TO TASK 15: exit criterion 3 is NOT ANSWERABLE as written ***

"Does the ensemble beat the best single source?" **cannot be measured on the backtest seasons.**
All four have `source_count = 1` — FantasyPros is the only source with historical projections;
Sleeper and ESPN have none. The ensemble on those seasons *is* FantasyPros.

Only 2026 has 3 sources, and it has no actuals yet. **Report this limitation honestly; do not
fabricate an answer.** This is a genuine finding about what four seasons of one vendor can
support, not a failure to compute something.

## Settled results — do not relitigate

- **The returns model LOST to naive.** `model_mae 19.183` vs `naive_baseline_mae 19.183`,
  `shrink_weight 1.000`, `beat_naive FALSE`. Per spec §5.3 the naive version ships and `ret_yds`
  is labelled **modeled**, not projected. Recorded in DEFERRED §8.3. A genuine negative result.
- **The milestone model reproduces the plan's targets** to five decimal places on real
  2023–24 data (`rushing ALL` 0.01637 / −3.749, resid sd 1.413 vs plan 0.01637 / −3.750 / 1.41).
- **Milestone fitting must be filtered to skill positions** (QB/RB/WR/TE). Non-skill positions
  carry `pass_yds` rows of exactly 0.0 from fumble laterals; sd is 0.0 and `_ols` correctly
  RAISES. Fail-closed working as intended — the caller filters.
- **Tier contiguity is ENFORCED, not assumed.** GMM components overlap, so relabelling by
  descending mean is necessary but NOT sufficient; `_enforce_contiguity` clamps labels
  non-decreasing in VOR order, moving players only ever down.

## What the previous sessions learned — this shapes how to work

**Nine defects this phase would have passed a green test suite.** Every one needed real data or
an independent probe. Verify against real data, not just tests:

1. `historical_stats` permanently empty — joined a table that is empty *by design*.
2. Milestone uncertainty silently zero — key-shape mismatch between two modules.
3. An honesty guard that was *algebraically incapable* of failing (0 losses in 300 trials).
4. `_season_totals` grouped by `player_uid` alone, merging seasons — invisible because every
   fixture was single-season.
5. A row-at-a-time load measured **1214.63 s** vs **0.089 s** for the parquet path (13,647×).
6. **Look-ahead bias in historical ADP** — `/nfl/players` is not season-scoped, so 2026 ADP was
   attached to a 2022 board. Fixed with an undocumented `year=` param. **The param is `year`,
   NOT `season` — passing `season=` silently does nothing.**
7. `projections ensemble` retargeted at a backtest season and reported success.
8. **Tier contiguity violated on real data** — the existing test was correct but its fixture
   could not express the failure.
9. **The DEF/DST seam** — found only by running Wave D's modules together end to end. It failed
   closed (raised at pick 169 of 180) rather than short-drafting silently.

**Method that worked:** when a subagent reports a result, verify the load-bearing claim yourself
on running code before accepting it. When a reviewer raises a finding, reproduce it. Mutation-test
new guards — a guard that cannot fail is worse than no guard. **Seven user rulings this phase came
from contradictions between the plan's own tasks — when that happens, present the evidence and
ask; do not adjudicate silently.**

**Tell the user the real numbers.** A board that looks wrong is more useful than a number that
looks right.
