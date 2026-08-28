# Phase 2.5 + Phase 3 — Draft-Day Tool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn Phase 2's ranked board into a live draft-day tool — you type in picks as they happen, and it tells you who to take next and why.

**Architecture:** Four sequential stages, each independently useful and shippable on its own. **2.5** closes two structural gaps found by Phase 2's review (a recurring key seam, and a missing ADP standard deviation that `survival` is specified on). **3a** is the decision engine: board state, survival curves, roster marginal value, VONA, and a CLI you can actually draft from. **3b** is the operator surface: tier cliffs, offline mode, and the dashboard. **3c** is Yahoo live sync, which is blocked and stays optional.

**Tech Stack:** Python 3.12 via uv, polars, DuckDB, httpx, respx (test mocking), typer (CLI), FastAPI + SSE (dashboard, stage 3b), pytest.

**Spec:** `docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md` — read §2.2–2.3 (why survival re-fitting matters), §3.3 (the valuation ladder), §5.2 (module responsibilities), §5.3 (draft runtime), §6 (failure modes), §7.1 (phase-exit verification), §8 Phase 3.
**Replan:** `docs/superpowers/specs/2026-08-27-replan-after-phase-2.md` — the 9-day context and why the ordering is what it is.

---

## Priority model — nothing is dropped

**Draft day is Sat 2026-09-05.** Every stage below gets built. The ordering exists so that *if* time runs out, what is finished is a coherent tool rather than a half-wired one.

| Stage | Deliverable | Status if time runs out |
|---|---|---|
| **2.5** (Tasks 1–3) | Structural fixes + real ADP stddev | Must finish. ~1 day. Everything downstream inherits it |
| **3a** (Tasks 4–10) | The decision engine + draft CLI | **This is the draft-day tool.** Stop here and you can draft |
| **3b** (Tasks 11–14) | Tier cliffs, offline mode, dashboard | Better ergonomics for the same decisions |
| **3c** (Tasks 15–17) | Yahoo live sync | Blocked on a credential; slots in unchanged if it lands |

**Hard checkpoint: a full dry run on the real board no later than Thu 2026-09-03.** That is the re-aimed Phase 3 exit criterion. Whatever stage is complete on that date is what gets used, and two days of slack remain.

---

## Global Constraints

Every task's requirements implicitly include this section.

- **Strict TDD.** Write the failing test, RUN it, confirm it fails for the stated reason, then implement. Never implementation first.
- **NO NETWORK IN ANY TEST.** Live pulls are operator actions only. The repo holds a real `.env` with a live `FANTASYPROS_API_KEY`; any test touching an env-sourced `Config` field must monkeypatch it. Use `respx` for HTTP.
- **Null is not zero, anywhere.** An unprojected stat, an absent baseline, an absent dispersion, an unknown ADP are all `None`. Never `0.0`.
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking result. Every significant defect in Phases 0–2 was silent and passed a green suite.
- **`DST` is the canonical position code, not `DEF`.** `league.toml`'s roster key says `DEF`; `identity.normalize.normalize_position` maps `DEF`/`D/ST` → `DST`. After Task 1 this is handled once inside `ScoringRules` — do not add a second normalization site.
- **The registry is APPEND-ONLY and READ-ONLY here.** Never call `Registry.get_or_assign`. Reach it via `Registry.load()` / `.entries` / `.by_uid` only. The `player_registry` DB table is vestigial (0 rows) — never join it.
- **NEVER `con.executemany` over row tuples.** DuckDB probes for `pandas` on every `execute()`; pandas is not installed, so each probe walks the whole import path and fails — measured **649× slower** at 4,080 rows. Use one `INSERT ... SELECT read_parquet()` via a temp file; `board._write_player_value` is the pattern.
- **When building a polars frame for that parquet handoff, INFER dtypes — never declare `pl.Datetime("us")`.** It silently drops the timezone. Relatedly, the DuckDB timezone round-trip is **not symmetric**: reading a naive `TIMESTAMP` as UTC is fine, but writing a tz-aware value back stores LOCAL time (this cost a rollback during Phase 2's backfill).
- **`.pl()` on a duckdb result FAILS** — pyarrow is not installed. Use `fetchall()` and build the polars frame yourself. Do NOT add pyarrow or pandas.
- **No silent defaults for `strategy`.** `league.toml`'s `[valuation] baseline_strategy = "adp_cutoff"` is the *validated* default and may be read as one; a hardcoded fallback elsewhere may not.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`.** Add named paths only. Never commit `board.csv`.
- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start with `export PATH="$HOME/.local/bin:$PATH"`. Run tests with `uv run pytest`.
- The console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing player names with accents, or you get a spurious `UnicodeEncodeError` that is not a real failure.
- **Baseline: 690 tests passing at commit `f863681`.** Every task reports its exact final count.
- Commit after every task, then `git show --stat HEAD` to confirm scope.

## Phase-exit verification (parent spec §7.1 — binds this plan)

Thirteen significant defects across three phases **all passed a green test suite**. Before this plan is declared done, all four must be satisfied:

1. **Live-data invariants** stated and checked against the real DB, not fixtures.
2. **Mutation-test every guard** — break what it protects, confirm a test fails.
3. **Reproduce load-bearing claims independently** — the recurring trap is a fixture that cannot express the failure.
4. **Check the artifact does not refute itself** — state one internal consistency check and run it.

---

## File Structure

**Created:**

| File | Responsibility |
|---|---|
| `ffdraft/data/sources/ffcalculator.py` | FFCalculator ADP adapter — the only source of real ADP `stdev` |
| `ffdraft/engine/survival.py` | P(player available at pick k), from ADP mean + stddev |
| `ffdraft/engine/roster.py` | Roster state → marginal value per position |
| `ffdraft/engine/recommend.py` | VONA: combines survival, marginal value and tier cliffs into a ranked list with reasons |
| `ffdraft/live/__init__.py` | Draft runtime package |
| `ffdraft/live/state.py` | Draft state: who is picked, whose turn, my roster |
| `ffdraft/live/session.py` | Persist/restore a draft session (offline mode) |
| `ffdraft/live/dashboard.py` | FastAPI + SSE surface |
| `ffdraft/live/yahoo_sync.py` | Yahoo poller and pick-event diffing (stage 3c) |

**Modified:**

| File | Change |
|---|---|
| `ffdraft/scoring/rules.py` | Normalize roster keys once, at construction (Task 1) |
| `ffdraft/engine/types.py` | Drop the now-redundant normalization in `starter_slots`; add `DraftState`/`Recommendation` contracts |
| `ffdraft/pipeline.py` | Wire the FFCalculator pull |
| `ffdraft/cli.py` | `draft` command group |

---

# STAGE 2.5 — Structural fixes (Tasks 1–3)

**Why first:** Task 1 prevents a fifth instance of a defect that has already shipped four times, and every later task in this plan writes code that consumes the dict it fixes. Task 2 unblocks `survival`, which is the heart of 3a. Neither is large; both are much more expensive after the code that depends on them exists.

---

## Task 1: Normalize roster keys inside `ScoringRules`

**Files:**
- Modify: `ffdraft/scoring/rules.py` (the `load_rules` return, ~line 106)
- Modify: `ffdraft/engine/types.py` (`starter_slots`, ~line 52)
- Test: `tests/test_scoring_rules.py`, `tests/test_engine_types.py`

**Interfaces:**
- Produces: `ScoringRules.roster` is keyed by **canonical position codes** (`DST`, never `DEF`), with non-position slots (`FLEX`) passed through unchanged. Every consumer — `types.starter_slots`, `draft_sim._open_slots`, `roster_score._starting_slots`, and Task 8's `roster.marginal_value` — can now read it directly.

**Context you need.** This exact seam has caused **four** shipped defects: the `BN` bench-slot mismatch (40% of every roster silently unscoreable), `DEF` in `draft_sim` (all 32 defenses undraftable, raised at pick 169 of 180), `DEF` in `roster_score` (a drafted defense would score 0 all season), and `DEF` in `types.starter_slots` (DST replacement level became the *best* defense; 31 of 32 went negative). Each was fixed at the call site. This task fixes the class.

`identity.normalize.normalize_position` maps `DEF`/`D/ST` → `DST`. `types.NON_POSITION_SLOTS` (a `frozenset({"FLEX", "BN"})`) already names the exception.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_scoring_rules.py
def test_roster_keys_are_canonical_positions_not_the_leagues_spelling():
    """THE SEAM THAT CAUSED FOUR DEFECTS, closed at the source.

    `league.toml` spells the defense slot `DEF`; the canonical code is `DST`,
    which is what the registry, every board and every `player_value` row
    carry. Normalizing at construction means no consumer can read a raw
    `DEF` -- previously each of the four consumers had to remember, and the
    fourth did not, silently, for months.

    `FLEX` is a SLOT, not a position, and must pass through untouched or
    flex allocation loses its slot count.
    """
    from ffdraft.scoring import rules

    r = rules.load_rules("league.toml")

    assert "DST" in r.roster, f"expected canonical DST, got {sorted(r.roster)}"
    assert "DEF" not in r.roster, "the league's DEF spelling must not survive"
    assert r.roster["DST"] == 1
    assert r.roster["FLEX"] == 2      # slot, not a position -- unnormalized
    assert r.roster["QB"] == 1
    # The SHAPE is unchanged -- this is a rename, not a re-count.
    assert sum(r.roster.values()) == 9
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_scoring_rules.py::test_roster_keys_are_canonical_positions_not_the_leagues_spelling -v`
Expected: FAIL with `assert 'DST' in {'QB': 1, 'WR': 2, 'RB': 1, 'TE': 1, 'FLEX': 2, 'K': 1, 'DEF': 1}`

- [ ] **Step 3: Normalize at construction**

In `ffdraft/scoring/rules.py`, replace `roster={k: int(v) for k, v in roster.items()}` in the `load_rules` return with:

```python
        roster=_canonical_roster(roster),
```

and add above `load_rules`:

```python
def _canonical_roster(roster: dict[str, object]) -> dict[str, int]:
    """Roster slots keyed by CANONICAL position codes.

    `league.toml` spells the defense slot `DEF`; `identity.normalize` maps
    DEF/D-ST to `DST`, which is what the registry, every board and every
    `player_value` row carry. Normalizing HERE, once, is what stops the seam
    that has already produced four separate defects -- each one a consumer
    that read this dict and forgot to normalize:

      * bench slots filed under "BN" made 40% of every roster unscoreable
      * draft_sim's `DEF` made all 32 defenses undraftable (raised at pick
        169 of 180)
      * roster_score's `DEF` would have scored a drafted defense 0 all season
      * starter_slots' `DEF` made the DST replacement level the BEST defense,
        so 31 of 32 defenses priced negative

    `FLEX` (and `BN`) are SLOTS, not positions: `normalize_position` has no
    business mapping them, and mapping them would lose the flex slot count.
    """
    from ffdraft.engine.types import NON_POSITION_SLOTS
    from ffdraft.identity.normalize import normalize_position

    out: dict[str, int] = {}
    for slot, count in roster.items():
        key = slot if slot in NON_POSITION_SLOTS else normalize_position(slot)
        if key in out:
            raise ValueError(
                f"roster slots {slot!r} and another entry both normalize to"
                f" {key!r}; league.toml must not name the same position twice"
            )
        out[key] = int(count)
    return out
```

> **Import note:** import both inside the function. `ffdraft.engine.types` imports `ScoringRules` from this module at module scope, so a top-level import here is a circular import.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_scoring_rules.py -v`
Expected: PASS

- [ ] **Step 5: Remove the now-redundant normalization in `starter_slots`**

`types.starter_slots` normalizes its own copy (added when the fourth defect was found). With Task 1 that is dead weight, and two normalization sites is exactly the drift this task exists to prevent. Replace its body with:

```python
    # Keys are ALREADY canonical -- `ScoringRules` normalizes at construction
    # (see `rules._canonical_roster` for the four defects that motivated it).
    # Do NOT re-normalize here: a second site is how the two spellings drift
    # apart again.
    return {slot: count * r.teams for slot, count in r.roster.items()}
```

Keep `tests/test_engine_types.py::test_starter_slots_uses_the_canonical_dst_key_not_leagues_def` exactly as it is — it now passes for a better reason, and it is the regression guard if anyone reverts Task 1.

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -q`
Expected: **690 passed** (+1 new = 691). Report the exact count.

> If `test_engine_baseline.py` or `test_backtest_*` fail here, that is a real signal, not noise: something was depending on the raw `DEF` spelling. Investigate rather than adjusting the test.

- [ ] **Step 7: Mutation-test the guard**

Revert `_canonical_roster` to `{k: int(v) for k, v in roster.items()}`, run `uv run pytest tests/test_scoring_rules.py tests/test_engine_types.py -q`, and confirm **both** the new test and `test_starter_slots_uses_the_canonical_dst_key_not_leagues_def` fail. Restore, confirm `git diff` is clean, and record both outputs in the task report.

- [ ] **Step 8: Commit**

```bash
git add ffdraft/scoring/rules.py ffdraft/engine/types.py tests/test_scoring_rules.py
git commit -m "fix: normalize roster keys once, inside ScoringRules"
```

---

## Task 2: FFCalculator ADP adapter

**Files:**
- Create: `ffdraft/data/sources/ffcalculator.py`
- Modify: `ffdraft/pipeline.py`, `ffdraft/cli.py`
- Test: `tests/test_sources_ffcalculator.py`

**Interfaces:**
- Produces: `ffcalculator.fetch(client, *, teams, year, limiter, con) -> tuple[list, bytes]` and `ffcalculator.to_adp(payload) -> pl.DataFrame` with columns `ffcalculator_id, display_name, merge_name, position, team_abbr, adp, adp_stdev, adp_high, adp_low, times_drafted`.
- Consumes: `ratelimit.request_with_backoff`, `identity.normalize.{merge_name, normalize_position, normalize_team}`, `identity.dst.lookup_dst`.

**Why this exists.** Parent spec §5.2 specifies `survival` as *"P(available at pick k) from ADP mean + **stddev**, logistic CDF"*. **Neither ingested ADP source has a stddev** — FantasyPros and Sleeper both emit a bare point `adp`. FFCalculator has it, is free and unauthenticated, and is drawn from **real drafts** rather than an expert consensus.

**Verified live 2026-08-27 — do not re-derive:**

```
GET https://fantasyfootballcalculator.com/api/v1/adp/ppr?teams=12&year=2026
HTTP 200
{"players": [...]}   # 267 entries
fields: adp, adp_formatted, bye, high, low, name, player_id, position, stdev, team, times_drafted
  {"name": "Jahmyr Gibbs",   "position": "RB", "team": "DET", "adp": 1.5, "stdev": 0.7, ...}
  {"name": "Bijan Robinson", "position": "RB", "team": "ATL", "adp": 2.2, "stdev": 0.6, ...}
  {"name": "Puka Nacua",     "position": "WR", "team": "LAR", "adp": 3.1, "stdev": 0.8, ...}
```

Attribution is requested by the provider — put it in the module docstring.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_sources_ffcalculator.py
import polars as pl
import pytest

from ffdraft.data.sources import ffcalculator


def _payload():
    """Shaped exactly like the live response, verified 2026-08-27."""
    return {
        "status": "Success",
        "players": [
            {"player_id": 4321, "name": "Jahmyr Gibbs", "position": "RB",
             "team": "DET", "adp": 1.5, "stdev": 0.7, "high": 1, "low": 4,
             "times_drafted": 812, "bye": 5},
            {"player_id": 9876, "name": "Bijan Robinson", "position": "RB",
             "team": "ATL", "adp": 2.2, "stdev": 0.6, "high": 1, "low": 5,
             "times_drafted": 790, "bye": 12},
            # A team defense: the position code is DEF upstream, DST canonical.
            {"player_id": 5555, "name": "Denver Broncos", "position": "DEF",
             "team": "DEN", "adp": 120.4, "stdev": 14.2, "high": 96, "low": 168,
             "times_drafted": 310, "bye": 14},
        ],
    }


def test_to_adp_carries_the_stdev_survival_needs():
    """The ONLY reason this source exists.

    FantasyPros and Sleeper both emit a bare point `adp`; `survival` is
    specified on ADP mean AND stddev. A frame that silently dropped `stdev`
    would look complete and leave the curve unfittable.
    """
    frame = ffcalculator.to_adp(_payload())

    assert "adp_stdev" in frame.columns
    gibbs = frame.filter(pl.col("merge_name") == "jahmyrgibbs").to_dicts()[0]
    assert gibbs["adp"] == pytest.approx(1.5)
    assert gibbs["adp_stdev"] == pytest.approx(0.7)
    assert gibbs["times_drafted"] == 812


def test_team_defenses_get_the_canonical_dst_code():
    """Upstream says DEF; DST is canonical. This seam has caused four defects."""
    frame = ffcalculator.to_adp(_payload())
    den = frame.filter(pl.col("team_abbr") == "DEN").to_dicts()[0]
    assert den["position"] == "DST"


def test_a_missing_stdev_is_null_never_zero():
    """Null is not zero. A 0.0 stdev is a claim of PERFECT market consensus --
    the survival curve would become a step function and report a player as
    certainly available right up to their ADP, then certainly gone."""
    payload = _payload()
    payload["players"][0]["stdev"] = None
    frame = ffcalculator.to_adp(payload)
    gibbs = frame.filter(pl.col("merge_name") == "jahmyrgibbs").to_dicts()[0]
    assert gibbs["adp_stdev"] is None


def test_an_empty_player_list_fails_closed():
    """An empty ADP frame is indistinguishable at a glance from a real one,
    and would silently make every survival curve flat."""
    with pytest.raises(ValueError, match="no players"):
        ffcalculator.to_adp({"status": "Success", "players": []})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_sources_ffcalculator.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.data.sources.ffcalculator'`

- [ ] **Step 3: Implement the adapter**

```python
# ffdraft/data/sources/ffcalculator.py
"""FantasyFootballCalculator ADP -- the project's THIRD ADP source, and the
only one that carries a STANDARD DEVIATION.

WHY THIS SOURCE EXISTS. `engine.survival` is specified (parent spec 5.2) as
"P(available at pick k) from ADP mean + stddev, logistic CDF". FantasyPros
and Sleeper both emit a bare point `adp` and nothing else, so the stddev half
of that specification had no data behind it. This source supplies it.

It is also the better substrate on its own terms: FFCalculator's numbers come
from REAL MOCK AND LIVE DRAFTS (`times_drafted` is the sample size behind each
row), where FantasyPros' ADP is an expert consensus. A survival curve models
what a ROOM will do, so a distribution measured from rooms is the right prior.

Verified live 2026-08-27: HTTP 200, 267 players for teams=12&year=2026.
Free, no authentication, commercial use permitted.

ATTRIBUTION (requested by the provider): ADP data courtesy of
Fantasy Football Calculator -- https://fantasyfootballcalculator.com

POSITION CODES: team defenses arrive as `DEF`; `DST` is canonical here. Route
them through `lookup_dst` like every other adapter so the team abbreviation
and position agree with the registry.
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

BASE = "https://fantasyfootballcalculator.com/api/v1/adp/ppr"

#: Mirrors `fantasypros.ADP_COLUMNS` in spirit, plus the three fields that are
#: the entire reason this source is ingested. `times_drafted` is the sample
#: size behind `adp_stdev` -- a stdev over 12 drafts is not the same claim as
#: one over 800, and `survival` is entitled to know which it has.
ADP_COLUMNS = [
    "ffcalculator_id", "display_name", "merge_name", "position", "team_abbr",
    "adp", "adp_stdev", "adp_high", "adp_low", "times_drafted",
]


def fetch(
    client: httpx.Client,
    *,
    teams: int,
    year: int,
    limiter: RateLimiter,
    con=None,
) -> tuple[list, bytes]:
    """One request; the endpoint returns every position at once."""
    resp = request_with_backoff(
        client, "GET", BASE, limiter=limiter, con=con, source="ffcalculator",
        params={"teams": teams, "year": year},
    )
    return resp.json(), resp.content


def _float_or_none(value: object) -> float | None:
    """NULL IS NOT ZERO. A 0.0 stdev claims perfect market consensus, which
    would make the survival curve a step function: certainly available right
    up to the ADP, then certainly gone. Absent means unknown."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def to_adp(payload: object) -> pl.DataFrame:
    """ADP frame with the dispersion `survival` needs.

    Raises on an empty player list: an empty ADP frame is indistinguishable
    at a glance from a real one and would flatten every survival curve.
    """
    players = payload.get("players") if isinstance(payload, dict) else None
    if not players:
        raise ValueError(
            "ffcalculator returned no players -- refusing to emit an empty ADP"
            " frame. Check the `teams` and `year` parameters."
        )

    rows = []
    for p in players:
        name = p.get("name")
        if not name:
            continue
        team = p.get("team")
        position = p.get("position")

        dst = lookup_dst(name) or (lookup_dst(team) if team else None)
        if dst is not None or (position and normalize_position(position) == "DST"):
            display = dst.display_name if dst else name
            team_abbr = dst.team_abbr if dst else normalize_team(team or "")
            pos = "DST"
        else:
            display = name
            team_abbr = normalize_team(team or "")
            pos = normalize_position(position or "")

        rows.append(
            {
                "ffcalculator_id": str(p.get("player_id") or ""),
                "display_name": display,
                "merge_name": merge_name(display),
                "position": pos,
                "team_abbr": team_abbr,
                "adp": _float_or_none(p.get("adp")),
                "adp_stdev": _float_or_none(p.get("stdev")),
                "adp_high": _float_or_none(p.get("high")),
                "adp_low": _float_or_none(p.get("low")),
                "times_drafted": int(p.get("times_drafted") or 0),
            }
        )

    return pl.DataFrame(rows, schema={
        "ffcalculator_id": pl.Utf8, "display_name": pl.Utf8,
        "merge_name": pl.Utf8, "position": pl.Utf8, "team_abbr": pl.Utf8,
        "adp": pl.Float64, "adp_stdev": pl.Float64, "adp_high": pl.Float64,
        "adp_low": pl.Float64, "times_drafted": pl.Int64,
    })
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_sources_ffcalculator.py -v`
Expected: PASS (4 tests)

- [ ] **Step 5: Wire the pull into `pipeline` and the CLI**

Add to `ffdraft/pipeline.py` (follow `pull_all`'s existing snapshot-then-load shape; entity `"adp_ffcalculator"`, retention class `"reference"`):

```python
FFCALCULATOR_ADP_ENTITY = "adp_ffcalculator"


def pull_ffcalculator_adp(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    *,
    client: httpx.Client,
    teams: int,
    year: int,
    limiter: RateLimiter,
) -> SnapshotMeta:
    """Snapshot FFCalculator's ADP. Its OWN entity, never the shared `adp`.

    The live board's `adp` entity is read by newest-snapshot with no source
    filter, so writing a third source's frame there would bury the other two.
    This is the same scoping mistake that misfiled the historical ADP
    snapshots during Phase 2 (DEFERRED 8.x) -- a season-or-source-scoped
    entity is the fix, not a convention anyone has to remember.
    """
    payload, _raw = ffcalculator.fetch(
        client, teams=teams, year=year, limiter=limiter, con=con
    )
    frame = ffcalculator.to_adp(payload)
    return snapshot.write_snapshot(
        cfg, con, "ffcalculator", FFCALCULATOR_ADP_ENTITY, frame,
        retention_class="reference",
    )
```

Add a `ffdraft adp pull` CLI command that calls it and prints the row count, the count of non-null `adp_stdev`, and the median `times_drafted`.

- [ ] **Step 6: Run the full suite, then pull live (operator action)**

```bash
uv run pytest -q
PYTHONIOENCODING=utf-8 uv run python -m ffdraft.cli adp pull --teams 12 --year 2026
```

Expected: ~267 rows, **non-null `adp_stdev` on essentially all of them**. Report the three numbers. If `adp_stdev` is null on more than a handful, STOP and report — that is the one thing this source exists to provide.

- [ ] **Step 7: Verify identity resolution against the registry**

```bash
PYTHONIOENCODING=utf-8 uv run python -c "
from ffdraft.config import load_config
from ffdraft.data import db
from ffdraft.identity.registry import Registry
import polars as pl, pathlib
cfg=load_config(); con=db.connect(cfg)
p=con.execute(\"SELECT path FROM snapshot_log WHERE entity='adp_ffcalculator' ORDER BY pulled_at DESC LIMIT 1\").fetchone()[0]
f=pl.read_parquet(pathlib.Path(cfg.root)/p/'data.parquet')
reg={e.merge_name for e in Registry.load(cfg).entries}
hit=f.filter(pl.col('merge_name').is_in(list(reg)))
print(f'{hit.height} of {f.height} resolve against the registry')
print(f.filter(~pl.col('merge_name').is_in(list(reg))).select('display_name','position').head(10))
"
```

Report the hit rate and eyeball the misses. **Do not** add registry entries — it is append-only and read-only here. Unresolved rows are dropped and counted, exactly as every other adapter does.

- [ ] **Step 8: Commit**

```bash
git add ffdraft/data/sources/ffcalculator.py tests/test_sources_ffcalculator.py ffdraft/pipeline.py ffdraft/cli.py
git commit -m "feat: FFCalculator ADP adapter, the only source with a real stddev"
```

---

## Task 3: Fit `ADP_NOISE_SD` from real draft dispersion

**Files:**
- Modify: `ffdraft/backtest/runner.py` (the `ADP_NOISE_SD` constant, ~line 99)
- Test: `tests/test_backtest_runner.py`

**Interfaces:**
- Consumes: Task 2's `adp_stdev` column.
- Produces: `runner.ADP_NOISE_SD` with a measured provenance comment, or an explicit record that the measured value is close enough to 6.0 to leave it.

**Why now.** `ADP_NOISE_SD = 6.0` is the opponent-noise scale in the draft simulator and it is an **unfit placeholder** — design §5.8 says it *"is itself fit from how far real drafts deviate from ADP"* and that fit was never done (DEFERRED §10.2). It is held constant across every strategy and λ point, so it has not biased any comparison; but the shipped baseline margin is 0.77× spread, which is not so wide that an unvalidated constant is irrelevant. Task 2 just made the right data available.

- [ ] **Step 1: Measure the real dispersion (operator action, no test)**

```bash
PYTHONIOENCODING=utf-8 uv run python -c "
import pathlib, polars as pl
from ffdraft.config import load_config
from ffdraft.data import db
cfg=load_config(); con=db.connect(cfg)
p=con.execute(\"SELECT path FROM snapshot_log WHERE entity='adp_ffcalculator' ORDER BY pulled_at DESC LIMIT 1\").fetchone()[0]
f=pl.read_parquet(pathlib.Path(cfg.root)/p/'data.parquet').filter(pl.col('adp_stdev').is_not_null())
print('players:', f.height)
print('adp_stdev: mean %.2f median %.2f p25 %.2f p75 %.2f' % (
    f['adp_stdev'].mean(), f['adp_stdev'].median(),
    f['adp_stdev'].quantile(0.25), f['adp_stdev'].quantile(0.75)))
top=f.filter(pl.col('adp')<=180)
print('within the drafted pool (adp<=180): mean %.2f median %.2f' % (
    top['adp_stdev'].mean(), top['adp_stdev'].median()))
"
```

Record all of it in the task report.

- [ ] **Step 2: Decide, and write the decision down**

The simulator's noise is a single scalar applied per player. The defensible estimate is the **median `adp_stdev` within the drafted pool** (`adp <= 180`) — the mean is dragged by late-round players with enormous variance who are never drafted in the simulated rounds.

- If the measured median is within ~1 pick of 6.0, **keep 6.0** and record that it was validated rather than assumed.
- Otherwise **change it** to the measured median.

Either way, replace the constant's comment with the measurement, the date, and the query that produced it. **Do not** silently keep a placeholder.

- [ ] **Step 3: Add a test pinning the provenance**

```python
def test_adp_noise_sd_is_a_measured_value_not_a_placeholder():
    """Spec 5.8 requires this be FIT from how far real drafts deviate from
    ADP. It shipped through Phase 2 as an unfit placeholder (DEFERRED 10.2)
    because no ingested source carried a dispersion. FFCalculator does.

    Pins the VALUE so a future edit is deliberate, and pins that the constant
    is documented -- an undocumented magic number here is indistinguishable
    from the placeholder it replaced.
    """
    import inspect

    from ffdraft.backtest import runner

    assert runner.ADP_NOISE_SD > 0
    src = inspect.getsource(runner)
    marker = src[: src.index("ADP_NOISE_SD")]
    assert "measured" in marker.lower() or "ffcalculator" in marker.lower(), (
        "ADP_NOISE_SD must carry its provenance in a comment above it"
    )
```

- [ ] **Step 4: Re-run the sweep if the value changed**

If Step 2 changed the constant, the shipped baseline decision was measured under the old one. Re-run and confirm the winner holds:

```bash
PYTHONIOENCODING=utf-8 uv run python -m ffdraft.cli backtest run \
  --season 2022 --season 2023 --season 2024 --season 2025 \
  --strategy worst_starter --strategy man_games --strategy adp_cutoff \
  --lambda 0:0 --seed 1 --seed 2 --seed 3
PYTHONIOENCODING=utf-8 uv run python -m ffdraft.cli backtest report --run-id <new_run_id>
```

**If the winner changes, STOP and report.** That is a real finding: it would mean the baseline choice was sensitive to an unvalidated constant, which is worth knowing before draft day. Do not quietly update `league.toml`.

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/backtest/runner.py tests/test_backtest_runner.py
git commit -m "fit: ADP_NOISE_SD measured from real draft dispersion"
```

---

# STAGE 3a — The decision engine (Tasks 4–10)

**This is the draft-day tool.** If everything after Task 10 is unfinished, you can still draft: you type picks as they happen and get a ranked recommendation with a reason.

---

## Task 4: Draft state contracts

**Files:**
- Modify: `ffdraft/engine/types.py`
- Test: `tests/test_engine_types.py`

**Interfaces:**
- Produces: `types.DraftState` and `types.Recommendation`, frozen dataclasses consumed by Tasks 5–10.

**Why a separate task.** Same reason Phase 2 froze its contracts first: Tasks 5–9 can then be built and reviewed independently, because none needs another's implementation to exist — only these types.

- [ ] **Step 1: Write the failing test**

```python
def test_draft_state_knows_whose_pick_it_is_in_a_snake():
    """Snake order is the whole reason `my_next_picks` is not arithmetic the
    caller can do inline: in a 12-team snake from seat 3 the gaps alternate
    (3, 22, 27, 46...), and a tool that got this wrong would compute survival
    against the wrong pick number -- the single most load-bearing input to
    every recommendation it makes.
    """
    from ffdraft.engine import types

    state = types.DraftState(
        teams=12, rounds=15, draft_slot=3, picked=(), my_uids=()
    )
    assert state.overall_pick == 1
    assert state.my_next_picks(count=4) == (3, 22, 27, 46)

    after_two_rounds = types.DraftState(
        teams=12, rounds=15, draft_slot=3,
        picked=tuple(f"p{i:05d}" for i in range(1, 25)), my_uids=("p00003",),
    )
    assert after_two_rounds.overall_pick == 25
    assert after_two_rounds.my_next_picks(count=2) == (27, 46)


def test_a_recommendation_carries_its_reason():
    """Parent spec 3.3: 'explainable in one sentence per recommendation'. A
    ranked list with no reason cannot be sanity-checked under a 60-second
    clock, which is the only condition it is ever read in."""
    from ffdraft.engine import types

    rec = types.Recommendation(
        player_uid="p00001", display_name="Jahmyr Gibbs", position="RB",
        vor=315.43, vona=42.1, survival_next=0.02, tier=1,
        reason="RB1 in tier 1; 2% chance he lasts to your next pick",
    )
    assert rec.reason
    assert 0.0 <= rec.survival_next <= 1.0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_types.py -k "draft_state or recommendation" -v`
Expected: FAIL with `AttributeError: module 'ffdraft.engine.types' has no attribute 'DraftState'`

- [ ] **Step 3: Implement the contracts**

```python
@dataclass(frozen=True)
class DraftState:
    """Who has been picked, and whose turn it is.

    `picked` is every drafted uid in PICK ORDER -- the ordering is what makes
    `overall_pick` derivable rather than separately tracked state that could
    disagree with it. `my_uids` is the subset on my roster.
    """
    teams: int
    rounds: int
    draft_slot: int
    picked: tuple[str, ...]
    my_uids: tuple[str, ...]

    @property
    def overall_pick(self) -> int:
        """1-indexed overall pick currently on the clock."""
        return len(self.picked) + 1

    def pick_number(self, rnd: int) -> int:
        """My overall pick in round `rnd`, 1-indexed, SNAKE order.

        Odd rounds run 1..teams, even rounds run teams..1. Getting this wrong
        computes survival against the wrong pick, which is the most
        load-bearing input in the whole engine.
        """
        if rnd % 2 == 1:
            seat = self.draft_slot
        else:
            seat = self.teams - self.draft_slot + 1
        return (rnd - 1) * self.teams + seat

    def my_next_picks(self, *, count: int = 3) -> tuple[int, ...]:
        """My next `count` picks that have not happened yet."""
        upcoming = [
            self.pick_number(rnd)
            for rnd in range(1, self.rounds + 1)
            if self.pick_number(rnd) >= self.overall_pick
        ]
        return tuple(upcoming[:count])


@dataclass(frozen=True)
class Recommendation:
    """One ranked suggestion, carrying the sentence that justifies it."""
    player_uid: str
    display_name: str
    position: str
    vor: float
    vona: float
    survival_next: float
    tier: int | None
    reason: str
```

- [ ] **Step 4: Run tests, then commit**

```bash
uv run pytest tests/test_engine_types.py -v
git add ffdraft/engine/types.py tests/test_engine_types.py
git commit -m "feat: draft state and recommendation contracts"
```

---

## Task 5: `survival` — P(available at pick k)

**Files:**
- Create: `ffdraft/engine/survival.py`
- Test: `tests/test_engine_survival.py`

**Interfaces:**
- Consumes: Task 2's `adp`/`adp_stdev` frame.
- Produces: `survival.probability(adp, adp_stdev, pick) -> float` and `survival.attach(frame, *, pick) -> pl.DataFrame` adding a `survival` column.

**The model.** Logistic CDF, per parent spec §5.2: `P(available at pick k) = 1 / (1 + exp((k - adp) / s))` where `s = adp_stdev * sqrt(3) / pi` converts a standard deviation into the logistic scale parameter. At `k == adp` this gives exactly 0.5, which is the definition of average draft position.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_survival.py
import math

import polars as pl
import pytest

from ffdraft.engine import survival


def test_at_his_own_adp_a_player_is_a_coin_flip():
    """The definition of ADP. If this is not 0.5 the curve is not centered on
    the quantity it claims to be centered on."""
    assert survival.probability(adp=24.0, adp_stdev=6.0, pick=24) == pytest.approx(0.5)


def test_survival_decreases_monotonically_with_pick_number():
    """A player cannot become MORE likely to be available later. This is the
    property test the parent spec 7 names, and it is the one a sign error
    breaks."""
    probs = [survival.probability(adp=24.0, adp_stdev=6.0, pick=k)
             for k in range(1, 60)]
    assert probs == sorted(probs, reverse=True)
    assert all(0.0 <= p <= 1.0 for p in probs)


def test_a_tight_market_is_sharper_than_a_loose_one():
    """The whole reason this source was ingested. Two players with the SAME
    ADP but different market agreement must not get the same curve: the
    consensus pick is nearly gone 6 picks later, the contested one is a
    real gamble. A model ignoring stdev collapses these two cases."""
    tight = survival.probability(adp=24.0, adp_stdev=1.0, pick=30)
    loose = survival.probability(adp=24.0, adp_stdev=20.0, pick=30)
    assert tight < loose
    assert tight < 0.01      # consensus: he is gone
    assert loose > 0.30      # contested: a real chance


def test_an_unknown_dispersion_is_not_treated_as_certainty():
    """NULL IS NOT ZERO. `adp_stdev=None` means the market spread was never
    measured; substituting 0.0 makes the curve a STEP FUNCTION -- available
    with probability 1 right up to the ADP, then 0. That is the most
    confident possible claim derived from the least information, which is
    exactly the inversion this project forbids."""
    with pytest.raises(ValueError, match="dispersion"):
        survival.probability(adp=24.0, adp_stdev=None, pick=30)


def test_attach_falls_back_to_a_position_median_and_says_so():
    """A player with an ADP but no stdev must still be rankable. The fallback
    is the POSITION's median dispersion -- never 0.0 -- and the row is flagged
    so the substitution is visible rather than silent."""
    frame = pl.DataFrame({
        "player_uid": ["a", "b", "c"],
        "position": ["RB", "RB", "RB"],
        "adp": [10.0, 20.0, 30.0],
        "adp_stdev": [4.0, 6.0, None],
    })
    out = survival.attach(frame, pick=25)

    assert out.filter(pl.col("player_uid") == "c")["survival_estimated"][0] is True
    assert out.filter(pl.col("player_uid") == "a")["survival_estimated"][0] is False
    assert out["survival"].null_count() == 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_survival.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.survival'`

- [ ] **Step 3: Implement**

```python
# ffdraft/engine/survival.py
"""P(a player is still available at pick k).

THE MODEL (parent spec 5.2): a logistic CDF centered on the player's ADP.

    P(available at k) = 1 / (1 + exp((k - adp) / s))
    s = adp_stdev * sqrt(3) / pi

The scale conversion is not decoration: a logistic distribution with scale
`s` has standard deviation `s * pi / sqrt(3)`, so dividing out that factor
makes `adp_stdev` mean what the source says it means. Skipping it silently
inflates every curve's spread by about 1.8x.

At `k == adp` this is exactly 0.5, which is the definition of average draft
position and the cheapest possible check that the curve is centered right.

WHY THE DISPERSION IS REQUIRED AND NEVER DEFAULTED. Two players with the
same ADP and different market agreement have genuinely different curves --
a consensus pick at ADP 24 with stdev 1 is gone by pick 30 (p < 0.01),
while a contested one at stdev 20 is still a live chance (p > 0.30). A
model that ignores dispersion collapses those two into one answer, and it
is the answer that gets you sniped. `adp_stdev` comes from FFCalculator,
the only ingested source that carries it.

NULL IS NOT ZERO, and here the difference is stark: `adp_stdev = 0.0` makes
this a STEP FUNCTION -- certainly available up to the ADP, certainly gone
after. That is the most confident possible claim built from the least
information. `probability` therefore RAISES on a null dispersion, and
`attach` substitutes the position's median with a visible flag.
"""
from __future__ import annotations

import math

import polars as pl

#: sd = scale * pi / sqrt(3) for a logistic distribution; invert it.
_SCALE_FROM_SD = math.sqrt(3.0) / math.pi

#: Floor on the logistic scale. A real stdev of 0 (every drafter took him at
#: exactly the same pick) would divide by zero; this keeps the curve steep
#: but finite.
_MIN_SCALE = 1e-3


def probability(*, adp: float, adp_stdev: float | None, pick: int) -> float:
    """P(available at `pick`). Raises on a null dispersion -- see module docs."""
    if adp_stdev is None:
        raise ValueError(
            "adp_stdev is None: the market dispersion for this player was"
            " never measured, and substituting 0.0 would make the survival"
            " curve a step function -- the most confident possible claim from"
            " the least information. Use `attach`, which substitutes the"
            " position median and flags the row."
        )
    scale = max(float(adp_stdev) * _SCALE_FROM_SD, _MIN_SCALE)
    # Guard the exponent: at ~700 this overflows, and the answer is 0.0 anyway.
    z = (float(pick) - float(adp)) / scale
    if z > 700:
        return 0.0
    if z < -700:
        return 1.0
    return 1.0 / (1.0 + math.exp(z))


def attach(frame: pl.DataFrame, *, pick: int) -> pl.DataFrame:
    """Add `survival` and `survival_estimated` for one pick number.

    `frame` needs `position`, `adp` and `adp_stdev`. A row whose `adp_stdev`
    is null takes its POSITION's median dispersion -- never 0.0, and never
    the board-wide median, because positions genuinely differ in how much
    drafters agree about them. `survival_estimated` is True on exactly those
    rows, so a substituted value is never mistaken for a measured one.

    A row with a null `adp` gets `survival = 0.0` and `survival_estimated =
    True`: a player the market never ranked is not in the room's consensus
    order at all, so he will not be taken by an ADP-driven opponent. That is
    a different claim from "certainly gone" and the flag records it.
    """
    if frame.height == 0:
        raise ValueError("cannot attach survival to an empty frame")

    medians = (
        frame.filter(pl.col("adp_stdev").is_not_null())
        .group_by("position")
        .agg(pl.col("adp_stdev").median().alias("med"))
    )
    by_pos = dict(zip(medians["position"].to_list(), medians["med"].to_list()))

    surv: list[float] = []
    estimated: list[bool] = []
    for row in frame.iter_rows(named=True):
        adp, sd = row.get("adp"), row.get("adp_stdev")
        if adp is None:
            surv.append(0.0)
            estimated.append(True)
            continue
        if sd is None:
            sd = by_pos.get(row.get("position"))
            estimated.append(True)
            if sd is None:
                # No measured dispersion anywhere in this position: fail
                # closed rather than invent one.
                raise ValueError(
                    f"no measured adp_stdev for position"
                    f" {row.get('position')!r}, so there is no median to"
                    " substitute -- refusing to fabricate a dispersion."
                )
        else:
            estimated.append(False)
        surv.append(probability(adp=adp, adp_stdev=sd, pick=pick))

    return frame.with_columns(
        pl.Series("survival", surv, dtype=pl.Float64),
        pl.Series("survival_estimated", estimated, dtype=pl.Boolean),
    )
```

- [ ] **Step 4: Run tests, mutation-test, commit**

```bash
uv run pytest tests/test_engine_survival.py -v
```

Mutation: change `_SCALE_FROM_SD` to `1.0` and confirm `test_a_tight_market_is_sharper_than_a_loose_one` still passes but the *magnitudes* shift — then add an assertion that pins the scale conversion, because a test that cannot see a 1.8× error in the spread is not pinning the model. Record it.

```bash
git add ffdraft/engine/survival.py tests/test_engine_survival.py
git commit -m "feat: survival curves from real ADP dispersion"
```

---

## Task 6: `roster` — marginal value per position

**Files:**
- Create: `ffdraft/engine/roster.py`
- Test: `tests/test_engine_roster.py`

**Interfaces:**
- Consumes: `types.DraftState`, `ScoringRules.roster` (canonical keys, Task 1).
- Produces: `roster.open_slots(state, r) -> dict[str, int]` and `roster.marginal_multiplier(state, r, position) -> float`.

**Why this matters (parent spec §5.2).** *"`roster` is what distinguishes this from a cheat sheet. A fourth WR is worth its FLEX-marginal contribution, not its raw VOR."*

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_roster.py
import pytest

from ffdraft.engine import roster, types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def test_a_filled_dedicated_slot_stops_being_urgent(r):
    """The point of the module. With QB1 already filled, a second QB competes
    only for a bench spot, so it must not carry the same urgency as the first
    -- this league starts ONE quarterback."""
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    assert roster.open_slots(empty, r)["QB"] == 1

    have_qb = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("qb1",), my_uids=("qb1",)
    )
    # `open_slots` needs positions; the state carries uids, so the caller
    # supplies the mapping.
    assert roster.open_slots(have_qb, r, positions={"qb1": "QB"})["QB"] == 0

    assert roster.marginal_multiplier(
        have_qb, r, "QB", positions={"qb1": "QB"}
    ) < roster.marginal_multiplier(empty, r, "QB", positions={})


def test_flex_keeps_rb_wr_te_valuable_after_their_dedicated_slots_fill(r):
    """This league is RB1/WR2/TE1 plus TWO flex. A third WR is not worthless
    -- he is a flex starter. Treating dedicated slots as the whole demand
    would push every flex-eligible position to bench value two rounds early."""
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1,
        picked=("wr1", "wr2"), my_uids=("wr1", "wr2"),
    )
    positions = {"wr1": "WR", "wr2": "WR"}
    assert roster.open_slots(state, r, positions=positions)["WR"] == 0
    # Still wanted, because FLEX is open.
    assert roster.marginal_multiplier(state, r, "WR", positions=positions) > 0.5


def test_a_position_with_nothing_left_to_fill_is_bench_value_only(r):
    """Every starting slot a position can fill is full, so the next one is a
    backup. It must be worth SOMETHING (injuries, bye weeks) but clearly less
    than a starter -- a 0.0 would drop him off the board entirely, which is
    wrong for a 6-slot bench."""
    picked = ("k1",)
    positions = {"k1": "K"}
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=picked, my_uids=picked
    )
    m = roster.marginal_multiplier(state, r, "K", positions=positions)
    assert 0.0 < m < 0.5


def test_dst_uses_the_canonical_code_after_task_1(r):
    """Regression on the seam that caused four defects. `league.toml` says
    DEF; after Task 1 `r.roster` says DST, and this module must agree."""
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    slots = roster.open_slots(empty, r)
    assert slots["DST"] == 1
    assert "DEF" not in slots
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_roster.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.roster'`

- [ ] **Step 3: Implement**

```python
# ffdraft/engine/roster.py
"""Roster state -> marginal value per position.

THIS IS WHAT DISTINGUISHES THE TOOL FROM A CHEAT SHEET (parent spec 5.2). A
cheat sheet ranks players by value in the abstract. A draft tool ranks them
by value TO THIS ROSTER: a fourth WR is worth his flex-marginal contribution,
not his raw VOR, and the second QB in a one-QB league is a backup no matter
how good he is.

THE MULTIPLIER, and why it is not binary. Positions do not go from "needed"
to "worthless" -- they step down:

  * a DEDICATED starting slot open        -> 1.0  (full value)
  * only FLEX open, and eligible          -> 0.85 (a real starter, slightly
                                             discounted: flex competes across
                                             three positions, so the marginal
                                             flex starter is weaker than the
                                             marginal dedicated one)
  * nothing but bench                     -> 0.25 (injuries and byes are real
                                             in a 15-round, 6-bench league --
                                             0.0 would drop him off the board)

The three constants are judgment, not measurement, and they are named
constants precisely so that is visible. They are also the natural thing for
a Phase 5 Monte Carlo to replace with a measured quantity.
"""
from __future__ import annotations

from ffdraft.engine import types
from ffdraft.scoring.rules import ScoringRules

#: See the module docstring. Judgment, not measurement.
DEDICATED_VALUE = 1.0
FLEX_VALUE = 0.85
BENCH_VALUE = 0.25


def open_slots(
    state: types.DraftState,
    r: ScoringRules,
    *,
    positions: dict[str, str] | None = None,
) -> dict[str, int]:
    """Unfilled STARTING slots by position, after my picks so far.

    `positions` maps player_uid -> canonical position. It is a parameter
    rather than a lookup because this module stays pure -- the registry read
    belongs to the caller, which already holds it.

    Keys are canonical (`DST`, not `DEF`) because `ScoringRules` normalizes
    at construction (Task 1). FLEX is counted separately in `_flex_open`.
    """
    positions = positions or {}
    remaining = {
        slot: count
        for slot, count in r.roster.items()
        if slot not in types.NON_POSITION_SLOTS
    }
    for uid in state.my_uids:
        pos = positions.get(uid)
        if pos and remaining.get(pos, 0) > 0:
            remaining[pos] -= 1
    return remaining


def _flex_open(
    state: types.DraftState,
    r: ScoringRules,
    positions: dict[str, str],
) -> int:
    """Unfilled FLEX slots: total flex minus flex-eligible players who have
    already overflowed their dedicated slots."""
    total_flex = r.roster.get("FLEX", 0)
    dedicated = open_slots(state, r, positions=positions)
    overflow = 0
    counts: dict[str, int] = {}
    for uid in state.my_uids:
        pos = positions.get(uid)
        if pos in types.FLEX_POSITIONS:
            counts[pos] = counts.get(pos, 0) + 1
    for pos, n in counts.items():
        started = r.roster.get(pos, 0) - dedicated.get(pos, 0)
        overflow += max(0, n - started)
    return max(0, total_flex - overflow)


def marginal_multiplier(
    state: types.DraftState,
    r: ScoringRules,
    position: str,
    *,
    positions: dict[str, str] | None = None,
) -> float:
    """How much a player at `position` is worth to THIS roster, in [0, 1]."""
    positions = positions or {}
    if open_slots(state, r, positions=positions).get(position, 0) > 0:
        return DEDICATED_VALUE
    if position in types.FLEX_POSITIONS and _flex_open(state, r, positions) > 0:
        return FLEX_VALUE
    return BENCH_VALUE
```

- [ ] **Step 4: Run tests, then commit**

```bash
uv run pytest tests/test_engine_roster.py -v
git add ffdraft/engine/roster.py tests/test_engine_roster.py
git commit -m "feat: roster marginal value"
```

---

## Task 7: `recommend` — VONA

**Files:**
- Create: `ffdraft/engine/recommend.py`
- Test: `tests/test_engine_recommend.py`

**Interfaces:**
- Consumes: `survival.attach`, `roster.marginal_multiplier`, the board frame from `player_value`, `types.DraftState`.
- Produces: `recommend.rank(board, state, r, *, positions, count=10) -> list[types.Recommendation]`.

**The formula.** VONA is *value over next available* — what you lose by waiting:

```
vona(player) = marginal_multiplier * (player.vor - E[best VOR at this position at my next pick])
E[best available] = sum over candidates of (survival * vor) / sum(survival)     # expected value, not a max
```

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_recommend.py
import polars as pl
import pytest

from ffdraft.engine import recommend, types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _board():
    """Two RBs of nearly equal value, one certain to be gone and one certain
    to last, plus a lone elite WR."""
    return pl.DataFrame({
        "player_uid": ["rb_gone", "rb_lasts", "wr_elite"],
        "display_name": ["Gone Back", "Lasting Back", "Elite Receiver"],
        "position": ["RB", "RB", "WR"],
        "vor": [200.0, 195.0, 210.0],
        "tier": [1, 1, 1],
        "adp": [5.0, 60.0, 4.0],
        "adp_stdev": [1.0, 3.0, 1.0],
    })


def test_scarcity_beats_raw_value(r):
    """THE POINT OF VONA. `rb_lasts` is nearly as good as `rb_gone` and will
    still be there next turn, so taking `rb_gone` now buys only 5 points --
    while the elite WR has no replacement at all and buys far more. A ranking
    on raw VOR would take the WR too (he is highest), so the discriminating
    case is the RB PAIR: `rb_gone` must NOT outrank `rb_lasts` by its raw
    5-point edge once survival is priced in.
    """
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    recs = recommend.rank(_board(), state, r, positions={}, count=3)

    by_uid = {rec.player_uid: rec for rec in recs}
    # The back who will not last is worth more NOW than the one who will.
    assert by_uid["rb_gone"].vona > by_uid["rb_lasts"].vona
    # And every recommendation explains itself.
    assert all(rec.reason for rec in recs)


def test_a_filled_position_is_discounted(r):
    """Roster need is applied, not just computed. With QB1 filled, a QB's
    VONA must fall even though his VOR has not changed."""
    board = pl.DataFrame({
        "player_uid": ["qb_a"], "display_name": ["A QB"], "position": ["QB"],
        "vor": [100.0], "tier": [1], "adp": [30.0], "adp_stdev": [5.0],
    })
    empty = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    filled = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("qb0",), my_uids=("qb0",)
    )
    a = recommend.rank(board, empty, r, positions={}, count=1)[0]
    b = recommend.rank(board, filled, r, positions={"qb0": "QB"}, count=1)[0]
    assert b.vona < a.vona


def test_already_drafted_players_are_never_recommended(r):
    """The single most embarrassing possible output."""
    state = types.DraftState(
        teams=12, rounds=15, draft_slot=1, picked=("rb_gone",), my_uids=()
    )
    recs = recommend.rank(_board(), state, r, positions={}, count=5)
    assert all(rec.player_uid != "rb_gone" for rec in recs)


def test_an_empty_board_fails_closed(r):
    state = types.DraftState(teams=12, rounds=15, draft_slot=1, picked=(), my_uids=())
    empty = pl.DataFrame(schema={
        "player_uid": pl.Utf8, "display_name": pl.Utf8, "position": pl.Utf8,
        "vor": pl.Float64, "tier": pl.Int64, "adp": pl.Float64,
        "adp_stdev": pl.Float64,
    })
    with pytest.raises(ValueError, match="no available players"):
        recommend.rank(empty, state, r, positions={}, count=5)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_recommend.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.recommend'`

- [ ] **Step 3: Implement**

```python
# ffdraft/engine/recommend.py
"""VONA -- value over next available. The ranked answer to "who now?".

THE QUESTION THIS ANSWERS is not "who is best?" -- the board already says
that -- but "who do I lose by waiting?". A back who is 5 points better than
the next one at his position and will still be there in 20 picks costs you
almost nothing to pass on. A receiver with no comparable replacement costs
you his whole margin.

    vona = marginal_multiplier * (vor - E[best VOR still available at my
                                        next pick, same position])

E[...] is an EXPECTATION over the survival curve, not a max over survivors:

    E = sum(survival_i * vor_i) / sum(survival_i)

The max would be wildly optimistic -- it assumes the single best survivor is
the one who actually falls, which is the least likely outcome among many.
The survival-weighted mean is what you should actually expect to see on the
clock.

`marginal_multiplier` (engine.roster) is what makes this "best for MY team"
rather than "best": a fourth WR is discounted to his flex or bench value.

EVERY RECOMMENDATION CARRIES A SENTENCE. Parent spec 3.3 requires it, and
under a 60-second clock an unexplained ranking cannot be sanity-checked --
which means it will either be followed blindly or ignored entirely.
"""
from __future__ import annotations

import polars as pl

from ffdraft.engine import roster as roster_mod
from ffdraft.engine import survival as survival_mod
from ffdraft.engine import types
from ffdraft.scoring.rules import ScoringRules

#: How many of my own upcoming picks to look ahead across.
LOOKAHEAD_PICKS = 2


def rank(
    board: pl.DataFrame,
    state: types.DraftState,
    r: ScoringRules,
    *,
    positions: dict[str, str],
    count: int = 10,
) -> list[types.Recommendation]:
    """The `count` best picks for THIS roster at THIS moment.

    `board` needs `player_uid, display_name, position, vor, tier, adp,
    adp_stdev`. Drafted players are removed first -- recommending someone
    already taken is the single most embarrassing possible output.
    """
    available = board.filter(~pl.col("player_uid").is_in(list(state.picked)))
    if available.height == 0:
        raise ValueError(
            "no available players left on the board -- refusing to return an"
            " empty recommendation that reads like 'nobody is worth taking'."
        )

    upcoming = state.my_next_picks(count=LOOKAHEAD_PICKS + 1)
    # The pick AFTER this one is what "waiting" costs you.
    next_pick = upcoming[1] if len(upcoming) > 1 else state.overall_pick + state.teams

    with_survival = survival_mod.attach(available, pick=next_pick)

    # E[best available at my next pick], per position.
    expected: dict[str, float] = {}
    for pos in with_survival["position"].unique().to_list():
        sub = with_survival.filter(pl.col("position") == pos)
        weights = sub["survival"].to_list()
        vors = sub["vor"].to_list()
        total = sum(weights)
        expected[pos] = (
            sum(w * v for w, v in zip(weights, vors)) / total if total > 0
            else 0.0
        )

    recs: list[types.Recommendation] = []
    for row in with_survival.iter_rows(named=True):
        pos = row["position"]
        mult = roster_mod.marginal_multiplier(state, r, pos, positions=positions)
        edge = float(row["vor"]) - expected.get(pos, 0.0)
        vona = mult * edge
        surv = float(row["survival"])

        if surv < 0.15:
            urgency = f"only a {surv:.0%} chance he lasts to pick {next_pick}"
        elif surv > 0.60:
            urgency = f"likely still there at pick {next_pick} ({surv:.0%})"
        else:
            urgency = f"{surv:.0%} chance he lasts to pick {next_pick}"
        need = {
            roster_mod.DEDICATED_VALUE: "fills a starting slot",
            roster_mod.FLEX_VALUE: "fills your flex",
            roster_mod.BENCH_VALUE: "bench depth only",
        }.get(mult, "")
        tier = row.get("tier")
        tier_txt = f"tier {tier} {pos}" if tier is not None else pos

        recs.append(
            types.Recommendation(
                player_uid=row["player_uid"],
                display_name=row["display_name"],
                position=pos,
                vor=float(row["vor"]),
                vona=vona,
                survival_next=surv,
                tier=tier,
                reason=f"{tier_txt}; {urgency}; {need}",
            )
        )

    recs.sort(key=lambda x: (-x.vona, x.player_uid))
    return recs[:count]
```

- [ ] **Step 4: Run tests, then commit**

```bash
uv run pytest tests/test_engine_recommend.py -v
git add ffdraft/engine/recommend.py tests/test_engine_recommend.py
git commit -m "feat: VONA recommendations with reasons"
```

---

## Task 8: `live.state` — board state and manual pick entry

**Files:**
- Create: `ffdraft/live/__init__.py`, `ffdraft/live/state.py`
- Test: `tests/test_live_state.py`

**Interfaces:**
- Produces: `state.DraftSession` with `mark_pick(name_or_uid) -> str`, `undo() -> str`, `state() -> types.DraftState`.

**Manual entry is a first-class feature (parent spec §5.3)**, not a fallback. Name resolution must be forgiving — you are typing under a clock — but must **never** guess silently between two plausible players.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_live_state.py
import pytest

from ffdraft.live import state as live_state


@pytest.fixture
def session():
    roster_map = {
        "p1": ("Jahmyr Gibbs", "RB"),
        "p2": ("Bijan Robinson", "RB"),
        "p3": ("Justin Jefferson", "WR"),
        "p4": ("Jaylen Waddle", "WR"),
    }
    return live_state.DraftSession(
        teams=12, rounds=15, draft_slot=3, players=roster_map
    )


def test_a_partial_name_resolves(session):
    """You are typing under a 60-second clock. 'gibbs' must work."""
    assert session.mark_pick("gibbs") == "p1"
    assert session.state().picked == ("p1",)


def test_an_ambiguous_name_refuses_rather_than_guessing(session):
    """The failure that loses a draft. Two plausible matches must ASK, never
    pick one -- marking the wrong player corrupts every subsequent
    recommendation and is not obvious until much later."""
    with pytest.raises(live_state.AmbiguousPlayer) as exc:
        session.mark_pick("ja")
    assert "Jahmyr Gibbs" in str(exc.value)
    assert "Justin Jefferson" in str(exc.value)
    assert session.state().picked == ()      # nothing was recorded


def test_an_unknown_name_refuses(session):
    with pytest.raises(live_state.UnknownPlayer):
        session.mark_pick("nobody at all")


def test_a_player_cannot_be_drafted_twice(session):
    session.mark_pick("gibbs")
    with pytest.raises(live_state.AlreadyDrafted):
        session.mark_pick("gibbs")


def test_undo_reverses_the_last_pick(session):
    """Mis-entry under time pressure is certain to happen at least once."""
    session.mark_pick("gibbs")
    session.mark_pick("bijan")
    assert session.undo() == "p2"
    assert session.state().picked == ("p1",)


def test_my_picks_are_tracked_separately(session):
    """From seat 3 the first pick is overall 3, so picks 1-2 are opponents'."""
    session.mark_pick("gibbs")        # pick 1, not mine
    session.mark_pick("bijan")        # pick 2, not mine
    session.mark_pick("jefferson")    # pick 3, MINE
    st = session.state()
    assert st.my_uids == ("p3",)
    assert len(st.picked) == 3
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_live_state.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.live'`

- [ ] **Step 3: Implement**

```python
# ffdraft/live/state.py
"""Draft state, driven by manual pick entry.

MANUAL ENTRY IS A FIRST-CLASS FEATURE (parent spec 5.3), not a fallback for
when the API lags. For a 12-team draft, typing each pick is entirely
tractable, and it is the only path that works with Yahoo blocked.

NAME RESOLUTION MUST BE FORGIVING BUT NEVER SILENT. You are typing under a
60-second clock, so 'gibbs' has to work. But an ambiguous prefix must RAISE
and name the candidates rather than guessing: marking the wrong player
corrupts every subsequent recommendation -- survival, roster need, VONA --
and the mistake is not visible until several picks later, by which point it
cannot be reconstructed. Refusing costs three seconds; guessing wrong can
cost the draft.

`undo` exists because a mis-entry under time pressure is not a possibility,
it is a certainty.
"""
from __future__ import annotations

from ffdraft.engine import types


class UnknownPlayer(ValueError):
    """No candidate matched."""


class AmbiguousPlayer(ValueError):
    """More than one candidate matched; the caller must disambiguate."""


class AlreadyDrafted(ValueError):
    """That player is already off the board."""


class DraftSession:
    """Mutable draft state. One instance per draft."""

    def __init__(
        self,
        *,
        teams: int,
        rounds: int,
        draft_slot: int,
        players: dict[str, tuple[str, str]],
    ) -> None:
        """`players` maps player_uid -> (display_name, position)."""
        self.teams = teams
        self.rounds = rounds
        self.draft_slot = draft_slot
        self.players = players
        self._picked: list[str] = []
        self._mine: list[str] = []

    # ---- resolution ----------------------------------------------------
    def resolve(self, query: str) -> str:
        """uid for `query`. Raises rather than guessing -- see module docs."""
        q = query.strip().lower()
        if not q:
            raise UnknownPlayer("empty query")
        if q in self.players:
            return q

        exact = [uid for uid, (name, _) in self.players.items() if name.lower() == q]
        if len(exact) == 1:
            return exact[0]

        matches = [
            (uid, name)
            for uid, (name, _) in self.players.items()
            if q in name.lower()
        ]
        if not matches:
            raise UnknownPlayer(f"no player matches {query!r}")
        if len(matches) > 1:
            listed = ", ".join(sorted(name for _, name in matches[:8]))
            raise AmbiguousPlayer(
                f"{query!r} matches {len(matches)} players: {listed}."
                " Type more of the name."
            )
        return matches[0][0]

    # ---- mutation ------------------------------------------------------
    def mark_pick(self, query: str) -> str:
        """Record the next pick. Returns the uid."""
        uid = self.resolve(query)
        if uid in self._picked:
            name = self.players[uid][0]
            raise AlreadyDrafted(f"{name} was already drafted")

        overall = len(self._picked) + 1
        self._picked.append(uid)
        if self._is_my_pick(overall):
            self._mine.append(uid)
        return uid

    def undo(self) -> str:
        """Reverse the last pick. Returns the uid removed."""
        if not self._picked:
            raise ValueError("nothing to undo")
        uid = self._picked.pop()
        if self._mine and self._mine[-1] == uid:
            self._mine.pop()
        return uid

    # ---- queries -------------------------------------------------------
    def _is_my_pick(self, overall: int) -> bool:
        rnd = (overall - 1) // self.teams + 1
        seat = (
            self.draft_slot if rnd % 2 == 1
            else self.teams - self.draft_slot + 1
        )
        return overall == (rnd - 1) * self.teams + seat

    def state(self) -> types.DraftState:
        return types.DraftState(
            teams=self.teams,
            rounds=self.rounds,
            draft_slot=self.draft_slot,
            picked=tuple(self._picked),
            my_uids=tuple(self._mine),
        )
```

- [ ] **Step 4: Run tests, then commit**

```bash
uv run pytest tests/test_live_state.py -v
git add ffdraft/live/__init__.py ffdraft/live/state.py tests/test_live_state.py
git commit -m "feat: draft session with manual pick entry"
```

---

## Task 9: `ffdraft draft` — the interactive CLI

**Files:**
- Modify: `ffdraft/cli.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: everything from Tasks 4–8.
- Produces: `ffdraft draft start --slot N` — reads the board, loops on input, prints the top N recommendations after every pick.

**After this task the tool is usable.** Everything later improves ergonomics.

- [ ] **Step 1: Write the failing test**

```python
def test_draft_start_requires_a_slot():
    """Your seat determines every survival calculation -- there is no
    defensible default, and a wrong one silently misprices the whole draft."""
    result = runner.invoke(app, ["draft", "start"])
    assert result.exit_code != 0
    assert "--slot" in result.stdout or "--slot" in str(result.output)


def test_draft_start_refuses_a_slot_outside_the_league(cfg, monkeypatch):
    """Seat 13 in a 12-team league is a typo, and it would produce a snake
    order that silently never matches a real pick."""
    import shutil
    shutil.copy(_REPO_LEAGUE_TOML, cfg.league_toml)
    result = runner.invoke(app, ["draft", "start", "--slot", "13"])
    assert result.exit_code != 0
    assert "13" in result.stdout
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli.py -k draft_start -v`
Expected: FAIL — `No such command 'draft'`

- [ ] **Step 3: Implement the command group**

Add a `draft_app = typer.Typer(help="Live draft.")` registered as `app.add_typer(draft_app, name="draft")`, and a `start` command that:

1. Validates `--slot` is in `1..r.teams`, failing closed with the seat printed.
2. Loads the board from `player_value` for the newest **season** then newest `as_of` (**season first — a global `ORDER BY as_of DESC` picks a backtest season; this already shipped once as a defect**), for `league.toml`'s `[valuation] baseline_strategy`.
3. Joins FFCalculator ADP on `player_uid` to attach `adp` and `adp_stdev`.
4. Builds a `DraftSession`, then loops: print the top 10 recommendations with reasons; read a line; `mark_pick`; on `AmbiguousPlayer` print the candidates and re-prompt; support `undo`, `roster`, `quit`.

Print at every turn: overall pick, whether it is my pick, my next two picks, my roster so far, and the recommendations.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_cli.py -q`
Expected: PASS

- [ ] **Step 5: Dry run against the real board (operator action)**

```bash
PYTHONIOENCODING=utf-8 uv run python -m ffdraft.cli draft start --slot 3
```

Enter 10–15 real picks. **Report the first three recommendation sets verbatim.** Check by eye: are the reasons sensible? Does a position stop being recommended once its slots fill? Does an early QB run change what it suggests?

- [ ] **Step 6: Commit**

```bash
git add ffdraft/cli.py tests/test_cli.py
git commit -m "feat: interactive draft CLI"
```

---

## Task 10: Stage 3a live-data invariants (§7.1 gate)

**Files:**
- Test: `tests/test_live_invariants.py`
- Modify: `docs/DEFERRED.md`

**No new behavior — this is the phase-exit gate**, and it is a task because §7.1 makes it a requirement rather than a habit.

- [ ] **Step 1: State and check the invariants against the REAL database**

Write a script (not a test — it reads the real DB) asserting each, and report the actual number beside each verdict:

1. **Every board player has an ADP or is explicitly flagged.** Count how many of the top 180 by VOR have a null `adp` after the FFCalculator join. A high number means the identity join is failing and every survival curve is guesswork.
2. **Survival is monotonic in pick number** for 20 randomly sampled real players across picks 1–180.
3. **Survival is in [0,1]** for every board player at every one of my 15 picks.
4. **`survival_estimated` is True on exactly the rows with a null `adp_stdev`** — no silent substitutions.
5. **No recommendation is ever an already-drafted player**, over a simulated 180-pick draft.
6. **The recommendation set changes when the roster changes** — take a QB, and the top QB's VONA must fall. A recommender that ignores roster state would pass every other check here.

- [ ] **Step 2: Mutation-test every guard added in Tasks 4–9**

For each: break what it protects, confirm a test fails, restore. At minimum: `survival`'s null-dispersion raise, `recommend`'s already-drafted filter, `state`'s ambiguity raise, `roster`'s flex handling, and `DraftState.pick_number`'s snake alternation (change `rnd % 2 == 1` to `True` — a straight-order bug that a seat-1 fixture cannot see).

- [ ] **Step 3: Artifact self-consistency check (§7.1 requirement 4)**

State one internal check on the recommendation output and run it. Suggested: **`vor - vona/multiplier` must equal the position's expected-next-available value for every row** — the same arithmetic reconciliation that caught the Phase 2 cheat-sheet defect where `points` disagreed with `vor` on 174 of 180 rows.

- [ ] **Step 4: Record results and commit**

Add a `## 11. Phase 3a outcome` section to `docs/DEFERRED.md` with every measured number, then commit.

```bash
git add tests/test_live_invariants.py docs/DEFERRED.md
git commit -m "test: stage 3a live-data invariants"
```

> **CHECKPOINT — report to the user before continuing.** State: the invariant results with numbers, the dry-run recommendations, and whether the tool is draft-ready. **If Thu 2026-09-03 has arrived, stop here.** Stage 3a is the tool; the rest is ergonomics.

---

# STAGE 3b — Operator surface (Tasks 11–14)

Everything here improves how the same decisions are delivered. None changes what the engine decides.

---

## Task 11: Tier-cliff surfacing

**Files:** Modify `ffdraft/engine/recommend.py`; Test `tests/test_engine_recommend.py`

Phase 2 already computes tiers and enforces contiguity. This surfaces the **cliff**: when the last player in a tier is on the board, that is the decision point, and it is the single most actionable signal a draft tool has.

- [ ] **Step 1:** Write a failing test asserting that the last player in a tier gets a reason containing "last in tier", and that `rank` exposes `players_left_in_tier`.
- [ ] **Step 2:** Run it; expect FAIL.
- [ ] **Step 3:** Implement — count remaining available players sharing `(position, tier)`; when the count is 1, prepend `"LAST at tier {t} {pos} — next tier is a real drop"` to the reason.
- [ ] **Step 4:** Run tests, commit.

## Task 12: Session persistence and offline mode

**Files:** Create `ffdraft/live/session.py`; Test `tests/test_live_session.py`

**Failure mode this exists for (parent spec §6):** the laptop dies, or you must restart mid-draft. Losing draft state at pick 90 is unrecoverable under a clock.

- [ ] **Step 1:** Failing test — `save(session, path)` then `load(path)` reproduces `picked`, `my_uids` and `draft_slot` exactly; loading a file from a different `league_id` raises rather than silently mixing leagues.
- [ ] **Step 2:** Run it; expect FAIL.
- [ ] **Step 3:** Implement as JSON (human-readable and hand-editable mid-draft, which a pickle is not). Auto-save after every `mark_pick`.
- [ ] **Step 4:** Add `ffdraft draft resume --session <path>`.
- [ ] **Step 5:** Run tests, commit.

## Task 13: Morning-of snapshot mode

**Files:** Modify `ffdraft/cli.py`; Test `tests/test_cli.py`

Guarantees the tool works with **the network off**. Everything it needs is already local; this task proves it and adds `--offline` to refuse any network path explicitly rather than discovering the dependency at the worst moment.

- [ ] **Step 1:** Failing test — `draft start --offline` succeeds with all HTTP mocked to raise `ConnectError`.
- [ ] **Step 2:** Run it; expect FAIL.
- [ ] **Step 3:** Implement; assert the board and ADP both resolve from the local DB and snapshots.
- [ ] **Step 4:** Verify by disabling the network and running a 10-pick draft. Commit.

## Task 14: FastAPI + SSE dashboard

**Files:** Create `ffdraft/live/dashboard.py`; Test `tests/test_live_dashboard.py`

The glanceable surface (parent spec §5.4). **Deliberately last in 3b** — it is the largest piece and the one whose absence costs the least, because the CLI already delivers every decision.

- [ ] **Step 1:** Failing test — `GET /board` returns the current recommendations as JSON; `POST /pick` records a pick and the next `GET /board` reflects it.
- [ ] **Step 2:** Run it; expect FAIL.
- [ ] **Step 3:** Implement FastAPI app over the *same* `DraftSession` — no second copy of draft state, or the two surfaces will disagree mid-draft.
- [ ] **Step 4:** Add the SSE stream and a single-page HTML view: recommendations, tier cliffs, survival odds, roster needs, my next picks.
- [ ] **Step 5:** Measure end-to-end latency from `POST /pick` to updated render. Parent spec budgets **under 1 s**. Report the measured number.
- [ ] **Step 6:** Run tests, commit.

---

# STAGE 3c — Yahoo live sync (Tasks 15–17)

**Blocked on the Yahoo developer credential, which has not moved in three phases.** Build only if it lands. Nothing above depends on it.

## Task 15: Yahoo draft poller
Create `ffdraft/live/yahoo_sync.py`: poll `draftresults` every ~3 s with a token bucket and exponential backoff. Test with `respx`. **First measure real latency** — parent spec §8 names this the key unknown for Phase 3.

## Task 16: Pick-event diffing and reconciliation
Diff polled results against local state; emit pick events. **Manual entries win on conflict** — the human saw the room, and a reconciliation that silently overwrites a hand-entered pick is worse than no sync at all. Display staleness prominently (§5.3).

## Task 17: Yahoo sync invariants
Same §7.1 gate as Task 10, against a live mock draft: no pick is lost, no pick is double-counted, and manual and synced state never silently disagree.

---

## Self-Review

**Spec coverage.** Parent spec §5.2 `survival` → Task 5; `roster` → Task 6; `recommend` → Task 7. §5.3 draft runtime → Tasks 8, 9, 12, 13; Yahoo polling → 15–16; manual entry first-class → Task 8; staleness → Task 16. §5.4 dashboard → Task 14; CSV cheat sheet → already shipped in Phase 2. §3.3 "structure so B drops in" → `survival`/`roster`/`recommend` are pure functions over frames, which is what a Phase 5 Monte Carlo consumes. §6 failure modes → Tasks 12 (state loss), 13 (network loss), 8 (mis-entry). §7.1 → Task 10, and Task 17 for 3c. §8 Phase 3 exit criteria → Task 10's dry run (re-aimed), Task 14's latency budget, Task 13's offline verification. Replan §2.1 → Task 2; §2.4 → Task 1; DEFERRED §10.2 → Task 3; §10.3 → **not scheduled**, correctly: it is post-draft work with no draft-day value, and it stays recorded in DEFERRED.

**Placeholder scan.** Every code step carries real code. Tasks 11–17 are step-listed rather than code-complete, which is deliberate and flagged: they sit after the Thu 09-03 checkpoint, and their interfaces depend on measurements Tasks 5–10 produce (actual survival magnitudes, real latency). Writing their code now would be inventing numbers. **The executing agent must expand each into full TDD steps at the top of that task**, exactly as Tasks 1–10 are written.

**Type consistency.** `types.DraftState` (Task 4) is consumed with identical field names in Tasks 6, 7, 8. `types.Recommendation` (Task 4) is what Task 7 returns and Tasks 9/14 render. `survival.attach` adds `survival`/`survival_estimated`, both read in Task 7 and checked in Task 10. `roster.marginal_multiplier`'s three constants are named in Task 6 and referenced by name in Task 7's reason text. `ScoringRules.roster` is canonical after Task 1, relied on in Tasks 6 and 9. `ffcalculator.to_adp`'s `adp`/`adp_stdev` column names (Task 2) are what Task 5 consumes and Task 9 joins.
