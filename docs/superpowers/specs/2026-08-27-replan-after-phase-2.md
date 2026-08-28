# Re-plan after Phase 2

**Written:** 2026-08-27
**Status:** proposal, pending decision
**Parent spec:** `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` §8
**Supersedes on specific points:** `docs/superpowers/specs/2026-08-23-phase-replan-after-phase-1.md`
**Trigger:** Phase 2 is complete (690 tests). It produced measurements — and two negative
results — that were not available when the phasing or the previous replan were written.

> **DRAFT DAY IS SAT 2026-09-05 — 9 DAYS OUT.** The previous replan was written at 13 days and
> recommended Phase 2 → Phase 3a. Phase 2 is now done. Everything below is written against the
> 9-day constraint: what must ship, what can slip, and what should not be started.

---

## 1. Recommendation in one paragraph

**Go straight to Phase 3a and cut its scope to what fits in 9 days.** Phase 2 landed its whole
deliverable and answered both open questions, so nothing is owed. Three things changed that
Phase 3a's design depends on: `survival` needs an ADP **standard deviation** that no currently
ingested source provides (fixable in about an hour — FFCalculator has it, verified live); the
ensemble **lost** to a single source, which changes what the board should be built from; and
the DEF/DST key seam recurred for a fourth time, which is now a structural problem worth one
prophylactic fix before Phase 3 adds more consumers. None of these is large. All three are
cheaper to handle now than mid-build on draft week.

---

## 2. What Phase 2 changed that later phases assume

### 2.1 `survival` has no standard deviation to fit — but the fix is an hour

**This is the most concrete planning gap, and it is in the critical path.**

Parent spec §3.3 specifies `survival` as *"P(available at pick k) from ADP mean + stddev,
logistic CDF"*, and Phase 3's research list says *"validate survival-curve fit against real ADP
stddev data."* **Neither ingested ADP source carries a stddev.** Measured — both FantasyPros
and Sleeper emit a bare point `adp` column and nothing else.

A two-source spread can stand in, and the sources do disagree enough to be informative (326
players in both; median |Δ| 9.1 picks, p90 67.5, max 316.7). But two points is not a
distribution, and a logistic CDF fitted to it would be a shape asserted rather than measured.

**FFCalculator closes this properly and is already in the parent spec's own source inventory**
(Appendix A: *"Real-draft ADP **with standard deviation** — required input for survival
curves"*). It was never ingested. **Verified live on 2026-08-27:**

```
GET https://fantasyfootballcalculator.com/api/v1/adp/ppr?teams=12&year=2026
HTTP 200, 267 players
fields: adp, adp_formatted, bye, high, low, name, player_id, position, stdev, team, times_drafted
  Jahmyr Gibbs    adp 1.5  stdev 0.7
  Bijan Robinson  adp 2.2  stdev 0.6
  Puka Nacua      adp 3.1  stdev 0.8
```

Free, no auth, commercial use permitted, attribution requested. It carries `stdev`, `high`,
`low` **and `times_drafted`** (the sample size behind each row) — and it is drawn from *real
drafts*, which is the right substrate for a survival curve, rather than an expert consensus.

**Recommendation: add an FFCalculator ADP adapter as the first task of Phase 3a.** It is one
adapter against a working, unauthenticated JSON endpoint, following the five existing adapter
patterns. Doing it first means `survival` is designed against real data instead of a proxy.

> Do not let this become a research spike. The endpoint is verified, the fields are known, and
> the only open question is identity resolution against `player_id`/`name`, which is exactly
> what the Phase 0 resolver exists for.

### 2.2 The ensemble lost — decide what the draft-day board is built from

Exit criterion 3 is answered, and the answer is negative: on the balanced panel the
equal-weight ensemble scores **1948.85** against **Sleeper alone at 2119.36** — a 170-point
deficit, corroborated independently by projection MAE (Sleeper 184.60, ensemble 188.79, i.e.
the ensemble sits *between* the best source and the worse two — the dilution signature).

**By user ruling the equal-weight ensemble ships anyway**, with the measurement recorded in
`league.toml`. A weighted ensemble was investigated and converges on Sleeper-alone *from below*
without overtaking it, so it was not built.

**Phase 3a implication:** none of this needs revisiting before the draft. But Phase 3a is where
`--source` selection would live if it is ever wanted, and the decision is now cheap because the
measurement exists. **Recommendation: do not act on this before draft day.** Re-assess when a
new source with historical projections is added, or when 2026 actuals land — both already
recorded as triggers in `league.toml`.

### 2.3 λ shipped disabled, and the spec's stated theory is contradicted

Design §5.6 predicts `lambda_early` **negative** (protect foundation picks) and `lambda_late`
positive. **Measured, every negative-early point is actively harmful:** λ=0 → 1909.75,
`-1:1` → 1041.97, `-2:2` → 786.01. The only grid point that beat λ=0 was the *sign-inverted*
`0.5:-0.5`, and even that carried a mean fold margin of +3.70 against roster spreads of
234–441, with the per-season optimum flipping. It ships disabled.

**Implication for Phase 5** (Monte Carlo draft simulation), which is the phase most likely to
reintroduce a risk-posture parameter: **the sign convention in §5.6 is not supported by this
league's data.** Anything built on it should re-measure rather than inherit the assumption. The
useful finding is not "λ is useless" but "on four seasons, a round-dependent risk tilt could not
be shown to help, and the direction the spec predicted is the worse one."

### 2.4 The DEF/DST seam recurred four times — fix the class before Phase 3

Four separate defects this project shipped were **the same defect**: a roster/position key
crossing a module boundary unnormalized.

| # | Where | Symptom |
|---|---|---|
| 1 | `draft_sim` bench slots (`BN`) | 40% of every roster silently unscoreable |
| 2 | `draft_sim` / `league.toml` `DEF` | all 32 defenses undraftable; raised at pick 169 of 180 |
| 3 | `roster_score` `DEF` | a drafted defense would have scored 0 all season |
| 4 | `types.starter_slots` `DEF` | DST replacement level was the **best** defense; 31 of 32 negative |

Each was fixed individually. The class was never closed. `league.toml` says `DEF`;
`normalize_position` maps it to the canonical `DST`; every consumer must remember to normalize,
and the fourth one did not — for months, invisibly, until a whole-branch review went looking.

**Recommendation: normalize `r.roster` once, inside `ScoringRules`, before Phase 3a starts.**
`scoring/rules.py` was frozen for Phase 2, which is why fix #4 landed in `starter_slots`
instead. Phase 3 adds `roster` marginal-value logic — a fifth consumer of exactly this dict —
so this is the last cheap moment to close it. Estimated cost: one change plus a test, well under
an hour. `types.NON_POSITION_SLOTS` (added in Phase 2) already names the `FLEX`/`BN` exception
the normalization must respect.

---

## 3. Phase 3a scope at 9 days

The previous replan's split — **3a (no Yahoo) / 3b (Yahoo sync)** — was correct and is
reaffirmed. Yahoo is still blocked. Nothing below needs it.

At 9 days, Phase 3a's parent-spec deliverable list does not all fit. Ordered by
value-per-day, with the cut line stated explicitly:

**Must ship (the draft is unusable without these):**

1. **FFCalculator ADP adapter** (§2.1) — unblocks `survival` and is the input everything else
   in 3a consumes. Half a day.
2. **`ScoringRules` roster normalization** (§2.4) — one hour, prevents a fifth instance in code
   written this week.
3. **Manual pick entry + board state.** The draft-day loop. Without this there is no tool.
4. **`survival`** — P(available at pick k) from the now-real ADP mean and stddev.
5. **`roster` marginal value + VONA** — the recommendation itself. This is the phase's point.

**Should ship if the above lands with room:**

6. **Tier-cliff surfacing** in the recommendation. Phase 2 already computes tiers and enforces
   contiguity; this is presentation, not new machinery.
7. **Offline mode from a morning-of snapshot.** Cheap insurance, and the snapshot layer already
   exists.

**Cut unless everything above is done and verified:**

8. **FastAPI + SSE dashboard.** The most time and the least differentiated value at 9 days — a
   CLI that prints the ranked recommendation after each entered pick delivers the same decision
   support. The parent spec's sub-1s render budget is a dashboard requirement, not a decision
   quality one.
9. **Live survival re-fitting** (the per-position bias term). Genuinely valuable — §2.3 of the
   parent spec calls it higher-value than a better point estimate — but it is the most
   speculative thing in 3a and the hardest to validate before Saturday. A static curve from real
   ADP stddev is a solid v1.
10. **Replay test harness**, and the *"3 Sleeper mock drafts + 1 Yahoo mock"* exit criterion.
    The Yahoo half is blocked regardless. **Recommendation: re-aim this criterion at what is
    reachable** — one full dry run against the real 2026 board with manually entered picks,
    which exercises the same path.

**Do not start:** Phases 4–6. None has a draft-day dependency and each is a genuine phase of
work. Phase 4 (MCP) in particular is tempting because it is small, but it adds a second
interface to a tool whose first interface will not be finished.

---

## 4. Practices that earned their keep, and should be phase-exit requirements

The previous replan made live-data invariant checking a standing requirement. **Phase 2
confirms that and adds three more.** All four are cheap and each caught something real.

### 4.1 Live-data invariants (already required — keep)

Phase 2 stated four and checked them on the real DB: every projected player priced (703/703),
tier counts in `[3,8]` and contiguous (0 violations across 6 positions), no null `adjusted_vor`
where dispersion exists (0 of 553), backtest reproducible under seed (96/96, delta 0.0).

### 4.2 Mutation-test every guard — NEW

A guard that cannot fail is worse than none: it reads as a check and is decoration. Phase 2
shipped one guard *algebraically incapable* of failing (0 losses in 300 trials), and the final
review found **six more** unpinned behaviors that all passed a green suite.

**Requirement: for each guard, break the thing it protects and confirm a test fails.** Phase 2's
final tally was 17 planted mutants, 17 caught. Every fix in the review round was verified this
way, and two of them exposed *tests whose fixtures could not express the failure they named*.

### 4.3 Verify the load-bearing claim on running code, not just tests — NEW

**Every significant defect this project has shipped passed a green test suite** — thirteen now,
across three phases. Not one was found by the suite. Each needed real data or an independent
probe.

The specific trap, seen repeatedly: **a fixture that cannot express the failure**. The
single-season fixture that hid a cross-season merge; evenly-spaced synthetic VOR that could not
produce overlapping GMM components; a `starter_slots` test asserting `sum(slots.values())`,
which a wrong *key* leaves unchanged; an ordering test seeding no priced rows, so every VOR was
null and it could not tell two orderings apart.

**Requirement: when a subagent or a reviewer reports a result, reproduce the load-bearing claim
independently before accepting it.** In this phase that caught an over-generalized cache proof
(byte-identical on 2022 only because those rows had no ties), and it confirmed a Critical
finding that reopened a shipped decision.

### 4.4 Check that the artifact does not refute itself — NEW

Phase 2's cheat sheet printed a `points` column that disagreed with the `vor` beside it on
**174 of 180 rows**, worst by 100 points, because the two came from different quantities. The
ranking was correct; the printed number contradicted it. Separately, a declaration read
*"milestone bonuses not modeled"* on every row of a board that models them.

**Requirement: for any artifact a human acts on, state one internal consistency check and run
it.** Here it was arithmetic — within a position, `points − vor` is the replacement level and
must be constant. It took one query and would have caught both defects immediately. A wrong
number a user can check against another number on the same page is worse than a missing one,
because it discredits the parts that are right.

---

## 5. Concrete changes to the parent spec

| # | Change | Where | Why |
|---|---|---|---|
| 1 | **Add FFCalculator as an ingested ADP source**, first task of Phase 3a | §8 Phase 3, Appendix A | `survival` is specified on ADP stddev that no ingested source has; FFCalculator has it, verified live |
| 2 | **Normalize `r.roster` inside `ScoringRules`** before Phase 3a | §5 / Phase 3 | Same key seam has caused 4 defects; Phase 3 adds a 5th consumer |
| 3 | **Split Phase 3 into 3a / 3b** | §8 Phase 3 | Reaffirmed from the Phase 1 replan; Yahoo still blocked at 9 days |
| 4 | **Re-aim Phase 3's mock-draft exit criterion** | §8 Phase 3 | *"1 Yahoo mock"* is unreachable; one full dry run on the real board exercises the same path |
| 5 | **Record that §5.6's λ sign convention is contradicted by measurement** | §5.6 | Prevents Phase 5 inheriting a disproven assumption |
| 6 | **Mark open question #3 (ensemble vs single source) RESOLVED — negative** | §9 | Answered with the draft-outcome metric; ensemble loses to Sleeper by 170.51 |
| 7 | **Add mutation-testing, independent verification, and artifact self-consistency as phase-exit requirements** | §7 Testing | Each caught real defects in Phase 2; the suite caught none of them |
| 8 | **Note G3/G4 stay closed, and why the check could not have reopened them** | §8 / DEFERRED §9.4 | VOR subtracts a per-position constant, so within-position spread cannot change — the criterion as written was arithmetically incapable of reopening them |

---

## 6. Suggested sequence from here

1. **`ScoringRules` roster normalization** (~1 hour). Do it first: it is the cheapest item and
   every subsequent line of Phase 3 code inherits the fix.
2. **FFCalculator ADP adapter** (~half a day). Unblocks everything else in 3a.
3. **Phase 3a**, scoped to §3's *must ship* list, in that order.
4. **Dry run on the real board** — the re-aimed exit criterion — no later than **Thu 2026-09-03**,
   leaving two days of slack before Saturday.
5. **Phase 3b** if and only if the Yahoo credential lands. It has not moved in three phases;
   plan as though it will not.
6. **Phases 4–6** after the draft.

**The honest fallback, stated plainly:** if Phase 3a slips, the shipped Phase 2 board plus a
spreadsheet is already a better draft aid than most people bring. That fallback exists today —
`board.csv`, 180 players, ranked by VOR, every omission declared per row. Nothing in the next
9 days should put it at risk, which is the main argument for doing the two small structural
fixes first and cutting the dashboard rather than the recommendation engine.
