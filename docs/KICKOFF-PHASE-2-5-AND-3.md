Build the draft-day tool. Phase 2 is COMPLETE and closed. **Start at Task 1.**

Read these first, in this order:
  1. `.superpowers/sdd/progress.md` — **THE LEDGER. Read it before anything else.** Every
     decision, measured number and user ruling from five prior sessions. It is gitignored, so
     it exists ONLY on disk and is not recoverable from git.
  2. `docs/superpowers/plans/2026-08-27-phase-2-5-and-phase-3-draft-day.md` — **THE PLAN.**
     17 tasks in 4 stages. Tasks 1–10 are code-complete; 11–17 are step-listed by design.
  3. `docs/superpowers/specs/2026-08-27-replan-after-phase-2.md` — why the ordering is what it
     is, and the 9-day context.
  4. `docs/DEFERRED.md` §9 (Phase 2 outcome), §10 (what was carried into Phase 3).
  5. Parent spec `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md`
     — **§7.1 is mandatory** (phase-exit verification), plus §5.2, §5.3, §6.

Use the `superpowers:subagent-driven-development` skill — one fresh subagent per task, review
between them.

## State of play

**Branch `master`, HEAD `f863681`+. 690 tests passing, 1 expected warning, suite ~125 s.**
Working tree clean except `board.csv` (generated, intentionally untracked — **never commit it**).

**DRAFT DAY IS SAT 2026-09-05. Today is 2026-08-27 — 9 DAYS.** This is the dominant constraint.

```
Phase 0, 1, 2                          DONE, closed, reviewed
Stage 2.5  Tasks 1-3   structural       <-- START HERE. ~1 day.
Stage 3a   Tasks 4-10  THE DRAFT TOOL   <-- stop here and you can draft
Stage 3b   Tasks 11-14 ergonomics
Stage 3c   Tasks 15-17 Yahoo (blocked)
```

**HARD CHECKPOINT: a full dry run on the real board no later than Thu 2026-09-03.** That is the
re-aimed Phase 3 exit criterion (the original "1 Yahoo mock draft" is unreachable — Yahoo has
been blocked for three phases). Whatever stage is done that day is what gets used.

**Nothing in this plan is optional-by-omission.** The user's instruction was *reprioritize, do
not drop*. If time allows, build all four stages. The ordering exists so that an unfinished
plan still leaves a coherent tool.

## What Phase 2 shipped, that you are building on

`board.csv` — 180 players, season 2026, **ranked by VOR**, every omission declared per row.
Validated defaults live in `league.toml` `[valuation]`:

```toml
baseline_strategy = "adp_cutoff"                       # NOT man_games -- changed after a backfill
ensemble_vs_single_source = "ensemble_loses_to_sleeper" # a real, recorded negative result
[valuation.risk]
enabled = false                                         # lambda MEASURED AND REJECTED
```

Read these as the validated defaults. **Do not re-derive or re-tune them**, and do not modify
`league.toml` (Task 1 touches `rules.py`, not the TOML).

## Task 1 — start here, it is one hour and everything inherits it

`types.starter_slots` was the **fourth** shipped defect caused by one root cause: a roster key
crossing a module boundary unnormalized. `league.toml` says `DEF`; canonical is `DST`.

| # | Where | Symptom |
|---|---|---|
| 1 | `draft_sim` bench (`BN`) | 40% of every roster silently unscoreable |
| 2 | `draft_sim` `DEF` | all 32 defenses undraftable; raised at pick 169 of 180 |
| 3 | `roster_score` `DEF` | a drafted defense would score 0 all season |
| 4 | `types.starter_slots` `DEF` | DST replacement level was the **best** defense; 31 of 32 negative |

**Phase 3 adds a fifth consumer of that dict (`engine/roster.py`, Task 6).** Task 1 normalizes
once inside `ScoringRules` and closes the class. Controller-verified: the normalization yields
`{'QB':1,'WR':2,'RB':1,'TE':1,'FLEX':2,'K':1,'DST':1}` — `DEF` gone, `FLEX` intact, sum still 9.
**The imports must be INSIDE the function** — `engine/types.py` imports `ScoringRules` at module
scope, so a top-level import in `rules.py` is circular.

## Task 2 — the ADP standard deviation, verified live

Parent spec §5.2 specifies `survival` as *"ADP mean + **stddev**, logistic CDF"*, and **neither
ingested ADP source has a stddev** — FantasyPros and Sleeper both emit a bare point `adp`.
FFCalculator has it, is in the spec's own Appendix A, and was never ingested.

**Verified live 2026-08-27 — do not re-research this:**

```
GET https://fantasyfootballcalculator.com/api/v1/adp/ppr?teams=12&year=2026
HTTP 200, 267 players
fields: adp, adp_formatted, bye, high, low, name, player_id, position, stdev, team, times_drafted
  Gibbs adp 1.5 stdev 0.7 | Bijan 2.2/0.6 | Nacua 3.1/0.8
```

Free, no auth, commercial OK, attribution requested. From **real drafts**, not an expert
consensus — the right substrate for a survival curve. Write it under its own snapshot entity
(`adp_ffcalculator`), **never the shared `adp` entity**: that is read by newest-snapshot with no
source filter, and a third source written there buries the other two. This exact scoping mistake
already misfiled the historical ADP snapshots once.

## Verified maths — the plan's tests assert these; they are correct

```
snake, 12 teams, seat 3   -> picks 3, 22, 27, 46
survival at own ADP        -> exactly 0.5
sd=1  @ pick 30 (adp 24)   -> 0.0000     (consensus pick: he is gone)
sd=20 @ pick 30 (adp 24)   -> 0.3672     (contested: a real chance)
monotonic in pick number   -> True
```

The scale conversion `s = adp_stdev * sqrt(3) / pi` is load-bearing: a logistic with scale `s`
has sd `s*pi/sqrt(3)`, so omitting it inflates every curve's spread by ~1.8× while still looking
plausible.

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start
  with `export PATH="$HOME/.local/bin:$PATH"`.
- Console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing player names, or you get a
  spurious `UnicodeEncodeError` that is **not** a real failure.
- Suite takes ~125 s. Do NOT let a 2-minute timeout convince you it hung — allow 8 minutes.
- **`.pl()` on a duckdb result FAILS — pyarrow is not installed.** Use `fetchall()` and build
  the polars frame yourself. Do NOT add pyarrow or pandas.
- **NEVER `con.executemany` over row tuples.** DuckDB probes for `pandas` on every `execute()`;
  pandas is not installed, so each probe walks the whole import path and fails. Measured
  **649×** slower at 4,080 rows. Use `INSERT ... SELECT read_parquet()` via a temp file.
- **INFER dtypes for that parquet handoff — never declare `pl.Datetime("us")`** (silently drops
  the timezone). And the DuckDB tz round-trip is **not symmetric**: reading a naive TIMESTAMP as
  UTC is fine, writing a tz-aware value back stores LOCAL time. That cost a rollback in Phase 2.
- **Strict TDD.** Failing test, RUN it, confirm the failure reason, then implement.
- **NO NETWORK IN ANY TEST.** The repo has a real `.env` with a live `FANTASYPROS_API_KEY`.
  Live pulls are *operator actions*. Use `respx`.
- **Null is not zero, anywhere.** Absent stat, absent baseline, absent dispersion, unknown ADP
  are all `None`. For `survival` specifically: a `0.0` dispersion makes the curve a **step
  function** — the most confident possible claim from the least information.
- **Fail closed.** A degraded input raises; never an empty-but-valid-looking result.
- **The registry is APPEND-ONLY and this phase READS it.** `Registry.load()` / `.entries` /
  `.by_uid` only. Never `Registry.get_or_assign`. The `player_registry` DB *table* is vestigial
  (0 rows) — never join it.
- **Board queries order by SEASON first, then `as_of`.** A global `ORDER BY as_of DESC` picks a
  backtest season, because `backtest pull` stamps historical seasons with a newer timestamp.
  This already shipped as a defect: the exporter served the **2025 backtest board as the 2026
  draft board**.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never commit
  `board.csv`.** Add named paths only, then `git show --stat HEAD` to confirm scope.
- Do not write under `ffdraft/auth/` or `ffdraft/league/` until stage 3c.

## Phase-exit verification — parent spec §7.1, and it is MANDATORY

**Thirteen significant defects across three phases ALL passed a green test suite.** Not one was
caught by the tests. Each needed real data or an independent probe. All four are required:

1. **Live-data invariants** stated and checked on the real DB, not fixtures.
2. **Mutation-test every guard** — break what it protects, confirm a test fails. A guard that
   cannot fail is worse than none. Phase 2 shipped one *algebraically incapable* of failing.
3. **Reproduce load-bearing claims independently.** The recurring trap is **a fixture that
   cannot express the failure**: a single-season fixture hiding a cross-season merge;
   evenly-spaced synthetic VOR that cannot make overlapping GMM components; a test asserting
   `sum(slots.values())`, which a wrong *key* leaves unchanged; an ordering test seeding no
   priced rows, so every value was null and it could not tell two orderings apart.
4. **Check the artifact does not refute itself.** Phase 2's cheat sheet printed a `points`
   column that disagreed with the `vor` beside it on **174 of 180 rows**. The ranking was right;
   the printed number contradicted it. One arithmetic check would have caught it immediately.

## How to work — this shapes everything

**When a subagent reports a result, verify the load-bearing claim yourself on running code
before accepting it.** In Phase 2 that caught an over-generalized cache proof and confirmed a
Critical finding that reopened a shipped decision. When a reviewer raises a finding, reproduce
it before fixing.

**Nine user rulings across this project came from contradictions between the plan's own tasks.**
When two requirements cannot both be satisfied, **present the evidence and ask** — do not
adjudicate silently, and never commit a red suite.

**Tell the user the real numbers.** A board that looks wrong is more useful than a number that
looks right. Three of the phase's defects were plausible-looking numbers that were silently
wrong.

## Checkpoints — stop and report

1. **After Task 3**, if `ADP_NOISE_SD` changed: re-run the sweep and confirm `adp_cutoff` still
   wins. **If the winner changes, STOP** — that means the shipped baseline was sensitive to an
   unvalidated constant, which is a real finding to report before draft day.
2. **After Task 10** (end of stage 3a): report the invariant results with numbers, the dry-run
   recommendations verbatim, and whether the tool is draft-ready. **If Thu 2026-09-03 has
   arrived, stop here** — 3a is the tool; the rest is ergonomics.
3. **Before starting stage 3c**, confirm the Yahoo credential actually landed. It has not moved
   in three phases; do not build against a hope.

## The fallback, stated plainly

If everything slips, **`board.csv` as it exists today already beats what most drafters bring**:
180 players ranked by VOR, tiers, uncertainty, and four per-row declarations. That fallback is
real and already committed. It is the reason to do the two small structural fixes first and to
cut the dashboard before the recommendation engine — never the other way round.
