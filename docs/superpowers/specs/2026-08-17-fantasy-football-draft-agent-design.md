# Fantasy Football Draft Agent — Design Spec

**Date:** 2026-08-17
**Status:** Approved design, not yet implemented
**Scope:** Draft-time decision support for a Yahoo snake redraft league, with a designed path to in-season management.

---

## 1. Goals

Build an agent that helps run a fantasy football team from draft through the season, starting with the draft.

At draft time the system must:

1. Aggregate player stat projections from multiple reputable sources.
2. Price every player under **this league's exact scoring rules**, and reprice instantly when those rules change.
3. Track the live draft board — who is gone, who took them, at what pick.
4. Recommend not just the best player available, but **the best player for this roster at this moment**, accounting for positional scarcity, the shape of the rest of the draft, and what is likely to survive to the next pick.

### Non-goals (v1)

- Automating the submission of draft picks. Decided against; see §3.1.
- Auction, keeper, or dynasty valuation. League is snake redraft; these are explicitly out of scope.
- Championship-probability optimization via full season simulation. Deferred; see §3.3.
- DFS, betting, or best-ball formats.

---

## 2. Research findings that shape this design

These are the findings that drove the decisions in §3. They are recorded here because several are counterintuitive, and the design will look wrong to a future reader who does not have them.

### 2.1 Yahoo's API can watch a draft but cannot pick in one

- **Reads are officially supported and live.** `/league/{league_key}/draftresults` returns an empty list before a draft and, per the documentation, "if called during the draft ... includes the players that have been drafted thus far." League scoring, roster slots, and stat modifiers come from `settings()` and `stat_categories()`.
- **Writes exist, but not for drafting.** Yahoo documents `PUT` on the roster resource (lineup changes) and `POST` on the transactions collection (add/drop, waiver claims with FAAB). Every mature wrapper library exposes `add_player`, `drop_player`, `claim_player`, `change_positions` — and none exposes a draft method. There is no draft-pick write endpoint.
- **Submitting a pick is only reachable from the browser.** Commercial tools do this today: the FantasyPros browser extension "allows you to make your picks without leaving the draft room," and DraftKick Live and Draft Caddie auto-sync Yahoo draft rooms. They operate inside the user's already-authenticated session and drive the draft room's own UI.
- **Constraints:** Yahoo's API terms prohibit reverse-engineering the API and permit throttling for excessive use. Other projects operate against a ~1000 req/hr app-level figure; some report tighter. Draft order is not exposed until roughly 30 minutes before the draft.

### 2.2 Projection quality dominates draft-algorithm sophistication

A dynamic-programming analysis that solved the draft properly found the optimal policy beat naive "best projected player available" by roughly **5 points per game**, while randomly-valid drafting was about twice as bad as autodraft. The author's conclusion is that draft strategy matters far less than commonly assumed relative to projection quality.

**Design consequence:** spend effort on the ensemble and the replacement baseline, not on an exotic optimizer.

### 2.3 The exploitable edge is behavioral, not mathematical

A study of 1,350 real Sleeper leagues (12,590 teams) found:

- Teams **herd** on the immediately preceding picks, especially QB early and K/DST throughout.
- The most common roster shapes — the ones matching conventional wisdom — **underperformed** fringe builds that pushed RB/WR and de-prioritized K/DST.
- Value decay differs sharply by position: RB/WR/TE show sharp initial drops, QB and K decay closer to linearly.

**Design consequence:** live positional-run detection and adaptive survival curves are a higher-value feature than a marginally better point estimate.

### 2.4 Replacement baseline choice is where VOR's power lives

Common baselines are worst-starter, man-games (accounts for missed games), and draft-position cutoff. The baseline is format- and scoring-specific. Getting it wrong makes every downstream number precise nonsense.

**Design consequence:** baseline is a pluggable, swappable strategy, defaulting to man-games, and is a first-class thing to backtest.

### 2.5 Cross-source disagreement is a usable uncertainty signal

Fantasy Football Analytics quantifies uncertainty as the variance in projected points across sources combined with variance in expert consensus rankings. Recommended application is position-in-draft dependent: low-uncertainty/high-VOR early, high-variance ceiling swings late.

**Design consequence:** the ensemble must retain dispersion, not just the central estimate.

---

## 3. Decisions

### 3.1 Automation posture: watch and recommend, human clicks

The agent polls Yahoo's official `draftresults` endpoint for live picks and surfaces ranked recommendations. The user makes the selection in Yahoo's draft room.

**Rationale:** stays entirely within sanctioned API use, has no ToS gray area, has nothing fragile to break on draft night, and is the safest fallback for every other option. A browser-side one-click-pick layer (extension or Playwright/CDP against a logged-in Chrome) is a strictly optional later add-on that does not change the recommendation engine.

### 3.2 Store stat lines, never fantasy points

Sources publish points under their own default scoring, which is not comparable across sources and not correct for this league. The system ingests **raw projected stat lines** (carries, targets, yards, TDs, receptions, and so on) and applies this league's scoring vector itself.

**This is the load-bearing decision of the whole design.** It is what makes every source comparable, makes "modify and update league scoring" a config change rather than a rebuild, and makes cross-source disagreement a real uncertainty signal instead of an artifact of differing scoring assumptions.

### 3.3 Valuation ladder: build A properly, design for B, treat C as offline

- **A — Deterministic VONA engine.** Ensemble → VOR against a calibrated baseline → survival curves from ADP → VONA weighted by roster need. Explainable in one sentence per recommendation, recomputes in well under 100 ms.
- **B — Monte Carlo draft simulation.** Simulate the remaining draft thousands of times; opponents sample from their survival curves modulated by positional need; score each candidate by the distribution of final rosters. Must land in ~1–2 s to be usable on a 60-second clock.
- **C — Championship-probability objective.** Full season simulation with correlated outcomes, optimizing P(win league).

**Decision:** implement A end-to-end and make it genuinely good. Structure the code so B drops in against the same survival curves and value model without a rewrite. B is not required for a usable draft tool. C is an offline strategy study (run in the offseason to answer questions like "does Zero-RB work in *this* league"), not a draft-time tool.

**Rationale:** §2.2. A is not a throwaway stepping stone — B consumes A's outputs, and A remains the fast path and the sanity check when the simulator says something surprising.

### 3.4 Interaction surface: local dashboard plus Claude alongside

A local web page auto-refreshes the board over SSE — ranked recommendations, tier cliffs, survival odds, roster needs — glanceable in about three seconds. Claude Code runs alongside via an MCP server for judgment calls that benefit from conversation.

Both read the same engine state, so the dashboard and the conversation can never disagree.

### 3.5 Language and storage: Python + DuckDB

Python 3.12 with uv. DuckDB as a single-file, zero-ops columnar store, with immutable Parquet snapshots of every pull. Polars for transforms, numpy/scipy for distributions, FastAPI + SSE for the dashboard, FastMCP for the MCP server. All Windows-native; no WSL required.

Parquet snapshots provide a full audit trail, enable backtesting, and mean the board runs entirely offline from local disk if every network call fails on draft day.

---

## 4. Architecture

```
  SOURCES              INGEST              ENGINE (pure)           SURFACES
  ---------            ------              -------------           --------
  FantasyPros -+     +- adapters -+      +- scoring      -+      +- dashboard
  Sleeper      +---->|  resolver  |----->|  ensemble      |----->|  (SSE)
  ESPN         |     |  snapshots |      |  distributions |      |
  Yahoo        +---->|  (Parquet) |      |  baseline/VOR  |      +- MCP server
  FFCalc ADP   |     +-----+------+      |  survival      |      |  (Claude)
  nflverse     +           |             |  tiers         |      |
                       +---v----+        |  roster-need   |      +- CSV cheat
  Yahoo draftresults-->| DuckDB |<------>|  recommend     |         sheet
       (live poll)     +--------+        +----------------+
```

The engine layer is **pure functions with no I/O**. Everything it needs is passed in; everything it produces is returned. This is what makes it testable, backtestable, and safe to call from both the dashboard and MCP concurrently.

---

## 5. Component detail

### 5.1 `ffdraft.data` — ingestion

**Source adapters.** One module per provider, each returning the same record shape:

```
(source, native_player_id, season, week|None, stat_name, value, pulled_at)
```

Adapters are isolated so a rotting scraper degrades the ensemble rather than breaking the pull. Planned adapters: `fantasypros`, `sleeper`, `espn`, `yahoo`, `ffcalculator_adp`, `nflverse_actuals`.

**Player identity resolver.** *The single biggest practical risk in this project.* Six sources, six ID schemes, plus alias problems (Hollywood/Marquise Brown), name suffixes, and inconsistent DST naming.

Design:

- Internal `player_uid` as the canonical key.
- Crosswalk seeded from nflverse ID maps and FantasyPros canonical IDs.
- Fallback fuzzy match on normalized name + team + position, **gated on corroborating evidence** (see below).
- Explicit `manual_overrides.csv` for stubborn cases.
- **Anything unresolved is surfaced loudly and never silently dropped.** A silently dropped player is a player you do not draft.

**Two rules learned the hard way in Phase 0 (2026-08-21). Both are design-level, not implementation detail:**

**1. Name similarity is not evidence of identity.** A fuzzy match may auto-merge *only* when a discriminator positively corroborates it — in practice, a birthdate present and equal on both sides. A conflict, or an absence on either side, escalates to the review list instead of merging. Measured live: without this gate, the fuzzy tier merged 42 pairs of different real people, including `Jordan Faison` → `Jordan Addison` (a starting WR). No score threshold can separate those cases, because `Jordan Faison` and `Jordan Addison` are genuinely similar strings — the fix is requiring a second, independent signal, not a higher bar on the first. See `docs/superpowers/specs/2026-08-21-evidence-gated-fuzzy-design.md`.

**2. Seed crosswalk ids are high-confidence evidence, not ground truth.** The nflverse/DynastyProcess crosswalk contains wrong ids: 26 native ids are claimed by two different players, and at least one id is simply incorrect (it names a player who is really someone else). Because seed confidence outranks an exact name+position match, a bad crosswalk id silently wins. Two consequences for the design: a native id that a single seed source claims for two different players must fail closed rather than resolve, and a seed id that merely *disagrees* with other sources on attributes cannot be escalated on — measured, that would flag ~2,000 correct resolutions to catch a handful of wrong ones. See `DEFERRED.md` §2.4/§2.5.

**Underlying both: the registry is append-only, so a wrong merge is permanent and unrecoverable.** That asymmetry — a missed match costs one review item, a wrong match costs a corrupted identity forever — is why every ambiguous case escalates. **Tune toward more escalation, never less.**

**Storage.** Every pull writes a timestamped Parquet snapshot first, then loads into DuckDB. Snapshots are immutable.

### 5.2 `ffdraft.engine` — valuation (pure)

| Module | Responsibility |
|---|---|
| `scoring` | League scoring vector (from Yahoo, or hand-editable `league.toml`) applied to stat lines |
| `ensemble` | Per-player, per-stat aggregation; weighted mean + trimmed/robust mean; **retains dispersion** |
| `distribution` | Player → distribution. Center from ensemble; spread from cross-source dispersion + position-level historical residual variance; availability/injury haircut. Skewed, not Gaussian |
| `baseline` | Replacement level. Pluggable: worst-starter / man-games / ADP-cutoff. Default man-games. Format-aware |
| `vor` | Points above baseline |
| `survival` | P(available at pick *k*) from ADP mean + stddev, logistic CDF. **Re-fits live** with a per-position bias term |
| `tiers` | Gaussian mixture clustering on consensus ranks per position (Boris Chen method) → tier-cliff signal |
| `roster` | Roster state → marginal value per position. **This is what makes it "best for my team"** |
| `recommend` | Combines the above into a ranked list, each entry carrying a one-sentence reason |

Two of these deserve emphasis:

**`survival` re-fitting is the mechanism that exploits §2.3.** A static ADP-derived curve is only a prior. During the draft, a per-position bias term measures how *this* room is actually drafting versus ADP. When the room starts a QB run, the curves shift and the board reprices before the run finishes.

**`roster` is what distinguishes this from a cheat sheet.** A fourth WR is worth its FLEX-marginal contribution, not its raw VOR. Marginal value is computed against the starter slots this roster still needs to fill.

### 5.3 `ffdraft.live` — draft runtime

- Polls Yahoo `draftresults` every ~3 s with exponential backoff.
- Treats `draftresults` as source of truth; diffs against local board state to emit pick events.
- Token bucket keeps request rate far under Yahoo's limit. Player universe and league settings are cached (static within a draft).
- **Manual pick entry is a first-class feature, not a fallback hack.** If the API lags, the user types a name and the engine never stalls.
- Staleness is displayed prominently — the user must always know whether the board is live or stale.

### 5.4 Surfaces

- **Dashboard:** FastAPI + SSE. Auto-refreshing board, recommendations with reasons, tier cliffs, survival odds, roster needs, next-pick countdown.
- **MCP server:** FastMCP, exposing `get_board`, `recommend`, `explain_player`, `what_if_scoring`, `mark_pick`, `roster_state`.
- **Claude Code skills:** `/draft-day`, `/refresh-projections`, `/tune-scoring`.
- **CSV cheat sheet:** printable fallback that works with no software running at all.

---

## 6. Failure modes

This system must work correctly for about two hours, once a year, under time pressure. Failure handling is a design requirement, not polish.

| Failure | Response |
|---|---|
| Yahoo API down or lagging | Manual pick entry; dashboard shows staleness banner |
| A projection source broken on draft day | Ensemble runs on whatever resolved; per-player source count displayed; never silently degrade |
| Total network loss | Morning-of snapshot means the full board runs offline from local Parquet |
| Unresolved player IDs | Surfaced in a review list pre-draft; never dropped |
| Dashboard process crashes | CSV cheat sheet is the paper fallback; engine state is recoverable from DuckDB |
| Engine returns something surprising | Deterministic VONA path (A) is always available as the sanity check |
| **An upstream source degrades without erroring** | **Fail closed and raise. Never return an empty-but-valid-looking result.** See below |

**Silent degradation is the failure mode that actually occurred.** Every real defect found while building Phase 0 was silent rather than loud, and each would have corrupted a result while reporting success:

- ESPN's team-lookup endpoint began returning a different payload shape. The parse found nothing and returned `{}` with HTTP 200 — which would have given 2,616 players a blank team and reported the pull as `ok`.
- Two duplicated upstream rows crashed an entire 3,297-row source, because the failure was disproportionate rather than isolated.
- A review-list severity was unreachable dead code for the project's whole life; its tests passed because they hand-built the values the real code could never produce.

The generalizable rules, now enforced in the code:

1. **A lookup that comes back implausibly empty or short must raise**, not return a degraded result a caller cannot distinguish from a legitimate one.
2. **A test fixture that is parsed output, not a captured response, does not test the parser.** Whatever produced it is untested no matter how many tests consume it.
3. **A few bad upstream rows must not destroy a whole source** — skip and count them, and surface the count where a human reads it.

**Dress rehearsal is a hard requirement.** Sleeper's mock draft API is free and unauthenticated, so the entire live pipeline can be exercised against real mock drafts repeatedly before the real draft. A Yahoo mock draft is the final rehearsal.

---

## 7. Testing strategy

- **Golden-file scoring tests.** Known stat line + known league rules → known point total. Pins the most correctness-critical code.
- **Backtest harness.** Replay the full pipeline against 2023–2025 snapshots versus nflverse actuals. This is both how source weights get fit and how the claim "the ensemble beats the best single source" gets *proven* rather than assumed. If it does not beat the best single source, that is a finding, and the design should change.
- **Replay tests.** Record a real `draftresults` sequence; re-run it through the live engine deterministically.
- **Property tests.** Survival curves monotonic in pick number; probabilities in [0,1]; VOR ordering stable under monotone scoring transforms.

### 7.1 Phase-exit verification requirements (added 2026-08-27, after Phase 2)

**Every significant defect this project has shipped — thirteen across three phases — passed a
green test suite.** Not one was caught by the tests. Each needed real data or an independent
probe. The four requirements below are what actually caught them, and they are cheap. Each
remaining phase must satisfy all four before it is declared done.

**1. State and check live-data invariants.** *(Standing since the 2026-08-23 replan.)* Name the
properties that must hold on the real database and assert them there, not on fixtures. Phase 2's
four: every projected player priced (703/703), tier counts in `[3,8]` and contiguous in VOR order
(0 violations across 6 positions), no null `adjusted_vor` where dispersion exists (0 of 553), and
the backtest reproducible under its recorded seed (96/96, delta 0.0).

**2. Mutation-test every guard.** A guard that cannot fail is worse than none — it reads as a
check and is decoration. Phase 2 shipped one guard *algebraically incapable* of failing (0 losses
in 300 trials), and its final review found six more unpinned behaviors that all passed a green
suite. **Break the thing each guard protects and confirm a test fails.** Phase 2's tally: 17
planted mutants, 17 caught.

**3. Reproduce the load-bearing claim independently.** The recurring trap is **a fixture that
cannot express the failure** — a single-season fixture hiding a cross-season merge; evenly-spaced
synthetic VOR that cannot produce overlapping GMM components; a test asserting
`sum(slots.values())`, which a wrong *key* leaves unchanged; an ordering test seeding no priced
rows, so every value was null and it could not tell two orderings apart. When a subagent or
reviewer reports a result, verify the claim on running code before accepting it. In Phase 2 this
caught an over-generalized proof (byte-identical on one season only because those rows had no
ties) and confirmed a Critical finding that reopened a shipped decision.

**4. Check that the artifact does not refute itself.** For anything a human acts on, state one
internal consistency check and run it. Phase 2's cheat sheet printed a `points` column that
disagreed with the `vor` beside it on **174 of 180 rows**, worst by 100 points, while a
declaration read *"milestone bonuses not modeled"* on a board that models them. The ranking was
correct; the printed numbers contradicted it. The check was one query — within a position,
`points − vor` is the replacement level and must be constant. **A wrong number a user can check
against another number on the same page is worse than a missing one, because it discredits the
parts that are right.**

---

## 8. Phasing

Each phase is independently useful. Effort is relative sizing (S/M/L), not hours.

Every phase separates work into **Research** (unknowns that must be resolved before designing), **Detailed design** (decisions still to be made), and **Implementation** (code to write). Exit criteria are what makes a phase done.

**This spec is deliberately broader than one implementation plan.** It is the shared design that all seven phases are cut from. Each phase gets its own implementation plan written against this document when it is picked up — do not attempt to plan Phases 0–6 as a single unit. Phases 0–3 are the draft deliverable; Phases 4–6 are follow-on work with no draft-day dependency.

---

### Phase 0 — Foundations: Yahoo auth, league config, player identity

**Purpose:** De-risk everything downstream. This is the boring phase that determines whether the rest works.

**Effort:** M

**Research required:**

- Confirm Yahoo developer app registration still works end-to-end in 2026 (consumer key/secret, Fantasy Sports permission, redirect URI constraints — Yahoo does not permit `localhost` callbacks but does permit subdomains of a controlled domain).
- Read the actual Yahoo Fantasy Sports API Terms of Use clauses. *The legal page 404'd during research; this needs direct retrieval and reading.*
- Determine empirically what Yahoo's real rate limit is for this app.

**Detailed design required:**

- Token storage and refresh strategy (where the refresh token lives on Windows, how re-auth is triggered).
- `player_uid` scheme and crosswalk table schema.
- Manual override file format.

**Implementation:**

- OAuth2 flow + token refresh.
- `settings()` / `stat_categories()` → `league.toml` generation.
- Player universe pull from Yahoo + nflverse ID maps.
- Identity resolver with fuzzy fallback and override file.
- DuckDB schema + Parquet snapshot writer.

**Exit criteria:**

- Can authenticate, pull league settings, and print the league's exact scoring rules.
- At least 98% of *draft-relevant* players resolve to a `player_uid` across all configured sources, where draft-relevant is defined as: any player inside the top `teams × roster_size` of consensus ADP, plus every player at K and DST. The remainder appear in a review list rather than being dropped.

> **STATUS (2026-08-22).** The identity criterion is **met: 98.77% (322/326), 4 in the review list, `ffdraft doctor` exits 0** — measured against a full live pull of five sources and reproduced across three runs. Reproducibility, the review list, and the `doctor` gate are all verified on real data; 331 tests pass.
>
> The auth/league-settings criterion is **blocked on the Yahoo developer app**, which is still awaiting approval. Tasks 12–15 are deliberately skipped rather than stubbed — nothing has been written under `ffdraft/auth/` or `ffdraft/league/`, so they slot in unchanged when the credential lands.
>
> **Phase 1 is not gated on this.** Coverage was reached without Yahoo, and §5.2 already permits a hand-written `league.toml` in place of generated settings. See `docs/superpowers/plans/2026-08-21-phase-0-closeout.md` §9 for the full outcome, including three silent-degradation defects the live run exposed.

---

### Phase 1 — Ingestion, ensemble, and scoring

**Purpose:** Produce a correctly-priced projection for every player under this league's rules. **Useful on its own — this alone is a better cheat sheet than most people draft with.**

**Effort:** L

**Research required:**

- Confirm the current shape of each source's stat-line output. Specifically: Sleeper's undocumented `api.sleeper.com/projections/nfl/{year}` endpoints (explicitly unstable per the maintainer), ESPN's `kona_player_info` view with `X-Fantasy-Filter`, and the FantasyPros API endpoint set for the current season.
- Decide whether to buy FantasyPros Premium (~$8.99/mo bundled with HOF). Recommended: yes — it is the single highest-value purchase and provides ECR, ADP, tiers, projections, and canonical IDs through one official API.
- Establish whether `ffanalytics` (R) is still functional or should be treated as a recipe book. Last major release was 2022; scrapers rot.
- Retrieve Fantasy Nerds pricing. *Their pricing page 403'd during research.*

**Detailed design required:**

- Canonical stat vocabulary (the union of stats any source projects, normalized).
- Aggregation math: weighting scheme, trimming thresholds, and how to handle a source that projects a stat no other source does.
- How to handle players a source omits entirely (missing is not zero).

**Implementation:**

- Source adapters (start with FantasyPros, Sleeper, ESPN, Yahoo).
- FFCalculator ADP adapter (`/api/v1/adp/ppr?teams=N&year=YYYY`, free, includes stddev; attribution requested).
- Ensemble aggregation retaining dispersion.
- Scoring application.
- CSV cheat sheet export.

**Exit criteria:**

- At least 4 independent projection sources ingesting successfully.
- Every player has a point projection under league scoring plus a dispersion measure.
- Golden-file scoring tests pass.

---

### Phase 2 — Baselines, VOR, tiers, uncertainty

**Purpose:** Turn projections into a ranked board that understands positional scarcity.

**Effort:** M

**Research required:**

- Backtest the three baseline methods (worst-starter, man-games, ADP-cutoff) against 2023–2025 actuals to pick a default with evidence rather than by assertion.
- Fit source weights from backtest accuracy.
- Determine whether the ensemble actually beats the best single source. **If it does not, this is a finding that should change the design.**

**Detailed design required:**

- Man-games baseline computation for this league's roster slots and team count.
- Distribution shape per position (skew parameters; how the injury/availability haircut is applied).
- Tier count selection for the Gaussian mixture (BIC, or fixed per position).

**Implementation:**

- `baseline` with three pluggable strategies.
- `vor`.
- `distribution`.
- `tiers` (GMM on consensus ranks).
- Uncertainty score (cross-source dispersion + rank disagreement, scaled).
- Backtest harness.

**Exit criteria:**

- Ranked board with VOR, tier, and uncertainty for every player.
- Backtest report comparing baselines and comparing ensemble versus best single source.

---

### Phase 3 — Live draft: sync, survival, VONA, dashboard

**Purpose:** The draft-day tool.

**Effort:** L

**Research required:**

- **Empirically measure `draftresults` latency during a live draft.** The documentation says it populates during a draft; actual lag is unverified and is the key unknown for this phase. Test against a Yahoo mock draft. *(Phase 3b only — Yahoo is still blocked; see the split below.)*
- Confirm draft order availability timing (~30 min pre-draft per FantasyPros).
- ~~Validate survival-curve fit against real ADP stddev data.~~ **RESOLVED AS A PLANNING GAP, 2026-08-27 — and it is a blocker, not a research question.** `survival` is specified in §3.3 as *"ADP mean + stddev, logistic CDF"*, but **neither ingested ADP source carries a stddev**: FantasyPros and Sleeper both emit a bare point `adp` and nothing else (measured). A two-source spread can proxy it — the sources do disagree usefully (326 players in both; median |Δ| 9.1 picks, p90 67.5) — but two points is not a distribution, and a CDF fitted to it is a shape asserted rather than measured. **FFCalculator (Appendix A) has the real thing and was never ingested.** Verified live 2026-08-27: `GET fantasyfootballcalculator.com/api/v1/adp/ppr?teams=12&year=2026` → HTTP 200, 267 players, fields including `stdev`, `high`, `low` and `times_drafted` (Gibbs adp 1.5 stdev 0.7). Free, no auth, commercial use permitted, and drawn from **real drafts** rather than an expert consensus — the right substrate for a survival curve. **Add the adapter as the first task of Phase 3a**, so `survival` is designed against real data instead of a proxy. This is one adapter against a working unauthenticated endpoint, following five existing patterns — not a spike.

**Detailed design required:**

- Survival curve functional form and the live bias-term update rule (how fast does it adapt, and what prevents overreaction to two picks?).
- Roster marginal-value model: exact treatment of FLEX and bench slots.
- VONA formulation combining survival probability, marginal roster value, and tier cliffs into one ranked output.
- Dashboard layout, and specifically what belongs above the fold at a 3-second glance.
- Pick-event reconciliation between API state and manual entries.

**Implementation:**

- Yahoo poller + token bucket + backoff.
- Pick-event diffing and board state.
- `survival` with live re-fitting.
- `roster` marginal value.
- `recommend`.
- FastAPI + SSE dashboard.
- Manual pick entry.
- Offline mode from morning-of snapshot.
- Replay test harness.

**Exit criteria:**

- ~~Full pipeline exercised end-to-end against at least 3 Sleeper mock drafts and at least 1 Yahoo mock draft.~~ **RE-AIMED 2026-08-27:** the Yahoo half is unreachable (blocked since Phase 0, three phases running), so the criterion as written cannot be met for reasons unrelated to the code. **Replace with: one full dry run against the real 2026 board with manually entered picks**, which exercises the identical path — board state, survival, VONA, recommendation — without the blocked dependency. Sleeper mocks remain valuable if time allows; they are no longer the gate.
- Recommendations render in under 1 s measured end-to-end from pick-event receipt to updated dashboard. (This is a separate budget from the sub-100 ms engine recompute in §3.3; the difference is polling, serialization, and render.) **Note this is a DASHBOARD requirement.** If the dashboard is cut for time (see the 9-day scope in the 2026-08-27 replan), the binding budget is the engine recompute alone — a CLI that prints the ranked recommendation after each entered pick delivers the same decision support.
- Offline mode verified by disabling the network mid-mock.

> **PHASE 3 IS SPLIT — 3a (no Yahoo) / 3b (Yahoo sync).** Proposed in the 2026-08-23 replan §4 and reaffirmed 2026-08-27. Yahoo has been blocked since Phase 0 and remains blocked **9 days before the draft**, so the blocked dependency must be the optional half, not the foundation. **3a:** manual pick entry, board state, survival from FFCalculator ADP, roster marginal value, VONA, tier cliffs, offline mode — all of which work without a credential. **3b:** poller, token bucket, pick-event diffing, reconciliation. Slots in unchanged if the credential lands; costs nothing if it does not. See `docs/superpowers/specs/2026-08-27-replan-after-phase-2.md` §3 for the 9-day scope, including what is explicitly cut.

---

### Phase 4 — MCP server and Claude integration

**Purpose:** The conversation layer for judgment calls the dashboard cannot express.

**Effort:** S–M

**Research required:**

- None blocking. Confirm the FastMCP transport choice (stdio versus HTTP) for this local setup.

**Detailed design required:**

- Tool surface and argument schemas.
- How much state the MCP tools return, avoiding dumping the whole board into context on every call.
- Skill definitions for `/draft-day`, `/refresh-projections`, `/tune-scoring`.

**Implementation:**

- FastMCP server over the existing engine.
- Claude Code skills.

**Exit criteria:**

- Can hold a useful conversation about a live board mid-mock-draft without the dashboard disagreeing with Claude.

---

### Phase 5 — Monte Carlo draft simulation (option B)

**Purpose:** Second opinion alongside deterministic VONA. **Post-draft work; not required for draft day.**

**Effort:** L

**Research required:**

- Opponent pick-model design: how much do real drafters deviate from ADP, and does a need-modulated model fit better than pure ADP sampling? The Lee & Liu herding data is the reference point.
- Performance profiling: how many simulations are achievable in the ~1–2 s budget.

**Detailed design required:**

- Opponent policy model.
- Own-policy model inside the simulation (greedy on VONA, or lookahead).
- Evaluation function for a completed roster.
- How to present A and B side by side when they disagree.

**Implementation:**

- Simulator, opponent models, parallel execution.
- Dashboard panel showing simulated outcomes.

**Exit criteria:**

- Simulator returns in under 2 s, and its recommendations are explicable relative to A's.

---

### Phase 6 — In-season agent

**Purpose:** The payoff on §2.1. The write endpoints Yahoo withholds for drafting are exactly the ones it provides for lineups, waivers, and FAAB. **The autonomy unavailable at the draft is fully available for the rest of the season.**

**Effort:** L

**Research required:**

- Weekly projection sources and their update cadence.
- Waiver/FAAB bid valuation methods.
- Start/sit decision methods under matchup and weather effects.

**Detailed design required:**

- Autonomy policy: what the agent does unattended versus what requires confirmation.
- Scheduling (nightly refresh, Tuesday waivers, Sunday-morning lineup lock).
- Rollback and audit for automated transactions.

**Implementation:**

- Weekly projection pipeline.
- Lineup optimizer using `PUT` roster.
- Waiver claims via `POST` transactions with FAAB.
- Scheduled jobs.

**Exit criteria:**

- Agent proposes a lineup and a waiver claim, and can execute both on confirmation.

---

## 9. Open questions and risks

| # | Item | Type | Resolved by | Blocks |
|---|---|---|---|---|
| 1 | Yahoo Fantasy API Terms of Use — legal page 404'd during research; needs direct retrieval and reading | Research | **Partly resolved 2026-08.** The general YDN API Terms (REV 3-2022) were located and read: they impose a **24-hour retention limit on Yahoo _user_ data** (manager/team names, guids), which is implemented as the `yahoo_user` retention class. The **Fantasy-specific** terms URL still 404s publicly — registration is the only way to read them, so capturing them verbatim to `docs/reference/` remains open (`DEFERRED.md` §1.3). **As of 2026-08-22 this is the only Phase 0 exit criterion with no workaround:** every other non-Yahoo criterion has been met, and the two remaining auth/league-settings criteria have partial substitutes (a hand-written `league.toml`, per §5.2), but the terms cannot be read without an approved developer app | Phase 0 |
| 2 | Real-world `draftresults` latency during a live draft | Research | Empirical test | Phase 3 |
| 3 | Whether the ensemble beats the best single source | Research | **RESOLVED 2026-08-27 — NEGATIVE. The ensemble LOSES.** Measured with the draft-outcome metric (not a proxy), each arm built and drafted identically with only the projection source differing, on the balanced panel [2022, 2024, 2025]: **sleeper 2119.36 vs ensemble 1948.85 = −170.51**, the ensemble winning only 1 of 3 seasons head-to-head; it also loses on the full 4-season panel (−92.65). Corroborated independently by projection accuracy (rush_yds MAE: sleeper 184.60, **ensemble 188.79**, fantasypros 201.48, espn 205.86) — the ensemble sits BETWEEN the best source and the worse two, which is the dilution signature. **Answering it at all required backfilling ESPN and Sleeper history for 2022–2025**, since all four backtest seasons were single-source until then. **By user ruling the equal-weight ensemble ships anyway**, with the measurement recorded in `league.toml`; a weighted ensemble was investigated and converges on sleeper-alone *from below* without ever overtaking it, so it was not built. Re-assess when a new source with historical projections is added, or when 2026 actuals land | Phase 2 — **resolved; design consequence accepted deliberately** |
| 4 | Player identity resolution coverage across six ID schemes | Risk | **RESOLVED 2026-08-21: 98.77% (322/326 draft-relevant, 4 blocking), `ffdraft doctor` exits 0.** Measured against a full live pull of five sources (39,140 rows) resolved into a promoted 12,404-entry registry, reproduced across three independent runs. The 4 misses are genuinely absent players, not threshold misses. **Note this was achieved WITHOUT Yahoo** — the earlier prediction that a sixth source would be needed to clear 98% was wrong, which materially reduces how much Yahoo gates. **But the same run exposed the real risk, which was never coverage:** the fuzzy tier fired for the first time and merged 42 pairs of *different people* into one uid each, permanently (the registry is append-only). See §5.1's identity rules, `DEFERRED.md` §2.1/§2.4/§2.5, and `docs/superpowers/specs/2026-08-21-evidence-gated-fuzzy-design.md`. **The lesson: coverage was the stated risk; merge correctness was the actual one.** A high coverage number says nothing about whether the merges behind it are right | Phase 0 — **coverage resolved; merge correctness is the standing risk** |
| 5 | Sleeper's undocumented endpoints could be blocked at any time (maintainer's own warning) | Risk | Mitigated by multi-source design | Phase 1 |
| 6 | `ffanalytics` maintenance status (last major release 2022) | Research | Inspection | Phase 1 |
| 7 | Fantasy Nerds pricing — page 403'd during research | Research | Retrieval | Phase 1 |
| 8 | Draft date not yet set; if it lands inside the build window, compress to Phases 0–2 plus manual pick entry | Planning | User | Phasing |
| 9 | **Does Yahoo still grant the `fspt-w` write scope?** Yahoo's access portal now states the Fantasy API is **read-only**, contradicting §2.1. Phase 0 requests `fspt-w` purely to observe the answer — no write is ever performed — and `ffdraft auth status` reports the granted scope. **If write access is gone, Phase 6 collapses to a recommendation-only in-season assistant.** | Risk | Task 13 scope probe, once the Yahoo app is approved | **Phase 6 entirely** |

**On #8:** phases 0–2 plus manual pick entry produce a genuinely strong cheat sheet with live VONA driven by typing picks. That is a much safer target than a half-finished live sync on draft night. The Yahoo poller and dashboard can land after the draft and still serve the in-season agent.

---

## Appendix A — Source inventory

| Source | Access | Cost | Notes |
|---|---|---|---|
| FantasyPros API | Official REST, `x-api-key` | $8.99/mo w/ HOF | **Recommended buy.** ECR, ADP, tiers, projections, news, injuries, canonical IDs, 130+ experts. Free tier is sample data only |
| Sleeper | Undocumented `api.sleeper.com/projections/nfl/{year}/{week}` | Free, no auth | Real projections. Maintainer warns endpoints are unstable. Never the only leg |
| ESPN | `kona_player_info` view + `X-Fantasy-Filter` header | Free | Unofficial but historically stable. ESPN's own projections |
| Yahoo | OAuth2 | Free | Consensus projections; also the authoritative source for this league's scoring |
| ffanalytics (R) | Scraper library | Free | Aggregates CBS, ESPN, FantasyPros, FantasySharks, FFToday, NumberFire, FFNerd, NFL.com, RTSports, Walterfootball. Has average/robust/weighted aggregation. Last major release 2022 |
| FFCalculator ADP | `api/v1/adp/ppr?teams=12&year=2026` | Free, commercial OK | Real-draft ADP **with standard deviation** — required input for survival curves. Daily updates. Attribution requested. **NOT YET INGESTED, AND IT IS THE ONLY SOURCE OF THE `stdev` `survival` NEEDS** — FantasyPros and Sleeper both emit a bare point `adp`. **Verified live 2026-08-27:** HTTP 200, 267 players, fields `adp, adp_formatted, bye, high, low, name, player_id, position, stdev, team, times_drafted` (Gibbs adp 1.5 stdev 0.7). No auth. First task of Phase 3a |
| nflverse / nflreadpy | Python/R | Free | Play-by-play back to 1999. Not projections — this is the backtest and calibration substrate |
| Fantasy Nerds | Official REST | Unknown (page 403'd) | Free key returns sample data only |
| 4for4 | Web + Draft Hero sync | $29–59/season | Consistently top-ranked accuracy. No API; CSV export |
| Establish The Run | Draft Kit Pro | $54.99 | Silva's Top 150, tiers. No API |
| FTN | Web tool | ~$0.95/wk via MFL | Simulation-based projections, CSV export |

## Appendix B — Key references

- Yahoo Fantasy Sports API docs — https://yahoofantasysportsapidocs.readthedocs.io/guide/
- `yahoo_fantasy_api` Python wrapper — https://yahoo-fantasy-api.readthedocs.io/en/latest/yahoo_fantasy_api.html
- FantasyPros API — https://www.fantasypros.com/api-data/
- FantasyPros Yahoo browser extension (precedent for in-draft pick submission) — https://support.fantasypros.com/hc/en-us/articles/360034462253
- Sleeper undocumented endpoints — https://github.com/joeyagreco/sleeper/discussions/11
- ESPN hidden API endpoint list — https://gist.github.com/nntrn/ee26cb2a0716de0947a0a4e9a157bc1c
- FFCalculator ADP REST API — https://help.fantasyfootballcalculator.com/article/42-adp-rest-api
- nfl_data_py — https://github.com/nflverse/nfl_data_py
- ffanalytics — https://github.com/FantasyFootballAnalytics/ffanalytics
- DP draft analysis (the "5 points per game" finding) — https://approximatemethods.com/fantasy3.html
- Lee & Liu, drafting strategies / herding study — https://sjdm.org/~baron/journal/22/220318/jdm220318.html
- FFA on VOR baselines — https://fantasyfootballanalytics.net/2024/08/winning-fantasy-football-with-projections-value-over-replacement-and-value-based-drafting.html
- FFA on projection uncertainty — https://fantasyfootballanalytics.net/2024/09/fantasy-football-projections-and-uncertainty.html
- Snake value-based drafting — https://subvertadown.com/article/fantasy-snake-drafts-and-strategizing-for-scarcity----snake-value-based-drafting
- Yahoo Fantasy Football MCP server (prior art) — https://github.com/derekrbreese/fantasy-football-mcp-public
