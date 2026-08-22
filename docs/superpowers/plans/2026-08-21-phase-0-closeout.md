# Phase 0 Closeout Plan — the non-Yahoo remainder

**Written:** 2026-08-21
**Base commit:** `cb3115d` · branch `master` · 299 tests passing · working tree clean
**Scope:** everything needed to close Phase 0 *except* Tasks 12–15, which stay blocked on
the Yahoo developer app.

---

## 1. Why now rather than after Yahoo

Three reasons, in decreasing order of how much they'd cost to defer:

1. **The registry is append-only.** Every `identity resolve` run permanently assigns
   `player_uid`s and a wrong merge is unrecoverable. The seed-ordering bug found in the
   last session merged two real players while all 296 tests passed. Stress-testing that
   invariant against a full live universe is far safer now, while the registry is small
   enough to discard and rebuild, than after Yahoo makes it maximal.
2. **Attribution gets harder with a fifth source.** Today every pairing is characterized
   (FantasyPros↔ESPN 193/202; nflverse↔sleeper 0). If the live number disappoints, the
   cause is findable. Add Yahoo — with its own name conventions, and with fuzzy matching
   still never once having fired on real data (§2.1) — and a disappointing number has two
   candidate causes instead of one.
3. **The thresholds feed Task 14's design.** `FUZZY_MIN_SCORE=88.0` / `FUZZY_MIN_MARGIN=5.0`
   rest on a single measurement in which fuzzy never triggered. Knowing whether they're
   calibrated is more useful *before* the Yahoo adapter is written than after.

Nothing here needs a Yahoo credential. Nothing here expires: all four sources are
`reference` retention class, so a pull done now stays valid.

---

## 2. Current state — verified, not remembered

> **OUTCOME (2026-08-21/22).** The table below is the state *at the time this plan was
> written*. Results after execution are in the right-hand column. Criteria 3, 4, 5 and 6
> are closed on real numbers; 1, 2 and 7 remain Yahoo-blocked and were not attempted.
> The headline result: **98.77% (322/326), `doctor` exits 0** — and the run that produced
> it also exposed a fuzzy false-merge defect, since fixed. See §9.

| Exit criterion | Status when planned | Blocker | **Result** |
|---|---|---|---|
| 1 Auth works | ✗ | Yahoo | unchanged — not attempted |
| 2 League rules | ✗ | Yahoo | unchanged — not attempted |
| 3 Coverage ≥98% | ⚠️ measurable, unmeasured | **this plan** | ✓ **98.77% (322/326), 4 blocking** |
| 4 Remainder visible | ✓ 137 blocking, paste-ready lines | — | ✓ 4 blocking on live data |
| 5 `doctor` exit 0 | ⚠️ exits 1, correctly, because 3 fails | **this plan** | ✓ **exits 0** |
| 6 Reproducible | ✓ byte-identical registry on re-run | — | ✓ re-verified at 60× fixture scale |
| 7 Terms captured | ✗ `docs/reference/` absent | Yahoo | unchanged — not attempted |

Verified facts that shape the tasks below:

- `.env` has a live `FANTASYPROS_API_KEY` (40 chars) and `YAHOO_LEAGUE_ID`.
  `YAHOO_CLIENT_ID` / `YAHOO_CLIENT_SECRET` are genuinely unset — Yahoo remains blocked.
- `ffdraft players pull` has **no CLI flags at all** — no `--season`, no `--data-dir`.
- `load_config(root=...)` accepts a root, but `cli._ctx()` never passes one; it uses
  `Path.cwd()`. **A scratch run is therefore achievable by running from a different
  working directory**, with no code change required.
- `season = datetime.now(timezone.utc).year` → **2026**, used for the ESPN player universe
  and the FantasyPros consensus-rankings endpoint.
- Committed fixtures are 202 records each — independently sampled, hence the near-zero
  cross-source overlap that makes the 20.35% figure a sample artifact.
- 8 items remain `open` in DEFERRED.md §4/§5. None blocks an exit criterion.

---

## 3. The uncertainty this plan is designed to reduce

Stated plainly, because the point of the exercise is to not be surprised:

- **U1 — Is 2026 the right season?** If the NFL season has rolled, ESPN and FantasyPros may
  return a different or empty universe. A wrong season silently pulls the wrong data.
  *Reduced by:* Task 1, which probes before pulling anything.
- **U2 — Does the live coverage actually clear 98%?** Unknown. Could plausibly land
  anywhere from ~90% to ~99%.
  *Reduced by:* Task 3, and by Task 4 which makes a shortfall diagnosable rather than
  merely disappointing.
- **U3 — Does a full pull break something only scale exposes?** Fixtures are 202 records;
  live is 5,000–12,000 per source. Rate limits, pagination, memory, and the append-only
  registry invariant are all untested at that size.
  *Reduced by:* Task 2 (scratch run, throwaway registry), Task 3's uid-collision audit.
- **U4 — Are the fuzzy thresholds calibrated?** Fuzzy has literally never fired on real
  data. Its first real firing happens during this plan.
  *Reduced by:* Task 4, which reports fuzzy's behavior specifically.

---

## 4. Guiding constraints

Carried forward, non-negotiable:

- **Fail closed.** Tune toward MORE escalation, never less. Do not touch
  `FUZZY_MIN_SCORE` / `FUZZY_MIN_MARGIN` to make a number look better. If the live data
  argues for a change, that is a *finding to report*, not a change to make unilaterally.
- **NO NETWORK IN ANY TEST.** The live pulls in this plan are *operator actions*, never
  tests. No test may gain a network dependency. The repo's real `.env` holds a live
  FantasyPros key — any test touching an env-sourced Config field must monkeypatch it.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never print
  an API key or token value.**
- **The registry is append-only** — a `player_uid` once assigned is never reassigned.
- **Do not write under `ffdraft/auth/` or `ffdraft/league/`.** Tasks 12–15 stay skipped,
  not stubbed.
- Retention: all four sources are `reference`. No `yahoo_user` snapshot exists yet.
- Python 3.12 via uv, Windows-native. `uv` is not on the default PATH — in Bash start with
  `export PATH="$HOME/.local/bin:$PATH"`.

---

## 5. Tasks

### Task 1 — Season probe (do this before pulling anything)

**Why first:** every later task inherits a wrong season silently. Cheapest possible
de-risking of U1.

Against the live APIs, read-only, no writes to the repo:
- ESPN: does `.../seasons/2026/players?view=players_wl` return a populated universe?
  Compare 2026 vs 2025 record counts.
- FantasyPros: does `/nfl/2026/consensus-rankings?position=ALL&scoring=PPR&type=draft`
  return a populated board? Compare against 2025.
- Confirm the FantasyPros key is still `tier=premium` (the free tier returns sample data
  and cannot satisfy criterion 3 — DEFERRED.md notes this explicitly).

**Deliverable:** a one-paragraph finding stating which season is correct and whether the
`datetime.now().year` default is right. **Stop and report if 2026 looks wrong** — do not
proceed to a full pull on a guessed season.

**Exit:** season confirmed, or escalated to the user.

---

### Task 2 — Full live pull into a scratch directory

**Why scratch:** a real pull permanently assigns uids into the git-tracked
`player_registry.csv`. That is by design (it is the audit trail), but it is a permanent
commitment. Measure first; commit deliberately.

**Mechanism** (no code change needed): create a scratch root outside the repo, copy in
`.env` and the three hand-maintained lookup tables (`teams.csv`, `aliases.csv`,
`manual_overrides.csv` — *not* `player_registry.csv`, which is generated state), and run
the CLI from there so `load_config()`'s `Path.cwd()` resolves to the scratch root.

Then run, in order:
```
ffdraft players pull
ffdraft identity resolve
ffdraft doctor
ffdraft identity review
```

**Watch for and record:**
- Per-source row counts, and any source reporting an `error` or a non-zero `adp_error` /
  `skipped_null_id`.
- Rate-limit behavior against FantasyPros (the limiter is conservative and untested live).
- Wall-clock time and peak memory — a 12,000-record Sleeper universe is 60× the fixture.
- Whether `pull_all`'s per-source failure isolation actually holds when a real endpoint
  misbehaves.

**Do not commit anything from this task.** The scratch registry is throwaway.

**Exit:** all four sources pulled, or a clear account of which failed and why.

---

### Task 3 — Measure, and audit the registry for merge damage

This is the task the whole plan exists for.

**Report the real coverage number** from `ffdraft doctor`: percentage, resolved/total
draft-relevant, blocking count. Whatever it is. Do not tune anything to improve it.

**Then audit the append-only invariant** — this matters more than the headline number,
because a bad merge is silent and unrecoverable:
- Any `player_uid` carrying two entries that are plausibly different real people
  (same `merge_name` + `position`, differing `birthdate` / `gsis_id` / `mfl_id`).
- Any registry entry with a null birthdate that acquired a natural key which could
  collide — the exact hazard the `_SEED_SOURCES` ordering guard exists to prevent, now
  exercised at ~50× the fixture scale.
- Confirm idempotence at scale: run `identity resolve` twice, assert
  `git diff --stat` on the scratch `player_registry.csv` is empty on the second run
  (exit criterion 6, re-verified on real data).

**Exit:** a real coverage number plus an explicit statement that the registry is or is not
free of suspected bad merges.

---

### Task 4 — Diagnose the gap (only if coverage < 98%)

Skip entirely if criterion 3 passes.

Break the shortfall down so it is actionable rather than a bare number:
- **By method:** how many `exact` / `dst` / `seed_*` / `fuzzy` / unresolved.
- **Did fuzzy fire at all, for the first time ever?** If so: how many accepted, at what
  scores, and — sampling by hand — were they *correct*? This is the first real evidence
  about `FUZZY_MIN_SCORE=88.0` / `FUZZY_MIN_MARGIN=5.0`.
- **Are the misses systematic or long-tail?** A cluster (all rookies, all DSTs from one
  source, all suffixed names) is fixable. A scattered tail may just be genuinely absent
  players.
- **How many are fixable via `manual_overrides.csv`,** and would applying them clear 98%?

**Threshold changes are a recommendation to the user, never a unilateral edit.** Present
the evidence and the proposed change; let the user decide. Standing instruction: tune
toward more escalation, never less.

**Exit:** a written diagnosis naming the top 2–3 causes and the cheapest path to ≥98%.

---

### Task 5 — Promote the verified registry (needs user go-ahead)

Only after Tasks 3 and 4 show a registry free of suspected bad merges.

Run the same pull+resolve against the **real repo root** so uid assignments land in the
git-tracked `data/registry/player_registry.csv`, then commit it as the audit trail.

**Explicit checkpoint: get the user's go-ahead before this task.** It is the one
irreversible step in the plan — every uid assigned here is permanent.

If Task 4 identified manual overrides worth applying, add them to `manual_overrides.csv`
in the same commit, since they change the resolution outcome.

**Exit:** registry committed; `ffdraft doctor` re-run against the real root; criteria 3 and
5 either closed or precisely characterized.

---

### Task 6 — Close the 8 open hygiene/correctness items

Independent of the pull; can proceed in parallel or after. Each is small, and each has a
test. Strict TDD throughout.

| Item | Fix |
|---|---|
| 4.2 | Shared fixture clearing all four Config env vars, so an ambient shell var cannot leak into a test |
| 4.3 | Single source of truth for `TABLES` / `SCHEMA_SQL` (derive one from the other) |
| 5.1 | Delete `load_aliases`'s unreachable fallback branch |
| 5.2 | Add `STL` to `teams.csv` |
| 5.3 | Make registry sentinel degradation consistent — a blank/missing high-water mark should warn like a non-numeric one, not silently reset |
| 5.4 | Log `Retry-After` clamping (currently silent; the hourly-cap path already warns) |
| 5.5 | Catch the unwritable-`data/` `PermissionError` and report it readably, like every other DB-open failure |
| §2.2 carry-over | `_apply_resolved_uids`'s `fetchone()` → `fetchall()` loop for the multi-`as_of` placeholder case |

**Exit:** all 8 closed in DEFERRED.md, full suite green.

---

### Task 7 — Update the record

- `docs/DEFERRED.md`: close §2.3 with the real number; close §4/§5 items; keep the Yahoo
  items open and accurate.
- The plan's exit-criteria table: mark 3/5/6 with real results.
- If the fuzzy thresholds got their first real firing, update §2.1 — it currently says
  "fuzzy never actually fired here."
- `.superpowers/sdd/progress.md`: append the closeout record.

**Exit:** documentation matches reality; a reader can tell exactly what is done, what is
Yahoo-blocked, and what the measured coverage actually is.

---

## 6. Sequencing and checkpoints

```
Task 1 (season probe)  ──► STOP if season is wrong
   │
Task 2 (scratch pull)  ──► STOP if sources fail
   │
Task 3 (measure + audit registry)
   │
   ├── coverage ≥98% ──────────────► Task 5 (needs user go-ahead)
   └── coverage <98% ──► Task 4 ──► report, then Task 5 (needs user go-ahead)

Task 6 (8 hygiene items) — independent, any time
Task 7 (docs) — last
```

**Two hard checkpoints requiring the user:**
1. After Task 1, if the season looks wrong.
2. Before Task 5 — the irreversible registry commit.

**One soft checkpoint:** after Task 3, report the number before doing anything about it.

---

## 7. What this plan does *not* claim

- It does not close Phase 0. Criteria 1, 2, and 7 are Yahoo-blocked and stay open.
- It does not guarantee ≥98%. It guarantees an *honest measurement* and, if short, a
  diagnosis. A genuine sub-98% result is a finding, not a failure of the plan.
- It does not touch Tasks 12–15 or anything under `ffdraft/auth/` or `ffdraft/league/`.

## 8. Definition of done

1. Real coverage measured against live full-universe pulls and reported honestly.
2. The registry audited for bad merges and idempotent at scale.
3. If short of 98%, a written diagnosis naming causes and the cheapest path.
4. The verified registry committed (with user go-ahead).
5. All 8 open hygiene items closed.
6. Documentation matching reality.
7. Yahoo work untouched and still cleanly slot-in-able.

---

## 9. Outcome (executed 2026-08-21/22)

All eight items in §8 are met. 299 → **323 tests passing.**

### The number

**98.77% (322/326 draft-relevant, 4 blocking). `ffdraft doctor` exits 0.**

Reproduced identically across three independent runs — two throwaway scratch roots and
one real repo root. Not obtained by loosening anything: `FUZZY_MIN_SCORE` and
`FUZZY_MIN_MARGIN` were never touched, and the one change that altered resolution made it
*stricter*. The 4 misses are genuinely absent players, not threshold misses (three carry
`adp=0` / `ecr>420`, swept into the pool only by the K/DST rule).

This supersedes the 20.35% fixture figure, which was always a sampling artifact.

### How each uncertainty resolved

- **U1 (season):** 2026 confirmed. ESPN 2,616 players for 2026 vs 2,725 for 2025, 404 for
  2027; FantasyPros self-reports `season: 2026`, `tier: premium`. Default was right.
- **U2 (does it clear 98%):** yes, 98.77% — near the top of the predicted ~90–99% band.
- **U3 (does scale break something):** yes, twice, and both were caught before they could
  corrupt the committed registry. See below.
- **U4 (are the thresholds calibrated):** **the thresholds were fine; the tier was not.**
  This was the plan's most valuable question.

### Three defects the live run exposed

1. **`espn.fetch_pro_teams` returned `{}` silently** (`b4fc7f5`). The fantasy endpoint
   stopped serving `settings.proTeams`. It did not raise — an ESPN pull would have
   produced 2,616 players with blank `team_abbr` and reported success, quietly corrupting
   the measurement. Repointed at the site API with a fail-closed `_MIN_PRO_TEAMS` guard.
   Found by Task 1's probe, before any data was pulled — the cheapest possible catch.
2. **Two duplicate upstream rows killed an entire source** (`fb4f458`). `ffb_ids`
   publishes two `player_id`s twice; both formatted the identical placeholder uid and the
   primary key rejected all 3,297 rows. Now skipped and counted, matching the existing
   null-id policy. Task 2 also confirmed `pull_all`'s per-source failure isolation holds
   live: the other four sources completed normally while this one failed.
3. **Fuzzy fired for the first time ever and made 42 false merges** (`5a7e259`) —
   including `Jordan Faison` → `Jordan Addison`, a draft-relevant starting WR. This is the
   finding that justified running this plan before Yahoo rather than after. Fixed by
   requiring a corroborating birthdate before any fuzzy auto-merge; see
   `docs/superpowers/specs/2026-08-21-evidence-gated-fuzzy-design.md` and DEFERRED.md §2.1.
   Verified live: fuzzy merges 86 → 15 (all genuine typo fixes), fuzzy-caused bad merges
   42 → 1 (and that one is correct), **coverage unaffected**.

The §1 premise held exactly as argued: had this run happened after Yahoo, the registry
would have been maximal and 42 permanent bad merges would have been unrecoverable.

### Checkpoints

- **Checkpoint 1 (season)** — not triggered on the season, but the ESPN defect was
  escalated here rather than worked around.
- **Checkpoint 2 (report the number)** — 98.77% reported before acting on it, together
  with the fuzzy finding that made the number less important than it looked.
- **Checkpoint 3 (registry promotion)** — **initially NO-GO.** The first run cleared 98%
  while silently corrupting the registry; promoting it would have been permanent. Go-ahead
  was given only after the fuzzy fix and a clean re-audit. Registry promoted in `abb03b7`:
  12,404 entries, 12,405 distinct uids, zero duplicates, one fuzzy merge and it is correct.

### Deviations from the plan as written

- **Task 4** ("only if coverage < 98%") was moot as specified, since coverage cleared the
  bar. It was repurposed to diagnose the *merge-safety* failure instead — the discriminator
  evidence-gathering that produced the fuzzy fix.
- **Three unplanned code changes** were required, all escalated to the user first. The plan
  anticipated measuring, not repairing; U3 turned out to bite harder than expected.
