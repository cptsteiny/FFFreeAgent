# Kickoff — Stage 3b (operator surface), spec-first

**Read this whole file before doing anything.** It is committed so a fresh session finds it
from git alone. The session ledger it summarizes is gitignored and exists only on disk.

---

## Do these in order. Do NOT start implementing.

1. **Write a design spec** for Stage 3b →
   `docs/superpowers/specs/2026-08-28-stage-3b-operator-surface.md`
2. **Write an implementation plan** from that spec →
   `docs/superpowers/plans/2026-08-28-stage-3b-operator-surface.md`
3. Only then implement, via `superpowers:subagent-driven-development`.

The existing Tasks 11–14 are **step-listed, not code-complete** — deliberately. The parent
plan's own self-review says so and instructs the executor to expand them, *because their
interfaces depend on measurements Stage 3a has now produced*. Those measurements exist now
(below), so the spec can be written against real numbers instead of guesses.

Use `superpowers:brainstorming` before the spec, and `superpowers:writing-plans` for the plan.

---

## Read these first, in this order

1. `.superpowers/sdd/progress.md` — **THE LEDGER. Gitignored, on-disk only, not recoverable
   from git.** Every decision, measured number and user ruling from six sessions. The Stage
   2.5 / 3a section is at the end.
2. `docs/superpowers/plans/2026-08-27-phase-2-5-and-phase-3-draft-day.md` — the parent plan.
   **Tasks 1–10 are DONE and closed.** Tasks 11–17 start at line 1756.
3. `docs/DEFERRED.md` §9 (Phase 2 outcome), §10 (carried into Phase 3), **§11 (Phase 3a
   outcome — the invariant numbers)**.
4. Parent spec `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` —
   **§7.1 is mandatory** (phase-exit verification), plus §5.3 (draft runtime), §5.4
   (dashboard), §6 (failure modes).

---

## State of play

**Branch `master`, HEAD `6b7e504`. 790 tests passing, 1 expected warning, suite ~130 s.**
Working tree clean except `board.csv` (generated, intentionally untracked — **never commit it**).

```
Phase 0, 1, 2                       DONE, closed
Stage 2.5  Tasks 1-3   structural    DONE
Stage 3a   Tasks 4-10  THE TOOL      DONE -- draft-ready, verified on real data
Stage 3b   Tasks 11-14 ergonomics    <-- SPEC THIS
Stage 3c   Tasks 15-17 Yahoo         blocked, credential unmoved for 3 phases
```

**DRAFT DAY IS SAT 2026-09-05.** Today is 2026-08-28 — 8 days.
**HARD CHECKPOINT: a full dry run on the real board no later than Thu 2026-09-03.**
Stage 3a already satisfies it. Everything in 3b is upside; **none of it changes what the
engine decides.** If 3b is unfinished on 09-03, ship 3a.

### The 12 commits of this session

```
68c8eb8 fix: normalize roster keys once, inside ScoringRules
62b7f77 test: pin the roster-slot collision guard; refresh a stale docstring
962ea82 feat: FFCalculator ADP adapter, the only source with a real stddev
5ea14fb fix: a non-finite ADP dispersion is null, not a number
1047dba fit: ADP_NOISE_SD measured from real draft dispersion
bfebe4a feat: draft state and recommendation contracts
9e40609 feat: survival curves from real ADP dispersion
95674cb feat: roster marginal value per position
4ad0cff feat: VONA recommendations with reasons
2177883 feat: draft session with manual pick entry
e45027b feat: interactive draft CLI
6b7e504 test: stage 3a live-data invariants
```

---

## What Stage 3a shipped, that 3b builds on

`ffdraft draft start --slot N` — loads the real board, loops on typed picks, prints ranked
recommendations with reasons. Verified live:

```
board: 703 player(s), season=2026 as_of=2026-08-23 strategy=adp_cutoff
market: 262 of 703 board player(s) have an FFCalculator ADP (rest NULL, never 0.0)

Overall pick 1  (round 1)     my next picks: 3, 22
 1. Jahmyr Gibbs        RB  VOR 315.4  VONA 230.8   0%  tier 1 RB; only a 0% chance he lasts to pick 22; fills a starting slot
 2. Bijan Robinson      RB  VOR 308.7  VONA 224.0   0%
 3. Puka Nacua          WR  VOR 247.9  VONA 195.3   0%
 4. Christian McCaffrey RB  VOR 277.1  VONA 192.5   0%
```

Ordering is **VONA, not VOR** — McCaffrey (277.1) below Nacua (247.9) because RB is deeper.

### Frozen interfaces — 3b consumes these, do not change their shape

| Symbol | Contract |
|---|---|
| `types.DraftState(teams, rounds, draft_slot, picked, my_uids)` | frozen; `.overall_pick`, `.pick_number(rnd)`, `.my_next_picks(count=)` |
| `types.Recommendation` | fields exactly: `player_uid, display_name, position, vor, vona, survival_next, tier, reason` — **no multiplier field** |
| `live.state.DraftSession(teams=, rounds=, draft_slot=, players={uid:(name,pos)})` | `.mark_pick(q)->uid`, `.undo()->uid`, `.state()->DraftState`; raises `UnknownPlayer` / `AmbiguousPlayer` / `AlreadyDrafted` |
| `recommend.rank(board, state, r, *, positions, count=10)` | needs `player_uid, display_name, position, vor, tier, adp, adp_stdev`; raises on empty board |
| `survival.attach(frame, *, pick=)` | adds `survival`, `survival_estimated`; raises on empty frame / null-dispersion |
| `roster.open_slots` / `roster.marginal_multiplier` | **RAISE** if `my_uids` holds a uid missing from `positions` — pass a complete mapping |
| `roster` constants | `DEDICATED_VALUE=1.0`, `FLEX_VALUE=0.85`, `BENCH_VALUE=0.25` |
| `cli._load_draft_board(cfg, con, *, strategy)` | `-> (frame, season, as_of, adp_matched)` |
| `cli._newest_value_season(con, strategy)` | **SEASON DESC, then as_of DESC** |

---

## Measurements Stage 3a produced — the spec should be written against these

### Stage 3a invariants, on the real DB (season 2026, 703 players, `adp_cutoff`)

| # | Invariant | Measured |
|---|---|---|
| 1 | ADP present or flagged | **6 of top-180 null (3.3%)**; 441/703 board-wide (62.7%), 0 unflagged |
| 2 | Survival monotonic | 3600 steps, 0 rising |
| 3 | Survival in [0,1] | 10545 values, 0 violations |
| 4 | `survival_estimated` exact | 0 disagreements; 441 flagged |
| 5 | Never recommends a drafted player | 1800 checks, 0 offences |
| 6 | Roster changes recommendations | top QB rank **30 → 97**, VONA −84.8% |

Artifact self-consistency: `vor − vona/mult == E[next available]`, **703 rows, max delta
1.42e-14** (controller reproduced with an independent E computation).

### *** A REAL FINDING THAT TASK 11 MUST RESOLVE — measured 2026-08-28, do not re-derive ***

Task 11 as step-listed says: *"when the count is 1, prepend `LAST at tier {t} {pos}`"*.
**On the real board that signal almost never fires.** Tier counts:

```
FULL BOARD (703)            TOP 180 BY VOR
QB   t1=30 t2=9  t3=52      QB   t1=21
RB   t1=42 t2=43 t3=73      RB   t1=42 t2=19
WR   t1=33 t2=26 t3=52 t4=80 t5=42   WR t1=33 t2=26 t3=13
TE   t1=21 t2=21 t3=100     TE   t1=20
K    t1=28 t2=9  t3=10      K    t1=1
DST  t1=3  t2=13 t3=16      DST  t1=3 t2=2
```

Singleton `(position, tier)` groups in the top 180: **exactly 1 — kicker tier 1.**
TE tier 1 holds **21 players spanning a 120.1-point VOR range** (max 126.3, min 6.2).

So a `count == 1` cliff rule fires only after 20 TEs are gone, and the "tier" it protects
is not a tight value band at all. **The spec must decide what a cliff actually is** — e.g.
a VOR gap threshold to the next available player at the position, a top-N-remaining count,
survival-weighted expected drop, or a re-fit of tiers on the draftable pool rather than the
whole board. Do not just implement the plan's `count == 1`; it would ship a signal that
looks actionable and nearly never triggers.

### Carried-forward honest negatives (from §11, not passed checks)

- **The QB-run scenario is a non-event, not a pass.** No QB is ever in the top 10 (best QB
  Josh Allen 121.8 VOR vs RB1 315.4); a one-QB league correctly should not draft one early.
- **441 players show `survival = 0.0`**, which reads on screen like "certainly gone" but
  means "the market never ranked him". Only Kenneth Gainwell (RB, VOR 140.19) is in real
  draft range. A valuable player absent from FFCalculator's 265 would look maximally urgent
  for the wrong reason. **A display fix is squarely in 3b's scope.**
- `survival._MIN_SCALE` (1e-3) ships untested — engages only below stdev ~0.0018 vs a
  real-data minimum of 0.6.
- `ffcalculator.fetch` never calls `raise_for_status()`; fail-closed by luck (JSONDecodeError
  on an HTML body). Repo precedent is mixed: espn/sleeper/ffb_ids/nflverse_stats call it,
  fantasypros does not.
- `pyproject.toml` has `packages = ["ffdraft"]` with no `find` directive. Harmless for
  editable installs; a non-editable build would miss subpackages.

---

## Validated defaults — read, do not re-derive or re-tune

`league.toml` `[valuation]`:

```toml
baseline_strategy = "adp_cutoff"                        # re-validated under the refit noise constant
ensemble_vs_single_source = "ensemble_loses_to_sleeper" # a real, recorded negative result
[valuation.risk]
enabled = false                                          # lambda MEASURED AND REJECTED
```

`ADP_NOISE_SD = 12.2` (was an unfit 6.0), fit 2026-08-28 from FFCalculator's real-draft
dispersion: drafted-pool median, n=259. The sweep was re-run and **`adp_cutoff` still wins**:

```
                 sd=6.0     sd=12.2
adp_cutoff       1634.22 -> 1692.08   WINNER both, 3 of 4 seasons, 12 of 12 slots
man_games        1553.27 -> 1631.31
worst_starter    1472.70 -> 1566.95
margin 80.95 -> 60.78; margin/spread 0.15x -> 0.11x   (winner holds, case is THINNER)
```

The dispersion is **heteroscedastic** — median stdev 2.25 (ADP 0–24) rising to 16.80
(120–180), a 7.5× rise. 12.2 is a pooled median over a non-constant quantity; a
pick-dependent noise model is the natural successor. Recorded in the constant's comment.

**Do not modify `league.toml`.**

---

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start
  with `export PATH="$HOME/.local/bin:$PATH"`.
- Console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing player names, or you get a
  spurious `UnicodeEncodeError` that is **not** a real failure.
- Suite takes ~130 s. Do NOT let a 2-minute timeout convince you it hung — allow 8 minutes.
- **`.pl()` on a duckdb result FAILS — pyarrow is not installed.** Use `fetchall()` and build
  the polars frame yourself. Do NOT add pyarrow or pandas.
- **NEVER `con.executemany` over row tuples.** DuckDB probes for `pandas` on every
  `execute()`; measured **649×** slower at 4,080 rows. Use `INSERT ... SELECT read_parquet()`.
- **INFER dtypes for that parquet handoff — never declare `pl.Datetime("us")`.** The DuckDB
  tz round-trip is **not symmetric**: reading a naive TIMESTAMP as UTC is fine, writing a
  tz-aware value back stores LOCAL time.
- **Strict TDD.** Failing test, RUN it, confirm the failure reason, then implement.
- **NO NETWORK IN ANY TEST.** The repo has a real `.env` with a live `FANTASYPROS_API_KEY`.
  Live pulls are *operator actions*. Use `respx`.
- **Null is not zero, anywhere** — and **non-finite is not a measurement either**. `NaN`
  passes every null check and compares False against everything; it bit this project once
  already (see `ffcalculator._float_or_none` and `survival`).
- **Fail closed.** A degraded input raises; never an empty-but-valid-looking result.
- **The registry is APPEND-ONLY and this phase READS it.** `Registry.load()` / `.entries` /
  `.by_uid` only. Never `Registry.get_or_assign`. The `player_registry` DB *table* is
  vestigial (0 rows) — never join it.
- **Board queries order by SEASON first, then `as_of`.** A global `ORDER BY as_of DESC` picks
  a backtest season: 2025 backtest rows carry `as_of 2026-08-25`, two days NEWER than the
  live 2026 board's `2026-08-23`. This already shipped as a defect once, and a mutation
  confirms it still serves 843 rows of season 2025 if reverted.
- **FFCalculator ADP is snapshot entity `adp_ffcalculator`, never the shared `adp`** (which
  fantasypros and sleeper both write, distinguished only by `source`). Joined via the
  registry's `(merge_name, position)` key — `player_xref` has no ffcalculator rows.
  Resolve snapshot paths against `cfg.root`, **not** the process CWD.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never commit
  `board.csv`.** Add named paths only, then `git show --stat HEAD` to confirm scope.
- Do not write under `ffdraft/auth/` or `ffdraft/league/` until stage 3c.

---

## Phase-exit verification — parent spec §7.1, MANDATORY

**Thirteen significant defects across three phases ALL passed a green test suite.** All four
are required before 3b is declared done:

1. **Live-data invariants** stated and checked on the real DB, not fixtures.
2. **Mutation-test every guard** — break what it protects, confirm a *named* test fails.
3. **Reproduce load-bearing claims independently.**
4. **Check the artifact does not refute itself.**

### *** THE RECURRING TRAP: A FIXTURE THAT CANNOT EXPRESS THE FAILURE ***

**Six plan-supplied tests were caught this session passing while the behavior they claimed to
pin was broken.** Assume the same of any test you write:

| Where | The test passed while… |
|---|---|
| Task 3 | it greped only the text *above* `ADP_NOISE_SD`, never the value — reverting 12.2→6.0 passed green |
| Task 5 | the survival model was **1.8× too wide** (`_SCALE_FROM_SD = 1.0` survived all five tests) |
| Task 5 | a board-wide median stood in for a per-position one (all-RB fixture: both are 5.0) |
| Task 6 | the **entire flex branch** was deleted (fixture used K, which is not flex-eligible) |
| Task 7 | the scarcest player scored 0.00 (self-inclusive E; deep-pool fixture masked it) |
| Task 8 | the **snake was replaced by straight order** (odd rounds agree; you must cross into an even round, pick 13+) |

Earlier phases: a single-season fixture hiding a cross-season merge; evenly-spaced synthetic
VOR that cannot make overlapping GMM components; a test asserting `sum(slots.values())`,
which a wrong *key* leaves unchanged; an ordering test seeding no priced rows.

---

## How to work

**When a subagent reports a result, verify the load-bearing claim yourself on running code
before accepting it.** This session that caught a plan-supplied `to_adp` that turned all 265
players into team defenses, and confirmed the six toothless tests above. Note also that a
controller mutation probe *itself* went wrong once — I mutated `board_value` instead of
`_newest_value_season` and wrongly concluded a guard was dead. **Check you mutated the code
path actually under test.**

**When two requirements cannot both be satisfied, present the evidence and ask.** Eleven user
rulings on this project came from contradictions inside the plan's own tasks. Do not
adjudicate silently, and never commit a red suite.

**Tell the user the real numbers, including bad ones.** Three of Phase 2's defects were
plausible-looking numbers that were silently wrong.

---

## What the spec needs to decide (the actual open questions)

1. **Task 11 — what is a tier cliff, really?** See the measured tier structure above. The
   plan's `count == 1` rule is near-dead on this board. Options: VOR-gap threshold,
   top-N-remaining, survival-weighted expected drop, or re-fitting tiers on the draftable
   pool. This is the most valuable thing in 3b and the one that needs real design.
2. **Task 12 — session persistence.** JSON, auto-save after every `mark_pick`, refuse to load
   a different `league_id`. What exactly is the recovery story mid-draft under a clock?
3. **Task 13 — offline mode.** `--offline` must refuse network paths explicitly rather than
   discovering the dependency at the worst moment. Everything needed is already local; prove it.
4. **Task 14 — dashboard.** Largest piece, deliberately last, absence costs least. Must share
   the *same* `DraftSession` — a second copy of draft state will disagree mid-draft. Parent
   spec budgets **under 1 s** from `POST /pick` to updated render; measure and report it.
5. **Display of `survival = 0.0` for unranked players** (see honest negatives) — a 3b concern.

Also decide: does anything in 3b justify touching `Recommendation`'s frozen shape? Task 11
step-lists `players_left_in_tier` as exposed by `rank`, which implies either a new field or a
separate return channel. **That is a contract change affecting Tasks 9 and 14 — decide it in
the spec, not mid-implementation.**

---

## The fallback, stated plainly

**Stage 3a is already the tool, and it is committed.** `ffdraft draft start --slot N` works on
the real board today, with all six invariants passing. If 3b slips entirely, you draft with
what exists. That is why 3b is ordered ergonomics-last and why the dashboard is deliberately
the final task — the CLI already delivers every decision the engine makes.
