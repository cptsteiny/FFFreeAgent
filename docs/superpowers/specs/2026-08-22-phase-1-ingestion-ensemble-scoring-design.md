# Phase 1 — Ingestion, ensemble, and scoring

**Written:** 2026-08-22
**Status:** approved, pending implementation plan
**Parent spec:** `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` §5.1, §5.2, §8
**Depends on:** Phase 0 (complete for all non-Yahoo work; identity coverage 98.77%)

**Purpose (from the parent spec):** produce a correctly-priced projection for every player
under this league's rules. *Useful on its own — this alone is a better cheat sheet than most
people draft with.*

---

## 1. The league this is being priced for

Real settings, captured from Yahoo 2026-08-22. **League 512030, "All the Marbles", 12 teams,
head-to-head. Draft: Sat Sep 5, 6:00pm PDT.**

**Roster (9 starters + 6 bench + IR):**

```
QB, WR, WR, RB, TE, W/R/T, W/R/T, K, DEF, BN×6, IR
```

Note the shape: **one required RB and two W/R/T flex spots.** This is not a conventional
2RB/2WR/1FLEX roster, and it shifts positional scarcity — flex spots make RB/WR/TE
substitutable at the margin. That is a Phase 2 baseline/VOR concern, recorded here because
it is a property of the league, not of the phase.

**Scoring — full PPR with substantial non-default customization.** Lines that differ from
Yahoo's defaults are the ones most likely to be mis-assumed, so they are called out:

| Stat | This league | Yahoo default |
|---|---|---|
| Receptions | **1.0** | 0.5 |
| Interceptions | **−3** | −1 |
| Fumbles | **−1** | 0 |
| Fumbles Lost | **−2** | — |
| Return Yards | **20 yds/pt** | 0 |
| Offensive Fumble Return TD | **3** | 6 |
| DST Interception | **3** | 2 |
| DST Fumble Recovery | **4** | 2 |
| DST 4th Down Stops | **2** | 0 |
| DST Yards Allowed tiers | **6 / 4 / 1 / 0 / −1 / −3** | all 0 |
| DST Points Allowed 7–13 | **3** | 4 |
| DST Points Allowed 35+ | **−3** | −4 |

Standard lines: pass yds 25/pt, pass TD 4, rush/rec yds 10/pt, rush/rec TD 6, 2PT 2,
return TD 6, FG 3/3/3/4/5 by distance, missed FG −3/−2/−1 (0–19/20–29/30–39), PAT 1/−1,
DST sack 1, TD 6, safety 2, block 2, return TD 6, extra point returned 2,
points-allowed tiers 10/7/3/1/0/−1/−3.

**Fumbles stack.** `Fumbles −1` and `Fumbles Lost −2` both fire, so a lost fumble costs
**−3** and a retained fumble costs −1. Confirmed as intentional; encoded as written with a
comment in `league.toml` so it is not later "fixed" as a double-count bug.

### Yardage milestone bonuses — scored by this league, NOT modeled in Phase 1

```
Passing:   1 pt @ 200 yds,  2 @ 300,  3 @ 400
Rushing:   1 pt @  50 yds,  2 @ 100,  3 @ 150
Receiving: 1 pt @  50 yds,  2 @ 100,  3 @ 150
```

These are **per game**, and they cannot be derived from a season-total projection. A
projected 1,200 rushing yards says nothing about how many individual games cleared 100 —
that depends on per-game variance, not the season mean. Two players with identical season
totals can differ by several bonus points per week depending on how concentrated their
production is.

**Decision: Phase 1 scores the core stat vocabulary and does not model these.** The gap is
recorded explicitly rather than silently absorbed:

- The known bias direction is **systematic underrating of high-volume RB/WR** — the players
  most likely to clear 50/100/150 repeatedly — and of high-volume QBs at 300+.
- It is *not* random error; it does not average out across the board.
- Modeling it correctly needs per-game distributions, which is exactly what Phase 2's
  `distribution` module builds. Pulling that forward would mean guessing at variance
  assumptions before the backtest exists to validate them.
- FantasyPros does emit `rush_yds_100/200` and `pass_yds_300/400` fields, but they are
  single-source (never ensemblable) and their thresholds do not match this league's
  50/150 lines. Using them would trade an honest gap for a wrong number.

**Every cheat sheet Phase 1 produces must state that milestone bonuses are unmodeled.** A
projection that is quietly missing a scoring rule is worse than one that says so.

---

## 2. Architecture

Four stages, each independently testable, matching parent §5.1/§5.2:

```
projection adapters  →  canonical stat frame  →  ensemble  →  scoring  →  cheat sheet
    (per source)         (player_uid keyed)      (mean+sd)   (league.toml)    (CSV)
```

**The load-bearing seam is the adapter boundary.** Adapters emit *canonical* stat names;
nothing downstream ever sees a source's native vocabulary. This is what keeps
`rec_rec` vs `rec` and `rush_yds` vs `rush_yd` from leaking into the scoring engine.

Adapters reuse Phase 0's identity path unchanged: FantasyPros' `mflid` and Sleeper's
`player_id` already resolve to `player_uid` through the existing registry, so projections
join on the canonical key from the first row. No new identity work.

---

## 3. Canonical stat vocabulary

Core scoring stats only — the union of what this league actually scores and what sources
reliably emit:

**Offense**
```
pass_yds  pass_tds  pass_ints  pass_att  pass_cmp
rush_yds  rush_tds  rush_att
rec       rec_yds   rec_tds
fumbles   fumbles_lost   two_pt
ret_yds   ret_tds
```

**Kicking** — distance-tiered, because this league scores 3/3/3/4/5 by distance:
```
fg_0_19  fg_20_29  fg_30_39  fg_40_49  fg_50p
fg_miss_0_19  fg_miss_20_29  fg_miss_30_39
xp_made  xp_miss
```

**DST**
```
def_sacks  def_int  def_fr  def_td  def_safety  def_block
def_ret_td  def_pa  def_ya  def_4th_stop  def_xp_ret
```

Source-specific extras — Sleeper's reception-distance buckets and first downs,
FantasyPros' milestone fields and `scrimage_yards_*` — are **dropped at the adapter
boundary**. Adding one later is a vocabulary entry plus an adapter mapping, not a redesign.

**Null is not zero, anywhere.** A source that omits a stat emits null. A RB with no passing
attempts has null `pass_yds`, not 0. Scoring treats null as *no contribution*, which is
distinct from a source actively projecting zero. This rule is the same fail-closed instinct
as Phase 0's identity work: absence of data must never masquerade as data.

### Known vocabulary risks

- **Kicker distance tiers.** FantasyPros emits only `fg`/`fga`/`xpt` — aggregate, not
  tiered. This league needs tiers. Expect kicker projections to be either single-source or
  require allocating aggregate FGs across distance buckets. **Probe before building.**
- **DST yards-allowed tiers.** This league scores them 6/4/1/0/−1/−3; most sources do not
  project defensive yards allowed at all. Same expectation: single-source or modeled.
- Both are recorded as open risks in §7, not assumed away.

---

## 4. Ensemble

Per `(player_uid, stat)`: **unweighted mean over the sources that have it**, carrying
`stddev` and `source_count`.

**Missing is skipped, never zeroed.** A player projected by 2 of 4 sources gets the mean of
those 2. This is the decision that determines whether deep sleepers are draftable — treating
absence as a zero projection would bury exactly the players where a late-round edge lives.

**No trimming.** The parent spec calls for "weighted mean + trimmed/robust mean", but
trimming needs enough sources to have something to trim. At n=2–4, dropping the high and low
discards half the data. Revisit if source count grows.

**No weights yet.** The parent spec is explicit that source weights get *fit* by Phase 2's
backtest. Inventing them now would bake unvalidated guesses into every downstream number and
would prejudge the very question ("does the ensemble beat the best single source?", open
question #3) the backtest exists to answer.

**`source_count` travels with every projection through to the cheat sheet**, so a
one-source player is visibly thinner rather than silently equal to a four-source consensus.

`stddev` is the cross-source dispersion the parent spec §2.5 calls "a usable uncertainty
signal", and it is what Phase 2's `distribution` module consumes. It is the reason
aggregation must retain spread rather than collapsing to a point estimate.

---

## 5. Scoring

`league.toml` holds the scoring vector: canonical stat → points per unit, plus the tiered
tables (FG distance, DST points-allowed, DST yards-allowed) that are not simple
multipliers.

Applying it is a dot product over the ensembled stat line, with tiered stats resolved
through their tables.

**Written by hand from the captured Yahoo settings**, since Yahoo API access is still
blocked (parent §8, `DEFERRED.md` §1). This is a *transcription of real settings*, not a
guess — but it is unverified against the API, so:

- `league.toml` carries a header comment recording its provenance (Yahoo settings page,
  captured 2026-08-22) and that it has not been machine-verified.
- When Phase 0 Task 15 lands, it generates `league.generated.toml` and the two are
  **diffed, not overwritten** — the parent spec already defines this mechanism, and
  `.gitignore` already treats the generated file as a transient artifact.
- Any discrepancy found at that point is a finding to report, since it would mean every
  projection priced before it was subtly wrong.

**Golden-file tests** pin known stat line + known rules → known point total, parameterized
on the config so swapping in machine-verified settings does not rewrite the suite. Cases
must include the customizations most likely to be got wrong: full-PPR receptions, −3
interceptions, stacking fumble penalties, return yards, and the DST tier tables.

---

## 6. Draft-relevant denominator

Phase 0 measured coverage with `draft_relevant_ids(n=300)`, a generous default chosen before
the real roster was known. The parent spec defines draft-relevant literally as
`teams × roster_size`, plus every K and DST.

With the real settings: **12 teams × 15 roster spots (9 starters + 6 bench; IR excluded) = 180.**

Re-measured at the faithful denominator:

| n | relevant | resolved | blocking | coverage |
|---|---|---|---|---|
| 300 (Phase 0 default) | 326 | 322 | 4 | **98.77%** |
| **180 (spec-literal)** | **241** | **237** | **4** | **98.34%** |

**The same 4 players miss either way.** The percentage falls only because the denominator
shrinks while K and DST (66 players, included regardless of ADP) stay fixed — so they make up
a larger share of a smaller pool. Both numbers are honest; **98.34% is the one faithful to
the spec's definition**, and it still clears the ≥98% exit criterion, by a thinner margin.

Position mix at n=180: RB 73, WR 64, K 34, DST 32, TE 22, QB 16.

**Decision: adopt n=180 as the default**, derived from `league.toml` rather than hardcoded,
so the denominator follows the league. The Phase 0 exit-criterion record keeps both figures.

---

## 7. Exit criteria, and the honest risks

Parent spec Phase 1 exit criteria:

1. At least 4 independent projection sources ingesting successfully.
2. Every player has a point projection under league scoring plus a dispersion measure.
3. Golden-file scoring tests pass.

**Risk 1 — the fourth source.** Verified live: FantasyPros (600 players, full stat lines,
premium tier) and Sleeper (355+/position, full stat lines) both work today. The parent spec
names ESPN and Yahoo as the other two. **Yahoo is blocked**, so criterion 1 requires ESPN's
`kona_player_info` to yield stat-line *projections* — not merely the player universe Phase 0
already pulls — or a substitute source. **This is probed first, before anything is built on
the assumption**, the same way Phase 0's season probe ran before any pull. If ESPN does not
yield projections, the choice (substitute a source, or ship at 3 and record it) goes to the
user rather than being decided silently.

**Risk 2 — kicker and DST vocabulary.** This league scores FG distance tiers and DST
yards-allowed tiers; sources may project neither. Probed alongside Risk 1. A position that
cannot be ensembled is a finding to report, not a gap to paper over — K and DST are 66 of
the 241 draft-relevant players.

**Risk 3 — milestone bonuses unmodeled** (§1). Known, quantified in direction, deferred to
Phase 2 with the reason recorded.

**Not a risk:** identity. Phase 0's registry resolves both confirmed sources on native ids
already.

---

## 8. Constraints carried from Phase 0

These are project-wide and non-negotiable; Phase 1 does not get to relax them.

- **Strict TDD.** Failing test first, run it, confirm the failure reason, then implement.
- **NO NETWORK IN ANY TEST.** Live pulls are operator actions. The repo holds a real `.env`
  with a live `FANTASYPROS_API_KEY`; any test touching an env-sourced Config field must
  control it.
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking
  result (parent §6). A source that returns nothing must not be indistinguishable from a
  source that returns zeros.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`.**
- **The registry is append-only.** Phase 1 reads identities; it must not assign or reassign
  any `player_uid`.
- Retention: projection data is `reference` class, same as player universes.
- Python 3.12 via uv, Windows-native. `uv` is not on the default PATH.
- Do not write under `ffdraft/auth/` or `ffdraft/league/` — Tasks 12–15 stay skipped, not
  stubbed.
