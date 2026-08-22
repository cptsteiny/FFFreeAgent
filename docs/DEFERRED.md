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
`_apply_resolved_uids` fetchone→fetchall) is now closed; 323 tests pass. Two things remain:
Tasks 12–15, blocked on Yahoo (§1), and a representative coverage measurement (§2.3) — the
≥98% criterion is now *measurable* but is still *unmeasured*, because the committed unit
fixtures have almost no cross-source overlap.**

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
| 2.1 | **The fuzzy thresholds now have a first real measurement (Task 16, 2026-08-20).** FantasyPros gave the first meaningful cross-source overlap (FP↔ESPN: 193/202 on `(merge_name, position)`; previously seed↔Sleeper was 0). Resolving 202 ESPN records against a FantasyPros-seeded registry: **193 resolved (95.5%) — 161 `exact`, 32 `dst`, 0 fuzzy, 0 ambiguous, 9 unresolved.** The 9 scored 32–52, far below the 88 floor, so they are genuinely absent from the registry rather than threshold misses. **`FUZZY_MIN_SCORE = 88.0` / `FUZZY_MIN_MARGIN = 5.0` are causing neither false escalation nor risky merges on real data.** Still worth re-measuring once Yahoo (Task 14) adds a source with different name conventions, since fuzzy never actually fired here. Standing instruction: tune toward *more* escalation, never less. | measured, keep |
| 2.2 | ~~`draft_relevant_ids` wiring~~ **FIXED (Unit 3).** `pipeline.coverage(cfg, con, *, n=300)` bridges fantasypros_id space (`draft_relevant_ids`) to player_uid space (`player_xref`), then wires the result into both `ffdraft doctor` (≥98% gate) and `ffdraft identity review` (`build_review`'s `draft_relevant_ids` argument, so unresolved draft-relevant players finally classify `blocking` instead of always `informational`). The trap this item warned about — an unresolved draft-relevant player has no `player_xref` row by construction, so walking xref alone silently drops it from the denominator — is handled by starting from `draft_relevant_ids` itself and treating any fantasypros id with no xref hit as an unresolved member of the denominator (via its `resolution_log` row), never by omission. `pull_all` was extended to also snapshot the consensus-rankings/ADP frame (`fantasypros.rankings_to_adp`) under its own `entity='adp'`, since nothing previously wrote one. No ADP snapshot on disk → `CoverageReport.measurable=False`, and `doctor` reports "not measurable" rather than a lying 0%/100%, without failing the run. **Measured coverage against the committed unit-test fixtures is 20.35% (35/172), 137 blocking** — driven by the same fixture-overlap poverty noted in §3.2 (nflverse↔sleeper overlap is 0; the one real-overlap pairing is FantasyPros↔ESPN at 193/202), not a defect in the bridge itself. See the Unit 3 report for the full breakdown and what representative measurement would take. **Carry-over fixed:** `pipeline._apply_resolved_uids` looked up the placeholder row for a resolved decision with `fetchone()`, but the table's primary key is `(player_uid, source, as_of)` — more than one `as_of` can legitimately match `(player_uid, source)` alone (e.g. two pulls of the same source on different days, both still unresolved), so only the first was ever overwritten. Self-healing on the next run, not a stuck state, but still a correctness gap within one run. Changed to `fetchall()` and loop over every matching row; `test_apply_resolved_uids_updates_every_matching_as_of_row` covers it. The placeholder-uid contract is unchanged: unresolved rows are still found with `player_uid LIKE 'unresolved:%'`, never `IS NULL`. | closed |
| 2.3 | **The ≥98% exit criterion is measurable but NOT yet meaningfully measured.** End-to-end against `tests/fixtures/`, coverage is **20.35% (35/172 draft-relevant, 137 blocking)**. That is a property of the fixtures, not a resolver defect: each fixture was sampled independently, so cross-source overlap is near zero — nflverse↔sleeper is literally **0** on both native ids and `(merge_name, position)`; nflverse↔espn and nflverse↔fantasypros are 26/202. The one pairing with real overlap is FantasyPros↔ESPN at **193/202 (95.5%)**, reproducing §2.1 exactly. Compounding it, the `ffb_ids` fixture carries no `mfl_id`/position/team columns, so it seeds nothing at all. **What a representative measurement needs:** a full-universe `ffdraft players pull` against the live APIs (no sampling), then `ffdraft identity resolve && ffdraft doctor`. Until that runs, 20.35% is a floor artifact of the sample and the ≥98% criterion is *untested*, not *failed*. Do not tune thresholds against this number. | open — needs a live full pull |

## 3. Wiring left for after Task 17

From the plan's own "Wiring note for the executing engineer" — both commands are
deliberately thin shells because they can only be wired once real fixtures confirm payload
shapes.

| # | Item | Status |
|---|---|---|
| 3.1 | ~~`players pull`~~ **FIXED (`1defe58`, review fixes in `4275d22`).** Wired in `ffdraft/pipeline.py`: `pull_all` calls each adapter's `fetch`/`to_records`, writes the frame via `snapshot.write_snapshot` with `retention_class="reference"` (every source here is player-universe data; `yahoo_user` stays reserved for raw Yahoo bodies, still unwritten), and loads into `player_attributes`. **Placeholder-uid contract** (see `pipeline.UNRESOLVED_UID_PREFIX` / `_load_player_attributes`): DuckDB enforces NOT NULL on every PRIMARY KEY column, so `player_attributes.player_uid` cannot be left NULL at pull time. Instead each row is written as `unresolved:{source}:{source_player_id}`, a shape (`:` is not a legal registry-uid character) that can never collide with a real registry uid (`p` + exactly 5 digits). `ffdraft identity resolve` (§3.2) must find these rows with `player_uid LIKE 'unresolved:%'` — **not** `IS NULL` — and overwrite them once resolution assigns a real uid. A row whose source_player_id is null is skipped rather than loaded (fail-closed: two such rows would collide on the identical placeholder and crash the whole source via a duplicate-key error) and the skip count is surfaced on `PullResult.skipped_null_id` and in the CLI summary. | closed |
| 3.2 | ~~`identity resolve`~~ **FIXED (Unit 2).** Wired as `pipeline.resolve_all` in `ffdraft/pipeline.py`, called by a thin `ffdraft identity resolve`. Reads the newest 'ok' snapshot per source by `snapshot_log.pulled_at` (never the directory name, which carries a uuid suffix and is not recency-ordered). **Registry seeding** (the step that determines whether measured coverage is ~0% or real): `nflverse` and `ffb_ids` snapshots are registered as PLAYER entries via `reg.get_or_assign(...)` before any universe source is resolved; `fantasypros` contributes its crosswalk ids to `rz.build_seed_index` but is never registered as a seed itself (it is resolved as an ordinary universe source, same as sleeper/espn), which would otherwise let it resolve against its own freshly-added entries. A seed row with no `position` is skipped from registration (cannot form a natural key; pure noise otherwise) — in the committed unit fixtures this drops all of `ffb_ids` (that CSV carries no position/team/mfl_id columns at all, so it contributes nothing to seeding or the id index for this specific small sample, not a defect). Placeholder uids (`unresolved:{source}:{source_player_id}`) are replaced with real ones via a targeted `UPDATE ... WHERE player_uid = ? AND source = ?`; a resolved uid colliding with an already-occupied `(player_uid, source, as_of)` row is skipped and counted (`ResolveSummary.attribute_update_collisions`), not raised. Only `outcome='resolved'` decisions reach `player_xref`, via `INSERT ... ON CONFLICT (source, source_player_id) DO UPDATE` that preserves `first_seen_at` and advances only `last_seen_at`. No snapshots at all exits cleanly (`ResolveSummary.ran=False`) rather than reporting a hollow 0%. Idempotence (exit criterion 6) verified: re-running against the same snapshots produces a byte-identical `player_registry.csv`. **Measured coverage against the committed unit-test fixtures is 24.42% (148/606)** — an honest number driven by fixture-data poverty (the committed fixtures are small, independently-sampled files with almost no deliberate cross-source id/name overlap for skill players outside DST), not a resolver defect; see the Unit 2 report for the full breakdown. Real coverage against production-scale pulls remains to be measured once `doctor` wires the formal check (Unit 3). | closed |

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
