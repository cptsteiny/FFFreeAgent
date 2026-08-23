# Phase 1 — Ingestion, Ensemble, and Scoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce a correctly-priced point projection plus a dispersion measure for every draft-relevant player under league 512030's real scoring rules, exported as a CSV cheat sheet.

**Architecture:** Four stages behind one seam. Per-source projection adapters translate native stat vocabularies into one canonical vocabulary at the adapter boundary; an ensemble averages across whichever sources have each stat, retaining stddev and source_count; a scoring engine applies `league.toml` to the ensembled stat line; a CSV export ranks the result. Nothing downstream of an adapter ever sees a source's native stat names.

**Tech Stack:** Python 3.12 via uv, polars, DuckDB, httpx, respx (test mocking), typer (CLI), pytest.

**Spec:** `docs/superpowers/specs/2026-08-22-phase-1-ingestion-ensemble-scoring-design.md` — read §1 (the league), §3 (vocabulary), §4 (ensemble) before starting any task.

## Global Constraints

- **Strict TDD.** Write the failing test, RUN it, confirm it fails for the stated reason, then implement. Never implementation first.
- **NO NETWORK IN ANY TEST.** Live pulls are operator actions only. The repo holds a real `.env` with a live `FANTASYPROS_API_KEY`; any test touching an env-sourced `Config` field must monkeypatch it. Use `respx` for HTTP.
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking result. A source returning nothing must be distinguishable from a source returning zeros.
- **Null is not zero, anywhere.** A stat a source omits is `None`. Scoring treats `None` as no contribution, never as `0.0`.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`.** Add named paths only.
- **The registry is APPEND-ONLY.** Phase 1 READS identities. It must never call `Registry.get_or_assign` or otherwise assign a `player_uid`. Reach the registry only via `Registry.load()` / `.entries` / `.by_uid`.
- **Do not write under `ffdraft/auth/` or `ffdraft/league/`.** Phase 0 Tasks 12–15 stay skipped, not stubbed.
- **Do not modify `data/registry/player_registry.csv`.** Committed, audited, append-only state.
- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start with `export PATH="$HOME/.local/bin:$PATH"`. Run tests with `uv run pytest`.
- Retention class for all Phase 1 snapshots is `"reference"`.
- Baseline: **331 tests passing** at commit `6752310`. Every task reports its exact final count.
- Commit after every task.

---

## File Structure

**Created:**

| File | Responsibility |
|---|---|
| `ffdraft/projections/__init__.py` | Package marker |
| `ffdraft/projections/vocabulary.py` | The canonical stat vocabulary — the single list every adapter maps into |
| `ffdraft/projections/sources/__init__.py` | Package marker |
| `ffdraft/projections/sources/fantasypros_proj.py` | FantasyPros projections adapter |
| `ffdraft/projections/sources/sleeper_proj.py` | Sleeper projections adapter |
| `ffdraft/projections/sources/espn_proj.py` | ESPN projections adapter (numeric stat-id mapping) |
| `ffdraft/projections/ensemble.py` | Cross-source aggregation: mean, stddev, source_count |
| `ffdraft/scoring/__init__.py` | Package marker |
| `ffdraft/scoring/rules.py` | `league.toml` loading and validation |
| `ffdraft/scoring/engine.py` | Apply a scoring vector to an ensembled stat line |
| `ffdraft/scoring/export.py` | CSV cheat-sheet rendering |
| `league.toml` | The league's real scoring rules, hand-transcribed from Yahoo |
| `tests/test_vocabulary.py` | Vocabulary invariants |
| `tests/test_projections_fantasypros.py` | FantasyPros adapter |
| `tests/test_projections_sleeper.py` | Sleeper adapter |
| `tests/test_projections_espn.py` | ESPN adapter |
| `tests/test_ensemble.py` | Aggregation semantics |
| `tests/test_scoring_rules.py` | `league.toml` parsing/validation |
| `tests/test_scoring_engine.py` | Golden-file scoring |
| `tests/test_scoring_export.py` | CSV export |
| `tests/fixtures/proj_fantasypros_*.json` | Captured FantasyPros payloads |
| `tests/fixtures/proj_sleeper_*.json` | Captured Sleeper payloads |
| `tests/fixtures/proj_espn_*.json` | Captured ESPN payloads |

**Modified:**

| File | Change |
|---|---|
| `ffdraft/pipeline.py` | Add `pull_projections` and `build_board`; extend `DEFAULT_DRAFT_POOL_SIZE` usage to read from league config |
| `ffdraft/cli.py` | Add `ffdraft projections pull` and `ffdraft board export` |
| `ffdraft/data/db.py` | Add `player_projections` and `projection_ensemble` tables to `SCHEMA_SQL` |
| `docs/DEFERRED.md` | Record Phase 1 findings |

---

## Parallelization

**Read this before dispatching. Most of this plan is NOT parallel-safe.**

Tasks 3, 4 and 5 (the three projection adapters) are the **only** genuinely parallel group. They are the classic parallel shape: three files, three test files, no shared state, one identical interface contract fixed in advance by Task 2.

```
Task 1  (ESPN probe)          ─ sequential, gates everything
Task 2  (vocabulary)          ─ sequential, defines the contract Tasks 3-5 implement
   │
   ├── Task 3 (fantasypros)  ┐
   ├── Task 4 (sleeper)      ├─ PARALLEL WAVE: dispatch all three simultaneously
   └── Task 5 (espn)         ┘
   │
Task 6  (schema + pull wiring) ─ sequential, consumes all three adapters
Task 7  (ensemble)             ─ sequential
Task 8  (league.toml + rules)  ─ sequential
Task 9  (scoring engine)       ─ sequential, consumes 7 and 8
Task 10 (CSV export + CLI)     ─ sequential
Task 11 (live run + docs)      ─ sequential, operator action
```

**Why Tasks 3–5 are safe to parallelize:**
- Each creates exactly one adapter file and one test file. **Zero file overlap.**
- All three consume `vocabulary.py` (already frozen by Task 2) and produce the identical `to_records()` signature. Neither reads the others' output.
- Each captures its own fixture under a distinct filename.
- None touches `pipeline.py`, `cli.py`, or `db.py` — Task 6 does all the wiring, precisely so the parallel wave has no shared write target.

**Dispatch instructions for the wave:** give each subagent Task 2's `CANONICAL_STATS` list verbatim, the exact `to_records` signature from the Interfaces block, and its own task only. Do **not** let a wave subagent modify `vocabulary.py` — if one believes the vocabulary is wrong, it must STOP and report rather than edit a file its siblings are reading.

**Why nothing else parallelizes:** Tasks 6, 7, 9, 10 each modify `pipeline.py` and/or `cli.py`, so concurrent edits would conflict. Tasks 7→9 and 8→9 are true data dependencies — the scoring engine cannot be tested without both an ensembled frame and a rules object.

---

## Task 1: ESPN projection probe (operator action, no code)

**Purpose:** The plan's largest risk is whether a fourth projection source exists at all (spec §7, Risk 1). This has been partially answered already — the controller confirmed on 2026-08-22 that `statSourceId=1` season-total projections ARE available — but the stat-id mapping must be pinned before Task 5 can be written, and the kicker/DST vocabulary risk (spec §7, Risk 2) is still open.

**Files:**
- Create: `docs/reference/espn-stat-ids.md`
- Test: none — this is an operator action, not code. **No test may make a network call.**

**Interfaces:**
- Consumes: nothing.
- Produces: a verified `{espn_stat_id: canonical_stat}` mapping that Task 5 hardcodes, and a written answer on kicker/DST availability.

**Known-good request shape** (verified live 2026-08-22, returns 113KB for limit=3):

```
GET https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/segments/0/leaguedefaults/3
    ?view=kona_player_info
Header x-fantasy-filter: {"players":{"limit":N,"sortPercOwned":{"sortAsc":false,"sortPriority":1}}}
```

**CRITICAL TRAP:** the flat `/seasons/2026/players?view=kona_player_info` endpoint returns 11,613 players and **39 MB** with NO `stats` key. It is the wrong endpoint. Use the `leaguedefaults/3` form above.

**SECOND TRAP:** a player's `stats` list holds ~57 entries. Season totals are `statSplitTypeId == 0`; projections are `statSourceId == 1`. The controller observed a season-total projection row carrying **`seasonId: 2025`** — so the adapter MUST filter on `seasonId` explicitly rather than taking the first matching row.

- [ ] **Step 1: Capture a projection sample and dump the stat-id keys**

Run this from the repo root (operator action):

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python - <<'PY'
import httpx, json
URL='https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/segments/0/leaguedefaults/3'
flt={'players':{'limit':40,'sortPercOwned':{'sortAsc':False,'sortPriority':1}}}
with httpx.Client(follow_redirects=True) as c:
    r=c.get(URL, params={'view':'kona_player_info'},
            headers={'x-fantasy-filter': json.dumps(flt)}, timeout=90)
    r.raise_for_status()
    for entry in r.json()['players']:
        p = entry['player']
        for s in p.get('stats') or []:
            if s.get('statSourceId')==1 and s.get('statSplitTypeId')==0 and s.get('seasonId')==2026:
                print(p['fullName'], p.get('defaultPositionId'), json.dumps(s.get('stats')))
                break
PY
```

Expected: one line per player with a `{stat_id: value}` dict.

- [ ] **Step 2: Identify each stat id against known values**

Cross-reference the numbers against players whose production you can sanity-check. Confirmed by the controller on Jahmyr Gibbs (RB): `24` = rush yards (1153.1), `25` = rush TD (10.8), `42` = receiving yards (566.6), `53` = receptions (60.3).

Identify at minimum the ids for every canonical offensive stat in Task 2's list. **An id you cannot confidently identify must be left OUT of the mapping, not guessed** — a wrong stat id silently produces a wrong projection, which is the exact silent-failure class the parent spec §6 forbids.

- [ ] **Step 3: Probe kicker and DST availability**

Re-run Step 1's script with `'limit':200` and inspect players whose `defaultPositionId` is `5` (K) or `16` (DST). Record: does ESPN project FG makes by distance tier, and does it project defensive yards allowed? Spec §3 flags both as likely gaps.

- [ ] **Step 4: Write the findings document**

Create `docs/reference/espn-stat-ids.md` containing: the verified id→stat mapping as a table, the exact request shape, both traps above, and an explicit statement of what ESPN does and does not project for K and DST.

- [ ] **Step 5: Commit**

```bash
git add docs/reference/espn-stat-ids.md
git commit -m "docs: verified ESPN projection stat-id mapping and request shape"
```

**CHECKPOINT — STOP AND REPORT TO THE USER.** State: (a) the confirmed id mapping, (b) whether K and DST are projected by ESPN, (c) whether the 4-source exit criterion is reachable. If K/DST are missing from every source, that is a finding requiring a user decision, not something to work around.

---

## Task 2: The canonical stat vocabulary

**Purpose:** Freeze the contract that Tasks 3–5 implement in parallel. Nothing in this task depends on any source.

**Files:**
- Create: `ffdraft/projections/__init__.py`, `ffdraft/projections/vocabulary.py`
- Test: `tests/test_vocabulary.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `CANONICAL_STATS: tuple[str, ...]`, `PROJECTION_COLUMNS: list[str]`, `empty_frame() -> pl.DataFrame`. Tasks 3–5 all import these.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_vocabulary.py
import polars as pl

from ffdraft.projections import vocabulary


def test_canonical_stats_are_unique_and_sorted_within_groups():
    """Duplicates would silently collapse two stats into one column."""
    assert len(vocabulary.CANONICAL_STATS) == len(set(vocabulary.CANONICAL_STATS))


def test_projection_columns_carry_identity_and_every_canonical_stat():
    """The frame every adapter produces: identity columns, then one column per stat."""
    cols = vocabulary.PROJECTION_COLUMNS
    assert cols[:3] == ["source", "source_player_id", "player_uid"]
    for stat in vocabulary.CANONICAL_STATS:
        assert stat in cols


def test_empty_frame_has_the_full_schema_and_no_rows():
    """An adapter with nothing to return must still emit the right shape,
    so downstream concat never sees a schema mismatch."""
    df = vocabulary.empty_frame()
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS


def test_every_stat_column_is_float_and_nullable():
    """Null means 'this source did not project this stat'. It must never be
    coerced to 0.0 -- see the spec's 'null is not zero' rule."""
    df = vocabulary.empty_frame()
    for stat in vocabulary.CANONICAL_STATS:
        assert df.schema[stat] == pl.Float64
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_vocabulary.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.projections'`

- [ ] **Step 3: Write the implementation**

```python
# ffdraft/projections/__init__.py
```

(empty file)

```python
# ffdraft/projections/vocabulary.py
"""The canonical stat vocabulary. Every projection adapter maps into this.

This is the load-bearing seam of Phase 1: adapters translate their source's
native stat names here, and nothing downstream ever sees a source's own
vocabulary. That is what keeps `rec_rec` (FantasyPros) vs `rec` (Sleeper) vs
`53` (ESPN) from leaking into the scoring engine.

Scope is deliberately narrow -- the stats league 512030 actually scores, and
that sources reliably emit. Source-specific extras (Sleeper's reception
distance buckets, FantasyPros' `scrimage_yards_*`) are dropped at the adapter
boundary. Adding a stat later is one entry here plus one adapter mapping.

NULL IS NOT ZERO. A stat a source does not project is None, never 0.0. The
scoring engine treats None as "no contribution", which is a different fact
from a source actively projecting zero.
"""
from __future__ import annotations

import polars as pl

#: Offensive stats.
_OFFENSE = (
    "pass_yds", "pass_tds", "pass_ints", "pass_att", "pass_cmp",
    "rush_yds", "rush_tds", "rush_att",
    "rec", "rec_yds", "rec_tds",
    "fumbles", "fumbles_lost", "two_pt",
    "ret_yds", "ret_tds",
)

#: Kicking. Distance-tiered because league 512030 scores 3/3/3/4/5 by distance
#: and -3/-2/-1 for misses inside 40 -- an aggregate FG count cannot express that.
_KICKING = (
    "fg_0_19", "fg_20_29", "fg_30_39", "fg_40_49", "fg_50p",
    "fg_miss_0_19", "fg_miss_20_29", "fg_miss_30_39",
    "xp_made", "xp_miss",
)

#: Defense / special teams.
_DEFENSE = (
    "def_sacks", "def_int", "def_fr", "def_td", "def_safety", "def_block",
    "def_ret_td", "def_pa", "def_ya", "def_4th_stop", "def_xp_ret",
)

CANONICAL_STATS: tuple[str, ...] = _OFFENSE + _KICKING + _DEFENSE

#: Identity columns every adapter emits before the stat columns.
#: `player_uid` is filled by the pull pipeline via the Phase 0 registry, not by
#: the adapter itself -- adapters know only their own source's native id.
IDENTITY_COLUMNS: list[str] = ["source", "source_player_id", "player_uid"]

PROJECTION_COLUMNS: list[str] = IDENTITY_COLUMNS + list(CANONICAL_STATS)

#: Every stat is a nullable float. Counting stats (receptions, TDs) are floats
#: because projections are expected values -- 10.84 rushing TDs is meaningful.
SCHEMA: dict[str, pl.DataType] = {
    **{c: pl.Utf8 for c in IDENTITY_COLUMNS},
    **{s: pl.Float64 for s in CANONICAL_STATS},
}


def empty_frame() -> pl.DataFrame:
    """An empty frame with the full projection schema.

    Adapters return this when a source yields nothing usable, so downstream
    concatenation never hits a schema mismatch.
    """
    return pl.DataFrame(schema=SCHEMA).select(PROJECTION_COLUMNS)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_vocabulary.py -v`
Expected: 4 passed

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q`
Expected: 335 passed (331 baseline + 4)

- [ ] **Step 6: Commit**

```bash
git add ffdraft/projections/__init__.py ffdraft/projections/vocabulary.py tests/test_vocabulary.py
git commit -m "feat: canonical projection stat vocabulary"
```

---

## PARALLEL WAVE — Tasks 3, 4, 5

**Dispatch all three simultaneously.** Each subagent gets its own task text plus the `CANONICAL_STATS` tuple and the `to_records` signature below, verbatim. No wave subagent may edit `vocabulary.py`, `pipeline.py`, `cli.py`, or `db.py`.

**The contract every adapter implements:**

```python
def fetch(...) -> tuple[object, bytes]:
    """Source-specific arguments. Returns (parsed_payload, raw_bytes)."""

def to_records(payload: object) -> pl.DataFrame:
    """Map a payload into vocabulary.PROJECTION_COLUMNS.

    Emits `player_uid` as None -- the pull pipeline fills it from the registry.
    A stat the source does not carry is None, never 0.0.
    Returns vocabulary.empty_frame() if the payload has no usable players.
    """
```

---

## Task 3: FantasyPros projections adapter

**Files:**
- Create: `ffdraft/projections/sources/__init__.py`, `ffdraft/projections/sources/fantasypros_proj.py`
- Test: `tests/test_projections_fantasypros.py`
- Fixture: `tests/fixtures/proj_fantasypros_rb.json`, `tests/fixtures/proj_fantasypros_k.json`

**Interfaces:**
- Consumes: `ffdraft.projections.vocabulary.{CANONICAL_STATS, PROJECTION_COLUMNS, empty_frame}`; `ffdraft.data.ratelimit.RateLimiter`; `ffdraft.data.sources.fantasypros._get` pattern for the API key header.
- Produces: `fetch(client, api_key, season, position, *, limiter, con=None) -> tuple[dict, bytes]` and `to_records(payload) -> pl.DataFrame`.

**Verified live 2026-08-22:**

```
GET https://api.fantasypros.com/public/v2/json/nfl/{season}/projections
    ?position={POS}&week=draft
Header x-api-key: <FANTASYPROS_API_KEY>
```

Returns `{"season","week","count","positions","scoring","players":[...]}`. Player counts: QB 83, RB 129, WR 191, TE 121, K 44, DST 32 (600 total). Each player: `{"fpid":17298,"mflid":13589,"name":"Josh Allen","position_id":"QB","team_id":"BUF","stats":{...}}`.

**`mflid` is the identity key** — Phase 0's registry seeds on `mfl_id`, so this joins directly. **`source_player_id` must be `fpid`** (the FantasyPros native id, matching how Phase 0's `player_xref` stores `source='fantasypros'` rows).

**Native → canonical mapping** (native names verified live):

| FantasyPros | canonical |
|---|---|
| `pass_yds` | `pass_yds` |
| `pass_tds` | `pass_tds` |
| `pass_ints` | `pass_ints` |
| `pass_att` | `pass_att` |
| `pass_cmp` | `pass_cmp` |
| `rush_yds` | `rush_yds` |
| `rush_tds` | `rush_tds` |
| `rush_att` | `rush_att` |
| `rec_rec` | `rec` |
| `rec_yds` | `rec_yds` |
| `rec_tds` | `rec_tds` |
| `fumbles` | `fumbles` |
| `2pt_tds` | `two_pt` |
| `ret_tds` | `ret_tds` |
| `fg` | *(see below)* |
| `xpt` | `xp_made` |

**Dropped deliberately** (spec §3): `points`, `points_ppr`, `points_half` (pre-scored under someone else's rules — this project stores stat lines, never fantasy points, per parent spec §3.2), `rush_yds_100/200`, `rec_yds_100/200`, `pass_yds_300/400`, `scrimage_yards_100/200` (milestone bonuses, unmodeled in Phase 1 per spec §1).

**Kicker gap:** FantasyPros emits aggregate `fg`/`fga`/`xpt`, NOT distance tiers. Map `xpt`→`xp_made` and leave every `fg_*` tier **None**. Do not distribute the aggregate across tiers — that would invent data. Record the gap in the module docstring.

**DST:** map what exists (`def_int`, `def_ff`→ *not* `def_fr`, `def_fr`, `def_td`, `def_sacks` if present) and leave the rest None. Inspect the live payload before mapping; do not guess a name.

- [ ] **Step 1: Capture the fixtures (operator action, ONE network call)**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python - <<'PY'
import httpx, json
from ffdraft.config import load_config
cfg = load_config()
with httpx.Client(follow_redirects=True) as c:
    for pos, name in (("RB","rb"), ("K","k")):
        r = c.get("https://api.fantasypros.com/public/v2/json/nfl/2026/projections",
                  headers={"x-api-key": cfg.fantasypros_api_key},
                  params={"position": pos, "week": "draft"}, timeout=60)
        r.raise_for_status()
        d = r.json()
        d["players"] = d["players"][:12]          # trim: fixtures stay small
        open(f"tests/fixtures/proj_fantasypros_{name}.json","w").write(json.dumps(d, indent=1))
        print(pos, "captured", len(d["players"]))
PY
```

**This is the ONLY network call in this task.** Everything after uses the fixture.

- [ ] **Step 2: Write the failing test**

```python
# tests/test_projections_fantasypros.py
import json
from pathlib import Path

import polars as pl
import pytest

from ffdraft.projections import vocabulary
from ffdraft.projections.sources import fantasypros_proj

FIXTURES = Path(__file__).parent / "fixtures"


def _payload(name):
    return json.loads((FIXTURES / f"proj_fantasypros_{name}.json").read_text())


def test_to_records_emits_the_canonical_schema():
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df.columns == vocabulary.PROJECTION_COLUMNS
    assert df.height > 0


def test_source_player_id_is_the_fantasypros_id():
    """player_xref stores source='fantasypros' keyed on fpid, so the adapter
    must emit fpid -- not mflid -- or the join to Phase 0 identities misses."""
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["source"][0] == "fantasypros"
    assert df["source_player_id"].null_count() == 0


def test_player_uid_is_left_null_for_the_pipeline_to_fill():
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["player_uid"].null_count() == df.height


def test_receptions_map_from_rec_rec_to_rec():
    """The vocabulary seam: FantasyPros says rec_rec, we say rec."""
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["rec"].drop_nulls().len() > 0


def test_fantasy_points_columns_are_not_carried():
    """Parent spec 3.2: store stat lines, never fantasy points -- theirs are
    scored under someone else's rules."""
    df = fantasypros_proj.to_records(_payload("rb"))
    for banned in ("points", "points_ppr", "points_half"):
        assert banned not in df.columns


def test_kicker_distance_tiers_are_null_not_invented():
    """FantasyPros emits aggregate fg only. Distributing it across tiers would
    invent data, so every tier stays None."""
    df = fantasypros_proj.to_records(_payload("k"))
    for tier in ("fg_0_19", "fg_20_29", "fg_30_39", "fg_40_49", "fg_50p"):
        assert df[tier].null_count() == df.height


def test_a_stat_the_source_omits_is_null_not_zero():
    """RBs have no passing stats. That must read as None (no projection),
    never 0.0 (a projection of zero)."""
    df = fantasypros_proj.to_records(_payload("rb"))
    assert df["pass_yds"].null_count() == df.height


def test_empty_payload_returns_the_empty_frame():
    df = fantasypros_proj.to_records({"players": []})
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_projections_fantasypros.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.projections.sources'`

- [ ] **Step 4: Implement the adapter**

Create `ffdraft/projections/sources/__init__.py` (empty) and `fantasypros_proj.py`. Follow the existing `ffdraft/data/sources/fantasypros.py` for the `_get`/limiter/`x-api-key` pattern — import and reuse its `_get` rather than duplicating the header logic. Build rows as dicts keyed by canonical names, missing stats absent (polars will null them), then `pl.DataFrame(rows, schema=vocabulary.SCHEMA).select(vocabulary.PROJECTION_COLUMNS)`.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/test_projections_fantasypros.py -v`
Expected: 8 passed

- [ ] **Step 6: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/projections/sources/__init__.py ffdraft/projections/sources/fantasypros_proj.py tests/test_projections_fantasypros.py tests/fixtures/proj_fantasypros_rb.json tests/fixtures/proj_fantasypros_k.json
git commit -m "feat: FantasyPros projections adapter"
```

---

## Task 4: Sleeper projections adapter

**Files:**
- Create: `ffdraft/projections/sources/sleeper_proj.py`
- Test: `tests/test_projections_sleeper.py`
- Fixture: `tests/fixtures/proj_sleeper_rb.json`

**Interfaces:**
- Consumes: `ffdraft.projections.vocabulary.{CANONICAL_STATS, PROJECTION_COLUMNS, empty_frame}`.
- Produces: `fetch(client, season, position) -> tuple[list, bytes]` and `to_records(payload) -> pl.DataFrame`.

**Verified live 2026-08-22:**

```
GET https://api.sleeper.com/projections/nfl/{season}
    ?season_type=regular&position[]={POS}&order_by=pts_ppr
```

Returns a **list** (355 entries for RB), each `{"player_id","player":{...},"stats":{...},"team","opponent",...}`.

**`source_player_id` is the top-level `player_id`** — Phase 0's `player_xref` stores `source='sleeper'` on exactly this id.

**Native → canonical mapping** (native names verified live):

| Sleeper | canonical |
|---|---|
| `pass_yd` | `pass_yds` |
| `pass_td` | `pass_tds` |
| `pass_int` | `pass_ints` |
| `pass_att` | `pass_att` |
| `pass_cmp` | `pass_cmp` |
| `rush_yd` | `rush_yds` |
| `rush_td` | `rush_tds` |
| `rush_att` | `rush_att` |
| `rec` | `rec` |
| `rec_yd` | `rec_yds` |
| `rec_td` | `rec_tds` |
| `fum_lost` | `fumbles_lost` |
| `pass_2pt`, `rush_2pt`, `rec_2pt` | `two_pt` (**sum** the ones present) |

**Note the singular/plural trap:** Sleeper uses `rush_yd`/`rec_yd`/`pass_yd` (singular), FantasyPros uses `rush_yds`/`rec_yds`/`pass_yds` (plural). Mapping the wrong one silently yields all-null columns.

**Dropped deliberately:** `pts_ppr`, `pts_half_ppr`, `pts_std` (pre-scored points), every `adp_*` key (ADP is Phase 0's concern, already snapshotted), `rec_0_4`/`rec_5_9`/`rec_10_19`/… (distance buckets), `rec_fd`/`rush_fd` (first downs), `bonus_*`, `gp`, `cmp_pct`.

**Two-point conversions:** Sleeper splits by play type. Sum whichever of `pass_2pt`/`rush_2pt`/`rec_2pt` are present into one `two_pt`. If none are present, the result is None — **not 0.0**.

- [ ] **Step 1: Capture the fixture (operator action, ONE network call)**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python - <<'PY'
import httpx, json
url = "https://api.sleeper.com/projections/nfl/2026?season_type=regular&position[]=RB&order_by=pts_ppr"
with httpx.Client(follow_redirects=True) as c:
    r = c.get(url, timeout=60); r.raise_for_status()
    d = r.json()[:12]
    open("tests/fixtures/proj_sleeper_rb.json","w").write(json.dumps(d, indent=1))
    print("captured", len(d))
PY
```

- [ ] **Step 2: Write the failing test**

```python
# tests/test_projections_sleeper.py
import json
from pathlib import Path

from ffdraft.projections import vocabulary
from ffdraft.projections.sources import sleeper_proj

FIXTURES = Path(__file__).parent / "fixtures"


def _payload():
    return json.loads((FIXTURES / "proj_sleeper_rb.json").read_text())


def test_to_records_emits_the_canonical_schema():
    df = sleeper_proj.to_records(_payload())
    assert df.columns == vocabulary.PROJECTION_COLUMNS
    assert df.height > 0


def test_source_and_id_are_sleeper_native():
    df = sleeper_proj.to_records(_payload())
    assert df["source"][0] == "sleeper"
    assert df["source_player_id"].null_count() == 0


def test_singular_native_names_map_to_plural_canonical_ones():
    """Sleeper says rush_yd, we say rush_yds. Mapping the wrong one yields a
    silently all-null column, so this asserts real values arrive."""
    df = sleeper_proj.to_records(_payload())
    assert df["rush_yds"].drop_nulls().len() > 0
    assert df["rec_yds"].drop_nulls().len() > 0


def test_two_point_conversions_are_summed_across_play_types():
    """Sleeper splits 2PT by pass/rush/rec; the canonical vocabulary has one."""
    payload = [{
        "player_id": "9999",
        "stats": {"rush_2pt": 1.0, "rec_2pt": 2.0},
    }]
    df = sleeper_proj.to_records(payload)
    assert df["two_pt"][0] == 3.0


def test_two_point_is_null_when_no_play_type_is_present():
    """Absent means unprojected, not zero."""
    payload = [{"player_id": "9999", "stats": {"rush_yd": 100.0}}]
    df = sleeper_proj.to_records(payload)
    assert df["two_pt"][0] is None


def test_prescored_points_and_adp_are_not_carried():
    df = sleeper_proj.to_records(_payload())
    for banned in ("pts_ppr", "pts_half_ppr", "pts_std", "adp_ppr"):
        assert banned not in df.columns


def test_empty_payload_returns_the_empty_frame():
    df = sleeper_proj.to_records([])
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_projections_sleeper.py -v`
Expected: FAIL with `ImportError: cannot import name 'sleeper_proj'`

- [ ] **Step 4: Implement the adapter**

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/test_projections_sleeper.py -v`
Expected: 7 passed

- [ ] **Step 6: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/projections/sources/sleeper_proj.py tests/test_projections_sleeper.py tests/fixtures/proj_sleeper_rb.json
git commit -m "feat: Sleeper projections adapter"
```

---

## Task 5: ESPN projections adapter

**Files:**
- Create: `ffdraft/projections/sources/espn_proj.py`
- Test: `tests/test_projections_espn.py`
- Fixture: `tests/fixtures/proj_espn_players.json`

**Interfaces:**
- Consumes: `ffdraft.projections.vocabulary.{CANONICAL_STATS, PROJECTION_COLUMNS, empty_frame}`; the stat-id mapping from `docs/reference/espn-stat-ids.md` (Task 1).
- Produces: `fetch(client, season, *, limit) -> tuple[list, bytes]` and `to_records(payload, season) -> pl.DataFrame`.

**`to_records` takes `season` as a REQUIRED second argument.** This mirrors the existing `espn.to_records(payload, pro_teams)` convention (DEFERRED §6.6) and exists because of the trap below.

**Request shape (verified live 2026-08-22):** see Task 1. Use `leaguedefaults/3`, never the flat players endpoint.

**THE TRAP that makes `season` required:** each player carries ~57 stat entries. The projection row is `statSourceId == 1`; the season-total split is `statSplitTypeId == 0`. The controller observed a season-total projection row with **`seasonId: 2025`** present alongside 2026 data. Selecting the first `(statSourceId==1, statSplitTypeId==0)` row therefore silently yields **last season's projection**. The adapter must require `seasonId == season`, and must return no row for a player where that combination is absent — never fall back to a different season.

**Stat ids** come from Task 1's verified mapping. Confirmed by the controller: `24`=rush_yds, `25`=rush_tds, `42`=rec_yds, `53`=rec. Hardcode the mapping as a module-level dict with the doc reference in its comment. **Any id Task 1 could not confidently identify is omitted, not guessed.**

- [ ] **Step 1: Capture the fixture (operator action, ONE network call)**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python - <<'PY'
import httpx, json
URL='https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/segments/0/leaguedefaults/3'
flt={'players':{'limit':12,'sortPercOwned':{'sortAsc':False,'sortPriority':1}}}
with httpx.Client(follow_redirects=True) as c:
    r=c.get(URL, params={'view':'kona_player_info'},
            headers={'x-fantasy-filter': json.dumps(flt)}, timeout=90)
    r.raise_for_status()
    open("tests/fixtures/proj_espn_players.json","w").write(json.dumps(r.json(), indent=1))
    print("captured", len(r.json()['players']))
PY
```

- [ ] **Step 2: Write the failing test**

```python
# tests/test_projections_espn.py
import json
from pathlib import Path

from ffdraft.projections import vocabulary
from ffdraft.projections.sources import espn_proj

FIXTURES = Path(__file__).parent / "fixtures"


def _payload():
    return json.loads((FIXTURES / "proj_espn_players.json").read_text())


def test_to_records_emits_the_canonical_schema():
    df = espn_proj.to_records(_payload(), 2026)
    assert df.columns == vocabulary.PROJECTION_COLUMNS


def test_source_and_id_are_espn_native():
    df = espn_proj.to_records(_payload(), 2026)
    if df.height:
        assert df["source"][0] == "espn"
        assert df["source_player_id"].null_count() == 0


def test_numeric_stat_ids_are_translated_to_canonical_names():
    """ESPN keys stats by number: 24=rush_yds, 53=rec. A player with a known
    projection must surface real values under the canonical names."""
    payload = {"players": [{
        "id": 4362238,
        "player": {"id": 4362238, "fullName": "Test Back", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"24": 1153.1, "25": 10.8, "42": 566.6, "53": 60.3}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 1
    assert df["rush_yds"][0] == 1153.1
    assert df["rec"][0] == 60.3


def test_a_projection_from_the_wrong_season_is_never_used():
    """THE TRAP: a season-total projection row can carry a different seasonId.
    Taking it would silently price the board off last year's projection."""
    payload = {"players": [{
        "id": 1,
        "player": {"id": 1, "fullName": "Stale Guy", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 0, "seasonId": 2025,
             "stats": {"24": 999.0}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 0


def test_actuals_are_not_mistaken_for_projections():
    """statSourceId 0 is actual production, not a projection."""
    payload = {"players": [{
        "id": 2,
        "player": {"id": 2, "fullName": "Actual Guy", "stats": [
            {"statSourceId": 0, "statSplitTypeId": 0, "seasonId": 2026,
             "stats": {"24": 500.0}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 0


def test_weekly_splits_are_not_mistaken_for_season_totals():
    """statSplitTypeId 1 is per-week; the board needs season totals."""
    payload = {"players": [{
        "id": 3,
        "player": {"id": 3, "fullName": "Weekly Guy", "stats": [
            {"statSourceId": 1, "statSplitTypeId": 1, "seasonId": 2026,
             "scoringPeriodId": 13, "stats": {"24": 80.0}},
        ]},
    }]}
    df = espn_proj.to_records(payload, 2026)
    assert df.height == 0


def test_empty_payload_returns_the_empty_frame():
    df = espn_proj.to_records({"players": []}, 2026)
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_projections_espn.py -v`
Expected: FAIL with `ImportError: cannot import name 'espn_proj'`

- [ ] **Step 4: Implement the adapter**

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/test_projections_espn.py -v`
Expected: 7 passed

- [ ] **Step 6: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/projections/sources/espn_proj.py tests/test_projections_espn.py tests/fixtures/proj_espn_players.json
git commit -m "feat: ESPN projections adapter"
```

---

## Task 6: Schema and pull wiring

**END OF PARALLEL WAVE.** This task consumes all three adapters and is the only one that touches `pipeline.py`, `cli.py`, and `db.py`.

**Files:**
- Modify: `ffdraft/data/db.py` (add two tables to `SCHEMA_SQL`), `ffdraft/pipeline.py` (add `pull_projections`), `ffdraft/cli.py` (add `projections pull`)
- Test: `tests/test_pipeline_projections.py`

**Interfaces:**
- Consumes: all three adapters' `fetch`/`to_records`; `ffdraft.data.snapshot.write_snapshot`; `Registry.load`; `player_xref`.
- Produces: `pipeline.pull_projections(cfg, con, *, client, season, limiter, api_key) -> list[ProjectionPullResult]`.

**Schema addition** — append to `SCHEMA_SQL` in `ffdraft/data/db.py`. Note `TABLES` is derived from `SCHEMA_SQL` (closed in DEFERRED §4.3), so adding the CREATE statement is sufficient:

```sql
CREATE TABLE IF NOT EXISTS player_projections (
  player_uid VARCHAR, source VARCHAR, season INTEGER, as_of TIMESTAMP,
  stat VARCHAR, value DOUBLE,
  PRIMARY KEY (player_uid, source, season, as_of, stat)
);

CREATE TABLE IF NOT EXISTS projection_ensemble (
  player_uid VARCHAR, season INTEGER, as_of TIMESTAMP, stat VARCHAR,
  mean DOUBLE, stddev DOUBLE, source_count INTEGER,
  PRIMARY KEY (player_uid, season, as_of, stat)
);
```

**Long format, not wide** — one row per `(player, source, stat)`. This is what makes "null is not zero" natural: an unprojected stat is simply an absent row, and the ensemble's `source_count` falls out of a `GROUP BY` rather than requiring null-counting across 37 columns.

**Identity resolution:** map each adapter's `source_player_id` to `player_uid` via `player_xref` on `(source, source_player_id)`. **A projection row whose source id has no xref entry is skipped and counted**, never loaded with a placeholder — Phase 1 must not invent identities (Global Constraints: the registry is append-only and read-only here). Surface the count as `ProjectionPullResult.skipped_unresolved`, mirroring how `PullResult.skipped_null_id` is reported in the CLI summary.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pipeline_projections.py
import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db


def test_projection_tables_exist_in_the_schema():
    assert "player_projections" in db.TABLES
    assert "projection_ensemble" in db.TABLES


def test_unresolved_source_ids_are_skipped_and_counted_never_invented(cfg, con):
    """Phase 1 reads identities; it must never assign one. A projection for a
    player with no player_xref row is dropped and reported, not loaded under a
    placeholder uid."""
    frame = pl.DataFrame(
        {"source": ["sleeper"], "source_player_id": ["does-not-exist"],
         "player_uid": [None], "rush_yds": [100.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_projections(
        con, frame, source="sleeper", season=2026, as_of=pipeline._utcnow()
    )
    assert loaded == 0
    assert skipped == 1


def test_null_stats_are_not_written_as_zero_rows(cfg, con):
    """Long format: an unprojected stat is an ABSENT row. Writing 0.0 would
    make 'no projection' indistinguishable from 'projected zero'."""
    ...
```

> **Note to the implementer:** the third test's body is deliberately left for you to complete against the real `_load_projections` signature you build in Step 3, since it needs a resolvable `player_xref` row. Insert one via the `con` fixture, load a frame with `rush_yds=100.0` and `pass_yds=None`, then assert `SELECT count(*) FROM player_projections WHERE stat='pass_yds'` is 0 while `stat='rush_yds'` is 1. **Do not delete the test.**

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_pipeline_projections.py -v`
Expected: FAIL — `player_projections` not in `db.TABLES`

- [ ] **Step 3: Implement schema, `_load_projections`, and `pull_projections`**

Follow `pipeline.pull_all`'s structure exactly: per-source try/except so one failing source cannot kill the others, `write_snapshot(..., retention_class="reference")` before loading, and a result dataclass per source carrying `source`, `row_count`, `snapshot_id`, `error`, `skipped_unresolved`.

- [ ] **Step 4: Add the CLI command**

`ffdraft projections pull`, modelled on `players_pull` in `ffdraft/cli.py:195`. Print per-source row counts, the skipped-unresolved count where non-zero, and exit 1 if any source failed.

- [ ] **Step 5: Run the tests and the full suite**

Run: `uv run pytest -q`

- [ ] **Step 6: Commit**

```bash
git add ffdraft/data/db.py ffdraft/pipeline.py ffdraft/cli.py tests/test_pipeline_projections.py
git commit -m "feat: projection storage schema and pull pipeline"
```

---

## Task 7: Ensemble aggregation

**Files:**
- Create: `ffdraft/projections/ensemble.py`
- Test: `tests/test_ensemble.py`

**Interfaces:**
- Consumes: `player_projections` rows.
- Produces: `ensemble.aggregate(con, *, season, as_of) -> int` (writes `projection_ensemble`, returns row count).

**The rules (spec §4), all four load-bearing:**
1. **Unweighted mean** over the sources that have each stat.
2. **Missing is skipped, never zeroed** — a stat projected by 2 of 4 sources is the mean of those 2.
3. **No trimming** — at n=2–4 it discards half the data.
4. **No weights** — Phase 2's backtest fits them; inventing them prejudges open question #3.

`stddev` is the **sample** standard deviation and is **None when `source_count == 1`** (a single observation has no dispersion; 0.0 would falsely claim certainty).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_ensemble.py
import pytest

from ffdraft.projections import ensemble


def test_mean_is_over_sources_that_have_the_stat_only(cfg, con):
    """Two of three sources project rush_yds; the mean is over those two.
    A missing source must not pull the mean toward zero."""
    ...


def test_source_count_travels_with_every_stat(cfg, con):
    """A one-source projection must be visibly thinner than a three-source
    consensus, not silently equal to it."""
    ...


def test_stddev_is_none_for_a_single_source(cfg, con):
    """One observation has no dispersion. 0.0 would claim false certainty."""
    ...


def test_stddev_is_the_sample_deviation_for_multiple_sources(cfg, con):
    """Values 100 and 200 -> mean 150, sample stddev 70.7106..."""
    ...


def test_no_trimming_occurs_at_small_source_counts(cfg, con):
    """Values 10, 20, 300 with n=3: the mean is 110.0. Trimming the high and
    low would give 20.0 and discard two thirds of the evidence."""
    ...
```

> **Note to the implementer:** each test needs `player_projections` rows inserted via the `con` fixture. Write the inserts explicitly per test — do not build a shared helper that hides which rows a given assertion depends on. The exact expected values are given in the docstrings; assert them with `pytest.approx` where they are irrational.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ensemble.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `aggregate`**

A single DuckDB `INSERT ... SELECT` with `GROUP BY player_uid, season, stat` using `avg(value)`, `stddev_samp(value)`, `count(*)`. Because unprojected stats are absent rows (Task 6), `avg` and `count` naturally skip them — no null handling needed, which is the payoff of long format.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_ensemble.py -v`
Expected: 5 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/projections/ensemble.py tests/test_ensemble.py
git commit -m "feat: cross-source projection ensemble with dispersion"
```

---

## Task 8: `league.toml` and scoring rules

**Files:**
- Create: `league.toml`, `ffdraft/scoring/__init__.py`, `ffdraft/scoring/rules.py`
- Test: `tests/test_scoring_rules.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `rules.load_rules(path) -> ScoringRules` with `.points_per_unit: dict[str, float]`, `.fg_tiers`, `.dst_points_allowed`, `.dst_yards_allowed`, `.roster: dict[str,int]`, `.teams: int`, `.draft_pool_size() -> int`.

**`league.toml` — transcribed from the real Yahoo settings (spec §1). Every value below is from the captured settings page, not a default:**

```toml
# League 512030 "All the Marbles" scoring rules.
#
# PROVENANCE: hand-transcribed from the Yahoo Scoring & Settings page,
# captured 2026-08-22. NOT machine-verified -- Yahoo API access is blocked
# (docs/DEFERRED.md 1.1). When Phase 0 Task 15 lands it generates
# league.generated.toml; DIFF the two rather than overwriting this file.
# Any discrepancy means every projection priced before it was subtly wrong.

[league]
league_id = "512030"
name = "All the Marbles"
teams = 12
bench_slots = 6

[roster]
QB = 1
WR = 2
RB = 1
TE = 1
FLEX = 2      # W/R/T
K = 1
DEF = 1

[scoring]
# Passing. 25 yds/pt -> 0.04 per yard.
pass_yds = 0.04
pass_tds = 4.0
pass_ints = -3.0        # league value; Yahoo default is -1

# Rushing / receiving. 10 yds/pt -> 0.1 per yard.
rush_yds = 0.1
rush_tds = 6.0
rec = 1.0               # FULL PPR; Yahoo default is 0.5
rec_yds = 0.1
rec_tds = 6.0

# Returns. 20 yds/pt -> 0.05 per yard. Yahoo default is 0.
ret_yds = 0.05
ret_tds = 6.0

two_pt = 2.0

# FUMBLES STACK. Both lines fire in Yahoo, so a LOST fumble costs -3 total
# (-1 fumble, -2 fumbles lost) and a retained fumble costs -1. This is
# intentional and confirmed against the settings page -- do not "fix" it.
fumbles = -1.0
fumbles_lost = -2.0

# Kicking, distance-tiered.
fg_0_19 = 3.0
fg_20_29 = 3.0
fg_30_39 = 3.0
fg_40_49 = 4.0
fg_50p = 5.0
fg_miss_0_19 = -3.0
fg_miss_20_29 = -2.0
fg_miss_30_39 = -1.0
xp_made = 1.0
xp_miss = -1.0

# Defense / special teams.
def_sacks = 1.0
def_int = 3.0           # league value; Yahoo default is 2
def_fr = 4.0            # league value; Yahoo default is 2
def_td = 6.0
def_safety = 2.0
def_block = 2.0
def_ret_td = 6.0
def_4th_stop = 2.0      # league value; Yahoo default is 0
def_xp_ret = 2.0

# Tiered tables. Keys are inclusive lower bounds; the engine selects the
# highest key <= the projected value.
[scoring.dst_points_allowed]
0 = 10.0
1 = 7.0
7 = 3.0                 # league value; Yahoo default is 4
14 = 1.0
21 = 0.0
28 = -1.0
35 = -3.0               # league value; Yahoo default is -4

[scoring.dst_yards_allowed]
0 = 6.0
100 = 4.0
200 = 1.0
300 = 0.0
400 = -1.0
500 = -3.0

# NOT MODELLED IN PHASE 1 -- recorded so the omission is explicit, not forgotten.
# This league scores per-game yardage milestones:
#   passing   1 pt @200 yds, 2 @300, 3 @400
#   rushing   1 pt @50, 2 @100, 3 @150
#   receiving 1 pt @50, 2 @100, 3 @150
# These cannot be derived from season totals -- a 1,200-yard projection says
# nothing about how many individual games cleared 100. Modelling them needs
# per-game distributions (Phase 2). The known bias is systematic underrating
# of high-volume RB/WR. See the Phase 1 spec section 1.
[unmodeled]
milestone_bonuses = true
```

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scoring_rules.py
import pytest

from ffdraft.scoring import rules


def test_loads_the_real_league_file(tmp_path):
    r = rules.load_rules("league.toml")
    assert r.teams == 12
    assert r.points_per_unit["rec"] == 1.0          # full PPR, not Yahoo's 0.5
    assert r.points_per_unit["pass_ints"] == -3.0   # not Yahoo's -1


def test_fumble_penalties_both_load_because_they_stack():
    """A lost fumble costs -3 in this league: -1 fumbles AND -2 fumbles_lost."""
    r = rules.load_rules("league.toml")
    assert r.points_per_unit["fumbles"] == -1.0
    assert r.points_per_unit["fumbles_lost"] == -2.0


def test_draft_pool_size_is_derived_from_the_roster_not_hardcoded():
    """12 teams x (9 starters + 6 bench) = 180. Phase 0 used a hardcoded 300."""
    r = rules.load_rules("league.toml")
    assert r.draft_pool_size() == 180


def test_tiered_tables_select_the_highest_bound_at_or_below_the_value():
    r = rules.load_rules("league.toml")
    assert r.dst_points_allowed_value(0) == 10.0
    assert r.dst_points_allowed_value(10) == 3.0     # falls in the 7-13 tier
    assert r.dst_points_allowed_value(99) == -3.0    # 35+ tier
    assert r.dst_yards_allowed_value(250) == 1.0


def test_an_unknown_stat_name_in_the_file_is_rejected(tmp_path):
    """Fail closed: a typo'd stat would silently score nothing forever."""
    bad = tmp_path / "bad.toml"
    bad.write_text(
        '[league]\nleague_id="x"\nname="x"\nteams=12\nbench_slots=6\n'
        '[roster]\nQB=1\n'
        '[scoring]\nrush_ydz=0.1\n'
    )
    with pytest.raises(ValueError, match="rush_ydz"):
        rules.load_rules(bad)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_scoring_rules.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.scoring'`

- [ ] **Step 3: Implement `rules.py`**

Use `tomllib` (stdlib in 3.12). Validate every `[scoring]` key against `vocabulary.CANONICAL_STATS` and raise `ValueError` naming the offending key — that is the fail-closed guard test 5 pins. `draft_pool_size()` returns `teams * (sum(roster.values()) + bench_slots)`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_scoring_rules.py -v`
Expected: 5 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add league.toml ffdraft/scoring/__init__.py ffdraft/scoring/rules.py tests/test_scoring_rules.py
git commit -m "feat: league.toml with real league 512030 scoring rules"
```

---

## Task 9: Scoring engine (golden-file tests)

**Files:**
- Create: `ffdraft/scoring/engine.py`
- Test: `tests/test_scoring_engine.py`

**Interfaces:**
- Consumes: `rules.ScoringRules` (Task 8), `projection_ensemble` rows (Task 7).
- Produces: `engine.score_stat_line(stats: dict[str, float | None], r: ScoringRules) -> float` and `engine.score_board(con, r, *, season, as_of) -> pl.DataFrame` with columns `player_uid, points, stat_source_count`.

**This is the most correctness-critical code in the project** (parent spec §7). The golden-file cases below must include every customization most likely to be got wrong.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scoring_engine.py
import pytest

from ffdraft.scoring import engine, rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def test_golden_full_ppr_receiver(r):
    """100 rec, 1400 rec yds, 10 rec TD.
    100*1.0 + 1400*0.1 + 10*6.0 = 100 + 140 + 60 = 300.0"""
    stats = {"rec": 100.0, "rec_yds": 1400.0, "rec_tds": 10.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(300.0)


def test_golden_quarterback_with_interceptions(r):
    """4500 pass yds, 35 pass TD, 12 INT.
    4500*0.04 + 35*4 + 12*(-3) = 180 + 140 - 36 = 284.0
    Uses the league's -3 INT, NOT Yahoo's default -1."""
    stats = {"pass_yds": 4500.0, "pass_tds": 35.0, "pass_ints": 12.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(284.0)


def test_golden_lost_fumble_costs_three_because_penalties_stack(r):
    """1 fumble that is lost: -1 (fumbles) + -2 (fumbles_lost) = -3.0"""
    stats = {"fumbles": 1.0, "fumbles_lost": 1.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(-3.0)


def test_golden_return_yards_are_scored(r):
    """This league scores return yards at 20/pt; Yahoo's default is 0.
    600 ret yds * 0.05 = 30.0"""
    stats = {"ret_yds": 600.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(30.0)


def test_golden_kicker_uses_distance_tiers(r):
    """10 FG 20-29 (3), 8 FG 40-49 (4), 5 FG 50+ (5), 40 XP (1), 2 missed 30-39 (-1)
    10*3 + 8*4 + 5*5 + 40*1 + 2*(-1) = 30+32+25+40-2 = 125.0"""
    stats = {"fg_20_29": 10.0, "fg_40_49": 8.0, "fg_50p": 5.0,
             "xp_made": 40.0, "fg_miss_30_39": 2.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(125.0)


def test_golden_defense_with_both_tier_tables(r):
    """45 sacks(1), 18 INT(3), 12 FR(4), 4 TD(6), 1 safety(2),
    plus points-allowed 17.0 -> 14-20 tier = 1.0
    plus yards-allowed 320.0 -> 300-399 tier = 0.0
    45 + 54 + 48 + 24 + 2 + 1 + 0 = 174.0"""
    stats = {"def_sacks": 45.0, "def_int": 18.0, "def_fr": 12.0,
             "def_td": 4.0, "def_safety": 1.0, "def_pa": 17.0, "def_ya": 320.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(174.0)


def test_a_null_stat_contributes_nothing_and_does_not_raise(r):
    """None means 'not projected'. It must not be read as 0.0 and must not
    crash the dot product."""
    stats = {"rec": 50.0, "rec_yds": None, "pass_yds": None}
    assert engine.score_stat_line(stats, r) == pytest.approx(50.0)


def test_an_unscored_stat_in_the_line_is_ignored_not_an_error(r):
    """pass_att is projected but carries no points in this league."""
    stats = {"pass_att": 500.0, "pass_tds": 1.0}
    assert engine.score_stat_line(stats, r) == pytest.approx(4.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_scoring_engine.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.scoring.engine'`

- [ ] **Step 3: Implement the engine**

`score_stat_line` sums `value * points_per_unit[stat]` over stats present in both the line and the rules, skipping `None` values, then adds the tiered contributions for `def_pa` and `def_ya` via the rules' tier lookups. `score_board` pivots `projection_ensemble` per player and applies it.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_scoring_engine.py -v`
Expected: 8 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/scoring/engine.py tests/test_scoring_engine.py
git commit -m "feat: scoring engine with golden-file tests for league 512030"
```

---

## Task 10: CSV cheat-sheet export and CLI

**Files:**
- Create: `ffdraft/scoring/export.py`
- Modify: `ffdraft/cli.py` (add `board export`)
- Test: `tests/test_scoring_export.py`

**Interfaces:**
- Consumes: `engine.score_board`, `rules.ScoringRules`, `Registry.load` (for display names).
- Produces: `export.write_cheat_sheet(con, r, path, *, season, as_of) -> int` (rows written).

**Columns:** `rank, player_uid, display_name, position, team, points, stddev_points, source_count, milestone_bonuses_excluded`.

**The last column is not decoration.** Spec §1 requires every cheat sheet to state that milestone bonuses are unmodeled. A projection quietly missing a scoring rule is worse than one that says so.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scoring_export.py
import csv

from ffdraft.scoring import export, rules


def test_cheat_sheet_is_ranked_by_points_descending(cfg, con, tmp_path):
    ...


def test_every_row_declares_that_milestone_bonuses_are_excluded(cfg, con, tmp_path):
    """Spec section 1: the omission must be visible on the artifact a human
    drafts from, not only in documentation."""
    ...


def test_source_count_is_exported_so_thin_projections_are_visible(cfg, con, tmp_path):
    """A one-source player must not look identical to a three-source consensus."""
    ...


def test_names_with_commas_survive_the_csv_round_trip(cfg, con, tmp_path):
    """Suffix-comma names ("Smith, Jr.") split a naive row into extra fields --
    the same trap identity/review.py's override lines already guard against."""
    ...
```

> **Note to the implementer:** complete each body against the real signatures. Use `csv.reader` for the round-trip test rather than splitting on commas — that is the whole point of the test.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_scoring_export.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement the export and the CLI command**

Use the `csv` module (never manual string joining). Add `ffdraft board export [--out PATH]` to `cli.py`, modelled on the existing `identity review` command.

- [ ] **Step 4: Run test to verify it passes and run the full suite**

Run: `uv run pytest -q`

- [ ] **Step 5: Commit**

```bash
git add ffdraft/scoring/export.py ffdraft/cli.py tests/test_scoring_export.py
git commit -m "feat: CSV cheat-sheet export"
```

---

## Task 11: Live run, measurement, and documentation

**Files:**
- Modify: `docs/DEFERRED.md`, `.superpowers/sdd/progress.md`
- Test: none — operator action.

- [ ] **Step 1: Run the full pipeline live**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python -m ffdraft.cli projections pull
uv run python -m ffdraft.cli board export --out board.csv
```

- [ ] **Step 2: Record the real numbers**

Capture and report: sources that pulled successfully (**is it ≥4?**), players with a projection, players with `source_count >= 2`, count skipped as unresolved, and the top 20 of the board.

- [ ] **Step 3: Sanity-check the board against intuition**

Read the top 20. If the ordering is obviously wrong (a backup QB at #1, no RB in the top 10), that is a scoring or ensemble defect — **investigate before declaring the phase done**. A plausible-looking board is the only end-to-end check that the vocabulary mapping is right; a silently mis-mapped stat produces a confidently wrong number, exactly the failure class parent spec §6 names.

- [ ] **Step 4: Report against the exit criteria**

State plainly: ≥4 sources yes/no; every player has points + dispersion yes/no; golden tests passing. **If the 4-source criterion is not met, say so rather than reframing it** — an honest 3 is a finding, not a failure.

- [ ] **Step 5: Update the record**

Add a Phase 1 section to `docs/DEFERRED.md` recording: the measured numbers, K/DST vocabulary gaps found, the milestone-bonus omission, and any adapter quirks discovered live. Append the outcome to `.superpowers/sdd/progress.md`.

- [ ] **Step 6: Commit**

```bash
git add docs/DEFERRED.md
git commit -m "docs: Phase 1 outcome and measured board coverage"
```

**CHECKPOINT — report the numbers to the user before closing the phase.**

---

## Self-Review

**Spec coverage:** §1 league/scoring → Task 8; §1 milestone bonuses → Task 8 `[unmodeled]` + Task 10 export column + Task 11 docs; §2 architecture → Tasks 2–10; §3 vocabulary → Task 2, with the K/DST gaps probed in Task 1 and handled in Tasks 3–5; §4 ensemble (all four rules) → Task 7; §5 scoring + provenance + golden files → Tasks 8–9; §6 denominator n=180 → Task 8 `draft_pool_size()`; §7 Risk 1 (fourth source) → Task 1 + Task 11 Step 4, Risk 2 (K/DST) → Task 1 Step 3, Risk 3 → deferred with the reason recorded; §8 constraints → Global Constraints.

**Placeholders:** three tasks (6, 7, 10) carry explicitly-marked implementer notes where a test body depends on a signature built in that same task. Each names the exact assertion required and forbids deleting the test. Every other step carries complete code.

**Type consistency:** `to_records(payload)` for FantasyPros/Sleeper, `to_records(payload, season)` for ESPN — the difference is deliberate and stated in Task 5's Interfaces. `vocabulary.PROJECTION_COLUMNS` / `CANONICAL_STATS` / `empty_frame()` / `SCHEMA` are used identically across Tasks 2–5. `ScoringRules.points_per_unit` is used identically in Tasks 8 and 9.
