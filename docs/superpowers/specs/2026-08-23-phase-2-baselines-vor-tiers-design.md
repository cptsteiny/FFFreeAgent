# Phase 2 — Baselines, VOR, tiers, and uncertainty

**Written:** 2026-08-23
**Status:** approved, pending implementation plan
**Parent spec:** `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` §5.2, §8
**Re-plan:** `docs/superpowers/specs/2026-08-23-phase-replan-after-phase-1.md`
**Depends on:** Phase 1 (complete — 464 tests, 703 players projected, 180-row board)

**Purpose (parent spec):** turn projections into a ranked board that understands positional
scarcity. Phase 1 proved this is necessary rather than optional: its raw-points board put 15 QBs
in the top 30 and buried every DST ~82 rank positions below expert consensus. Those distortions
are exactly what VOR exists to correct.

**Draft day is 2026-09-05.** Scope is the full Phase 2 as specified, at the user's explicit
direction after being shown the schedule risk. The implementation plan sequences draft-critical
work first so that a time overrun degrades gracefully.

---

## 1. What the pre-design research established

Every fact below was verified live on 2026-08-23, and several overturn assumptions in the
parent spec and the re-plan.

### 1.1 Milestone bonuses do not need a distribution model

Fitting realized per-game milestone bonuses against season totals on 2023–24 nflverse data:

| Stat | n (player-seasons) | correlation | fit |
|---|---|---|---|
| Rushing | 174 | **0.972** | bonus ≈ 0.01637 × yards − 3.75 |
| Receiving | 390 | **0.967** | bonus ≈ 0.01600 × yards − 3.55 |

Residual SD is **1.41 bonus points** against a mean of 6.2. The "concentration" effect the
parent spec worried about is real but second-order: at equal rushing yardage Kyren Williams
realized 19 bonus points where Derrick Henry realized 15 — a 4-point spread against a ~20-point
effect.

**This supersedes the re-plan**, which asserted bonuses needed `distribution` because they were
"the same computation." They are not. `distribution` is still built, for uncertainty only.

### 1.2 Four clean backtest seasons exist, not two

| Season | FantasyPros preseason projections | nflverse actuals | FantasyPros ADP |
|---|---|---|---|
| 2022 | ✅ 167 RB | ✅ | ✅ 575 |
| 2023 | ✅ 176 RB | ✅ | ✅ 548 |
| 2024 | ✅ 149 RB | ✅ | ✅ 723 |
| 2025 | ✅ 199 RB | ✅ | ✅ 544 |

Historical projections are genuine preseason values, not back-filled actuals — the 2024 RB
sample is Christian McCaffrey at 1,289 rushing yards, a season he lost to injury.

**Four seasons materially reduces the overfitting risk** on the round-dependent risk parameter
(§5.6), which was the main hazard in that decision.

### 1.3 nflverse's release path moved, and the new one is a superset

`releases/download/player_stats/player_stats_{season}.parquet` (53 columns) **404s for 2025**.
The current path is `releases/download/stats_player/stats_player_week_{season}.parquet`, which
serves **all** of 2022–2025 with **150 columns**, including defensive and special-teams stats
the old path omitted. Every field the backtest needs is present in both.

**Use the new path exclusively.** No dual-path logic; a single source with a verified season
range. This is recorded because silently reading the old path would 404 on the most recent
season — precisely the silent-degradation class this project keeps finding.

### 1.4 Two scoring gaps are closeable after all

The re-plan recorded `ret_yds` (G2) and under-40 FG tiers (G3) as "no source has the data."
That is true of *projection* sources. It is **not** true of history — the new nflverse path
carries both:

- **Return yards**: `punt_return_yards`, `kickoff_return_yards`. KaVontae Turpin accumulated
  1,091 return yards in 2024 — **54.6 points** under this league's 20 yds/pt.
- **FG by exact distance tier**: `fg_made_0_19`, `fg_made_20_29`, `fg_made_30_39`,
  `fg_made_40_49`, `fg_made_50_59`, `fg_made_60_` — the precise tiers this league scores.
- Also present: `fumbles_total` / `fumbles_lost_total` (matching the stacking rule), and
  defensive stats for DST.

This changes both gaps from *"unfixable"* to *"no vendor projects it, but a historically-grounded
projection is buildable."* §5.3 acts on the return-yards case; §5.9 declines the kicker case and
says why.

---

## 2. The league's valuation shape

Roster: `QB, WR, WR, RB, TE, W/R/T, W/R/T, K, DEF` + 6 BN. 12 teams.

Leaguewide starter slots:

| Position | Dedicated slots | Notes |
|---|---|---|
| QB | 12 | one per team, no superflex |
| WR | 24 | |
| RB | **12** | only one dedicated RB slot per team |
| TE | 12 | |
| **FLEX (W/R/T)** | **24** | allocated across RB/WR/TE — see §5.4 |
| K | 12 | |
| DEF | 12 | |

**The flex allocation is the central valuation question in this league.** With only one
dedicated RB slot but 24 flex slots, replacement level for RB, WR and TE is not determined by
their dedicated slots alone — it depends on how the flex pool distributes, which in turn depends
on the value curves themselves. This is unconventional and it is why baseline choice matters
more here than in a standard 2RB/2WR/1FLEX league.

---

## 3. Architecture

```
projection_ensemble (Phase 1)
      │
      ├──► milestone model ──┐
      ├──► return-yards model ┤
      │                       ├──► adjusted points ──► baseline ──► VOR
      │                       │                            │
      └──► dispersion ────────┘                            │
                    │                                      │
                    └──► λ(round) ──► adjusted VOR ──► tiers ──► board CSV
                                            ▲
   backtest (2022–2025) ─────────────────────┘
   validates: baseline choice · λ · ensemble vs best single source
```

**Module layout.** New valuation modules go under `ffdraft/engine/`, adopting the parent spec's
`ffdraft.engine` naming. Phase 1's `ffdraft/scoring/` and `ffdraft/projections/` stay where they
are — the parent spec nominally placed those under `engine` too, but they are built, tested and
working, and relocating them would be churn that risks a working pipeline for no functional gain.

| Module | Responsibility |
|---|---|
| `ffdraft/engine/milestone.py` | Empirical milestone-bonus model (§5.2) |
| `ffdraft/engine/returns.py` | Return-yardage projection from historical usage (§5.3) |
| `ffdraft/engine/baseline.py` | Replacement level; three pluggable strategies (§5.4) |
| `ffdraft/engine/vor.py` | Points above replacement (§5.5) |
| `ffdraft/engine/distribution.py` | Per-player outcome spread, for uncertainty (§5.6) |
| `ffdraft/engine/uncertainty.py` | Dispersion + rank disagreement → score; λ(round) (§5.6) |
| `ffdraft/engine/tiers.py` | GMM tiering within position (§5.7) |
| `ffdraft/data/sources/nflverse_stats.py` | Historical weekly actuals ingestion (§5.1) |
| `ffdraft/backtest/` | Draft simulation and evaluation harness (§5.8) |

---

## 4. Design decisions

| # | Decision | Rationale |
|---|---|---|
| D1 | Milestone bonuses via **empirical regression**, not `distribution` | r=0.97 from season totals (§1.1); no variance assumption needed |
| D2 | Historical actuals from **nflverse `stats_player_week`** | Verified 2022–2025, superset schema (§1.3) |
| D3 | **Three pluggable baselines**, chosen by backtest | Parent spec §5.2; baseline choice is where VOR's power lives |
| D4 | Backtest optimizes **draft-outcome value** | User decision; optimizes the real objective, not a proxy |
| D5 | **Round-dependent risk**, λ fit by backtest, guarded | User decision; four seasons make fitting viable (§1.2) |
| D6 | Tiers via **GMM on VOR within position** | A tier should group similar *value*; VOR is a better value measure than rank |
| D7 | Backtest scores rosters under **complete** league rules | Actuals carry every stat, so no reason to evaluate against partial scoring (§5.8) |
| D8 | **Project return yards**; **do not** project FG tiers | Return yards touch skill positions and are worth ~55 pts; FG tiers move a last-round pick (§5.9) |

---

## 5. Component detail

### 5.1 Historical actuals ingestion

`nflverse_stats.fetch(season) -> (payload, raw)` and `to_records(payload, season) -> pl.DataFrame`,
following the Phase 1 adapter contract exactly, including `season` as a **required** argument
(the DEFERRED §6.6 convention: a lookup that silently defaults produces wrong-but-unflagged data).

Weekly granularity is retained — it is what makes milestone calibration possible. Identity
resolves through the existing registry on `player_id` (nflverse ids are already a Phase 0 seed
source). Rows whose id has no `player_xref` entry are **skipped and counted**, never invented.

New table `historical_stats (player_uid, season, week, stat, value)` — long format, matching
`player_projections`, so an absent stat is an absent row rather than a fabricated zero.

**Fail closed:** the adapter raises if a requested season returns fewer than a sanity threshold
of rows, so a moved release path can never silently yield an empty backtest.

### 5.2 Milestone bonuses

```python
milestone.fit(historical: pl.DataFrame) -> MilestoneModel
milestone.apply(points_frame, model) -> pl.DataFrame   # adds milestone_points
```

Fit one linear model per `(stat_group, position)` where `stat_group ∈ {rushing, receiving,
passing}`, from realized per-game bonuses against season totals. Passing is fit separately — its
thresholds are 200/300/400, not 50/100/150.

- **Clamp at zero.** The fits have negative intercepts (−3.75 rushing), which would otherwise
  predict negative bonuses for low-volume players.
- **Report residual SD** with the model, and carry it into the uncertainty signal — a player
  whose bonus is less predictable is genuinely less certain.
- Refit as part of the pipeline, not hardcoded, so adding a season improves it.

**Golden-file tests** pin known player-seasons: given real 2024 rushing yards, the model must
reproduce the realized bonus within a stated tolerance.

### 5.3 Return yardage

No vendor projects `ret_yds`, but history is rich (§1.4). Model it from historical usage:

```python
returns.fit(historical) -> ReturnsModel
returns.project(model, player_uids, season) -> pl.DataFrame   # ret_yds estimate
```

Approach: a player's return yardage is dominated by *role* (is he the returner?) rather than
skill, and roles are sticky season-over-season but change with depth-chart moves. The model
therefore projects from the player's own prior-season return volume, shrunk toward the
position-and-role mean, with an explicit **null** for players with no return history rather than
a fabricated zero.

**This is the one place Phase 2 projects a stat no source provides, and it must be labelled as
such.** The cheat sheet marks return-yard contributions as modeled rather than projected, so a
reader can see which numbers rest on our inference. If the fitted model cannot beat "last
season's return yards" as a naive baseline on held-out seasons, **ship the naive version** — an
unvalidated model is worse than an honest simple one.

### 5.4 Baselines

```python
baseline.compute(points_frame, strategy, league) -> dict[position, float]
```

Three strategies, all format-aware:

1. **worst-starter** — replacement is the Nth-best player at a position, N = leaguewide starter
   slots for that position.
2. **man-games** — accounts for injury and bye weeks: replacement is the player you actually
   start across a season, not the nominal Nth. Parent spec's default.
3. **ADP-cutoff** — replacement is the value at the ADP boundary of realistically-drafted
   players. Now stronger than when the parent spec was written, since Phase 1 added a second ADP
   source.

**Flex allocation** (§2) is shared by all three. The 24 W/R/T slots are allocated
**iteratively by marginal value**: repeatedly assign the next flex slot to whichever of RB/WR/TE
has the highest value at its current margin, until all 24 are placed. This lets the data decide
the split instead of hardcoding one, and it adapts if the position landscape shifts.

The backtest selects the default. Until it reports, **no strategy is privileged** — the code
takes an explicit strategy argument with no silent default, so a caller cannot accidentally
depend on an unvalidated choice.

### 5.5 VOR

`vor.compute(points_frame, baselines) -> pl.DataFrame` — points above the position's replacement
level. Deliberately trivial; the judgment lives in the baseline.

### 5.6 Distribution and uncertainty

`distribution` builds a per-player outcome spread from three inputs: cross-source dispersion
(Phase 1's `stddev`), position-level historical residual variance (now computable from §5.1), and
the milestone model's residual SD (§5.2). Skewed rather than Gaussian, per parent spec §5.2.

`uncertainty` converts that into a score and applies the **round-dependent risk posture**:

```
adjusted_vor = vor + λ(round) × dispersion
λ(round) = λ_early + (λ_late − λ_early) × (round − 1) / (rounds − 1)
```

λ_early is expected negative (protect foundation picks) and λ_late positive (chase upside when
the floor is already low), but **both are fit by the backtest, not asserted.**

> **MEASURED 2026-08-27 — THE SIGN CONVENTION ABOVE IS CONTRADICTED BY THE DATA, AND λ SHIPS
> DISABLED.** Do not inherit the predicted signs into Phase 5 or any later risk model; re-measure.
>
> λ could not be tested at all until ESPN and Sleeper history was backfilled for 2022–2025: the
> term is `λ(round) × dispersion`, `dispersion` is the CROSS-SOURCE spread, and all four backtest
> seasons were single-source, so λ multiplied a null on every row and moved the score in **0 of
> 2592 cells**. After the backfill it moved **2482 of 2592**.
>
> With it finally live, **every negative-early grid point is actively harmful** — pooled means:
> λ=0 → 1909.75, `-0.5:0.5` → 1722.70, `-1:1` → 1041.97, `-2:2` → 786.01. The only point that
> beat λ=0 was the **sign-inverted** `0.5:-0.5` (1913.46), which was added purely as a sanity
> check on this theory.
>
> Even that winner does not survive the guard's intent. Out-of-sample folds: +50.02 / +0.20 /
> +0.30 / −35.70 — a mean margin of **+3.70 against roster spreads of 234–441**, with two of the
> three "wins" indistinguishable from zero and the per-season optimum flipping (2022–23 prefer
> `0.5:-0.5`; 2024–25 prefer `-0.5:0.0`). Per user ruling this section's own intent governs — *"a
> tuning parameter that cannot demonstrate value is a liability"* — so **λ ships disabled as a
> MEASURED REJECTION**, not as an untestable one. See `DEFERRED.md` §9.1b.

**The guard is non-negotiable:** the fitted λ must beat λ=0 on held-out seasons. With four
seasons the fit is viable but not generous, so the comparison is out-of-sample (fit on three,
evaluate on the fourth, rotated). **If λ does not beat λ=0, Phase 2 ships λ=0** and records that
the risk posture was not supported by evidence. A tuning parameter that cannot demonstrate value
is a liability, not a feature.

### 5.7 Tiers

`tiers.assign(vor_frame) -> pl.DataFrame` — Gaussian mixture on **VOR within position**, tier
count chosen by BIC and bounded to 3–8 to prevent degenerate single-member tiers.

This deviates from the parent spec's "GMM on consensus ranks" deliberately (D6): a tier exists to
mark a **value cliff**, and VOR measures value directly where rank is only ordinal. Ranks compress
exactly where it matters — the gap between RB1 and RB2 may be large while RB20 to RB21 is
negligible, yet ranks treat both as one step.

**Invariant:** tiers must be contiguous in VOR order within a position. A tiering that interleaves
is a defect, and is checked rather than assumed.

### 5.8 Backtest

The most involved component, and the one that answers the parent spec's open questions.

```
for season in 2022..2025:
    board   = build_board(historical_projections[season], strategy, λ)
    for slot in 1..12:
        roster = simulate_draft(board, historical_adp[season], slot, seed)
        score  = score_roster(roster, actuals[season], league.toml)
```

- **Opponents** pick from that season's ADP with noise. This is deliberately the *minimal*
  opponent model; sophisticated behavioral modeling stays in Phase 5 where the parent spec puts
  it. The noise scale is itself fit from how far real drafts deviate from ADP.
- **Own picks** follow the board under test, respecting roster constraints and flex eligibility.
- **Scoring uses complete league rules** (D7) — milestone bonuses, return yards and FG tiers all
  come from actuals, so rosters are evaluated under the rules you actually play, not the subset
  we can project. Evaluating against partial scoring would optimize for the wrong objective.
- **Determinism:** every run is seeded and reproducible. A backtest that cannot be replayed
  cannot be debugged.
- **Sweep all 12 draft slots** rather than one, because baseline strategies interact with draft
  position, and a single-slot result would be noise.

Outputs, written to `backtest_results`:

1. Mean and spread of roster points per baseline strategy → **the default baseline**.
2. λ=0 versus fitted λ, out-of-sample → **ship-or-drop decision on risk posture**.
3. Ensemble versus each single source → **the parent spec's open question #3**, answered with
   the same draft-outcome metric rather than a proxy.

### 5.9 Gaps deliberately left open (D8)

**Under-40 FG tiers (G3) are not projected**, despite §1.4 showing history exists. The earlier
measurement stands: the spread between the best and worst kicker is ~16 points, you draft one
kicker in the last round, and the pool is nearly interchangeable. Building and validating a
kicker model would consume real effort to reorder a decision that is nearly value-free. The gap
stays declared on the cheat sheet.

**DST points-allowed (G4) is not projected** for the same reason, with one caveat: exit criterion
8 tests whether VOR reveals DST spread to be larger than raw points suggested. If it does, this
decision is revisited with evidence.

---

## 6. Data model

New tables, all long-format for the same "absent row, not fabricated zero" reason as Phase 1:

```sql
historical_stats  (player_uid, season, week, stat, value)
player_value      (player_uid, season, as_of, baseline_strategy,
                   points, milestone_points, vor, dispersion,
                   adjusted_vor, tier, uncertainty, source_count)
backtest_results  (run_id, season, draft_slot, strategy, lambda_early,
                   lambda_late, roster_points, seed)
```

`player_value` carries `baseline_strategy` in the key so boards under different strategies coexist
and can be compared without a destructive rebuild.

### 6.1 Build order — the bootstrap, stated explicitly

The board depends on a baseline strategy and on λ; the backtest selects both. That is a genuine
ordering dependency and the implementation must not paper over it:

1. Build the valuation components with **strategy and λ as required arguments** — no defaults.
2. Run the backtest across all three strategies and a λ grid, over 2022–2025 × 12 slots.
3. The backtest reports the winning strategy and the ship-or-drop verdict on λ.
4. **Only then** is a default recorded in `league.toml` (or an adjacent config), and the
   production board is built with it.

Until step 3 completes, no code path may quietly assume a strategy. A caller that omits one
raises. This is what prevents an unvalidated default from silently becoming the shipped board —
the same fail-closed instinct as `espn.to_records(payload, season)` requiring its season.

---

## 7. Exit criteria

1. Ranked board with VOR, tier and uncertainty for every draft-relevant player.
2. Backtest report comparing three baselines by **draft-outcome value** across four seasons and
   all twelve draft slots.
3. A real answer to **"does the ensemble beat the best single source?"** — reported honestly
   whichever way it falls, since a negative result changes the design.
4. Milestone bonuses folded in and validated against historical actuals.
5. **VOR board correlates better with expert consensus than the raw-points board did.** Phase 1
   measured 0.804 overall / 0.970 within-position. A VOR board should improve the overall figure,
   because experts implicitly price scarcity. **If it gets worse, the baseline is wrong** and that
   is a finding, not a number to explain away.
6. `ret_yds` modeled, validated against a naive prior-season baseline, and labelled as modeled
   rather than projected on the artifact.
7. **Live-data invariants stated and verified on real data**: every projected player has a
   baseline and a non-null VOR; tier counts within bounds and contiguous in VOR order; no null
   `adjusted_vor` where dispersion exists; backtest reproducible under a fixed seed.
8. **G3/G4 revisit check answered**: does VOR show K or DST spread larger than raw points
   suggested? Reopen those gaps or confirm they stay accepted.

---

## 8. Risks

**R1 — λ overfits.** Four seasons × 12 slots is a reasonable sample but not a large one, and
λ has two parameters. Mitigation is the out-of-sample guard (§5.6) with a default to λ=0. This is
the single most likely place for Phase 2 to produce a confidently wrong number.

**R2 — the backtest's opponent model is too simple.** ADP-with-noise ignores positional runs and
roster-need effects, which are real. It will make drafts look more orderly than they are. This is
accepted for Phase 2; Phase 5 exists to improve it. The risk is that a baseline which exploits
orderly drafting is favored over one robust to chaos.

**R3 — historical projections have survivorship characteristics.** FantasyPros' archived
projections are what the API serves today, which may not be byte-identical to what was published
that preseason. Spot-checked as genuine (McCaffrey 2024), but not provable.

**R4 — the return-yards model is the one place we invent a projection.** Mitigated by validating
against a naive baseline, defaulting to the naive version, and labelling it on the artifact.

**R5 — schedule.** Full Phase 2 is large, and Phase 3a follows it before 2026-09-05. Mitigated by
sequencing draft-critical work first (milestone, baseline, VOR, tiers) and treating the backtest's
more exploratory outputs as the tail.

---

## 9. Constraints carried from Phases 0 and 1

Non-negotiable, and Phase 2 does not relax them:

- **Strict TDD.** Failing test first, run it, confirm the failure reason, then implement.
- **NO NETWORK IN ANY TEST.** Live pulls are operator actions. The repo holds a real `.env` with
  a live `FANTASYPROS_API_KEY`; any test touching an env-sourced Config field must control it.
- **Null is not zero, anywhere.** Absent stats, absent baselines and absent dispersion are null.
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking result.
- **The registry is append-only and read-only here.** Phase 2 assigns no `player_uid`.
- **Store stat lines, never fantasy points** at any source boundary.
- Never commit `.env` or any credential. Never `git add -A` / `git add .`.
- Do not write under `ffdraft/auth/` or `ffdraft/league/` — those stay skipped, not stubbed.
- Retention class for Phase 2 snapshots is `reference`.
- **Live-data invariant checks are a phase-exit requirement**, per the re-plan. Every real defect
  in Phases 0 and 1 was silent and passed a green test suite; this practice is what caught them.
