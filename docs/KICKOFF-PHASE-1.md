Execute Phase 1 of FFFreeAgent: ingestion, ensemble, and scoring. The deliverable is one
artifact — **a ranked CSV cheat sheet pricing every draft-relevant player under this
league's real scoring rules**, with a dispersion measure and an honest source count.

Read these first, in this order:
  1. `docs/superpowers/plans/2026-08-22-phase-1-ingestion-ensemble-scoring.md` — THE PLAN.
     11 tasks, complete code in every step, and an explicit parallelization section.
  2. `docs/superpowers/specs/2026-08-22-phase-1-ingestion-ensemble-scoring-design.md` —
     the approved design. §1 (the league), §3 (vocabulary), §4 (ensemble) are the ones
     you must read before writing any code.
  3. `docs/DEFERRED.md` — live debt. §1 is Yahoo and stays blocked. §2.1/§2.4/§2.5 are the
     identity lessons; read them before touching anything that resolves a player.
  4. `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` — the
     parent spec, only if you need the "why" behind a component. §3.2 (store stat lines,
     never fantasy points), §5.1, §5.2 and §6 are the relevant sections.

Use the `superpowers:subagent-driven-development` skill — one fresh subagent per task,
review between them. **Tasks 3, 4 and 5 dispatch as a parallel wave** (see below).

## State of play as of 2026-08-22

**Repo:** https://github.com/cptsteiny/FFFreeAgent — public, MIT, branch `master`.
Base commit `0d0c749`. **331 tests pass. Working tree clean.**

Phase 0 is closed for everything not blocked on Yahoo. Identity resolution measures
**98.77% (322/326)** at the old n=300 denominator and **98.34% (237/241)** at the
spec-literal one; `ffdraft doctor` exits 0. A 12,404-entry registry is committed and
audited. `ffdraft players pull` → `identity resolve` → `doctor` → `identity review` all
run end to end against live data.

**One pytest warning is expected and is not a defect** — `test_empty_sidecar_still_loads_correctly`
deliberately exercises a blank-sidecar path that now warns by design.

## What this phase produces

| Exit criterion (parent spec §8) | Status |
|---|---|
| ≥4 independent projection sources ingesting | **At risk — see below** |
| Every player has a point projection + dispersion | This phase's job |
| Golden-file scoring tests pass | This phase's job (Task 9) |

## The league you are pricing for — read this, it is not generic

League 512030 "All the Marbles", 12 teams, head-to-head, **draft Sat Sep 5 6:00pm PDT**.

Roster: `QB, WR, WR, RB, TE, W/R/T, W/R/T, K, DEF` + 6 BN + IR. Note that is **one required
RB and two flex spots** — unconventional, and it changes positional scarcity (a Phase 2
concern, but do not "correct" the roster into a standard shape).

**Full PPR with heavy customization.** The values most likely to be wrongly assumed:

| Stat | This league | Yahoo default |
|---|---|---|
| Receptions | **1.0** | 0.5 |
| Interceptions | **−3** | −1 |
| Fumbles | **−1** | 0 |
| Fumbles Lost | **−2** | — |
| Return Yards | **20 yds/pt** | 0 |
| DST Interception | **3** | 2 |
| DST Fumble Recovery | **4** | 2 |
| DST 4th Down Stops | **2** | 0 |
| DST Yards Allowed tiers | **6/4/1/0/−1/−3** | all 0 |

**Fumbles stack.** `Fumbles −1` and `Fumbles Lost −2` both fire, so a lost fumble costs
**−3**. This is confirmed intentional. Do not "fix" it as a double-count bug.

**Milestone bonuses are scored by this league and deliberately NOT modeled in Phase 1**
(1pt@200/300/400 passing; 1/2/3@50/100/150 rushing and receiving). They are per-game and
cannot be derived from season totals. The bias is systematic — it underrates high-volume
RB/WR — so **every cheat sheet must declare the omission on the artifact itself**, not just
in documentation. That is a required export column, not decoration.

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv. Windows-native, no WSL. `uv` is NOT on the default PATH: in the Bash
  tool start with `export PATH="$HOME/.local/bin:$PATH"`.
- **Strict TDD** for any code change: write the failing test, RUN it, confirm it fails for
  the stated reason, then implement. Never implementation first.
- **NO NETWORK IN ANY TEST.** Live pulls are *operator actions*, never tests. The repo has a
  real `.env` with a live `FANTASYPROS_API_KEY` — a test that failed to monkeypatch it once
  made a real API call during the suite. Any test touching an env-sourced Config field must
  control it. Use `respx` for HTTP.
- **Null is not zero, anywhere.** A stat a source does not project is `None`, never `0.0`.
  "No projection" and "projected zero" are different facts and must stay distinguishable.
- **Store stat lines, never fantasy points.** Sources hand you `points_ppr` / `pts_ppr`
  columns already scored under *someone else's* rules. Drop them at the adapter boundary
  (parent spec §3.2).
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking
  result. Every real defect in Phase 0 was silent — an endpoint returning `{}` with HTTP
  200, a fixture that was parsed output rather than a captured response, a review tier that
  could never fire. See parent spec §6.
- **The registry is APPEND-ONLY and this phase READS it.** Never call
  `Registry.get_or_assign` or otherwise assign a `player_uid`. A projection whose source id
  has no `player_xref` row is skipped and counted — never loaded under an invented identity.
  Access only via `Registry.load()` / `.entries` / `.by_uid`.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never print an
  API key or token value.**
- Do not write under `ffdraft/auth/` or `ffdraft/league/` — Tasks 12–15 stay skipped, not
  stubbed. **If you find yourself writing there, stop and tell me.**
- Retention class for all Phase 1 snapshots is `reference`.
- Commit after each task.

## Parallelization — be explicit about this

**Tasks 3, 4 and 5 (the three projection adapters) are the ONLY parallel-safe group.
Dispatch all three simultaneously.**

They each create exactly one adapter file and one test file, share zero files, consume one
contract frozen by Task 2, and **none of them touches `pipeline.py`, `cli.py` or `db.py`** —
Task 6 does all the wiring afterward, precisely so the wave has no shared write target.

Give each wave subagent Task 2's `CANONICAL_STATS` verbatim, the exact `to_records`
signature, and its own task only. **No wave subagent may edit `vocabulary.py`** — if one
believes the vocabulary is wrong it must STOP and report, because its siblings are reading
that file concurrently.

Everything else is sequential: Tasks 6, 7, 9, 10 each modify `pipeline.py` and/or `cli.py`,
and 7→9 and 8→9 are real data dependencies.

## The known risks, stated honestly

- **The fourth source.** FantasyPros (600 players, full stat lines, premium tier) and
  Sleeper (355+/position) are **verified working live**. ESPN projections are **confirmed to
  exist** (`statSourceId=1`, season totals, recognizable values). Yahoo is blocked. So four
  sources is reachable — but ESPN's numeric stat-id mapping must be pinned in Task 1 before
  Task 5 can be written. If it turns out to be three, **say three**. An honest 3 is a
  finding, not a failure.
- **Kicker and DST vocabulary.** Your league scores FG *distance tiers* and DST *yards
  allowed*; FantasyPros emits only aggregate `fg`/`fga`/`xpt`. The plan maps missing tiers
  to **null rather than distributing the aggregate**, because splitting it invents data.
  Whether any source covers this is Task 1 Step 3. This matters: K and DST are 66 of the
  241 draft-relevant players.

## Two live-verified traps that fail SILENTLY

Both are written into the plan; do not rediscover them the hard way.

1. **ESPN's flat `/seasons/2026/players?view=kona_player_info` returns 11,613 players,
   39 MB, and NO `stats` key at all.** It is the wrong endpoint. Use
   `/seasons/2026/segments/0/leaguedefaults/3?view=kona_player_info` with the
   `x-fantasy-filter` header.
2. **An ESPN season-total projection row can carry `seasonId: 2025`.** Taking the first
   `(statSourceId==1, statSplitTypeId==0)` match silently prices the board off last
   season's projection. `espn_proj.to_records(payload, season)` therefore takes `season` as
   a **required** second argument — the same convention as the existing
   `espn.to_records(payload, pro_teams)` (DEFERRED §6.6).

Also: Sleeper uses **singular** native names (`rush_yd`, `rec_yd`, `pass_yd`) where
FantasyPros uses **plural** (`rush_yds`, `rec_yds`, `pass_yds`). Mapping the wrong one
yields a silently all-null column.

## Checkpoints — stop and ask me

1. **After Task 1**, report the ESPN stat-id mapping and whether K/DST are projected by any
   source. If they are not, that is my decision, not something to work around.
2. **After Task 11 Step 3**, before declaring the phase done: read the top 20 of the board
   and sanity-check it. A backup QB at #1 or no RB in the top 10 means a mis-mapped stat,
   which produces a confidently wrong number. Investigate before reporting success.

## What "done" looks like

Four (or an honestly-reported three) projection sources ingesting; every draft-relevant
player carrying a point projection under league 512030's real rules plus a dispersion
measure and a source count; golden-file scoring tests passing on the customizations most
likely to be got wrong; a ranked CSV cheat sheet that declares its own milestone-bonus
omission; DEFERRED.md updated with what was found.

**Tell me the real numbers when you get there — how many sources actually ingested, how many
players have ≥2 sources, and what the top of the board looks like. A board that looks wrong
is more useful to me than a number that looks right.**
