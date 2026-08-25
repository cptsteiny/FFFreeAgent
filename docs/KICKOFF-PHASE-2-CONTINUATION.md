Continue Phase 2 of FFFreeAgent — baselines, VOR, tiers, and uncertainty. Tasks 1–9 are
complete and reviewed. **Resume at the Task 4 aggregation fix, then Task 10.**

Read these first, in this order:
  1. `.superpowers/sdd/progress.md` — **THE LEDGER. Read it before anything else.** It carries
     every decision, every measured number, and every user ruling from the previous session.
     It is gitignored, so it exists ONLY on disk — it is not recoverable from git.
  2. `docs/superpowers/plans/2026-08-23-phase-2-baselines-vor-tiers.md` — THE PLAN. Tasks 10–16
     remain. Task 10's brief is already extracted to `.superpowers/sdd/task-10-brief.md`.
  3. `docs/DEFERRED.md` §8 — Phase 2 findings: 8.1 crash safety, 8.2 the load performance fix,
     8.3 the returns-model negative result.
  4. `docs/superpowers/specs/2026-08-23-phase-2-baselines-vor-tiers-design.md` — §5.4/§5.6
     (baselines, risk posture), §6.1 (build order), §7 (exit criteria).

Use the `superpowers:subagent-driven-development` skill — one fresh subagent per task, review
between them.

## State of play

**Branch `master`, base commit `856c883`, 21 commits since. 547 tests passing.**
Working tree clean except `board.csv` (generated, intentionally untracked — do not commit it).

Tasks 1–9 complete and reviewed. `historical_stats` holds all four backtest seasons:
**1,027,815 rows / 2,751 players / weeks 1–18 / 15 stats / 68,521 `ret_yds` rows.**
Per-season identity resolution: 94.7 / 94.5 / 94.2 / 94.9 % for 2022–2025.

`ffdraft history pull` now takes **36 seconds** for all four seasons (was ~2.2 hours).

## FIRST THING TO DO — an in-flight fix may be uncommitted

A subagent was mid-fix when the session ended. Check:

```
git status --short
```

If `ffdraft/engine/milestone.py` and `tests/test_engine_milestone.py` are modified but
uncommitted, that is the **per-player-season aggregation fix**. Verify it before anything else:

```
uv run pytest tests/test_engine_milestone.py -q     # expect all pass
```

Then verify against REAL data — a green suite is NOT sufficient here, because every existing
fixture is single-season and the bug is invisible to them:

```python
# skill positions only (QB/RB/WR/TE); non-skill positions carry all-zero pass_yds
# rows and _ols correctly raises "insufficient variance"
m = milestone.fit(hist_2023_2024_skill_only, seasons=(2023, 2024))
```

**Acceptance criterion — the fit must reproduce these, measured on real 2023–24 data:**

| key | slope | intercept | plan target |
|---|---|---|---|
| `('rushing','RB')` | ~0.01654 | ~−3.790 | 0.01637 / −3.750 |
| `('receiving','WR')` or `ALL` | ~0.01599 | ~−3.533 | 0.01600 / −3.550 |

If it instead emits **0.01471 / −4.167** (rushing) or **0.01454 / −4.441** (receiving), the fix
did NOT work — those are the buggy pooled-per-uid values. Say so plainly and re-dispatch.

If the working tree is clean and the fix was committed, verify the same numbers anyway before
proceeding.

## Then: Task 10 — board assembly and CLI

Brief is at `.superpowers/sdd/task-10-brief.md`. It is sequential (touches `pipeline.py` and
`cli.py`). **Three requirements carried from prior rulings that the brief does not state:**

1. **Consume the `risk_unadjusted` flag** (user ruling). `uncertainty.apply_risk` emits a boolean
   column marking rows where a null spread meant no risk adjustment was applied. Task 10 must
   **use** it — break ties toward the measured player, and/or annotate the row — not merely carry
   it through. Without this, a one-source player passively outranks an equally-valued measured
   player in early rounds (verified: at λ=−0.5, known 200.0→190.0 while unknown stays 200.0).
2. **Filter to skill positions (QB/RB/WR/TE) before fitting milestone.** Non-skill positions
   (CB/DT/DE/S) carry hundreds of `pass_yds` rows of exactly 0.0 from fumble laterals; their
   standard deviation is 0.0 and `_ols` correctly RAISES. Fail-closed working as intended, but
   the caller must filter.
3. **`ret_yds` ships NAIVE and must be labelled MODELED, not projected.** See below.

**Record NO default strategy.** `ffdraft board value --strategy` is a required flag. Task 15
writes the first legitimate default, with the `run_id` that produced it (spec §6.1).

## The returns-model result — already decided, do not relitigate

Fit on all four seasons of real `ret_yds` (68,521 rows):

```
model_mae          19.183
naive_baseline_mae 19.183
shrink_weight      1.000
beat_naive         FALSE
```

The grid search chose weight 1.000, which **is** the naive baseline. Per spec §5.3 the **naive
version ships**, and `ret_yds` is labelled **modeled** on the cheat sheet (exit criterion 6).
This is recorded in DEFERRED §8.3. It is a genuine negative result — report it as such.

## Remaining work

```
Task 10   board assembly + CLI            sequential (pipeline/cli)   <-- NEXT
Task 11   backtest data ingestion         sequential
Wave D ├─ Task 12 draft simulator      ┐ 2 parallel
       └─ Task 13 roster scorer        ┘
Task 14   backtest sweep                  sequential
Task 15   analysis + the 3 decisions      sequential   <-- USER CHECKPOINT
Task 16   final board + invariants        sequential   <-- USER CHECKPOINT
```

## Checkpoints — stop and ask the user

1. **After Task 15**, report before proceeding: the winning baseline and its margin, whether λ
   shipped or was disabled, and the ensemble-versus-best-single-source answer. **If the ensemble
   loses, say so** — a negative result changes the design. Do not reframe it.
2. **After Task 16 Step 4**, report the expert-consensus correlation. Phase 1 measured
   **0.804 overall / 0.970 within-position** on the raw-points board. The VOR board should be
   **better overall**. **If it is worse, the baseline is wrong — investigate before reporting
   success.**

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start
  with `export PATH="$HOME/.local/bin:$PATH"`.
- Console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing accented player names, or you
  get a spurious `UnicodeEncodeError` that is **not** a real failure.
- **`.pl()` on a duckdb result FAILS — pyarrow is not installed.** Use `fetchall()` and build the
  polars frame yourself. Do NOT add pyarrow; do NOT "simplify" the parquet handoff in
  `_load_historical` into `con.register()` or a replacement scan, both of which require it.
- **Strict TDD.** Failing test, RUN it, confirm the failure reason, then implement.
- **NO NETWORK IN ANY TEST.** The repo has a real `.env` with a live `FANTASYPROS_API_KEY`. Live
  pulls are *operator actions*, never tests.
- **Null is not zero, anywhere.** Absent stat, absent baseline, absent dispersion are all `None`.
- **NO SILENT DEFAULTS for `strategy` or `λ`** until Task 15 reports.
- **Fail closed.** A degraded input raises; never an empty-but-valid-looking result.
- **The registry is APPEND-ONLY and this phase READS it.** Never call `Registry.get_or_assign`.
  Use only `Registry.load()` / `.entries` / `.by_uid`. nflverse ids resolve via
  `RegistryEntry.gsis_id`, NOT via `player_xref` (nflverse is a seed-only source and has zero
  xref rows by design). The `player_registry` DB *table* is vestigial — 0 rows, nothing writes
  to it. Do not join it.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never commit
  `board.csv`.**
- Do not modify `ffdraft/engine/types.py` (frozen), `vocabulary.py`, the three projection
  adapters, `ensemble.py`, `scoring/rules.py`, `scoring/engine.py`, or `league.toml` (except
  Task 15 Step 5, which adds the validated `[valuation]` section).
- Do not write under `ffdraft/auth/` or `ffdraft/league/` — Phase 0 Tasks 12–15 stay skipped.
- Retention class for Phase 2 snapshots is `reference`.
- Commit after each task. **Parallel agents share one git index** — after any commit in a
  parallel wave, run `git show --stat HEAD` to confirm scope; a sibling's `git add` can sweep
  files in. This happened twice and was caught both times.

## What the previous session learned — this shapes how to work

**Four defects this phase would have passed a green test suite.** Every one needed real data or
an independent probe to surface. Verify against real data, not just tests:

1. **Task 3** — `historical_stats` permanently empty: the code joined `player_xref` for
   `source='nflverse'`, which is empty *by design*. Every row skipped; the whole backtest would
   have run on nothing.
2. **Task 4** — milestone uncertainty silently zero: `fit` emitted `(group,"ALL")` keys while
   `distribution` matched real position codes. Proven by measuring that the fit-shaped key
   produced a spread *identical* to passing an empty dict.
3. **Task 5** — the returns honesty guard could not fail: a fixed 0.5 shrink weight made model
   error algebraically exactly half the naive error. 300 random trials, 0 losses, ratio pinned
   at 0.500. Post-fix: 160 losses in 200 trials.
4. **Task 4 again** — `_season_totals` grouped by `player_uid` alone, merging seasons. Invisible
   to every test because all fixtures are single-season.

**Also:** the row-at-a-time load measured **1214.63s** per season against **0.089s** for the
parquet path — a 13,647× difference that no unit test could reveal, because the fixtures are
tiny. Where a code path will meet six-figure row counts, benchmark it at that scale.

**Method that worked:** when a subagent reports a result, verify the load-bearing claim yourself
on running code before accepting it. When a reviewer raises a finding, reproduce it. Three user
rulings this phase came from contradictions between the plan's own tasks — when that happens,
present the evidence and ask; do not adjudicate silently.

**Tell the user the real numbers.** A board that looks wrong is more useful than a number that
looks right.
