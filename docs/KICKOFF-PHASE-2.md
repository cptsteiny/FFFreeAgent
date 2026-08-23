Execute Phase 2 of FFFreeAgent: baselines, VOR, tiers, and uncertainty. The deliverable is one
artifact — **a ranked draft board that understands positional scarcity**, with tiers, an
uncertainty signal, and a replacement baseline chosen by backtest rather than assertion.

Read these first, in this order:
  1. `docs/superpowers/plans/2026-08-23-phase-2-baselines-vor-tiers.md` — THE PLAN.
     16 tasks, four parallel waves, complete code in most steps, explicit parallelization section.
  2. `docs/superpowers/specs/2026-08-23-phase-2-baselines-vor-tiers-design.md` — the approved
     design. §1 (verified research), §2 (this league's valuation shape), §5.4/§5.6 (baselines and
     the risk posture) and §6.1 (build order) are the ones to read before writing any code.
  3. `docs/superpowers/specs/2026-08-23-phase-replan-after-phase-1.md` — why the phases were
     re-cut after Phase 1. §2 is the scoring-gap inventory; §5 is what Phase 0/1 taught about how
     to work. Note the SUPERSEDED block in §3 — it is corrected, not authoritative.
  4. `docs/DEFERRED.md` — live debt. §1 is Yahoo and stays blocked. §7 is the Phase 1 findings;
     §7.9 (the `as_of` defect) is the one to read before touching any pipeline code.
  5. `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` — the parent spec,
     only for the "why" behind a component. §2.4 (baselines), §2.5 (dispersion), §5.2 are relevant.

Use the `superpowers:subagent-driven-development` skill — one fresh subagent per task, review
between them. **Four waves dispatch in parallel** (see below).

## State of play as of 2026-08-23

**Repo:** https://github.com/cptsteiny/FFFreeAgent — public, MIT, branch `master`.
Base commit `ff08c98`. **464 tests pass. Working tree clean** except `board.csv`, which is a
generated artifact and is intentionally untracked — do not commit it.

Phases 0 and 1 are complete for everything not blocked on Yahoo. Three projection sources
(FantasyPros, Sleeper, ESPN) ingest live; 703 players carry a projection, 553 of them from ≥2
sources; the 180-row cheat sheet exports end to end via
`projections pull` → `projections ensemble` → `board export`.

**One pytest warning is expected and is not a defect** — `test_empty_sidecar_still_loads_correctly`
deliberately exercises a blank-sidecar path that warns by design.

**Draft day is Sat 2026-09-05.** Tasks 1–10 deliver a working VOR board; 11–16 are the backtest.
If the schedule tightens, stopping after Task 10 leaves a usable board whose baseline is
*explicitly* unvalidated — which is exactly why Task 10 records no default.

## What this phase produces

| Exit criterion (design §7) | Status |
|---|---|
| Ranked board with VOR, tier, uncertainty for every player | This phase's job |
| Backtest comparing 3 baselines by draft-outcome value | Tasks 12–15 |
| Answer: does the ensemble beat the best single source? | Task 15 |
| Milestone bonuses folded in and validated | Task 4 |
| VOR board correlates BETTER with expert consensus than raw points | Task 16 Step 4 |
| `ret_yds` modeled, validated, labelled as modeled | Tasks 5, 10, 16 |
| Live-data invariants verified on real data | Task 16 Step 3 |
| G3/G4 revisit check answered | Task 16 Step 5 |

## The league you are valuing for — this drives the whole phase

League 512030 "All the Marbles", 12 teams, head-to-head, full PPR with heavy customization.

Roster: `QB, WR, WR, RB, TE, W/R/T, W/R/T, K, DEF` + 6 BN + IR.

**That is ONE dedicated RB slot and TWO flex spots, and it is the central valuation problem.**
Leaguewide there are 12 dedicated RB slots but 24 W/R/T flex slots, so replacement level for
RB/WR/TE is not determined by dedicated slots alone — it depends on how the flex pool distributes,
which depends on the value curves themselves. Task 6 allocates flex **iteratively by marginal
value**. Do not hardcode a conventional 2RB/2WR/1FLEX shape; it would misprice the entire board.

Scoring lines most likely to be wrongly assumed: receptions **1.0**, interceptions **−3**,
fumbles **−1** AND fumbles lost **−2** (they **stack**, so a lost fumble costs −3 — confirmed
intentional, do not "fix" it), return yards **20 yds/pt**. `league.toml` is authoritative.

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv. Windows-native, no WSL. `uv` is NOT on the default PATH: in the Bash tool
  start with `export PATH="$HOME/.local/bin:$PATH"`.
- The console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing player names with accents,
  or you get a spurious `UnicodeEncodeError` that is **not** a real failure.
- **Strict TDD** for any code change: write the failing test, RUN it, confirm it fails for the
  stated reason, then implement. Never implementation first.
- **NO NETWORK IN ANY TEST.** Live pulls are *operator actions*, never tests. The repo has a real
  `.env` with a live `FANTASYPROS_API_KEY` — a test that failed to monkeypatch it once made a real
  API call during the suite. The whole suite currently passes with sockets blocked at the OS
  level; keep it that way.
- **Null is not zero, anywhere.** An unprojected stat, an absent baseline, and absent dispersion
  are all `None`, never `0.0`. A one-source player has null dispersion — that means *unknown*, not
  *certain*.
- **NO SILENT DEFAULTS for `strategy` or `λ`.** This is new in Phase 2 and it is structural: until
  Task 15's backtest reports, every function taking them requires them explicitly, and
  `ffdraft board value --strategy` is a required flag. A caller that omits one raises. The first
  legitimate default is written in Task 15 Step 5, with the `run_id` that produced it.
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking result.
  Every real defect in Phases 0 and 1 was silent and passed a green suite.
- **The registry is APPEND-ONLY and this phase READS it.** Never call `Registry.get_or_assign`.
  A row whose source id has no `player_xref` entry is skipped and counted, never invented.
  Access only via `Registry.load()` / `.entries` / `.by_uid`.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never print an API
  key or token value. Never commit `board.csv`.**
- Do not modify `ffdraft/projections/vocabulary.py` (frozen), the three projection adapters,
  `ffdraft/projections/ensemble.py`, `ffdraft/scoring/rules.py`, `ffdraft/scoring/engine.py`, or
  `league.toml` (except Task 15 Step 5, which adds the validated `[valuation]` section).
- Do not write under `ffdraft/auth/` or `ffdraft/league/` — Phase 0 Tasks 12–15 stay skipped, not
  stubbed. **If you find yourself writing there, stop and tell me.**
- Retention class for all Phase 2 snapshots is `reference`.
- Commit after each task.

## Parallelization — be explicit about this

**Four genuine waves; 10 of 16 tasks parallelize.**

```
Wave A  ├── Task 1  nflverse adapter       ┐ 2 parallel
        └── Task 2  engine/types.py        ┘
Task 3      schema + pull wiring             sequential (db/pipeline/cli)
Wave B  ├── Task 4  milestone              ┐
        ├── Task 5  returns                │ 4 parallel
        ├── Task 6  baseline + vor         │
        └── Task 7  distribution           ┘
Wave C  ├── Task 8  uncertainty            ┐ 2 parallel
        └── Task 9  tiers                  ┘
Task 10     board assembly + CLI             sequential (pipeline/cli)
Task 11     backtest data ingestion          sequential
Wave D  ├── Task 12 draft simulator        ┐ 2 parallel
        └── Task 13 roster scorer          ┘
Task 14     backtest sweep                   sequential
Task 15     analysis + the 3 decisions       sequential
Task 16     final board + invariants         sequential
```

**Task 2 is what makes Wave B safe.** `ffdraft/engine/types.py` freezes every dataclass the wave
implements or consumes. The load-bearing case: `distribution` (Task 7) needs the milestone model's
`residual_sd`, which would otherwise force it to wait on Task 4 — because the contract is frozen,
both build against it rather than against each other.

**Dispatch instructions for every wave:** give each subagent its own task text plus the
**verbatim** contents of `ffdraft/engine/types.py` and the exact signatures from its Interfaces
block. **No wave subagent may edit `types.py`, `pipeline.py`, `cli.py` or `db.py`** — if one
believes a contract is wrong it must STOP and report, because its siblings are reading that file
concurrently.

Everything else is sequential: Tasks 3, 10, 11 modify `pipeline.py` and/or `cli.py`, and
14→15→16 are real data dependencies.

## Verified upstream facts — do not re-derive, do not substitute

All verified live 2026-08-23.

- **nflverse historical actuals — use ONLY this path:**
  `releases/download/stats_player/stats_player_week_{season}.parquet` (150 cols, serves 2022–2025).
- **FantasyPros historical preseason projections** exist for 2022–2025 at the same endpoint Phase 1
  uses, with the season in the path. They are genuine preseason values — the 2024 RB sample is
  Christian McCaffrey at 1,289 rushing yards, a season he lost to injury.
- **FantasyPros historical ADP** exists for 2022–2025.
- **Milestone regression targets** (fit on 2023–24): rushing slope 0.01637, intercept −3.75,
  r=0.972, residual SD 1.41; receiving slope 0.01600, intercept −3.55, r=0.967.

## Traps that fail SILENTLY

All are written into the plan; do not rediscover them the hard way.

1. **The old nflverse path 404s for 2025.** `player_stats/player_stats_{season}.parquet` has 53
   columns and serves only 2022–2024. Reading it silently costs the most recent backtest season.
   Task 1 adds `validate_season`, which raises on a thin payload for exactly this reason.
2. **One `as_of` per pull run, not per source.** In Phase 1 each source stamped its own timestamp
   seconds apart, so the ensemble's `GROUP BY ... as_of` silently saw one source at a time — 2,423
   rows for 496 players instead of 5,481 for 703, every `source_count = 1`, nothing errored.
   Task 11 carries a regression test for this. See DEFERRED §7.9.
3. **Postseason rows must be filtered** (`season_type == "REG"`). Including them inflates every
   season total and corrupts the milestone fit.
4. **GMM component indices are arbitrary.** Task 9 must relabel clusters by descending mean VOR, or
   tier 1 will not be the top block and tiers will interleave. There is a test for contiguity.
5. **`fumbles` and `fumbles_lost` both fire.** A lost fumble costs −3. Intentional.

## The known risks, stated honestly

- **λ overfits.** Four seasons × 12 slots is reasonable but not generous, and λ has two parameters.
  This is the single most likely place for Phase 2 to produce a confidently wrong number. The guard
  is non-negotiable: fit on three seasons, evaluate on the fourth, rotated, and **if the fitted λ
  does not beat λ=0 out of sample, ship λ=0** and say so.
- **The backtest's opponent model is deliberately simple.** Opponents pick from historical ADP with
  noise, which ignores positional runs and roster-need effects. It will make drafts look more
  orderly than they are. Accepted for Phase 2; Phase 5 exists to improve it. The risk is favoring a
  baseline that exploits orderly drafting over one robust to chaos.
- **The return-yards model is the one place this project invents a projection.** No vendor projects
  `ret_yds`, but history is rich. Guard: if the model cannot beat "last season's return yards" on
  held-out data, **ship the naive version**. Label it as *modeled*, not projected, on the artifact.

## Checkpoints — stop and ask me

1. **After Task 15**, report the three decisions before proceeding: the winning baseline and its
   margin, whether λ shipped or was disabled, and the ensemble-versus-best-single-source answer.
   **If the ensemble loses, say so** — the parent spec is explicit that a negative result changes
   the design. Do not reframe it.
2. **After Task 16 Step 4**, before declaring the phase done: report the expert-consensus
   correlation. Phase 1 measured **0.804 overall / 0.970 within-position** on the raw-points board.
   The VOR board should be **better overall**, because experts implicitly price scarcity.
   **If it is worse, the baseline is wrong — investigate before reporting success.**

## What "done" looks like

A ranked board carrying VOR, tier and uncertainty for every draft-relevant player; a backtest
report that picked the baseline by draft-outcome value across four seasons and twelve draft slots;
an honest answer on whether the ensemble beats its best single source; milestone bonuses and
return yards folded in with their guards enforced; live-data invariants verified against the real
database rather than fixtures; and DEFERRED.md updated with what was found.

**Tell me the real numbers when you get there — the winning baseline and its margin, whether λ
shipped, the before/after expert correlation, and the top 20 of the new board. A board that looks
wrong is more useful to me than a number that looks right.**
