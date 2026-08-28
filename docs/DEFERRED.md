# Deferred work

Known-and-accepted debt from Phase 0. Nothing here is a surprise: every item was found
during implementation or review, deliberately not fixed at the time, and recorded with the
reason. Nothing here currently breaks a test or an exit criterion.

Items are grouped by what unblocks them, because most are waiting on a thing rather than on
a decision.

**As of 2026-08-22: Phase 0 tasks 1–11, 16 and 17 are complete and reviewed; `players pull`,
`identity resolve`, and the ≥98% coverage measurement (`pipeline.coverage`, wired into both
`ffdraft doctor` and `ffdraft identity review`) are all fully wired (§2.2, §3.1, §3.2). The
full hygiene/correctness backlog (§4.2, §4.3, §5.1–§5.5, and the §2.2 carry-over —
`_apply_resolved_uids` fetchone→fetchall) is now closed; 323 tests pass.**

**The ≥98% criterion has now been measured for real (§2.3): a full live pull of all five
sources, resolved against a promoted 12,404-entry registry, gives 98.77% (322/326
draft-relevant, 4 blocking) and `ffdraft doctor` exits 0. Exit criteria 3, 4, 5 and 6 are
closed with real numbers. That run also fired the fuzzy tier for the first time in the
project's history and exposed a false-merge defect that has since been fixed (§2.1) —
read that item before touching the resolver. What remains is Tasks 12–15, blocked on
Yahoo (§1).**

**Status key:** `blocked` (waiting on an external gate) · `open` (actionable now) ·
`accepted` (a trade-off we chose and are not planning to change)

---

## 1. Blocked on the Yahoo developer app

Phase 0 tasks 12–15 (token store, OAuth, Yahoo adapter, `league.toml`) are not started.
Registration may take a week and can go to human review. Every other Phase 0 task was
ordered to proceed without it.

| # | Item | Status |
|---|---|---|
| 1.1 | **Tasks 12–15 unimplemented.** Skipped deliberately, not stubbed, per instruction: no `YAHOO_CLIENT_ID` in `.env`. | blocked |
| 1.2 | **Record the granted OAuth scope** (parent spec §9 open question #9). The plan requests `fspt-w` purely to observe whether Yahoo still grants write access. `ffdraft auth status` reports it. Yahoo's access portal now says the API is read-only, which contradicts the parent spec and would undermine Phase 6 entirely. Record the answer in the parent spec's open-questions table. | blocked |
| 1.3 | **Capture the API Access and Use Agreement verbatim** to `docs/reference/`. The Fantasy-specific terms URL 404s publicly, so registration is the only way to read them. If they contradict README.md's compliance claims, the README needs correcting. | blocked |
| 1.4 | **`_walk` helper (Task 14)** is written against Yahoo's *documented* JSON nesting, not a captured response. Expect to adjust once a real fixture exists. | blocked |

## 2. Blocked on real cross-source overlap

| # | Item | Status |
|---|---|---|
| 2.1 | **FUZZY FIRED FOR THE FIRST TIME ON 2026-08-21, AND MADE FALSE MERGES. FIXED — read this before touching the resolver.** The earlier note here (Task 16, 2026-08-20) said the thresholds were "causing neither false escalation nor risky merges on real data" and that "fuzzy never actually fired here." The first full-universe live run retired that conclusion: resolving 39,140 records across five sources against a 12,404-entry registry, the fuzzy tier produced **86 resolved and 11 ambiguous**, and hand-inspecting all 86 found many were merges of **two different human beings** — `Jordan Faison`→`Jordan Addison` (a draft-relevant starting WR), `Cedric Johnson`→`Eric Johnson`, `Damon Payne`→`Da'Ron Payne`, `Justin Jones`→`Austin Jones`. A registry merge audit found 88 (uid, source) pairs absorbing 2+ source ids, **42 of them fuzzy-caused**. Because the registry is append-only, every one would have been permanent. **The thresholds were not at fault** — all 86 cleared 88.0/5.0 correctly. The real defect is that `token_sort_ratio` on a name is not evidence of identity: no threshold both admits `Wesly Mallard`→`Wesley Mallard` and rejects `Jordan Faison`→`Jordan Addison`. **FIX (`5a7e259`, spec `docs/superpowers/specs/2026-08-21-evidence-gated-fuzzy-design.md`):** a fuzzy match may now auto-merge only when the source and registry birthdates are both present and **equal**; a conflict, or an absence on either side, escalates as `ambiguous`. Layered strictly *after* the existing checks — it can only move `resolved`→`ambiguous`, never the reverse. **`FUZZY_MIN_SCORE = 88.0` / `FUZZY_MIN_MARGIN = 5.0` are UNCHANGED.** Verified live: fuzzy went 86→**15 resolved** (all genuine typo fixes with matching birthdates), fuzzy-caused merges 42→**1** (and that one is correct — `DeMichael Harris-DUP` is upstream's own duplicate marker for the same player), and **measured coverage was unaffected at 98.77%**. Accepted cost: fuzzy is now nearly inert for ESPN, which carries 0% birthdates — it resolved 314/314 draft-relevant players via the seed/exact tiers anyway. Standing instruction unchanged: tune toward *more* escalation, never less. | fixed, verified live |
| 2.1a | ~~`resolution_log.confidence` is not comparable across outcomes.~~ **FIXED (Task 8).** `resolve.py` wrote `min(best_score / 100.0, 0.85)` for a **resolved** fuzzy decision but the raw `best_score / 100.0` for an **ambiguous** one. So in the 2026-08-21 run all 86 accepted rows logged `0.85` while the 11 escalated rows logged 0.88–0.97 — *the accepted set appeared lower-scoring than the escalated set*. The gate itself ran on the uncapped `best_score` and was already correct; only the logged value was capped. **FIX:** dropped the cap — the resolved branch now writes `best_score / 100.0`, matching the other two branches. Logging-only; `FUZZY_MIN_SCORE`/`FUZZY_MIN_MARGIN` are unchanged and no decision's outcome (resolved/ambiguous/unresolved) changed. **This also revived a second, coupled defect:** `review.py`'s `low_confidence` severity (`outcome == "resolved" and method == "fuzzy" and confidence < LOW_CONFIDENCE_THRESHOLD`) was unreachable dead code — a fuzzy decision only reaches `resolved` at `best_score >= 88.0`, and the old `min(..., 0.85)` cap meant every accepted fuzzy confidence was exactly `0.85`, always above the old `LOW_CONFIDENCE_THRESHOLD = 0.80`. It had never fired once; the four tests covering it only passed because they hand-built `Decision` objects with confidences like `0.79`, never exercising the resolver. Uncapping alone does not fix this — uncapped, accepted matches log 0.88–1.00, still all above 0.80. **FIX:** raised `LOW_CONFIDENCE_THRESHOLD` to `0.90`, the midpoint of the now-reachable band (0.88–1.00) and the same value as `METHOD_CONFIDENCE["exact"]`, so it reads as "a fuzzy match trusted less than an exact one." Measured against the 15 accepted fuzzy merges from the 2026-08-21 live run (min 88.00, median 90.91, max 96.00), this flags 6/15 — all genuine nickname-expansion merges (e.g. `Dan Campbell`→`Daniel Campbell`), which is exactly the "barely cleared the bar" population this tier exists to surface for a human to eyeball; `low_confidence` items stay `resolved`, this is an audit signal, not an error. New tests drive both fixes end to end through `resolve_source` → `build_review`, not hand-built `Decision`s, so the tier's reachability from the real resolver is what's under test now. | closed |
| 2.2 | ~~`draft_relevant_ids` wiring~~ **FIXED (Unit 3).** `pipeline.coverage(cfg, con, *, n=300)` bridges fantasypros_id space (`draft_relevant_ids`) to player_uid space (`player_xref`), then wires the result into both `ffdraft doctor` (≥98% gate) and `ffdraft identity review` (`build_review`'s `draft_relevant_ids` argument, so unresolved draft-relevant players finally classify `blocking` instead of always `informational`). The trap this item warned about — an unresolved draft-relevant player has no `player_xref` row by construction, so walking xref alone silently drops it from the denominator — is handled by starting from `draft_relevant_ids` itself and treating any fantasypros id with no xref hit as an unresolved member of the denominator (via its `resolution_log` row), never by omission. `pull_all` was extended to also snapshot the consensus-rankings/ADP frame (`fantasypros.rankings_to_adp`) under its own `entity='adp'`, since nothing previously wrote one. No ADP snapshot on disk → `CoverageReport.measurable=False`, and `doctor` reports "not measurable" rather than a lying 0%/100%, without failing the run. **Measured coverage against the committed unit-test fixtures is 20.35% (35/172), 137 blocking** — driven by the same fixture-overlap poverty noted in §3.2 (nflverse↔sleeper overlap is 0; the one real-overlap pairing is FantasyPros↔ESPN at 193/202), not a defect in the bridge itself. See the Unit 3 report for the full breakdown and what representative measurement would take. **Carry-over fixed:** `pipeline._apply_resolved_uids` looked up the placeholder row for a resolved decision with `fetchone()`, but the table's primary key is `(player_uid, source, as_of)` — more than one `as_of` can legitimately match `(player_uid, source)` alone (e.g. two pulls of the same source on different days, both still unresolved), so only the first was ever overwritten. Self-healing on the next run, not a stuck state, but still a correctness gap within one run. Changed to `fetchall()` and loop over every matching row; `test_apply_resolved_uids_updates_every_matching_as_of_row` covers it. The placeholder-uid contract is unchanged: unresolved rows are still found with `player_uid LIKE 'unresolved:%'`, never `IS NULL`. | closed |
| 2.3 | ~~The ≥98% criterion is measurable but unmeasured~~ **MEASURED 2026-08-21: 98.77% (322/326 draft-relevant, 4 blocking). `ffdraft doctor` EXITS 0.** A full live pull of all five sources — nflverse 12,480 · ffb_ids 3,297 · sleeper 12,221 · espn 2,616 · fantasypros 8,526 (39,140 rows, ~200s) — resolved (~530s) against a promoted 12,404-entry registry. Reproduced identically across three independent runs (two throwaway scratch roots, one real repo root). The denominator is 326 draft-relevant players from a live 520-row ADP snapshot (98 WR, 97 RB, 37 TE, 34 K, 32 DST, 28 QB — K and DST inflate past `n=300` by design, see §6.8). **The 4 misses are genuinely absent, not threshold misses:** Andy Borregales (K, NE, adp 231), Tommy Myers (TE, FA), Matt Hibner (TE, BAL), Miles Davis (RB, CAR) — the last three carry `adp=0` and `ecr>420`, i.e. deep bench swept in only by the K/DST inclusion rule. **This supersedes the 20.35% fixture number**, which was always a sampling artifact (independently-sampled fixtures with near-zero cross-source overlap), never a resolver result. Exit criteria 3, 4, 5 and 6 are closed on these numbers; criterion 6 (idempotence) was re-verified at this scale — a second `identity resolve` leaves `player_registry.csv` byte-identical. **Caveat worth carrying:** this same run exposed the fuzzy false-merge defect in §2.1. The 98.77% was reproduced *after* that fix, so the number stands on a registry that has been audited for bad merges. | closed — measured live |

| 2.4 | **`build_seed_index` trusted a seed source's own internally-contradictory ids.** Found in the 2026-08-21 live run: the nflverse/DynastyProcess seed frame contains wrong ids -- two distinct seed rows claim the same native id for two different real people (`sleeper_id=2295` claimed by both mfl 12459 `Fred Williams` and mfl 12571 `Kevin Smith`). Because `seed_dynastyprocess` confidence (0.99) beats `exact` (0.90), this silently merged two different people onto one uid, permanently: Sleeper's real Kevin Smith resolved to `p05128` = Fred Williams. **`p05128` is now permanently wrong and cannot be repaired** -- the registry is append-only and out of scope for this fix; this closes the door on new instances, not the one that already happened. **Why the existing equal-confidence conflict guard didn't catch it:** that guard runs after `by_mfl` filtering has already discarded whichever colliding row isn't registered (`by_mfl.get(row.get("mfl_id"))` returns `None` and the row is silently skipped) -- so it sees exactly one surviving candidate and takes the "all top-tier seeds agree" branch, confidently mapping a native id upstream had already proven ambiguous. Measured prevalence on the live 12,480-row nflverse seed: 26 native ids (sleeper 6, espn 13, yahoo 5, fantasypros 2) claimed by 2+ distinct seed rows, ~52 rows total -- small, but each a potential permanent bad merge, and Yahoo (Tasks 12-15, blocked) is exactly what will resolve against `yahoo_id` next. **FIX (`182a997`):** a new detection pass over the raw seed rows, run *before* `by_mfl` filtering (not folded into the existing post-filter conflict check, precisely because that runs too late), finds every native id claimed by 2+ distinct `mfl_id`s within a single seed source and fails it closed immediately -- `chosen_uid=None`, `conflict=True`, `method="seed_id_collision"` (a distinct value from the pre-existing `"seed_conflict"` cross-seed-disagreement cause, so a reader/auditor can tell the two failure modes apart). Identity is per seed row, keyed by `mfl_id`: two rows sharing an `mfl_id` are the same player re-asserting the same native id, not a collision. A row with a null `mfl_id` is deliberately excluded from collision detection -- it cannot be identified as a distinct player, and it already contributes nothing downstream since `by_mfl.get(None)` is always `None`. The guard is per seed source; two *different* seeds disagreeing remains the existing, unchanged `seed_conflict` path. Strictly additive: can only turn a previously-false `resolved` into `ambiguous`, never the reverse -- verified via the full suite (327 -> 331 passing, 4 new tests, zero prior tests changed behavior). `FUZZY_MIN_SCORE`/`FUZZY_MIN_MARGIN`/`METHOD_CONFIDENCE` unchanged. | fixed |

## 3. Wiring left for after Task 17

From the plan's own "Wiring note for the executing engineer" — both commands are
deliberately thin shells because they can only be wired once real fixtures confirm payload
shapes.

| # | Item | Status |
|---|---|---|
| 3.1 | ~~`players pull`~~ **FIXED (`1defe58`, review fixes in `4275d22`).** Wired in `ffdraft/pipeline.py`: `pull_all` calls each adapter's `fetch`/`to_records`, writes the frame via `snapshot.write_snapshot` with `retention_class="reference"` (every source here is player-universe data; `yahoo_user` stays reserved for raw Yahoo bodies, still unwritten), and loads into `player_attributes`. **Placeholder-uid contract** (see `pipeline.UNRESOLVED_UID_PREFIX` / `_load_player_attributes`): DuckDB enforces NOT NULL on every PRIMARY KEY column, so `player_attributes.player_uid` cannot be left NULL at pull time. Instead each row is written as `unresolved:{source}:{source_player_id}`, a shape (`:` is not a legal registry-uid character) that can never collide with a real registry uid (`p` + exactly 5 digits). `ffdraft identity resolve` (§3.2) must find these rows with `player_uid LIKE 'unresolved:%'` — **not** `IS NULL` — and overwrite them once resolution assigns a real uid. A row whose source_player_id is null is skipped rather than loaded (fail-closed: two such rows would collide on the identical placeholder and crash the whole source via a duplicate-key error) and the skip count is surfaced on `PullResult.skipped_null_id` and in the CLI summary. | closed |
| 2.5 | **A seed crosswalk id can be simply WRONG, not merely ambiguous -- §2.4's guard does not catch this.** Second defect from the same live run, and a genuinely different class. nflverse maps `Sam Hartman` (mfl 16587) to `sleeper_id=11376`, but Sleeper says 11376 is **Richard Gouraige** (OL, b.1998-10-15; Hartman is QB, b.1999-07-29). Sleeper's real Gouraige therefore resolved to `p00710` = Sam Hartman. **`p00710` is permanently wrong.** §2.4's integrity guard cannot see this: only *one* seed row claims 11376, so there is no within-seed collision to detect -- the id is unambiguous and incorrect. Verified after the §2.4 fix shipped: Gouraige still resolves to `p00710`. **Why this is NOT being fixed by escalating on attribute disagreement:** measured over the 12,253 `seed_dynastyprocess` resolutions in the live run, 385 disagree with the registry on birthdate and 1,708 on position -- but sampling shows these are overwhelmingly the SAME player with noisy upstream metadata (`Von Miller` LB vs DE, `Calais Campbell` DE vs DT, transposed-digit birthdates like `1985-10-13` vs `1985-10-31`). Escalating on attribute conflict would flag ~2,000 correct resolutions to catch a handful of wrong ids, pushing the review list from 4 blocking items to thousands and making it useless -- a far worse outcome than the defect. A real fix needs a discriminator that separates "wrong id" from "noisy metadata", which this data does not currently supply. Recorded rather than fixed; revisit if Yahoo (Tasks 12-15) shows the same pattern on `yahoo_id`, where 5 collisions already exist. | open -- accepted for now |
| 3.2 | ~~`identity resolve`~~ **FIXED (Unit 2).** Wired as `pipeline.resolve_all` in `ffdraft/pipeline.py`, called by a thin `ffdraft identity resolve`. Reads the newest 'ok' snapshot per source by `snapshot_log.pulled_at` (never the directory name, which carries a uuid suffix and is not recency-ordered). **Registry seeding** (the step that determines whether measured coverage is ~0% or real): `nflverse` and `ffb_ids` snapshots are registered as PLAYER entries via `reg.get_or_assign(...)` before any universe source is resolved; `fantasypros` contributes its crosswalk ids to `rz.build_seed_index` but is never registered as a seed itself (it is resolved as an ordinary universe source, same as sleeper/espn), which would otherwise let it resolve against its own freshly-added entries. A seed row with no `position` is skipped from registration (cannot form a natural key; pure noise otherwise) — in the committed unit fixtures this drops all of `ffb_ids`. **Corrected 2026-08-21:** this note previously called that an artifact "for this specific small sample, not a defect." It is neither — it is the source's actual nature. The *live* `ffb_ids` CSV has the same 19 columns as the fixture and carries **no `position`, `team`, `mfl_id`, or `birthdate` column at all** (0 of 3,297 rows populate any of them), so `to_records` falls back to `yahoo_id` for `source_player_id` (null on 1,738 rows). `ffb_ids` can therefore **never** seed the registry at any sample size; it is a crosswalk-only contributor to `build_seed_index`. A useful corollary: this makes the `_SEED_SOURCES` ordering hazard (§6.9) *inert* rather than merely ordered-around, since the birthdate-less source registers nothing in the first place. Placeholder uids (`unresolved:{source}:{source_player_id}`) are replaced with real ones via a targeted `UPDATE ... WHERE player_uid = ? AND source = ?`; a resolved uid colliding with an already-occupied `(player_uid, source, as_of)` row is skipped and counted (`ResolveSummary.attribute_update_collisions`), not raised. Only `outcome='resolved'` decisions reach `player_xref`, via `INSERT ... ON CONFLICT (source, source_player_id) DO UPDATE` that preserves `first_seen_at` and advances only `last_seen_at`. No snapshots at all exits cleanly (`ResolveSummary.ran=False`) rather than reporting a hollow 0%. Idempotence (exit criterion 6) verified: re-running against the same snapshots produces a byte-identical `player_registry.csv`. **Measured coverage against the committed unit-test fixtures is 24.42% (148/606)** — an honest number driven by fixture-data poverty (the committed fixtures are small, independently-sampled files with almost no deliberate cross-source id/name overlap for skill players outside DST), not a resolver defect; see the Unit 2 report for the full breakdown. Real coverage against production-scale pulls remains to be measured once `doctor` wires the formal check (Unit 3). | closed |

Both need an end-to-end test driving the command against fixtures with `respx` active. The
no-network constraint still applies.

**Everything they need now exists.** All four non-Yahoo adapters are built and emit one
identical 12-column schema; every payload shape is confirmed by a committed fixture; the
resolver, review list, registry, snapshot writer and rate limiter are all done and reviewed.
Wiring these two commands is what turns a set of tested components into a working
pull-and-resolve, and it is what makes the ≥98% coverage exit criterion measurable end to
end. Two constraints to carry in: `identity resolve` must reach the registry only through
`Registry.load()` / `.entries` / `.by_uid` (§6.4), and `espn.to_records` and
`rankings_to_adp` each take a required second argument (§6.6 and Task 16).

## 4. Test-hygiene items

None of these is a defect today. Each is a latent trap.

| # | Item | Status |
|---|---|---|
| 4.1 | ~~`conftest`'s `cfg` fixture copies every `data/registry/*.csv`~~ **FIXED (`1dde2f7`).** This predicted failure actually happened: one `ffdraft identity resolve` run wrote a real `player_registry.csv` with 32 seeded DSTs into the working tree, and 10 unrelated tests failed. The fixture now copies only the hand-maintained lookup tables (`teams.csv`, `aliases.csv`, `manual_overrides.csv`); `player_registry.csv` is generated state and stays out. It remains git-tracked on purpose — git-visible uid assignments are the design's audit trail (§4.4.1). | fixed |
| 4.2 | ~~Config env-var tests set/unset only the vars they assert on~~ **FIXED.** Added `clean_config_env` to `tests/conftest.py`, a fixture that clears all four `Config` env vars (`YAHOO_CLIENT_ID`, `YAHOO_CLIENT_SECRET`, `YAHOO_LEAGUE_ID`, `FANTASYPROS_API_KEY`) via `monkeypatch.delenv`; every test in `tests/test_config.py` now requests it. Documented (and test-covered) limitation: the fixture only clears `os.environ` — `load_config()` still calls `load_dotenv(root / ".env", override=False)`, so a root whose directory holds a real `.env` (as the repo root does) repopulates the vars regardless of the fixture. The fixture closes the ambient-shell-var hole; it does not substitute for using an isolated `tmp_path` root with no `.env` of its own, which every test in the file already does. | fixed |
| 4.3 | ~~`TABLES` and `SCHEMA_SQL` are two independent literals~~ **FIXED.** Added `db.tables_from_schema(schema_sql)` (regex-extracts every `CREATE TABLE IF NOT EXISTS <name>` in appearance order) and made `TABLES = tables_from_schema(SCHEMA_SQL)` at module load — `TABLES` is now computed FROM `SCHEMA_SQL`'s text, not a parallel hand-maintained list, so the two cannot disagree by construction. The existing `SHOW TABLES` set-equality test still passes unchanged and stays valuable as a guard on the derivation itself. | fixed |

## 5. Small correctness gaps

| # | Item | Status |
|---|---|---|
| 5.1 | ~~`load_aliases` has an unreachable fallback branch~~ **FIXED.** Verified the premise before deleting: `Config` is a frozen dataclass constructed only inside `load_config()` (confirmed no other construction site in `ffdraft/` or `tests/`), which always sets `registry_dir = root / "data" / "registry"` — byte-identical to the fallback's `cfg.root / "data" / "registry"`. The branch could never fire. Deleted it; added `test_load_aliases_missing_file_returns_empty_dict` to pin the primary path's own missing-file handling so the behavior it depended on stays covered without the dead branch. | fixed |
| 5.2 | ~~`teams.csv` lacks `STL`~~ **FIXED.** Added `STL,LAR` to `data/registry/teams.csv`, following the file's existing relocation convention exactly (same shape as `LA,LAR` and `OAK,LV`). `data/registry/player_registry.csv` (generated, append-only) was not touched. | fixed |
| 5.3 | ~~Registry sentinel degradation is inconsistent~~ **FIXED.** A *present-but-blank* high-water-mark value (sidecar file with empty contents, or a sentinel row whose `display_name` column is empty) now warns via `warnings.warn`, the same as a non-numeric one already did — closing the observability gap named in the original item. Safety behaviour is unchanged: `__init__`'s `max(hwm, _max_entry_seq())` backstop still applies identically in every case, so a uid can never be reused. A genuinely *missing* sidecar file or sentinel row (never written at all — the normal state for a first run or a hand-written CSV) still does not warn, since that is expected, not degraded, input; see `test_missing_sentinel_hand_written_csv_loads_fine`. | fixed |
| 5.4 | ~~`Retry-After` clamping is silent to the caller~~ **FIXED.** `_parse_retry_after` in `ffdraft/data/ratelimit.py` now calls `logger.warning(...)` whenever the server-requested value exceeds `MAX_RETRY_AFTER`, matching the hourly-cap warning's style and level (`logger.warning` on `ffdraft.data.ratelimit`). A server asking for 86400s and being clamped to 120s now logs it. | fixed |
| 5.5 | ~~An unwritable `data/` parent directory raises a raw `PermissionError`~~ **FIXED.** `_ctx()` in `ffdraft/cli.py` now wraps `load_config()` itself in `try/except PermissionError`, reported in the same shape as the existing DB-open failure below it (echo what failed and why, a one-line remedy, `typer.Exit(1)`). Every DB-open failure path was already handled; this closes the one gap where the failure happened earlier, inside `load_config()`'s own `data_dir.mkdir()`. | fixed |

## 6. Accepted trade-offs

Recorded so nobody "fixes" them without knowing why they are the way they are.

| # | Item | Status |
|---|---|---|
| 6.1 | **`httpx.ConnectError` is excluded from `THROTTLE_EXCEPTIONS`.** httpx does not distinguish a DNS/config failure from a genuine mid-handshake TCP refusal. Excluding it makes a typo'd hostname fail fast instead of burning 5 retries with escalating sleeps — but it also means a transient Yahoo-side connection refusal is not retried. Distinguishing them needs `exc.__cause__` inspection (`socket.gaierror` vs `ConnectionResetError`). | accepted |
| 6.2 | **HTTP-date form of `Retry-After` not implemented.** RFC 9110 allows it; we parse delay-seconds only and fall back to exponential backoff on anything else. No crash. Yahoo historically sends delay-seconds. | accepted |
| 6.3 | **`merge_name` collides father/son pairs.** `Odell Beckham Jr` and `Odell Beckham Sr` both reduce to `odellbeckham`, and a suffix-only input (`"V"`, `"Jr."`) collapses to `""`. Inherent to any suffix-stripping join key. Task 9's margin test is the intended safety net: such a pair escalates as `ambiguous` rather than merging. | accepted |
| 6.4 | **The registry uid high-water mark lives in the CSV as a `p00000` sentinel row.** Any code reading `data/registry/player_registry.csv` directly must skip it. Access the registry through `Registry.load()` / `.entries` / `.by_uid`, which already excludes it. | accepted |
| 6.5 | **Snapshot paths carry a uuid suffix** (`{stamp}-{snapshot_id[:8]}`) after the same-second collision fix. Any code that globs or parses snapshot directory names must not assume the bare `{stamp}` form. | accepted |
| 6.6 | **`espn.to_records(payload, pro_teams)` requires the lookup argument.** The ESPN payload carries no team abbreviation at all, only `proTeamId`. The argument is deliberately not optional: defaulting it returned 170/170 players with an empty `team_abbr` and no error. | accepted |
| 6.7 | **Seed adapters re-derive `merge_name`** rather than joining on DynastyProcess's precomputed column, which keeps spaces (`'ty simpson'`) where ours strips them. A direct join matched 0/200. One normalization rule project-wide. | accepted |
| 6.8 | **`draft_relevant_ids(adp, n)` deliberately returns MORE than `n`.** Every K and DST is included regardless of ADP, so `n=300` yielded a 326-player denominator in the live measurement (34 K + 32 DST). Plan-mandated; not a bug. It does mean the denominator sweeps in deep-bench kickers and defenses with `adp=0`, which is why 3 of the 4 unresolved players in §2.3 look like obscure names rather than draft targets. *(The `adp=0` referred to here was FantasyPros' undrafted sentinel being stored as a literal zero; that storage defect is fixed in §6.12 — the K/DST-always-included behavior this entry documents is unchanged and still deliberate.)* | accepted |
| 6.9 | **`_SEED_SOURCES` iteration order is load-bearing.** `get_or_assign`'s natural key degrades when `birthdate` is None (`[('nmp', name, pos, '')]` instead of including the date), so a birthdate-carrying seed source must register *before* one that does not, or two distinct players sharing name+position merge into one uid — unrecoverably, since the registry is append-only. Guarded by a test that fails if the dict order is swapped. Currently also inert in practice because the only birthdate-less seed source (`ffb_ids`) registers nothing at all (§3.2) — but do not rely on that; the guard test is the real protection. | accepted |
| 6.10 | **Upstream `ffb_ids` publishes duplicate `player_id` values.** Two ids each cover two rows (`Josh Johnson`, `Chase Cota`). Because the pull-time placeholder uid is `unresolved:{source}:{source_player_id}`, both rows formatted the identical uid and the primary key rejected the batch — two bad rows killed all 3,297. `_load_player_attributes` now keeps the **first** occurrence and counts the rest on `PullResult.skipped_duplicate_id`, reported separately from `skipped_null_id` in the CLI summary (same fail-closed policy, different upstream cause). | accepted |
| 6.11 | **ESPN's `proTeams` lookup comes from the site API, not the fantasy API.** `lm-api-reads.../seasons/{season}?view=proTeams` stopped returning a `settings` key (live, 2026-08-21, for both 2025 and 2026): it now serves a bare season object, so the old parse silently returned `{}` — which would have given every ESPN player a blank `team_abbr` with no error, exactly the §6.6 hazard. `fetch_pro_teams` now reads `site.api.espn.com/apis/site/v2/sports/football/nfl/teams` (id→abbrev map verified byte-identical to the committed fixture) and **raises** if fewer than `_MIN_PRO_TEAMS = 32` teams come back, so it can never degrade silently again. Note both are unofficial endpoints; the guard, not the endpoint, is the real mitigation. | accepted |
| 6.12 | **A FantasyPros `rank_adp_ppr` of `0` means "undrafted", and is now stored as `None`.** *(Defect found and fixed 2026-08-23; predates the sibling task that mapped Sleeper's `999` sentinel — same concept, different sentinel value, which is why it was missed.)* `rankings_to_adp` stored the literal `0.0`, and `draft_relevant_ids` sorts ADP **ascending**, so a 0.0 sorted *ahead of the #1 overall pick*: all **48 of 513** players carrying the sentinel (every one deep bench, ECR 309–509; 27 RB / 14 WR / 7 TE) occupied the first 48 slots of the top-300, and the literal top of the sorted list was Isaac Guerendo ahead of Ja'Marr Chase. Fixed in `_adp_value`, the single place the rule can be got wrong: a valid ADP is strictly positive, so `0`, any non-positive, and any unparseable value become `None` — never a fabricated position. The row is still **kept** with a null `adp`, the same "null, not a fabricated value" treatment §6.8's no-join rows already got. **Measured effect** (live, `n=300`): draft-relevant pool **324 → 314**; 48 undrafted players out, 38 genuinely draftable ones (ADP 254–301) in; top of the sorted list Isaac Guerendo → Jahmyr Gibbs. The pool *shrinks* by 10 even though both ranked heads are exactly 300, because the K/DST union now adds fewer **new** ids (52 of 66 K/DST already sit inside the corrected top-300, versus 42 before). Resolution coverage moved **98.77% (320/324) → 99.68% (313/314)** — a corrected denominator, not a regression: the old one was measuring the wrong population. `board.csv` is byte-identical before and after, confirming this is pool selection and not scoring. | fixed |

---

## 7. Phase 1 findings — ingestion, ensemble, and scoring

Recorded 2026-08-23 at the close of Phase 1. Every number below is measured against a live pull, not
estimated.

### 7.1 Measured outcome

| Metric | Result |
|---|---|
| Projection sources ingesting | **3** (fantasypros, sleeper, espn) — **not 4**, see 7.2 |
| Distinct players with a projection | **703** |
| Players in the ensemble with >=2 sources | **553 of 703 (78.7%)** |
| Players covered by all 3 sources | 467 |
| Ensemble stat-rows | 5,481 |
| Board rows exported | 180 (`teams x roster_size`, derived from `league.toml`) |
| Tests | 445 passing |

Per-source player counts: fantasypros 599, sleeper 632, espn 496.

| # | Item | Status |
|---|---|---|
| 7.2 | **Only 3 projection sources, not the 4 the parent spec's exit criterion asks for.** Yahoo is the missing fourth and remains blocked on the developer app (§1.1). FantasyPros, Sleeper and ESPN all ingest full stat lines. This is reported as an honest 3 rather than reframed; the criterion is **not met**. | blocked |
| 7.3 | **ESPN's numeric stat ids are pinned in `docs/reference/espn-stat-ids.md`.** Every id was verified by arithmetic identity (`cmp + incompletions == attempts`) or by cross-source correlation against FantasyPros over 30 name-matched teams — never guessed. Ids that could not be confidently identified are **omitted from the mapping rather than guessed**, because a wrong stat id produces a silently wrong projection. | accepted |
| 7.4 | **ESPN's fumble stat ids could not be identified.** Candidates 68/72/73 carry plausible magnitudes and 72 == 73 exactly on every sampled player, but nothing independent confirmed the semantics. ESPN therefore contributes no `fumbles`/`fumbles_lost`; those come from FantasyPros and Sleeper only. Same for `ret_yds` and `two_pt`. | accepted |
| 7.5 | **`def_ya` must come from ESPN id 137 (per-game), never id 127 (season total).** Proven by `127 / 17 == 137` exactly. This league's yards-allowed tiers are per-game bounds, so feeding the 5,452-yard season total would park every defense in the bottom -3 tier. | accepted |
| 7.6 | **No source reliably projects DST points allowed (`def_pa`).** FantasyPros' `def_pa_a`..`def_pa_g` fields exist for all 32 teams but are **literally `0`** — structurally present, semantically empty; mapping them would write a fabricated zero into a scoring-relevant field. ESPN offers only a per-game bucket ladder (ids 129-136, summing to 17 games), Sleeper only a partial `pts_allow_0`. `def_pa` is left NULL and the omission is **declared on every cheat-sheet row** (`dst_points_allowed_unprojected`). DSTs are consequently underrated. | accepted |
| 7.7 | **Under-40 FG makes are unprojected, and no kicker reaches the board.** ESPN emits one combined under-40 bucket (id 80); Sleeper emits only `fgm_40_49`/`fgm_50p`; FantasyPros only an aggregate. Splitting an aggregate across the league's three separate 0-19/20-29/30-39 tiers would invent data, so all three stay NULL. **Measured consequence:** under-40 makes score 3.0 each and are a kicker's most common play — Fairbairn 19.6 makes (58.8 unscored points), Aubrey 19.2 (57.7). Kickers top out at **117.8 points against a 128.1 board cutoff**, so **zero kickers appear on the 180-player board** despite the roster requiring one. Declared per row as `fg_under_40_unprojected`. **A human drafting the K slot must look outside this board.** | accepted |
| 7.8 | **Sleeper projects kicker distance tiers**, which the design spec assumed no source would (`fgm_40_49`, `fgm_50p`, `fgmiss_40_49`, `fgmiss_50p`). K is genuinely multi-source at 40-49 and 50+. The `fgmiss_*` fields have no canonical home (this league only penalizes misses **inside** 40) and are dropped. | accepted |
| 7.9 | **`as_of` must be stamped once per pull run, not per source.** Found live: each source generated its own timestamp seconds apart, so the ensemble's `GROUP BY (player_uid, season, as_of, stat)` could only ever see **one source at a time**. It produced 2,423 rows for 496 players — ESPN's numbers alone — with every `source_count = 1` and NULL stddev, silently defeating the entire point of the phase. Nothing errored. Fixed in `f691d2a`; regression-pinned by a test asserting one distinct `as_of` per pull. **This is the canonical example of the silent-failure class §6 warns about.** | fixed |
| 7.10 | **Milestone bonuses remain unmodeled** (passing 1pt@200/2@300/3@400; rushing and receiving 1@50/2@100/3@150). They are per-game and cannot be derived from season totals — a 1,200-yard projection says nothing about how many individual games cleared 100. Modelling them needs the per-game distributions Phase 2 builds. The bias is **systematic underrating of high-volume RB/WR**, not random error. Declared on every row as `milestone_bonuses_excluded`. | accepted |
| 7.11 | **The board is QB-heavy at the top and this is correct, not a bug.** 15 of the top 30 are QBs. Hand-verified: Josh Allen computes 346.17 against the board's 346.13 (rounding only). This league pays 4pt passing TDs and the elite QBs all rush (Allen scores 70.6 points from 11.8 rushing TDs alone). With one QB slot and no superflex, QBs are abundant rather than valuable — converting raw points into draft value is Phase 2's VOR/baseline work, per design spec §6. | accepted |
| 7.12 | **`stddev_points` on the cheat sheet is a perfectly-correlated UPPER BOUND**, computed as `sum(|rate * stddev|)` over scored non-tiered stats. Quadrature was rejected because cross-stat independence is flatly false (sources disagreeing on a back's workload disagree on carries, yards and TDs together) and would understate risk precisely where it matters. The CSV cell does not say this; only the module docstring does. | accepted |
| 7.13 | **1,091 Sleeper and 3 FantasyPros projection rows were skipped as unresolved** — no `player_xref` entry for their `(source, source_player_id)`. They are skipped and counted, never loaded under an invented identity (the registry is append-only and read-only in this phase). Sleeper's large count is mostly deep-roster players outside the draft-relevant pool. | accepted |
| 7.14 | **The ensemble step had no CLI caller — the Phase 1 pipeline could not be run end to end.** `ensemble.aggregate` was invoked from tests only; no command built `projection_ensemble`, and `board export` failed while telling the user to "build the ensemble first", which the CLI offered no way to do. Every unit test passed over an unreachable deliverable — the same silent-failure class as §7.9, but at the assembly seam that unit tests cannot see by construction. Fixed: `ffdraft projections ensemble` now exists, `pull` and `board export` name it as the next step, and a CLI test drives loaded projections → ensemble → a real ranked CSV. | fixed |
| 7.15 | **`_load_projections` had no duplicate-id dedup, so one repeated player aborted a whole source and left the table half-written.** FantasyPros and Sleeper are pulled **per position** and the frames concatenated, so nothing upstream guarantees a player appears under exactly one position. A repeat collided on the primary key mid-`executemany` — which is **not atomic**, so rows before the collision stayed committed while the summary reported `0 players loaded` for that source. The resulting partial board would then aggregate with an inconsistent `source_count` and no signal anything was wrong. Fixed by mirroring §6.10 exactly: first-wins dedup, counted on `ProjectionPullResult.skipped_duplicate_id`, reported separately from `skipped_unresolved` (different upstream causes, different remedies). | fixed |
| 7.16 | **`ensemble.aggregate` counted rows, not distinct sources, and was not idempotent.** `count(*)` gave the right answer only because `player_projections`' primary key includes `source` — a sound but load-bearing and undocumented accident, on the one number (`source_count`) the board's honesty rests on. It is now `count(DISTINCT source)`. Verified against the live pull: **zero rows changed** — histogram identical at 1→2,715, 2→815, 3→1,951 — so no player's points, rank, or source count moved. `aggregate` also now delete-then-inserts scoped to `(season, as_of)`, matching every other loader, so a retried run is a clean replace instead of a raw `ConstraintException`. | fixed |
| 7.17 | **The FantasyPros DST mapping had zero test coverage.** Six canonical stats (`def_sack`→`def_sacks`, `def_int`, `def_fr`, `def_td`, `def_safety`, `def_retd`→`def_ret_td`) were exercised by no test — only RB and K fixtures existed. This is the silent-swap class: a wrong mapping yields confidently wrong numbers with no failure, and is especially quiet for DSTs because `def_pa`/`def_ya` are legitimately null anyway. Two spelling traps live in the table (singular `def_sack`→plural `def_sacks`; `def_retd`→`def_ret_td`). Pinned by `tests/fixtures/proj_fantasypros_dst.json` (12 real teams) and eight tests; **the mappings were already correct and the adapter was not modified.** Coverage was verified by mutation — seven deliberate breakages (both spelling traps, a `def_int`/`def_td` swap, `def_ff` smuggled in as `def_fr`, a dropped `def_safety`, a fabricated `def_pa`) were each caught. | fixed |
| 7.18 | **The `cfg` test fixture did not clear the credential environment.** `clean_config_env` exists precisely because a real repo-root `.env` holds a live `FANTASYPROS_API_KEY` and a test once made a real API call during the suite — but `cfg`, the fixture nearly every test uses, did not depend on it, so an ambient shell export flowed straight into `cfg.fantasypros_api_key`. Confirmed **latent, not active** (no Phase 1 test consumed the field). Fixed structurally: `cfg` now depends on `clean_config_env`, so every test gets the guard whether or not its author thought about credentials. Tests that deliberately set these vars are unaffected — they set them in the test body, which runs after fixture setup. | fixed |
| 7.19 | **External sanity check against 102-expert consensus (2026-08-23).** The board was compared to FantasyPros' live PPR expert-consensus ranking (513 players, 102 experts) — a source independent of the three we ingest. 178 of 180 board players matched by name. **Within-position Spearman: RB 0.989, WR 0.979, QB 0.968, TE 0.964; skill positions pooled 0.970.** That near-identical within-position ordering is the real evidence the stat mapping is correct. Overall Spearman is lower (**0.804**) purely because of cross-position placement, which is a scoring/value difference rather than a data error: (a) **QBs rank ~70 spots higher for us** — verified as a rules effect, not a bug, by re-scoring the same ensemble under Yahoo defaults, where QBs take 10 of the top 12 versus **4 of 12** under this league's full-PPR + −3-INT rules; (b) **DSTs rank ~82 spots higher for us** because we rank on raw points while experts rank on draft value, and the DST spread from best to 12th is only **24.8 points** (vs RB 105.2), so every startable defense is nearly interchangeable. Both effects are Phase 2 VOR/baseline concerns, already recorded at §7.11. Spot-checked the six largest "experts like them, we don't" outliers (RJ Harvey, Blake Corum, Godwin, Waddle, DeVonta Smith, Loveland): all six carry complete, coherent, 3-source stat lines — genuine projection disagreement, no missing or mis-mapped stat. | accepted |

---

## 8. Phase 2 findings — historical ingestion

### 8.1 `_load_historical` DELETE-then-INSERT has no crash safety (KNOWN DEBT)

`pipeline._load_historical` deletes a season then inserts it, with no transaction wrapping
either statement. DuckDB auto-commits each statement individually, so the DELETE commits
immediately. **If the process dies between the DELETE and the `executemany`, that season is
left deleted-but-not-reinserted — and the truncated result looks exactly like a successful
small load.** Nothing raises, and no size sanity-check runs on reload.

**This is not hypothetical — it happened.** Four concurrent `history pull` runs were started by
mistake; killing them left `historical_stats` holding 1,797 rows for 2022, down from 255,315.
A reader inspecting the table would see a plausible-looking row count, not an error.

The pattern is **plan-mandated** — Phase 2's Task 3 brief specified "delete-then-insert scoped
to the season", mirroring `_load_projections`, which does the same thing for
`player_projections`. So this is pre-existing convention, not a Task 3 defect. The blast radius
is materially larger here: a season is ~270,000 long-format rows against a few thousand for
projections, so the unsafe window is far longer.

**Minimal fix when this is picked up** (four lines, no schema or signature change):
wrap the DELETE and the `executemany` in `BEGIN TRANSACTION` / `COMMIT`, rolling the delete back
if the insert fails. Worth considering alongside it: a post-load row-count sanity check, since
"season loaded far fewer rows than its snapshot held" is the signal that would have caught this
immediately. The snapshot's `row_count` is already recorded in `meta.json`, so the comparison
is available for free.

**Operational note until then:** run `ffdraft history pull` ONCE, with no other ffdraft process
alive, and verify afterwards with
`SELECT season, count(*) FROM historical_stats GROUP BY season ORDER BY season`.
Expect roughly 250,000-270,000 rows per season for 2022-2025; anything far below that means an
interrupted load, and the remedy is simply to re-run the pull (it is idempotent per season).

### 8.2 Historical load was ~2.2 hours; now 36 seconds (RESOLVED, recorded for the lesson)

`_load_historical` originally resolved identity in a per-row Python loop and inserted via
`con.executemany` over ~270,000 parameter tuples per season. Measured cost: **~33 minutes per
season**, ~2.2 hours for the four backtest seasons.

Replaced with one vectorised polars join plus a single `INSERT ... SELECT read_parquet()`.
Benchmarked at exactly 270,000 rows:

| approach | time |
|---|---|
| `executemany` over row tuples | **1214.63 s** (20.2 min) |
| `INSERT ... SELECT read_parquet()` | **0.089 s** |

That is a measured **13,647x** difference on identical data.

Full four-season live pull including network fetch: **2.2 hours -> 36 seconds.**

Two notes for whoever touches this next:

- **Do not "simplify" the parquet handoff into `con.register(df)` or a replacement scan.** Both
  require `pyarrow`, which this project does not install. DuckDB reads parquet natively; that is
  why the payload goes through a temp file.
- The row-at-a-time version was not obviously wrong on inspection, and every unit test passed
  against it — the fixtures are tiny. The cost only appeared against real data. Where a code path
  will meet six-figure row counts, benchmark it at that scale rather than trusting the tests.

This **shrinks but does not close** §8.1: the DELETE and INSERT are still untransacted, so an
interrupted load can still truncate a season. The exposure window is now sub-second rather than
half an hour, which makes the failure far less likely but no less silent when it happens.

### 8.3 Return-yards model DID NOT beat naive on real data — the naive version ships

Spec §5.3 requires that if the fitted return-yardage model cannot beat "last season's return
yards" on held-out data, **the naive version ships**. Fit against all four seasons of real
`ret_yds` (68,521 rows, 2,751 players):

```
model_mae          19.183
naive_baseline_mae 19.183
shrink_weight      1.000
beat_naive         FALSE
```

The grid search selected `shrink_weight = 1.000` — which *is* the naive baseline, "trust last
season fully." The model honestly concluded that shrinking toward the position mean adds nothing
on real data, so both MAEs are identical.

**Consequence:** `ret_yds` ships as the naive prior-season projection, and must be labelled
**modeled**, not projected, on the cheat sheet (spec §5.3, exit criterion 6). This is a genuine
negative result, recorded as required rather than explained away.

**Why this result was reachable at all.** The single-season fallback originally fixed the shrink
weight at 0.5, which made the model error *algebraically* exactly half the naive error for any
n > 1 — `beat_naive` was a tautology, structurally incapable of returning False (measured: 0
losses in 300 random trials, ratio pinned at exactly 0.500). That path was removed and
single-season fits now raise. Post-fix the guard is genuinely losable (160 losses in 200 random
multi-season trials, ratio range 0.743–1.000), which is why it could report the honest answer
here. A guard that cannot fail is worse than no guard: it produces confident-looking validation
that carries no information.


---

## 9. Phase 2 outcome — measured board validation (Task 16, 2026-08-27)

Every number below was measured against the real database on the live 2026 snapshot
(`season=2026`, `as_of=2026-08-23 08:36:12.821222`, 703 players, 3 sources), with
`baseline_strategy = adp_cutoff` and lambda disabled. No network calls were made; the
2026 projections and all four historical seasons were already complete on disk, and
re-pulling would have stamped a new `as_of` and re-split `ensemble.aggregate`'s
`(player_uid, season, as_of, stat)` groups.

### 9.1 The three backtest decisions

| # | Decision | Evidence | Status |
|---|---|---|---|
| 9.1a | **Baseline `adp_cutoff`.** At lambda=0: `adp_cutoff` 2013.55 vs `man_games` 1909.45 vs `worst_starter` 1806.26. Margin +104.10 = **0.44x the winner's own spread** — far stronger than the pre-backfill 0.076x, but still **not a decisive separation**. Supporting: lowest spread of the three (234.45 vs 404.33 / 441.17), best in **11 of 12 draft slots**, wins **2 of 4 seasons** (2022, 2025; `worst_starter` takes 2023, `man_games` takes 2024). This CHANGED after the backfill — the pre-backfill run crowned `man_games` on projections carrying no cross-source information at all. `runner.ADP_NOISE_SD` (6.0) remains an unfit placeholder; spec §5.8's fit was never done. | accepted |
| 9.1b | **Lambda DISABLED — measured and rejected, not untestable.** The backfill made lambda live: it moved the score in **2482 of 2592 cells**, against **0 of 2592** before. The guard's majority-of-folds rule said *accept* at `0.5:-0.5`; the user ruled spec §5.6's intent governs, because two of the three winning folds are +0.20 and +0.30, the mean fold margin is **+3.70 against spreads of 234–441**, and the per-season optimum flips. **A SPEC CONTRADICTION IS RECORDED HERE:** §5.6 predicted a NEGATIVE `lambda_early` would protect foundation picks. Measured, every negative-early point is *actively harmful* — lambda=0 → 1909.75, `-1:1` → 1041.97, `-2:2` → 786.01. The winning grid point `0.5:-0.5` is the **sign-inverted** version of what the spec predicted. | accepted |
| 9.1c | **Ensemble LOSES to Sleeper alone.** Parent spec open question 3 closes with a NEGATIVE result. Balanced panel [2022, 2024, 2025], each arm built and drafted identically with only the projection source differing: **sleeper 2119.36 vs ensemble 1948.85 = −170.51**, ensemble winning 1 of 3 seasons; it also loses on the full 4-season panel (−92.65). Corroborated by `rush_yds` MAE — sleeper 184.60, ensemble 188.79, fantasypros 201.48, espn 205.86 — the dilution signature. **Equal weights kept deliberately by user ruling**; a weighted ensemble was measured and converges on sleeper-alone *from below* without ever overtaking it. | accepted, ensemble kept |

### 9.2 Live-data invariants (exit criterion 7) — all four PASS

Asserted against the real DB, not fixtures.

| Invariant | Measured | Verdict |
|---|---|---|
| Every projected player has a baseline and a non-null `vor` | **703 of 703** projected players carry a `player_value` row; **0** missing, **0** null `vor` | PASS |
| Tier counts within `[3, 8]` per position **and contiguous in VOR order** | DST 3, K 3, QB 3, RB 3, TE 3, WR 5 — all in bounds; contiguity verified by re-sorting each position on descending VOR and confirming labels are non-decreasing *and* that each tier occupies one unbroken block. **0 violations across all 6 positions.** Checked, not trusted: `tiers._enforce_contiguity` was violated on real data once, because GMM components overlap and relabelling by mean cannot fix it | PASS |
| No null `adjusted_vor` where dispersion exists | **553** rows carry a non-null `dispersion`; **0** of them have a null `adjusted_vor`. In fact **0 of 703** rows have a null `adjusted_vor` at all. `adjusted_vor == vor` on **703 of 703** rows — expected, not a defect: lambda is disabled, so `apply_risk` is inert by construction | PASS |
| Backtest reproduces identically under its recorded seed | Replayed a 96-row slice of recorded run `70435a7a396c` (2024+2025 x 12 slots x `adp_cutoff`+`man_games` x lambda `0:0` x seeds 1,2) as fresh run `0b9dd93e65ac`. **96 of 96 rows match; max absolute delta 0.0.** Both original runs remain intact at 3024 rows each — `d9df2bc58872` (pre-backfill) and `70435a7a396c` (post-backfill) are retained deliberately | PASS |

### 9.3 Expert-consensus correlation (exit criterion 5) — the VOR board is BETTER

Recomputed the Phase 1 sanity check (§7.19) against the same live FantasyPros PPR expert
consensus already on disk (513 players, 102 experts,
`data/snapshots/fantasypros/adp/20260823T225756Z-6dac79b4`), changing only the board.
Top 180 (`draft_pool_size`), matched by `merge_name`, Spearman on ranks. **178 of 180
matched** in both arms — the same match rate Phase 1 reported.

| Ordering | Overall Spearman | Skill positions pooled | QB | RB | WR | TE |
|---|---|---|---|---|---|---|
| **Raw points** (Phase 1's board, recomputed here) | **0.7938** | 0.9836 | 0.9769 | 0.9833 | 0.9420 | 0.9661 |
| **VOR** (Phase 2's valuation) | **0.8547** | 0.9781 | 0.9403 | 0.9755 | 0.9476 | 0.9564 |

**The VOR board correlates better overall: +0.0609.** The baseline is doing what §7.19
predicted it would. Both effects §7.19 blamed for the overall gap are corrected:

- **QBs**: 10 of the top 20 under raw points → **0 of the top 20** under VOR (30 → 21 in the
  top 180). With one QB slot and no superflex, elite QBs are abundant rather than valuable.
- **DSTs**: 23 in the top 180 under raw points → **5** under VOR.

*Reproduction note, stated so the comparison is not overclaimed:* this run recomputes the
raw-points arm at **0.7938** where §7.19 recorded **0.804**, and the pooled within-position
figure at **0.9836** where §7.19 recorded **0.970**. Phase 1's exact pooling procedure was
not scripted in the repo, so the two arms above were both computed by *this* method and are
like-for-like with each other; the drift against the recorded Phase 1 figure is a difference
in how within-position ranks are pooled, not a change in the data (the live 2026 board always
had 3 sources, so the backfill did not touch it). **The load-bearing comparison — 0.7938 vs
0.8547, same method, same matched set, only the ordering changed — is internally consistent.**

**Within-position correlation falls very slightly (0.9836 → 0.9781).** This is expected and is
not evidence against the baseline: VOR subtracts a per-position constant, so it is a strictly
monotone transform *within* a position and cannot reorder it. The pooled figure moves only
because the top-180 cut admits a different *set* of players per position (RB 41 → 59, WR 66 →
72, QB 30 → 21, TE 22 → 20), and the newly admitted deeper players are the ones experts and
projections disagree about most.

### 9.4 G3/G4 revisit (exit criterion 8) — both gaps STAY ACCEPTED

Best-to-12th spread, measured on the live board, raw points against VOR:

| Position | n | Points spread | VOR spread | Delta |
|---|---|---|---|---|
| **DST** | 32 | **24.79** | **24.79** | +0.00 |
| **K** | 47 | **16.83** | **16.83** | +0.00 |
| QB | 91 | 75.15 | 75.15 | +0.00 |
| TE | 142 | 87.59 | 87.59 | +0.00 |
| WR | 233 | 97.20 | 97.20 | +0.00 |
| RB | 158 | 110.43 | 110.43 | +0.00 |

**VOR reveals no additional spread at all, for any position, and the reason is arithmetic
rather than empirical:** VOR subtracts a single per-position replacement constant from every
player at that position, so *any* within-position difference — including a best-to-12th
spread — is identical under both. This measurement was therefore structurally incapable of
reopening G3/G4, and that is worth recording as a limitation of exit criterion 8 as written,
not as a clean confirmation.

What the numbers do confirm is the **relative** picture §7.19 relied on, which VOR *does*
change: DST at 24.79 and K at 16.83 remain the two flattest positions on the board, against
RB 110.43 and WR 97.20. The DST figure reproduces Phase 1's 24.8 exactly. Every startable
defense and kicker is still close to interchangeable, so the under-40 FG gap (§7 `G4`) and the
DST points-allowed gap (§7 `G3`) **stay accepted**. What VOR fixed was not their internal
spread but their *placement*: DSTs fall from 23 of the top 180 to 5.

### 9.5 Defect found live in this task

| # | Item | Status |
|---|---|---|
| 9.5a | **`ffdraft board export` exported a historical BACKTEST season as the live draft board.** Its snapshot query was a global `ORDER BY as_of DESC`, and `ffdraft backtest pull` writes historical seasons with a `pulled_at` NEWER than the live board's. Measured on the real DB at the start of this task: the first export wrote **season 2025** (the backtest board, `as_of 2026-08-25 06:57:39`) instead of **season 2026** (the live board, `as_of 2026-08-23 08:36:12`). Nothing on the artifact said so — the names are real NFL players and the numbers are real projections, just for a season already played. `board value` and `projections ensemble` both already carried the "SEASON FIRST, `as_of` SECOND" guard for exactly this reason and had their own recorded incidents; `board export` predates `backtest pull` and was never updated. **FIX:** `ORDER BY season DESC, as_of DESC`, pinned by a regression test that seeds the exact two-row shape (live 2026 at an older `as_of`, backtest 2025 at a newer one) and asserts the live player is the one exported. Mutation-tested: restoring the old query fails the test. | FIXED (Task 16) |

### 9.6 Adapter quirks confirmed live

| # | Item | Status |
|---|---|---|
| 9.6a | **ESPN projects only 93 players for 2023** (against 430–547 in its other seasons) and cannot fill a 180-pick draft. It fails closed rather than drafting a short roster. | accepted |
| 9.6b | **The DuckDB timezone round-trip is not symmetric.** Reading a naive `TIMESTAMP` as UTC is fine, but writing a tz-aware value back stores **LOCAL** time. This cost one rollback during the historical backfill. | accepted |

### 9.7 RESOLVED — the shipped CSV now ranks by VOR (user ruling 2026-08-27)

**Not resolved in Task 16; raised for a ruling rather than adjudicated.** The plan's Task 16
Step 1 says only to *add* the valuation columns to the cheat sheet, and that is what shipped:
`export.write_cheat_sheet` still sorts on `points` descending, so the `rank` column of
`board.csv` is the Phase 1 ordering with VOR carried alongside it.

Three things in the design point the other way:

- design §7.1 states the deliverable as a "**Ranked** board with VOR, tier and uncertainty";
- `engine/board.py::_rank` already sorts the board frame on `vor` (then `risk_unadjusted`,
  then `adjusted_vor`, then `player_uid`), and carries a long user ruling about exactly that
  ordering — but nothing downstream consumes it, because the CSV re-sorts on `points`;
- §9.3 above shows the VOR ordering is the one that satisfies exit criterion 5 (0.8547 vs
  0.7938). Measured on the *shipped* ordering, exit criterion 5 does not improve at all,
  because the shipped ordering is byte-for-byte the Phase 1 ordering.

The practical stake, from §9.3: the shipped CSV puts **10 QBs in its top 20** and 23 DSTs in
its top 180 — the two distortions §7.19 identified and Phase 2 was chartered to fix. A drafter
reading the `rank` column top-down gets the Phase 1 board; the corrected board is present, but
only as a column they must re-sort on themselves.

Changing `rank` to VOR order was **not** in Task 16's stated scope, and the two requirements
cannot both be satisfied, so it was recorded here for an explicit decision rather than made
silently.

**RULING (2026-08-27): rank by VOR.** `export.write_cheat_sheet` now sorts on
`_vor` descending, then `_adjusted_vor` descending, then `player_uid` -- mirroring
`engine.board._rank` so its standing ordering ruling is honoured rather than
quietly replaced by a second, subtly different sort. `points` is still exported
as its own column, so the raw-points view remains one spreadsheet sort away, and
a QB sitting high on `points` yet low on `vor` is exactly the scarcity lesson the
board exists to teach.

Measured on the regenerated live board (`board.csv`, 180 rows, season 2026,
`adp_cutoff`):

| | ranked by points (before) | ranked by VOR (after) |
|---|---|---|
| QBs in the top 20 | 10 | **0** |
| DSTs in the top 180 | 19 | **5** |
| Overall expert correlation | 0.7938 | **0.8547** |

The top 4 is now Gibbs, Robinson, McCaffrey, Taylor -- all RB, no QB. Under the
previous ordering Josh Allen ranked 3rd on 121.78 VOR while Jonathan Taylor sat
at rank 12 on 256.64, more than double.

**One caveat carried forward.** `risk_unadjusted` is not in this module's
`SELECT`, so key 2 of `_rank`'s four keys is unavailable here. It was not
re-added: with lambda disabled (§9.1b) `adjusted_vor == vor` on every row, so
that key cannot change any comparison today. **If lambda is ever enabled, the
`SELECT` must add `risk_unadjusted` and the sort must restore it at key 2** --
otherwise an unmeasured player could outrank an equally-valued measured one,
which is precisely what `_rank`'s ruling forbids. Recorded in the sort's own
comment as well as here.
### 9.8 FIXED — `types.starter_slots` never normalized the roster key (DEF/DST, 4th instance)

**Found by the final whole-branch review, 2026-08-27.** `league.toml` names the
defense slot `DEF`; the canonical code is `DST`. `draft_sim._open_slots` and
`roster_score._starting_slots` both normalize the roster keys and both document
why. `types.starter_slots` did not, so it emitted `{'QB':12, …, 'DEF':12}` with
no `DST` key at all.

`baseline.compute` looks the count up as `slots.get("DST", 0)` → **0**, and
`_nth_best(points, "DST", 0)` then returns the **best** defense as replacement
level instead of the 12th.

**Measured on the real 2026 board before the fix:**

| strategy | best DST `vor` | DSTs below replacement |
|---|---|---|
| `worst_starter` | **0.00** (its own baseline) | 31 of 32 |
| `man_games` | **0.00** | 31 of 32 |
| `adp_cutoff` | 26.33 | 19 of 32 |

`man_games` was *bit-identical* to `worst_starter` for DST, because its 1.15
inflation multiplied a zero index (`ceil(0 × 1.15) == 0`) — an independent
signature of the same root cause. `adp_cutoff` was spared because it returns
early at `baseline.py:117` on a path that never consults these slots, which is
why the live artifact and Task 16's "703 of 703 carry a non-null `vor`"
invariant both still passed.

**Why no test caught it:** the only test touching `starter_slots` asserted
`sum(slots.values())`, and a wrong *key* leaves the sum unchanged.

**Fix:** normalize the keys, exactly as the two sibling modules do, with
`FLEX`/`BN` passed through via the new `types.NON_POSITION_SLOTS` — named so the
distinction has one home rather than a fourth ad-hoc spelling. After the fix
`worst_starter`'s best DST prices at 26.33 with 19 of 32 below replacement, and
`man_games` diverges from `worst_starter` (30.77) as it always should have.
Mutation-tested: reverting the normalization fails the new test and nothing else.

**Consequence for the phase's headline decision — it STRENGTHENED it.** Two of
the three backtest arms had been measured with all 32 defenses mispriced, so the
sweep was re-run (`d98b9cc52516`). The bug had been *flattering the losers*:

| strategy at λ=0 | before | after |
|---|---|---|
| `adp_cutoff` | 2013.55 | **2013.55** (unchanged, as predicted) |
| `man_games` | 1909.45 | 1834.11 |
| `worst_starter` | 1806.26 | 1747.94 |

The margin widened from +104.10 to **+179.44** (0.77× the winner's spread, from
0.44×), `adp_cutoff` went from 2 of 4 seasons to **3 of 4**, and from 11 of 12
draft slots to **12 of 12**. λ's verdict also sharpened from `inapplicable` to
**`rejected`**. No decision reversed.

**Class, not instance.** This is the *fourth* time a roster/position key crossed
a module boundary unnormalized (after the `BN` bench-slot seam, the DEF/DST
draft seam, and the DEF/DST scoring seam). The reviewer's recommendation stands
and is carried to Phase 3: normalize `r.roster` **once**, inside `ScoringRules`,
so no consumer can read a raw `DEF` — closing the class rather than the instance.
`scoring/rules.py` was frozen for Phase 2, which is why the fix landed in
`starter_slots` instead.

---

### 9.9 FIXED — the artifact refuted itself, and lied about milestone bonuses

Both found by the final whole-branch review, 2026-08-27, and fixed together
because they interact.

**9.9a — `points` was not the `points` its own `vor` came from.**
`board.build` computes `points = base + milestone_points + ret_yds_points` and
derives `vor`, `tier` and the ranking from that total, but
`write_cheat_sheet` re-read `points` from `engine.score_board` — the base-only
figure — while reading `vor` from `player_value`. The two columns on every row
came from different quantities.

Measured on the shipped board: **174 of 180 rows disagreed**, worst by 100.16
points (Chimere Dike, WR: printed 73.19, actual 173.35). The invariant is
checkable on the artifact itself — within a position, `points − vor` is the
replacement level and must be constant — and the WR column took **72 distinct
values**. Return specialists were worst hit, since return yardage was the
dominant missing term: exactly the players whose case for being drafted is the
contribution that had gone missing.

This is worse than a wrong rank. The ordering was right; the printed `points`
refuted it, inviting a drafter to "correct" a board that was already correct.
Fixed by exporting the valuation's `points`. After: the implied baseline varies
by **0.01** within each position, which is CSV rounding (both columns print to
2dp), down from a 95-point spread.

**9.9b — the milestone declaration was Phase 1's, left behind.**
Emitted unconditionally as `"TRUE: per-game yardage milestone bonuses not
modeled"`. Phase 2 **built** that model: `board.build` folds `milestone_points`
into `points`, and **268 of 703** live players carry a non-zero bonus (up to
24.05). A drafter reading it would hand-adjust RB/WR upward for value already
in the number — double-counting exactly the players the declaration named. A
false declaration is worse than none, because it gets acted on.

The declaration flipped from an OMISSION to a PROVENANCE and now names the
row's own bonus: `"FALSE: per-game yardage milestone bonuses ARE modeled and
included in points (20.01 for this player, ESTIMATED from season totals)"`, or
`n/a` for a player with no priced row. The neighbouring `ret_yds_modeled`
declaration had been correctly updated for Phase 2 while this one was not, so
the two contradicted each other about the same board.

Both are mutation-tested: reverting either change fails its own test and
nothing else. Two existing tests were also corrected — one asserted the stale
"not modeled" wording, and the ordering test's fixture left `points` at 0.0 on
its priced rows, which the first fix made newly load-bearing.

---

### 9.10 FIXED — `board._adp_frame` resolved the snapshot path against the CWD

**Found by the final whole-branch review, 2026-08-27; previously deferred.**
`snapshot_log.path` is stored relative to the repo root
(`snapshot.write_snapshot` writes `rel.as_posix()`), and the canonical read is
`Path(cfg.root) / path` (`pipeline._read_seed_frame`). `board._adp_frame` used
a bare f-string, so it resolved against the **process CWD** and worked only
while that happened to equal `cfg.root`.

The reachable path is `adp_cutoff` — the **shipped default strategy**.
Reproduced by running from a non-root directory: `FileNotFoundError:
data/snapshots/fantasypros/adp/…/data.parquet`.

`runner.adp_for_season` already documented this defect and reimplemented the
read correctly, explicitly declining to fix `board.py` as out of task scope.
That was the right per-task call; at phase close the deferral is resolved
rather than carried.

The regression test **changes directory**, because that is the entire condition
the bug depended on — a fixture staying in the root could not express it, which
is why the existing board tests never caught it. Mutation-tested: reverting to
the f-string fails that test and nothing else.

---

## 10. Carried into Phase 3 (from the Phase 2 whole-branch review, 2026-08-27)

Three items that are cheap now and expensive later. Recorded here so they are not re-derived.

### 10.1 Normalize `r.roster` once, inside `ScoringRules` — DO THIS BEFORE PHASE 3a

**Four separate defects in this project were the same defect:** a roster/position key crossing a
module boundary unnormalized.

| # | Where | Symptom |
|---|---|---|
| 1 | `draft_sim` bench slots (`BN`) | 40% of every roster silently unscoreable |
| 2 | `draft_sim` / `league.toml` `DEF` | all 32 defenses undraftable; raised at pick 169 of 180 |
| 3 | `roster_score` `DEF` | a drafted defense would have scored 0 all season |
| 4 | `types.starter_slots` `DEF` (§9.8) | DST replacement level was the **best** defense; 31 of 32 negative |

Each was fixed individually; the class was never closed. `league.toml` says `DEF`,
`normalize_position` maps it to the canonical `DST`, and every consumer must remember — the
fourth one did not, invisibly, until a whole-branch review went looking.

**Phase 3 adds `roster` marginal-value logic — a fifth consumer of exactly this dict.**
Normalizing inside `ScoringRules` closes the class rather than the instance. `scoring/rules.py`
was frozen for Phase 2, which is the only reason fix #4 landed in `starter_slots`.
`types.NON_POSITION_SLOTS` already names the `FLEX`/`BN` exception the normalization must
respect. Estimated cost: one change plus a test.

### 10.2 `ADP_NOISE_SD = 6.0` is an unfit placeholder

`runner.ADP_NOISE_SD` is the opponent-noise scale in the draft simulator. Design §5.8 says it
*"is itself fit from how far real drafts deviate from ADP"*; **that fit was never done.** It is
held constant across every strategy and λ point, so it cannot bias any comparison made so far —
but the shipped baseline margin (0.77× spread) is not so wide that an unvalidated constant is
irrelevant. FFCalculator's `stdev` and `times_drafted` fields (§10.1's sibling item, and now
verified live) are the natural substrate for finally fitting it.

### 10.3 `ensemble_vs_single_source` reports feasibility only

`backtest/analysis.py::ensemble_vs_single_source` reports *whether* the comparison can be made
per season; the comparison itself was never written, because until the 2026-08-27 backfill no
season had both multiple sources and actuals. The answer in §9.1c was produced by a scratchpad
script (`scratchpad/ensemble_vs_single.py`), which is an operator action, not product code. **If
this becomes a shipped feature it needs a home in `analysis.py` with tests** — the reviewer
flagged the gap and it is real, just not draft-blocking.

---

## 11. Phase 3a outcome — live-data invariants (Task 10, 2026-08-28)

The **§7.1 phase-exit gate** for Stage 3a. Tasks 4–9 built the draft tool; this section is
the evidence that it works on the REAL board rather than on fixtures. It exists because
**thirteen significant defects across three phases all passed a green test suite** — not one
was caught by a test; each needed real data or an independent probe.

Board under test: `season=2026`, `as_of=2026-08-23 08:36:12.821222`, **703 players**,
`baseline_strategy=adp_cutoff`, loaded exactly the way `ffdraft draft start` loads it
(**SEASON DESC, then as_of DESC** — a global `ORDER BY as_of DESC` picks the 2025 backtest
board, a defect that has already shipped once here). League: 12 teams, 15 rounds,
QB1/RB1/WR2/TE1/FLEX2/K1/DST1. No network calls.

**Where the numbers come from.** The invariant LOGIC lives in `tests/test_live_invariants.py`
as pure functions and is exercised there against FIXTURES. The REAL-DATA run is an
**operator probe** (a scratchpad script) that imports those same functions — one definition,
two callers. A test that opened `data/ffdraft.duckdb` would fail on a fresh clone (the DB is
gitignored; Parquet snapshots are truth) and would drift red every time the board is rebuilt.

### 11.1 The six invariants — all PASS

| # | Invariant | Measured on the real board | Verdict |
|---|---|---|---|
| 1 | Every board player has an ADP or is explicitly flagged | **6 of the top 180 by VOR** have a null `adp` (3.3%); **441 of 703** board-wide (62.7%). **0** null-adp rows unflagged. | **PASS** |
| 2 | Survival monotonic in pick number | 20 randomly sampled real players × picks 1–180 = **3600 steps compared, 0 rising**, worst rise `0.0` | **PASS** |
| 3 | Survival in [0,1] at every one of my picks | **10545 values** (703 × 15 picks, seat 3 = 3,22,27,…,171): **0** out of range or non-finite; min `0.0`, max `1.0` | **PASS** |
| 4 | `survival_estimated` true on exactly the unmeasured rows | **0 disagreements** at each of picks 1/25/60/120/180; **441 flagged** of 703 at every pick | **PASS** |
| 5 | No recommendation is ever an already-drafted player | **180-pick** simulated draft, top-10 re-ranked at each = **1800 recommendations, 0 drafted players** | **PASS** |
| 6 | The recommendation set changes when the roster changes | Take Josh Allen (QB): Lamar Jackson's VONA falls **55.8628 → 14.7423 = −41.1205 (−73.61%)**; multiplier **1.0 → 0.25**; **every QB demoted 35–40 ranks** | **PASS** |

**Invariant 1 is the honest answer, not a clean one.** 441 of 703 board players carry no
FFCalculator ADP at all, and that is **BY DESIGN** (Task 7): a player the market never ranked
is not in an ADP-driven opponent's queue, so he gets `adp = NULL` → `survival = 0.0` and
`survival_estimated = True` — a different claim from "certainly gone", which is exactly what
the flag records. Null is never zero here. What matters for drafting is the **top 180** (the
pool a human actually picks from), and there the count is **6**, all in the tail of that
range: Kenneth Gainwell (RB, vor 140.19), KaVontae Turpin (WR, 54.27), Samaje Perine (RB,
50.64), AJ Dillon (RB, 48.69), Marvin Mims (WR, 19.21), LeQuint Allen (RB, 17.44). Four RB,
two WR — **no systematic per-position join failure**. Gainwell is the one worth knowing about:
he is a genuine miss (a known `(merge_name, position)` non-match, see `_ffcalculator_adp`) at
a VOR that puts him in real draft range.

**Invariant 6 is the one that discriminates.** A recommender that ignored roster state
entirely would pass 1–5 without a scratch. The measured fall is **−41.12 VONA (−73.61%)** on
the top remaining QB. The ratio is **0.2639**, not exactly `BENCH_VALUE/DEDICATED_VALUE = 0.25`,
and the gap is **real rather than noise**: drafting Josh Allen also removes him from the
leave-one-out pool, so the bar `E[next available QB]` moves **25.7640 → 22.6577**. Both
effects are correct and the multiplier step is exactly 1.0 → 0.25. The overall top-10 does
**not** change — it is all RB/WR, which a QB pick does not touch — so the discriminating
evidence is the QB block moving down the ranking together (Lamar 57→97, Maye 63→101, Hurts
65→103, Daniels 66→104, Burrow 81→116).

### 11.2 Mutation matrix — 5 of 5 guards are load-bearing

Each guard was broken, a NAMED test confirmed dead, the file restored, and `git diff` proved
clean. **No guard survived its mutation**, i.e. there is no decorative check among them.

| # | Guard mutated | Named test that died |
|---|---|---|
| M1 | `survival`'s null-dispersion raise → substitute `0.0` | `test_an_unknown_dispersion_is_not_treated_as_certainty`, `test_a_non_finite_input_is_rejected_rather_than_silently_ranked` |
| M2 | `recommend`'s already-drafted filter removed | `test_already_drafted_players_are_never_recommended`, `test_a_drafted_player_does_not_prop_up_the_expectation`, `test_a_fully_drafted_board_also_fails_closed`, `test_no_drafted_player_is_ever_recommended_over_a_long_draft` (+2) |
| M3 | `state`'s ambiguity raise → guess the first match | `test_an_ambiguous_name_refuses_rather_than_guessing`, `test_an_ambiguous_name_is_not_recorded_as_a_pick`, `test_draft_start_reprompts_on_an_ambiguous_name_without_marking_anyone` |
| M4 | `roster`'s flex handling → flex-eligible overflow falls to bench | `test_flex_keeps_rb_wr_te_valuable_after_their_dedicated_slots_fill`, `test_the_third_wr_is_a_flex_starter_and_the_fifth_is_not`, `test_a_flex_eligible_position_steps_down_to_flex_not_bench` |
| M5 | `DraftState.pick_number` snake: `rnd % 2 == 1` → `True` | `test_draft_state_knows_whose_pick_it_is_in_a_snake`, `test_my_picks_follow_the_snake_past_round_one` (+3) |

**M5's blind spot is now pinned by a test.** Under the straight-order mutant every **odd**
round agrees with the snake, and so does seat 1 in round 1 — the mutation is only visible from
an **even** round (seat 3 round 2: snake 22, straight order 15). A seat-1 or round-1-only
fixture **cannot** see it. `test_the_snake_mutant_is_only_visible_past_round_one` documents
that blind spot so a future fixture is not innocently narrowed back into it.

### 11.3 Artifact self-consistency (§7.1 requirement 4)

**Check:** `vor - vona/multiplier` must equal `E[next available at that position]` for every
recommendation row — the same arithmetic reconciliation that caught the Phase 2 cheat-sheet
defect where `points` disagreed with `vor` on 174 of 180 rows.

`types.Recommendation` carries **no multiplier field** (its fields are exactly `player_uid,
display_name, position, vor, vona, survival_next, tier, reason`) and **must not grow one** —
other tasks depend on its shape. The multiplier is therefore **recomputed from roster state**
via `roster.marginal_multiplier`, and `E` is rebuilt **independently** from the board's
survival-weighted leave-one-out mean rather than by calling `recommend._expected_without`, so
the check can catch the arithmetic drifting instead of confirming a function equals itself.

Run over two roster states on the real board — **1405 rows total** (703 empty-roster + 702
after one QB) — **max discrepancy 2.842e-14**, i.e. float noise. **PASS.**

### 11.4 Verdict — the tool is draft-ready

All six invariants pass on the real 2026 board, all five guards are load-bearing, and the
recommendation arithmetic reconciles to 2.8e-14 over 1405 rows. Full suite: **790 passed**,
1 expected warning (the pre-existing blank-sidecar `UserWarning` in `tests/test_registry.py`).

**Known limitations carried into the draft, none blocking:**

1. **6 of the top 180 have no ADP** and therefore `survival = 0.0` (flagged). The engine treats
   them as "not in an ADP opponent's queue", so they will never look urgent. **Kenneth Gainwell
   at vor 140.19 is the one to watch** — if he is on the clock in real draft range, his survival
   number carries no market information and the operator should judge him by VOR alone.
2. **`ADP_NOISE_SD = 6.0` is still an unfit placeholder** (§10.2). Unchanged by this task.
3. The three multipliers (1.0 / 0.85 / 0.25) remain **judgment, not measurement** — named
   constants precisely so that stays visible, and the natural target for a Phase 5 Monte Carlo.
