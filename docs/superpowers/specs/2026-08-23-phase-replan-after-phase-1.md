# Re-plan after Phases 0 and 1

**Written:** 2026-08-23
**Status:** proposal, pending decision
**Parent spec:** `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` §8
**Trigger:** Phases 0 and 1 are complete (464 tests). The evidence they produced was not
available when the phasing was written.

**Draft day is Sat 2026-09-05 — 13 days out.** That is the dominant planning constraint and
it drives every recommendation below.

---

## 1. Recommendation in one paragraph

**Do not restructure the phases, and do not add an interim phase.** The phase boundaries have
held up well. Make four targeted changes: fold milestone bonuses into Phase 2 as an explicit
deliverable of the `distribution` module (they are the same computation); split Phase 3 along
the Yahoo dependency so a blocked credential cannot cost you draft day; accept the remaining
scoring gaps with a written trigger for revisiting; and make live-data invariant checking a
standing phase-exit requirement, because that practice — not the test suite — caught every
real defect in both phases.

---

## 2. The complete scoring-gap inventory

Derived mechanically: every stat `league.toml` scores, checked against what the ensemble
actually holds. **Nine scored stats have zero data**, plus one rule that is not a stat at all.

| # | Gap | Points at stake | Spread across players | Draft impact |
|---|---|---|---|---|
| G1 | **Milestone bonuses** (per-game yardage) | 19–25 for elite RB/WR/QB | **High — differentiates** | **HIGH** |
| G2 | **`ret_yds`** (20 yds/pt; Yahoo default 0) | est. 40–60 for a true returner | Unknown, concentrated | **MEDIUM — unresearched** |
| G3 | **Under-40 FG tiers** (`fg_0_19/20_29/30_39` + 3 miss tiers) | ~50 per kicker | **Only 16** | LOW |
| G4 | **DST points allowed** (`def_pa`) | ≤17 swing | ≤17 | LOW–MEDIUM |
| G5 | `def_4th_stop`, `def_xp_ret` | ~2 each, rare | Negligible | NEGLIGIBLE |

### The insight that should drive sequencing

**Point magnitude is not draft impact, and ranking the gaps by size gets the priority
backwards.**

- **G3 is the largest single error (~50 pts) and nearly the lowest priority.** It shifts every
  kicker by roughly the same amount — the spread between the best and worst kicker is only 16
  points. You draft one kicker, in the last round, from a pool that is nearly interchangeable.
  Fixing it changes *whether* kickers appear on the board, not *which* kicker you take.
- **G1 is smaller per player (19–25 pts) and by far the highest priority.** It lands on the
  players you spend your first five picks on, and it differentiates between them — Bijan +25.0
  vs a replacement RB near zero. It reorders the part of the board where your draft is decided.

G4 sits in between: a ≤17-point swing is small absolutely, but DST spread from best to 12th is
only 24.8 points, so it could meaningfully reorder that position. Still a last-round pick.

### G2 is new and genuinely unknown

`ret_yds` was not on the previously-recorded gap list. It is scored at 0.05/yd — a real league
customization, since Yahoo's default is 0 — and **no source projects it.** FantasyPros emits
`ret_tds` but not `ret_yds`; Sleeper emits neither. A dedicated NFL returner accumulates
roughly 800–1,200 return yards, which is 40–60 points, or a full round of draft value. But the
effect is concentrated on a handful of players who both return kicks and matter in fantasy, and
we have not established who those are. **This needs a bounded research spike, not a guess.**

---

## 3. Where each gap belongs

The gaps split cleanly into two classes that want different treatment.

### Class A — needs a model, not a data source (G1)

Milestone bonuses cannot be fixed by finding a better feed. They are per-game thresholds and a
season total cannot express them: two players with identical projected yardage differ in bonus
points according to how concentrated their production is.

**This is exactly what Phase 2's `distribution` module computes.** The current Phase 2 plan
builds `distribution` for uncertainty and never mentions milestone bonuses. That is the gap in
the plan, and it is a one-line change to close: make milestone bonuses an explicit consumer and
an exit criterion of that module.

> **SUPERSEDED 2026-08-23, same day, by measurement.** The claim above — that milestone bonuses
> need `distribution` because they are "the same computation" — is **wrong**, and the Phase 2
> design does not follow it. Fitting realized bonuses against season totals on 2023–24 nflverse
> weekly data gives **r = 0.97 with a residual SD of 1.41 bonus points**. Season total predicts
> the bonus directly; no per-game distribution is required. Phase 2 therefore models milestone
> bonuses with an empirical regression, and builds `distribution` for **uncertainty only**.
>
> This also weakens one argument in §3 below ("no interim phase" partly because bonuses need
> `distribution` machinery). That conclusion still holds on its other grounds — the remaining
> gaps are small, concentrated on last-round positions, and 13 days is not enough to justify a
> new phase boundary — but the dependency argument no longer applies.
>
> The concentration effect the section describes is **real but second-order**: at equal rushing
> yardage, Kyren Williams realized 19 bonus points where Derrick Henry realized 15. That is a
> 4-point difference against a ~20-point effect, which is why the regression captures most of it.

**A measurement that de-risks this considerably:** I estimated the bonuses under per-game
coefficients of variation from 0.40 to 0.70. Magnitude moved (Lamar Jackson 16.6 → 21.8) but
**ordering barely did — 17 of the top 20 players were the same at both extremes.** So Phase 2
does not need a precisely calibrated variance model to capture most of the value. A simple
per-game distribution, validated against the backtest it is already building, gets you most of
the way. This meaningfully lowers the risk of pulling milestone bonuses forward.

### Class B — needs data we do not have (G2, G3, G4, G5)

All ingestion problems: no source projects the stat. More or different sources could fix them;
modeling cannot, without inventing numbers.

**Recommendation: accept G3, G4 and G5 as-is.** They are already declared per row on the cheat
sheet. All three affect only K and DST — last-round picks from shallow, interchangeable pools.
The cost of fixing them is a new data source; the benefit is better ordering within positions
where ordering barely matters.

**Recommendation: research G2 in Phase 2.** It is the only Class B gap that touches skill
positions, and its magnitude is unknown rather than known-small. Bounded question: which
draft-relevant players return kicks, do any sources project return yardage, and is the
resulting point swing large enough to matter?

### Explicit trigger for revisiting

Revisit G3/G4 only if one of these becomes true, rather than on a schedule:

1. A source that projects FG-by-distance or DST points-allowed is added for another reason.
2. The league changes roster requirements such that K or DST becomes a multi-slot position.
3. Phase 2's VOR shows K or DST spread is larger than the raw-points spread suggests.

---

## 4. Phase 3 is the real risk, and it should be split

**This is the most important structural change in this document, and it has nothing to do with
scoring.**

Phase 3 (live draft) assumes the Yahoo API for pick sync. **Yahoo has been blocked since
Phase 0 and remains blocked 13 days before your draft.** The current phasing treats Yahoo sync
as the backbone of Phase 3, with offline mode as one implementation bullet. That is backwards
given the evidence: the blocked dependency should be the optional half, not the foundation.

**Split Phase 3 along the dependency:**

- **Phase 3a — draft-day tool, no Yahoo required.** Manual pick entry, board state, survival
  curves fit from the ADP we now have from two sources, VONA, roster marginal value, dashboard,
  offline mode from a morning-of snapshot. **Every one of these works without a Yahoo
  credential.** This is a genuinely usable draft-day tool on its own: you type in picks as they
  happen, which is entirely tractable for a 12-team draft.
- **Phase 3b — Yahoo live sync.** The poller, token bucket, pick-event diffing and
  reconciliation. Slots in unchanged if the credential lands; costs you nothing if it does not.

This converts Yahoo from a single point of failure into an enhancement. Given the date, I would
sequence Phase 2 → Phase 3a and treat 3b as opportunistic.

---

## 5. What Phase 0/1 experience says about how to work

### Every real defect was silent

Not one bug in either phase announced itself. The complete list: `as_of` misalignment that made
the ensemble single-source; the ensemble never wired to the CLI; FantasyPros `adp = 0` sorting
undrafted players ahead of the first overall pick; FantasyPros `def_pa_*` fields present but
uniformly zero; Sleeper's `999` undrafted sentinel; ESPN season-total rows carrying a foreign
`seasonId`; ESPN's wrong endpoint returning 39 MB with no stats at all.

Every one produced a plausible-looking result and a clean exit. **The test suite caught none of
them** — 445 tests were green while the ensemble was silently single-source.

What caught them was asserting invariants against live data: *is there exactly one `as_of`? do
any stored ADPs equal zero? does the sorted pool start with the best player?*

**Recommendation: make this a phase-exit requirement, not a habit.** Each remaining phase
should state its live-data invariants and check them on real data before declaring done. This
costs little and has the best defect-per-effort ratio of anything done so far.

### External validation earns its keep

Comparing the board against a 102-expert consensus took one API call and produced the single
most reassuring artifact of Phase 1: **within-position correlation of 0.96–0.99**, which is
strong evidence the stat mapping is right. It also explained the QB/DST distortion as a
methodology difference rather than a bug.

**Recommendation: repeat this after Phase 2.** A VOR board should correlate *better* with
expert consensus than the raw-points board did, because experts implicitly price scarcity. If
it correlates worse, the baseline choice is wrong. That is a cheap, high-signal check on the
most judgment-heavy code in the project.

### Phase 2's open question just got more important

The parent spec asks whether the ensemble actually beats the best single source. With **three**
sources rather than the planned four, the ensemble has less to work with and that question is
sharper, not softer. It should stay a named Phase 2 exit criterion with a real answer.

### The 4-source criterion should be formally retired or re-aimed

Phase 1's exit criterion asked for four projection sources; we shipped three and said so.
Yahoo — the intended fourth — is blocked and would in any case be a projection source of
unremarkable quality. The remaining candidates were researched and are unattractive:
`ffanalytics` (R) has rotted, Fantasy Nerds pricing was never retrievable.

Given the 0.97 within-position correlation already achieved, **a fourth projection source is
low value.** Either formally accept three, or re-aim the criterion at a source that closes a
real gap (FG-by-distance or DST points-allowed) rather than adding a fourth opinion on stats we
already triangulate well.

---

## 6. Concrete changes to the parent spec

| Change | Where | Why |
|---|---|---|
| ~~Milestone bonuses become an explicit `distribution` deliverable~~ **Milestone bonuses become an explicit deliverable, modeled by empirical regression** (see the superseded note in §3) | Phase 2 | Highest-impact gap; r=0.97 from season totals, so `distribution` is not required |
| Add `ret_yds` research spike | Phase 2 research | Unknown magnitude, touches skill positions |
| Split Phase 3 into 3a (no Yahoo) and 3b (Yahoo sync) | Phase 3 | Blocked dependency must not gate draft day |
| Add live-data invariant checks as a phase-exit requirement | §7 Testing / all phases | Caught every real defect; tests caught none |
| Add expert-consensus correlation check after VOR | Phase 2 exit | Cheap, high-signal validation of baselines |
| Retire or re-aim the 4-source criterion | Phase 1 exit / §8 | Three accepted; a 4th opinion is low value |
| Record G3/G4/G5 as accepted with an explicit revisit trigger | §8 or DEFERRED | Prevents silent re-litigation |

**Not recommended:** a new interim phase. Milestone bonuses need Phase 2's `distribution`
machinery, so a standalone scoring phase would either duplicate that work or block on it. The
remaining gaps are individually small and concentrated on last-round positions. With 13 days to
draft, adding a phase boundary adds ceremony without changing what gets built.

---

## 7. Suggested sequence from here

1. **Phase 2**, with milestone bonuses folded in and the `ret_yds` spike scoped. This is what
   makes the board usable — the QB and DST distortions found in Phase 1 are precisely the
   problem VOR exists to solve, so this is confirmed necessary rather than speculative.
2. **Phase 3a**, the Yahoo-independent draft-day tool.
3. **Phase 3b** if and only if the Yahoo credential lands.
4. Phases 4–6 unchanged; none has a draft-day dependency.

If time runs short before Sep 5, the honest fallback is Phase 2's board plus manual entry —
which is already better than most drafters bring to the table, and is exactly what the parent
spec claimed for Phase 1 on its own.
