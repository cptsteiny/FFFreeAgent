# Phase 2 — Baselines, VOR, Tiers, and Uncertainty Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn Phase 1's raw-points board into a draft board that understands positional scarcity — VOR against a backtest-validated replacement baseline, tiers, an uncertainty signal, and the milestone-bonus and return-yard scoring gaps closed.

**Architecture:** Four layers behind frozen contracts. Historical actuals feed two empirical models (milestone bonuses, return yards) that correct the projected point total. A pluggable baseline computes replacement level, VOR measures points above it, and a round-dependent risk term plus GMM tiering produce the ranked board. A draft-outcome backtest over 2022–2025 selects the baseline, decides whether the risk term ships at all, and answers whether the ensemble beats its best single source.

**Tech Stack:** Python 3.12 via uv, polars, DuckDB, httpx, respx (test mocking), scikit-learn (GMM), typer (CLI), pytest.

**Spec:** `docs/superpowers/specs/2026-08-23-phase-2-baselines-vor-tiers-design.md` — read §1 (research findings), §2 (the league's valuation shape), §5 (component detail) and §6.1 (build order) before starting any task.

## Global Constraints

- **Strict TDD.** Write the failing test, RUN it, confirm it fails for the stated reason, then implement. Never implementation first.
- **NO NETWORK IN ANY TEST.** Live pulls are operator actions only. The repo holds a real `.env` with a live `FANTASYPROS_API_KEY`; any test touching an env-sourced `Config` field must monkeypatch it. Use `respx` for HTTP. The Phase 1 suite passes with sockets blocked at the OS level — keep it that way.
- **Null is not zero, anywhere.** A stat not projected is `None`; an absent baseline is `None`; absent dispersion is `None`. Never `0.0`.
- **Fail closed.** A degraded input raises; it never returns an empty-but-valid-looking result. Every real defect in Phases 0 and 1 was silent and passed a green suite.
- **The registry is APPEND-ONLY and READ-ONLY here.** Never call `Registry.get_or_assign`. Reach it only via `Registry.load()` / `.entries` / `.by_uid`. A row whose source id has no `player_xref` entry is skipped and counted, never invented.
- **Store stat lines, never fantasy points**, at every source boundary.
- **No silent defaults for `strategy` or `λ`** (spec §6.1). Until Task 15 reports, every function taking them requires them explicitly. A caller that omits one raises.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`.** Add named paths only. Never print an API key.
- **Do not modify** `ffdraft/projections/vocabulary.py` (frozen), the three projection adapters, `ffdraft/projections/ensemble.py`, `ffdraft/scoring/rules.py`, `ffdraft/scoring/engine.py`, `league.toml`, or anything under `ffdraft/auth/` or `ffdraft/league/`.
- **Do not commit `board.csv`** — a generated artifact, intentionally untracked.
- Python 3.12 via uv, Windows-native. `uv` is NOT on the default PATH: in the Bash tool start with `export PATH="$HOME/.local/bin:$PATH"`. Run tests with `uv run pytest`.
- The console is cp1252. Set `PYTHONIOENCODING=utf-8` before printing player names with accents, or you get a spurious `UnicodeEncodeError` that is not a real failure.
- Retention class for all Phase 2 snapshots is `"reference"`.
- Baseline: **464 tests passing** at commit `1d5fd83`. Every task reports its exact final count.
- Commit after every task.

---

## Verified upstream facts

These were verified live on 2026-08-23. Do not re-derive them; do not substitute alternatives.

**nflverse historical actuals — use this path only:**
```
https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_{season}.parquet
```
Serves 2022, 2023, 2024, 2025. **150 columns.** The older `player_stats/player_stats_{season}.parquet` path has 53 columns and **404s for 2025** — using it silently costs the most recent season.

Relevant columns: `player_id`, `player_display_name`, `season`, `week`, `season_type`, `passing_yards`, `passing_tds`, `rushing_yards`, `rushing_tds`, `receiving_yards`, `receiving_tds`, `receptions`, `fumbles_total`, `fumbles_lost_total`, `punt_return_yards`, `kickoff_return_yards`, `fg_made_0_19`, `fg_made_20_29`, `fg_made_30_39`, `fg_made_40_49`, `fg_made_50_59`, `fg_made_60_`.

Filter `season_type == "REG"` — postseason games do not count for fantasy.

**FantasyPros historical preseason projections** (same endpoint as Phase 1, different season):
```
GET https://api.fantasypros.com/public/v2/json/nfl/{season}/projections?position={POS}&week=draft
```
Verified for 2022 (167 RB), 2023 (176), 2024 (149), 2025 (199), 2026 (131). These are genuine preseason values — the 2024 RB sample is Christian McCaffrey at 1,289 rushing yards, a season he lost to injury.

**FantasyPros historical ADP** (same endpoint as Phase 1):
```
GET https://api.fantasypros.com/public/v2/json/nfl/{season}/consensus-rankings?type=draft&scoring=PPR&position=ALL&week=0
```
Verified for 2022 (575), 2023 (548), 2024 (723), 2025 (544).

**Milestone regression targets** (fit on 2023–24, for Task 4's validation):

| Stat | n | correlation | slope | intercept | residual SD |
|---|---|---|---|---|---|
| Rushing | 174 | 0.972 | 0.01637 | −3.75 | 1.41 |
| Receiving | 390 | 0.967 | 0.01600 | −3.55 | — |

**Phase 1 APIs this phase consumes** (do not change them):
```python
rules.load_rules(path) -> ScoringRules
# ScoringRules fields: league_id, name, teams, bench_slots, roster: dict[str,int],
#   points_per_unit: dict[str,float], fg_tiers, dst_points_allowed, dst_yards_allowed
# ScoringRules methods: draft_pool_size(), dst_points_allowed_value(v), dst_yards_allowed_value(v)
engine.score_stat_line(stats: dict[str, float | None], r: ScoringRules) -> float
engine.score_board(con, r, *, season, as_of) -> pl.DataFrame  # player_uid, points, stat_source_count
ensemble.aggregate(con, *, season, as_of) -> int
snapshot.write_snapshot(cfg, con, source, entity, df, *, retention_class, raw=None, params=None, now=None) -> SnapshotMeta
db.connect(cfg) -> duckdb.DuckDBPyConnection   # db.TABLES is derived from SCHEMA_SQL
```

**Test fixtures:** there is NO `con` fixture in `tests/conftest.py`. Available: `cfg` (isolated Config rooted in tmp_path, depends on `clean_config_env`), `clean_config_env`, `fixtures_dir`. Get a connection via `db.connect(cfg)` directly — see `tests/test_ensemble.py`.

---

## File Structure

**Created:**

| File | Responsibility |
|---|---|
| `ffdraft/engine/__init__.py` | Package marker |
| `ffdraft/engine/types.py` | **The frozen contracts** every wave module implements and consumes |
| `ffdraft/engine/milestone.py` | Empirical milestone-bonus model |
| `ffdraft/engine/returns.py` | Return-yardage model from historical usage |
| `ffdraft/engine/baseline.py` | Replacement level; three strategies + flex allocation |
| `ffdraft/engine/vor.py` | Points above replacement |
| `ffdraft/engine/distribution.py` | Per-player outcome spread |
| `ffdraft/engine/uncertainty.py` | Uncertainty score and λ(round) |
| `ffdraft/engine/tiers.py` | GMM tiering within position |
| `ffdraft/engine/board.py` | Assembles the valued board end to end |
| `ffdraft/data/sources/nflverse_stats.py` | Historical weekly actuals adapter |
| `ffdraft/backtest/__init__.py` | Package marker |
| `ffdraft/backtest/draft_sim.py` | Simulates one draft |
| `ffdraft/backtest/roster_score.py` | Scores a finished roster against actuals |
| `ffdraft/backtest/runner.py` | Sweeps seasons × slots × strategies; writes results |
| `ffdraft/backtest/analysis.py` | Selects baseline, fits λ, answers ensemble question |
| `tests/test_engine_types.py` … `tests/test_backtest_analysis.py` | One test module per unit |
| `tests/fixtures/nflverse_stats_2024_sample.parquet` | Trimmed historical fixture |

**Modified:**

| File | Change |
|---|---|
| `ffdraft/data/db.py` | Add `historical_stats`, `player_value`, `backtest_results` to `SCHEMA_SQL` |
| `ffdraft/pipeline.py` | Add `pull_historical`, `build_valued_board` |
| `ffdraft/cli.py` | Add `history pull`, `board value`, `backtest run`, `backtest report` |
| `docs/DEFERRED.md` | Record Phase 2 findings |

---

## Parallelization

**Read this before dispatching.** Four genuine parallel waves; ten of sixteen tasks parallelize.

```
Wave A  ├── Task 1  nflverse_stats adapter      ┐ 2 parallel
        └── Task 2  engine/types.py (contracts) ┘
Task 3      schema + historical pull wiring       ─ sequential (db/pipeline/cli)
Wave B  ├── Task 4  milestone                   ┐
        ├── Task 5  returns                     │ 4 parallel
        ├── Task 6  baseline + vor              │
        └── Task 7  distribution                ┘
Wave C  ├── Task 8  uncertainty                 ┐ 2 parallel
        └── Task 9  tiers                       ┘
Task 10     board assembly + CLI                  ─ sequential (pipeline/cli)
Task 11     backtest historical data ingestion    ─ sequential (operator + pipeline)
Wave D  ├── Task 12 draft simulator             ┐ 2 parallel
        └── Task 13 roster scorer               ┘
Task 14     backtest runner + sweep               ─ sequential
Task 15     backtest analysis + decisions         ─ sequential
Task 16     final board, invariants, docs         ─ sequential
```

**Why each wave is safe:**

- **Wave A** — Task 1 creates an adapter + test + fixture; Task 2 creates `types.py` + test. Zero file overlap, no dependency between them. Task 2 does not import Task 1.
- **Wave B** — the enabler is Task 2. Every module in this wave implements or consumes a dataclass frozen in `types.py`, so none needs another's code to exist. Each creates exactly one module (Task 6 creates two small sibling modules) plus one test file. **None touches `pipeline.py`, `cli.py`, `db.py`, or `types.py`.**
- **Wave C** — Task 8 consumes `DistributionRow` and produces `UncertaintyRow`; Task 9 consumes `VorRow` and produces `TierRow`. Both contracts are frozen in Task 2, and neither reads the other's output. Task 10 does all wiring.
- **Wave D** — Task 12 simulates a draft and returns a roster; Task 13 scores a roster. They meet only at the `Roster` type frozen in Task 2. Task 14 composes them.

**Dispatch instructions for every wave:** give each subagent its own task text plus the **verbatim** contents of `ffdraft/engine/types.py` and the exact signatures from its Interfaces block. **No wave subagent may edit `types.py`** — if one believes a contract is wrong it must STOP and report, because its siblings are reading that file concurrently.

**Why nothing else parallelizes:** Tasks 3, 10, 11 modify `pipeline.py` and/or `cli.py`. Tasks 14→15→16 are true data dependencies — analysis cannot run before the sweep produces results, and the final board cannot be built before analysis picks the strategy.

**Sequencing note (spec §9, R5):** Tasks 1–10 deliver a working VOR board. Tasks 11–16 are the backtest. If schedule pressure forces a stop, stopping after Task 10 leaves a usable, honest board whose baseline is explicitly unvalidated — which is why Task 10 must not record a default strategy.

---

## WAVE A — Tasks 1 and 2

**Dispatch both simultaneously.** Task 1 creates an adapter, a test and a fixture; Task 2 creates `types.py` and its test. Zero file overlap, and neither imports the other.

---

## Task 1: nflverse historical actuals adapter

**Files:**
- Create: `ffdraft/data/sources/nflverse_stats.py`
- Test: `tests/test_sources_nflverse_stats.py`
- Fixture: `tests/fixtures/nflverse_stats_2024_sample.parquet`

**Interfaces:**
- Consumes: nothing from other Phase 2 tasks.
- Produces:
```python
STATS_URL: str
HISTORICAL_COLUMNS: list[str]           # ["player_uid","season","week","stat","value"]
MIN_ROWS_PER_SEASON: int = 4000
def fetch(client: httpx.Client, season: int) -> tuple[pl.DataFrame, bytes]
def to_records(payload: pl.DataFrame, season: int) -> pl.DataFrame
```

`to_records` takes `season` as a **required** second argument, matching the `espn.to_records(payload, pro_teams)` and `espn_proj.to_records(payload, season)` convention (DEFERRED §6.6). It emits LONG format — one row per `(player, season, week, stat)` — with `player_uid` left `None` for the pipeline to fill, exactly like the Phase 1 projection adapters.

**Native → canonical mapping.** Reuse `ffdraft.projections.vocabulary.CANONICAL_STATS` names so historical actuals and projections share one vocabulary:

| nflverse | canonical |
|---|---|
| `passing_yards` | `pass_yds` |
| `passing_tds` | `pass_tds` |
| `rushing_yards` | `rush_yds` |
| `rushing_tds` | `rush_tds` |
| `receiving_yards` | `rec_yds` |
| `receiving_tds` | `rec_tds` |
| `receptions` | `rec` |
| `fumbles_total` | `fumbles` |
| `fumbles_lost_total` | `fumbles_lost` |
| `punt_return_yards` + `kickoff_return_yards` | `ret_yds` (**sum**; None if neither present) |
| `fg_made_0_19` | `fg_0_19` |
| `fg_made_20_29` | `fg_20_29` |
| `fg_made_30_39` | `fg_30_39` |
| `fg_made_40_49` | `fg_40_49` |
| `fg_made_50_59` + `fg_made_60_` | `fg_50p` (**sum**; None if neither present) |

**A stat absent from a row produces NO ROW**, never a zero. Sum-combinations follow the Phase 1 `_two_pt` pattern exactly: if none of the inputs is present the result is None, not 0.0.

**Filter `season_type == "REG"`.** Postseason does not score in fantasy, and including it would inflate every season total and corrupt the milestone fit.

- [ ] **Step 1: Capture the fixture (operator action, ONE network call)**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python - <<'PY'
import httpx, io, polars as pl
u="https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_2024.parquet"
with httpx.Client(follow_redirects=True, timeout=180) as c:
    df=pl.read_parquet(io.BytesIO(c.get(u).content))
keep=["player_id","player_display_name","season","week","season_type","position",
      "passing_yards","passing_tds","rushing_yards","rushing_tds","receiving_yards",
      "receiving_tds","receptions","fumbles_total","fumbles_lost_total",
      "punt_return_yards","kickoff_return_yards","fg_made_0_19","fg_made_20_29",
      "fg_made_30_39","fg_made_40_49","fg_made_50_59","fg_made_60_"]
keep=[c for c in keep if c in df.columns]
# 40 players x all weeks, so per-game milestone logic is exercisable
ids=df.filter(pl.col("season_type")=="REG")["player_id"].unique().head(40).to_list()
df.filter(pl.col("player_id").is_in(ids)).select(keep).write_parquet(
    "tests/fixtures/nflverse_stats_2024_sample.parquet")
print("captured", len(ids), "players")
PY
```

**This is the ONLY network call in this task.**

- [ ] **Step 2: Write the failing test**

```python
# tests/test_sources_nflverse_stats.py
from pathlib import Path

import polars as pl
import pytest

from ffdraft.data.sources import nflverse_stats
from ffdraft.projections import vocabulary

FIXTURES = Path(__file__).parent / "fixtures"


def _payload():
    return pl.read_parquet(FIXTURES / "nflverse_stats_2024_sample.parquet")


def test_to_records_emits_long_format_with_the_expected_columns():
    df = nflverse_stats.to_records(_payload(), 2024)
    assert df.columns == nflverse_stats.HISTORICAL_COLUMNS
    assert df.height > 0


def test_every_stat_name_is_in_the_canonical_vocabulary():
    """History and projections must share one vocabulary or nothing downstream joins."""
    df = nflverse_stats.to_records(_payload(), 2024)
    unknown = set(df["stat"].unique()) - set(vocabulary.CANONICAL_STATS)
    assert unknown == set()


def test_weekly_granularity_is_retained():
    """Per-game rows are what make milestone calibration possible."""
    df = nflverse_stats.to_records(_payload(), 2024)
    assert df["week"].n_unique() > 1


def test_player_uid_is_left_null_for_the_pipeline_to_fill():
    df = nflverse_stats.to_records(_payload(), 2024)
    assert df["player_uid"].null_count() == df.height


def test_postseason_rows_are_excluded():
    """Postseason does not score in fantasy; including it would inflate season
    totals and corrupt the milestone fit."""
    payload = pl.DataFrame({
        "player_id": ["A", "A"], "season": [2024, 2024], "week": [1, 22],
        "season_type": ["REG", "POST"], "rushing_yards": [100.0, 99.0],
    })
    df = nflverse_stats.to_records(payload, 2024)
    assert df.height == 1
    assert df["value"][0] == 100.0


def test_a_stat_absent_from_a_row_produces_no_row_not_a_zero():
    payload = pl.DataFrame({
        "player_id": ["A"], "season": [2024], "week": [1],
        "season_type": ["REG"], "rushing_yards": [50.0], "passing_yards": [None],
    })
    df = nflverse_stats.to_records(payload, 2024)
    assert set(df["stat"]) == {"rush_yds"}


def test_return_yards_sum_punt_and_kickoff():
    payload = pl.DataFrame({
        "player_id": ["A"], "season": [2024], "week": [1], "season_type": ["REG"],
        "punt_return_yards": [30.0], "kickoff_return_yards": [70.0],
    })
    df = nflverse_stats.to_records(payload, 2024)
    row = df.filter(pl.col("stat") == "ret_yds")
    assert row.height == 1
    assert row["value"][0] == 100.0


def test_return_yards_absent_entirely_is_null_not_zero():
    payload = pl.DataFrame({
        "player_id": ["A"], "season": [2024], "week": [1],
        "season_type": ["REG"], "rushing_yards": [10.0],
    })
    df = nflverse_stats.to_records(payload, 2024)
    assert df.filter(pl.col("stat") == "ret_yds").height == 0


def test_a_row_from_the_wrong_season_is_never_used():
    """Mirrors the ESPN seasonId trap: never fall back to another season."""
    payload = pl.DataFrame({
        "player_id": ["A"], "season": [2023], "week": [1],
        "season_type": ["REG"], "rushing_yards": [999.0],
    })
    df = nflverse_stats.to_records(payload, 2024)
    assert df.height == 0


def test_a_short_payload_raises_rather_than_yielding_a_thin_season():
    """Fail closed: a moved release path must never silently produce an empty
    backtest. This is the defect class that 404'd 2025 on the old path."""
    thin = pl.DataFrame({
        "player_id": ["A"], "season": [2024], "week": [1],
        "season_type": ["REG"], "rushing_yards": [10.0],
    })
    with pytest.raises(ValueError, match="too few"):
        nflverse_stats.validate_season(thin, 2024)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_sources_nflverse_stats.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.data.sources.nflverse_stats'`

- [ ] **Step 4: Implement the adapter**

Create `ffdraft/data/sources/nflverse_stats.py`. Structure:

```python
"""nflverse historical weekly actuals.

PATH TRAP: use releases/download/stats_player/stats_player_week_{season}.parquet
(150 columns, serves 2022-2025). The older player_stats/player_stats_{season}
path has 53 columns and 404s for 2025 -- reading it silently costs the most
recent season, which is exactly the silent-degradation class parent spec 6
forbids.

Emits LONG format in the Phase 1 canonical vocabulary so history and
projections join without translation. A stat absent from a row produces NO
ROW -- never a fabricated zero.
"""
from __future__ import annotations

import io

import httpx
import polars as pl

STATS_URL = ("https://github.com/nflverse/nflverse-data/releases/download/"
             "stats_player/stats_player_week_{season}.parquet")

HISTORICAL_COLUMNS: list[str] = ["player_uid", "season", "week", "stat", "value"]

#: A real regular season yields ~5,000-19,000 player-week rows. Anything far
#: below that means the release moved or the filter is wrong.
MIN_ROWS_PER_SEASON = 4000

_DIRECT_MAP: dict[str, str] = {
    "passing_yards": "pass_yds", "passing_tds": "pass_tds",
    "rushing_yards": "rush_yds", "rushing_tds": "rush_tds",
    "receiving_yards": "rec_yds", "receiving_tds": "rec_tds",
    "receptions": "rec",
    "fumbles_total": "fumbles", "fumbles_lost_total": "fumbles_lost",
    "fg_made_0_19": "fg_0_19", "fg_made_20_29": "fg_20_29",
    "fg_made_30_39": "fg_30_39", "fg_made_40_49": "fg_40_49",
}

#: Canonical stats built by SUMMING several native columns. If none of the
#: inputs is present the result is None, not 0.0 -- same rule as Phase 1's
#: sleeper_proj two_pt handling.
_SUMMED_MAP: dict[str, tuple[str, ...]] = {
    "ret_yds": ("punt_return_yards", "kickoff_return_yards"),
    "fg_50p": ("fg_made_50_59", "fg_made_60_"),
}
```

Then `fetch(client, season)` downloads and parses the parquet, returning `(DataFrame, raw_bytes)`; `validate_season(df, season)` raises `ValueError` naming the season and row count when `df.height < MIN_ROWS_PER_SEASON`; and `to_records(payload, season)` filters to `season_type == "REG"` and the requested `season`, then melts into long format, emitting a row only where a value is present and non-null.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/test_sources_nflverse_stats.py -v`
Expected: 10 passed

- [ ] **Step 6: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/data/sources/nflverse_stats.py tests/test_sources_nflverse_stats.py tests/fixtures/nflverse_stats_2024_sample.parquet
git commit -m "feat: nflverse historical weekly actuals adapter"
```

---

## Task 2: Frozen engine contracts

**This task defines the interfaces Waves B, C and D implement in parallel. Nothing here depends on any other task.**

**Files:**
- Create: `ffdraft/engine/__init__.py`, `ffdraft/engine/types.py`
- Test: `tests/test_engine_types.py`

**Interfaces:**
- Consumes: `ffdraft.scoring.rules.ScoringRules`.
- Produces: every dataclass below. Tasks 4–13 all import from here.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_types.py
import dataclasses

import pytest

from ffdraft.engine import types


def test_every_contract_is_frozen():
    """These are contracts read concurrently by parallel implementers. A
    mutable contract invites a module to mutate a shared model in place."""
    for name in ("MilestoneModel", "ReturnsModel", "Baselines", "Roster"):
        cls = getattr(types, name)
        assert dataclasses.fields(cls) is not None
        assert cls.__dataclass_params__.frozen, f"{name} must be frozen"


def test_baseline_strategies_are_the_three_the_spec_names():
    assert types.BASELINE_STRATEGIES == ("worst_starter", "man_games", "adp_cutoff")


def test_milestone_model_exposes_residual_sd_per_group():
    """distribution consumes this; it is why the two can be built in parallel."""
    m = types.MilestoneModel(
        coefficients={("rushing", "RB"): (0.01637, -3.75)},
        residual_sd={("rushing", "RB"): 1.41},
        seasons_fit=(2023, 2024),
    )
    assert m.residual_sd[("rushing", "RB")] == pytest.approx(1.41)


def test_baselines_records_which_strategy_produced_it():
    """A board must never carry a replacement level whose origin is unknown."""
    b = types.Baselines(strategy="man_games", by_position={"RB": 120.0},
                        flex_allocation={"RB": 8, "WR": 14, "TE": 2})
    assert b.strategy == "man_games"


def test_unknown_strategy_is_rejected():
    """Fail closed: a typo'd strategy would otherwise silently produce a board."""
    with pytest.raises(ValueError, match="nonsense"):
        types.validate_strategy("nonsense")


def test_roster_slots_come_from_the_league_not_a_constant():
    """This league is QB1/WR2/RB1/TE1/FLEX2/K1/DEF1 -- one RB, two flex. A
    hardcoded 2RB/2WR/1FLEX shape would misprice the whole board."""
    from ffdraft.scoring import rules
    r = rules.load_rules("league.toml")
    slots = types.starter_slots(r)
    assert slots["RB"] == 12          # 1 per team x 12
    assert slots["WR"] == 24
    assert slots["FLEX"] == 24
    assert sum(slots.values()) == 12 * 9
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_types.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine'`

- [ ] **Step 3: Write the implementation**

```python
# ffdraft/engine/types.py
"""Frozen contracts shared across the valuation engine.

This module is the seam that lets the valuation modules be built in
PARALLEL: each one implements or consumes a dataclass defined here, so no
module needs another's code to exist. Treat it as frozen once Task 2 lands.

Every dataclass is frozen because these are read concurrently and a mutable
model invites in-place mutation of shared state.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ffdraft.scoring.rules import ScoringRules

#: The three replacement-level strategies the spec names. No default is
#: exported: until the backtest reports (Task 15), a caller must choose
#: explicitly, so an unvalidated strategy cannot silently become the board.
BASELINE_STRATEGIES: tuple[str, ...] = ("worst_starter", "man_games", "adp_cutoff")

#: Positions eligible for this league's W/R/T flex slots.
FLEX_POSITIONS: tuple[str, ...] = ("RB", "WR", "TE")

#: Milestone stat groups. Passing is separate because its thresholds are
#: 200/300/400 where rushing and receiving are 50/100/150.
MILESTONE_GROUPS: tuple[str, ...] = ("rushing", "receiving", "passing")

MILESTONE_THRESHOLDS: dict[str, tuple[int, ...]] = {
    "rushing": (50, 100, 150),
    "receiving": (50, 100, 150),
    "passing": (200, 300, 400),
}


def validate_strategy(strategy: str) -> str:
    """Raise on an unknown strategy rather than silently producing a board."""
    if strategy not in BASELINE_STRATEGIES:
        raise ValueError(
            f"unknown baseline strategy {strategy!r}; "
            f"expected one of {BASELINE_STRATEGIES}"
        )
    return strategy


def starter_slots(r: ScoringRules) -> dict[str, int]:
    """Leaguewide starter slots per position, derived from league.toml.

    Derived, never hardcoded: this league is QB1/WR2/RB1/TE1/FLEX2/K1/DEF1,
    which is ONE dedicated RB and TWO flex spots. A hardcoded conventional
    shape would misprice every RB on the board.
    """
    return {pos: count * r.teams for pos, count in r.roster.items()}


@dataclass(frozen=True)
class MilestoneModel:
    """Linear fit of realized per-game milestone bonus onto season total.

    coefficients / residual_sd are keyed by (stat_group, position).
    residual_sd is consumed by `distribution` -- freezing it here is what
    lets milestone and distribution be built concurrently.
    """
    coefficients: dict[tuple[str, str], tuple[float, float]]
    residual_sd: dict[tuple[str, str], float]
    seasons_fit: tuple[int, ...]


@dataclass(frozen=True)
class ReturnsModel:
    """Return-yardage projection from historical usage.

    `naive_baseline_mae` and `model_mae` are recorded so Task 5 can enforce
    the spec rule: if the model does not beat the naive prior-season
    baseline, the naive version ships.
    """
    yards_by_uid: dict[str, float]
    shrink_weight: float
    seasons_fit: tuple[int, ...]
    naive_baseline_mae: float
    model_mae: float

    @property
    def beat_naive(self) -> bool:
        return self.model_mae < self.naive_baseline_mae


@dataclass(frozen=True)
class Baselines:
    """Replacement level per position, and the flex split that produced it."""
    strategy: str
    by_position: dict[str, float]
    flex_allocation: dict[str, int]


@dataclass(frozen=True)
class RiskProfile:
    """Round-dependent risk posture. lambda_early is expected negative
    (protect foundation picks), lambda_late positive (chase upside).

    BOTH are fit by the backtest, never asserted. `enabled` is False when
    the fit failed to beat lambda=0 out of sample, in which case the board
    ships unadjusted -- see spec 5.6.
    """
    lambda_early: float
    lambda_late: float
    rounds: int
    enabled: bool = True

    def lambda_for_round(self, rnd: int) -> float:
        if not self.enabled or self.rounds <= 1:
            return 0.0
        t = (rnd - 1) / (self.rounds - 1)
        return self.lambda_early + (self.lambda_late - self.lambda_early) * t


@dataclass(frozen=True)
class Roster:
    """A finished simulated roster: position -> list of player_uid."""
    slots: dict[str, tuple[str, ...]]
    draft_slot: int
    season: int

    def all_uids(self) -> tuple[str, ...]:
        return tuple(u for v in self.slots.values() for u in v)
```

Create `ffdraft/engine/__init__.py` empty.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_engine_types.py -v`
Expected: 6 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/__init__.py ffdraft/engine/types.py tests/test_engine_types.py
git commit -m "feat: frozen valuation engine contracts"
```

---

## Task 3: Schema and historical pull wiring

**END OF WAVE A.** This task consumes Task 1's adapter and is the only one touching `db.py`, `pipeline.py` and `cli.py` in this stretch.

**Files:**
- Modify: `ffdraft/data/db.py`, `ffdraft/pipeline.py`, `ffdraft/cli.py`
- Test: `tests/test_pipeline_historical.py`

**Interfaces:**
- Consumes: `nflverse_stats.fetch/to_records/validate_season` (Task 1); `snapshot.write_snapshot`; `player_xref`.
- Produces: `pipeline.pull_historical(cfg, con, *, client, seasons, ...) -> list[HistoricalPullResult]`.

**Schema additions** — append to `SCHEMA_SQL`. `TABLES` is derived from it (DEFERRED §4.3), so the CREATE statements suffice:

```sql
CREATE TABLE IF NOT EXISTS historical_stats (
  player_uid VARCHAR, season INTEGER, week INTEGER,
  stat VARCHAR, value DOUBLE,
  PRIMARY KEY (player_uid, season, week, stat)
);

CREATE TABLE IF NOT EXISTS player_value (
  player_uid VARCHAR, season INTEGER, as_of TIMESTAMP,
  baseline_strategy VARCHAR, points DOUBLE, milestone_points DOUBLE,
  ret_yds_points DOUBLE, vor DOUBLE, dispersion DOUBLE,
  adjusted_vor DOUBLE, tier INTEGER, uncertainty DOUBLE, source_count INTEGER,
  PRIMARY KEY (player_uid, season, as_of, baseline_strategy)
);

CREATE TABLE IF NOT EXISTS backtest_results (
  run_id VARCHAR, season INTEGER, draft_slot INTEGER, strategy VARCHAR,
  lambda_early DOUBLE, lambda_late DOUBLE, roster_points DOUBLE,
  seed INTEGER, ran_at TIMESTAMP,
  PRIMARY KEY (run_id, season, draft_slot, strategy, lambda_early, lambda_late)
);
```

**Identity resolution:** map nflverse `player_id` to `player_uid` via `player_xref` on `(source='nflverse', source_player_id)`. Rows with no xref entry are **skipped and counted** as `skipped_unresolved`, never invented.

**One `as_of` is not needed here** — historical stats are keyed by `(season, week)`, which is already the natural key. Do not add an `as_of` to `historical_stats`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pipeline_historical.py
import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db


def test_new_tables_exist_in_the_schema():
    for t in ("historical_stats", "player_value", "backtest_results"):
        assert t in db.TABLES


def test_unresolved_source_ids_are_skipped_and_counted_never_invented(cfg):
    """Phase 2 reads identities; it must never assign one."""
    con = db.connect(cfg)
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["does-not-exist"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_historical(con, frame, season=2024)
    assert loaded == 0
    assert skipped == 1


def test_a_resolvable_row_loads(cfg):
    con = db.connect(cfg)
    con.execute(
        "INSERT INTO player_xref VALUES (?,?,?,?,?,?,?)",
        ["p00001", "nflverse", "00-0000001", 1.0, "seed",
         "2026-01-01 00:00:00", "2026-01-01 00:00:00"],
    )
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["00-0000001"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    loaded, skipped = pipeline._load_historical(con, frame, season=2024)
    assert (loaded, skipped) == (1, 0)
    got = con.execute(
        "SELECT player_uid, value FROM historical_stats WHERE stat='rush_yds'"
    ).fetchone()
    assert got == ("p00001", 50.0)


def test_reloading_the_same_season_replaces_rather_than_duplicating(cfg):
    """A second pull of a season must be a clean replace, matching how
    _load_projections handles re-runs."""
    con = db.connect(cfg)
    con.execute(
        "INSERT INTO player_xref VALUES (?,?,?,?,?,?,?)",
        ["p00001", "nflverse", "00-0000001", 1.0, "seed",
         "2026-01-01 00:00:00", "2026-01-01 00:00:00"],
    )
    frame = pl.DataFrame(
        {"player_uid": [None], "source_player_id": ["00-0000001"],
         "season": [2024], "week": [1], "stat": ["rush_yds"], "value": [50.0]},
        schema_overrides={"player_uid": pl.Utf8},
    )
    pipeline._load_historical(con, frame, season=2024)
    pipeline._load_historical(con, frame, season=2024)
    n = con.execute("SELECT count(*) FROM historical_stats").fetchone()[0]
    assert n == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_pipeline_historical.py -v`
Expected: FAIL — `historical_stats` not in `db.TABLES`

- [ ] **Step 3: Implement schema, `_load_historical`, and `pull_historical`**

Follow `pipeline.pull_projections`'s structure: a per-season try/except so one failing season cannot kill the others, `write_snapshot(..., retention_class="reference")` before loading, delete-then-insert scoped to the season, and a result dataclass per season carrying `season`, `row_count`, `snapshot_id`, `error`, `skipped_unresolved`.

Call `nflverse_stats.validate_season` before loading so a moved release path raises rather than loading a thin season.

- [ ] **Step 4: Add the CLI command**

`ffdraft history pull [--season YEAR]...`, defaulting to 2022–2025, modelled on `projections_pull` in `ffdraft/cli.py`. Print per-season row counts and the skipped-unresolved count where non-zero; exit 1 if any season failed. Print the next command (`ffdraft board value`) on success, matching the Phase 1 convention.

- [ ] **Step 5: Run the tests and the full suite**

Run: `uv run pytest -q`

- [ ] **Step 6: Commit**

```bash
git add ffdraft/data/db.py ffdraft/pipeline.py ffdraft/cli.py tests/test_pipeline_historical.py
git commit -m "feat: historical stats schema and pull pipeline"
```

---

## WAVE B — Tasks 4, 5, 6, 7

**Dispatch all four simultaneously.** Each consumes `ffdraft/engine/types.py` (frozen by Task 2) and `historical_stats` (populated by Task 3). **No wave subagent may edit `types.py`, `pipeline.py`, `cli.py` or `db.py`.** Task 10 does all wiring.

---

## Task 4: Milestone bonus model

**Files:**
- Create: `ffdraft/engine/milestone.py`
- Test: `tests/test_engine_milestone.py`

**Interfaces:**
- Consumes: `types.MilestoneModel`, `types.MILESTONE_GROUPS`, `types.MILESTONE_THRESHOLDS`.
- Produces:
```python
def fit(historical: pl.DataFrame, *, seasons: tuple[int, ...]) -> types.MilestoneModel
def apply(points: pl.DataFrame, model: types.MilestoneModel) -> pl.DataFrame
```
`historical` is long format from `historical_stats` (`player_uid, season, week, stat, value`).
`apply` adds a `milestone_points` column, never mutating `points`.

**The measured targets** (spec §1.1) — the fit must land near these on 2023–24:

| group | slope | intercept | residual SD |
|---|---|---|---|
| rushing | 0.01637 | −3.75 | 1.41 |
| receiving | 0.01600 | −3.55 | — |

**Bonus values are INCREMENTAL**: 1 point at 50 yds, 2 at 100, 3 at 150 means a 120-yard game earns 1+2 = 3 points, not 2. Implement as "count of thresholds cleared, weighted by their incremental value" — for this league every increment is +1, so a game clearing all three thresholds earns 3.

**Clamp predictions at zero.** The negative intercepts would otherwise predict negative bonuses for low-volume players.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_milestone.py
import polars as pl
import pytest

from ffdraft.engine import milestone, types


def _weekly(uid, stat, values, season=2024):
    return pl.DataFrame({
        "player_uid": [uid] * len(values),
        "season": [season] * len(values),
        "week": list(range(1, len(values) + 1)),
        "stat": [stat] * len(values),
        "value": [float(v) for v in values],
    })


def test_realized_bonus_counts_each_threshold_cleared():
    """A 120-yard game clears 50 and 100 -> 2 points. A 160-yard game clears
    all three -> 3. This league's increments are 1/1/1."""
    weekly = _weekly("p1", "rush_yds", [120, 160, 10])
    got = milestone.realized_bonus(weekly, "rushing")
    assert got["p1"] == 2 + 3 + 0


def test_fit_recovers_the_measured_rushing_relationship():
    """Spec 1.1 measured slope 0.01637 on real data. A synthetic set built
    from that relationship must recover it."""
    rows = []
    for i, total in enumerate([400, 800, 1200, 1600]):
        per_game = total / 17
        rows.append(_weekly(f"p{i}", "rush_yds", [per_game] * 17))
    hist = pl.concat(rows)
    model = milestone.fit(hist, seasons=(2024,))
    slope, _ = model.coefficients[("rushing", "ALL")]
    assert slope > 0


def test_apply_adds_milestone_points_without_mutating_input():
    model = types.MilestoneModel(
        coefficients={("rushing", "ALL"): (0.01637, -3.75)},
        residual_sd={("rushing", "ALL"): 1.41},
        seasons_fit=(2023, 2024),
    )
    points = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                           "rush_yds": [1000.0], "rec_yds": [0.0],
                           "pass_yds": [0.0]})
    out = milestone.apply(points, model)
    assert "milestone_points" not in points.columns
    assert out["milestone_points"][0] == pytest.approx(0.01637 * 1000 - 3.75, abs=1e-6)


def test_predictions_are_clamped_at_zero():
    """The fitted intercept is negative; a low-volume player must not be
    charged a negative bonus."""
    model = types.MilestoneModel(
        coefficients={("rushing", "ALL"): (0.01637, -3.75)},
        residual_sd={("rushing", "ALL"): 1.41},
        seasons_fit=(2024,),
    )
    points = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                           "rush_yds": [10.0], "rec_yds": [0.0], "pass_yds": [0.0]})
    out = milestone.apply(points, model)
    assert out["milestone_points"][0] == 0.0


def test_passing_uses_its_own_thresholds():
    """Passing is 200/300/400, not 50/100/150. Sharing thresholds would
    massively overstate QB bonuses."""
    assert types.MILESTONE_THRESHOLDS["passing"] == (200, 300, 400)
    weekly = _weekly("p1", "pass_yds", [250, 350, 100])
    got = milestone.realized_bonus(weekly, "passing")
    assert got["p1"] == 1 + 2 + 0


def test_a_null_yardage_contributes_nothing_and_does_not_raise():
    points = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                           "rush_yds": [None], "rec_yds": [500.0],
                           "pass_yds": [None]},
                          schema_overrides={"rush_yds": pl.Float64,
                                            "pass_yds": pl.Float64})
    model = types.MilestoneModel(
        coefficients={("receiving", "ALL"): (0.016, -3.55)},
        residual_sd={("receiving", "ALL"): 1.4}, seasons_fit=(2024,))
    out = milestone.apply(points, model)
    assert out["milestone_points"][0] == pytest.approx(0.016 * 500 - 3.55, abs=1e-6)


def test_fit_records_residual_sd_for_the_distribution_module():
    rows = [_weekly(f"p{i}", "rush_yds", [t / 17] * 17)
            for i, t in enumerate([300, 700, 1100, 1500, 1900])]
    model = milestone.fit(pl.concat(rows), seasons=(2024,))
    assert model.residual_sd[("rushing", "ALL")] >= 0.0


def test_fit_raises_on_too_little_data_rather_than_returning_a_garbage_fit():
    """Fail closed: a two-point fit is not a model."""
    with pytest.raises(ValueError, match="insufficient"):
        milestone.fit(_weekly("p1", "rush_yds", [50, 60]), seasons=(2024,))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_milestone.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.milestone'`

- [ ] **Step 3: Implement `milestone.py`**

`realized_bonus(weekly, group)` groups by `player_uid` and, for each week's value, counts thresholds cleared from `types.MILESTONE_THRESHOLDS[group]`, summing across weeks. `fit` computes per-player season totals and realized bonuses, runs an ordinary least-squares fit of bonus on total per `(group, position)` — use `"ALL"` as the position key when the frame carries no position column — and stores the residual standard deviation. Raise `ValueError` mentioning "insufficient" when a group has fewer than 10 player-seasons. `apply` evaluates `max(0.0, slope * total + intercept)` per group and sums across groups.

Fit groups map to canonical stats: rushing→`rush_yds`, receiving→`rec_yds`, passing→`pass_yds`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_engine_milestone.py -v`
Expected: 8 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/milestone.py tests/test_engine_milestone.py
git commit -m "feat: empirical milestone bonus model"
```

---

## Task 5: Return-yardage model

**Files:**
- Create: `ffdraft/engine/returns.py`
- Test: `tests/test_engine_returns.py`

**Interfaces:**
- Consumes: `types.ReturnsModel`.
- Produces:
```python
def fit(historical: pl.DataFrame, *, seasons: tuple[int, ...]) -> types.ReturnsModel
def project(model: types.ReturnsModel, player_uids: list[str]) -> pl.DataFrame
```
`project` returns `player_uid, ret_yds` with **null** for players having no return history — never 0.0.

**This is the only stat Phase 2 projects that no vendor provides**, so it carries an explicit guard (spec §5.3): the model must beat a naive "last season's return yards" baseline on held-out seasons. `ReturnsModel.beat_naive` records the verdict, and **Task 10 ships the naive projection when it is False.**

Return yardage is dominated by *role* rather than skill, and roles are sticky but change with depth-chart moves. Project from the player's own prior-season volume, shrunk toward the position mean by `shrink_weight`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_returns.py
import polars as pl
import pytest

from ffdraft.engine import returns, types


def _hist(rows):
    return pl.DataFrame(
        {"player_uid": [r[0] for r in rows], "season": [r[1] for r in rows],
         "week": [1] * len(rows), "stat": ["ret_yds"] * len(rows),
         "value": [float(r[2]) for r in rows]})


def test_a_player_with_no_return_history_projects_null_not_zero():
    """Absence of a return role is not a projection of zero yards."""
    model = types.ReturnsModel(yards_by_uid={"p1": 800.0}, shrink_weight=0.5,
                               seasons_fit=(2024,), naive_baseline_mae=100.0,
                               model_mae=90.0)
    out = returns.project(model, ["p1", "p_unknown"])
    got = {r["player_uid"]: r["ret_yds"] for r in out.iter_rows(named=True)}
    assert got["p1"] is not None
    assert got["p_unknown"] is None


def test_fit_records_both_maes_so_the_guard_is_checkable():
    hist = _hist([("p1", 2023, 800), ("p1", 2024, 700),
                  ("p2", 2023, 100), ("p2", 2024, 150),
                  ("p3", 2023, 500), ("p3", 2024, 450)])
    model = returns.fit(hist, seasons=(2023, 2024))
    assert model.naive_baseline_mae >= 0.0
    assert model.model_mae >= 0.0
    assert isinstance(model.beat_naive, bool)


def test_beat_naive_is_false_when_the_model_is_worse():
    m = types.ReturnsModel(yards_by_uid={}, shrink_weight=0.5, seasons_fit=(2024,),
                           naive_baseline_mae=50.0, model_mae=60.0)
    assert m.beat_naive is False


def test_shrinkage_pulls_an_extreme_season_toward_the_mean():
    """A single 1200-yard season should not project 1200 again unshrunk."""
    hist = _hist([("p1", 2024, 1200), ("p2", 2024, 100),
                  ("p3", 2024, 120), ("p4", 2024, 90), ("p5", 2024, 110)])
    model = returns.fit(hist, seasons=(2024,))
    assert model.yards_by_uid["p1"] < 1200.0


def test_fit_raises_when_there_is_no_return_history_at_all():
    """Fail closed rather than returning an empty model that projects nothing
    while looking successful."""
    empty = pl.DataFrame({"player_uid": [], "season": [], "week": [],
                          "stat": [], "value": []},
                         schema={"player_uid": pl.Utf8, "season": pl.Int64,
                                 "week": pl.Int64, "stat": pl.Utf8,
                                 "value": pl.Float64})
    with pytest.raises(ValueError, match="no return"):
        returns.fit(empty, seasons=(2024,))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_returns.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.returns'`

- [ ] **Step 3: Implement `returns.py`**

`fit` filters `historical` to `stat == "ret_yds"`, sums per `(player_uid, season)`, and for each player projects the next season as `w * own_prior + (1 - w) * population_mean` with `shrink_weight` chosen by minimising held-out error over a small grid (e.g. 0.0–1.0 in steps of 0.1). Compute `naive_baseline_mae` from predicting the prior season unchanged and `model_mae` from the shrunk prediction, both on held-out seasons. Raise `ValueError` mentioning "no return" when no rows survive the filter.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_engine_returns.py -v`
Expected: 5 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/returns.py tests/test_engine_returns.py
git commit -m "feat: return-yardage model with naive-baseline guard"
```

---

## Task 6: Baselines and VOR

**Files:**
- Create: `ffdraft/engine/baseline.py`, `ffdraft/engine/vor.py`
- Test: `tests/test_engine_baseline.py`, `tests/test_engine_vor.py`

**Interfaces:**
- Consumes: `types.Baselines`, `types.BASELINE_STRATEGIES`, `types.FLEX_POSITIONS`, `types.starter_slots`, `types.validate_strategy`; `ScoringRules`.
- Produces:
```python
def compute(points: pl.DataFrame, *, strategy: str, r: ScoringRules,
            adp: pl.DataFrame | None = None) -> types.Baselines
def allocate_flex(points: pl.DataFrame, r: ScoringRules) -> dict[str, int]
# vor.py
def compute(points: pl.DataFrame, baselines: types.Baselines) -> pl.DataFrame
```
`points` carries `player_uid, position, points`. `vor.compute` adds a `vor` column.

**`strategy` is REQUIRED and has no default** (spec §6.1). Call `types.validate_strategy` first.

**Flex allocation** (spec §5.4, and the crux of this league): 24 W/R/T slots are allocated **iteratively by marginal value** — repeatedly give the next flex slot to whichever of RB/WR/TE has the highest-valued player still unclaimed at its current margin, until all 24 are placed. A position's baseline index is then `dedicated_slots + flex_slots_won`.

The three strategies:
- **worst_starter** — replacement is the player at index `starter_slots[pos] + flex_won[pos]` in that position's descending point order.
- **man_games** — same index, inflated by a bye/injury factor so replacement reflects who you actually start across a season. Use `ceil(index * 1.15)`, documented as the man-games inflation, since a 17-game season with one bye plus typical injury absence means roughly 15% more player-weeks are started than nominal slots imply.
- **adp_cutoff** — replacement is the worst-projected player within the draftable pool (`r.draft_pool_size()`) at that position; requires `adp` and raises if it is None.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_engine_baseline.py
import polars as pl
import pytest

from ffdraft.engine import baseline, types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _points(spec):
    uids, poss, pts = [], [], []
    for pos, values in spec.items():
        for i, v in enumerate(values):
            uids.append(f"{pos}{i}"); poss.append(pos); pts.append(float(v))
    return pl.DataFrame({"player_uid": uids, "position": poss, "points": pts})


def test_strategy_is_required_and_validated(r):
    """Fail closed: an unvalidated strategy must never silently produce a board."""
    with pytest.raises(ValueError, match="nonsense"):
        baseline.compute(_points({"RB": [100, 90]}), strategy="nonsense", r=r)


def test_flex_slots_go_to_the_position_with_the_most_value_at_the_margin(r):
    """This league has 24 flex slots and only ONE dedicated RB slot. If WRs
    are deeper at the margin they should win more flex slots."""
    pts = _points({"RB": [200 - i for i in range(60)],
                   "WR": [300 - i for i in range(60)],
                   "TE": [80 - i for i in range(30)]})
    alloc = baseline.allocate_flex(pts, r)
    assert sum(alloc.values()) == 24
    assert alloc["WR"] > alloc["TE"]


def test_worst_starter_baseline_is_the_nth_best_at_the_position(r):
    pts = _points({"RB": list(range(100, 40, -1))})
    b = baseline.compute(pts, strategy="worst_starter", r=r)
    assert b.strategy == "worst_starter"
    assert b.by_position["RB"] > 0


def test_man_games_baseline_is_deeper_than_worst_starter(r):
    """Byes and injuries mean you start more players than nominal slots, so
    replacement level sits further down the board."""
    pts = _points({"RB": list(range(200, 100, -1)), "WR": list(range(200, 100, -1)),
                   "TE": list(range(120, 60, -1))})
    ws = baseline.compute(pts, strategy="worst_starter", r=r)
    mg = baseline.compute(pts, strategy="man_games", r=r)
    assert mg.by_position["RB"] <= ws.by_position["RB"]


def test_adp_cutoff_requires_adp_and_raises_without_it(r):
    with pytest.raises(ValueError, match="adp"):
        baseline.compute(_points({"RB": [100, 90]}), strategy="adp_cutoff", r=r)


def test_baselines_record_the_strategy_that_produced_them(r):
    pts = _points({"RB": list(range(100, 40, -1))})
    b = baseline.compute(pts, strategy="worst_starter", r=r)
    assert b.strategy == "worst_starter"
    assert sum(b.flex_allocation.values()) == 24


def test_a_position_with_too_few_players_gets_a_null_baseline_not_zero(r):
    """Absence of a replacement-level player is not a replacement level of 0."""
    b = baseline.compute(_points({"RB": [100.0]}), strategy="worst_starter", r=r)
    assert b.by_position.get("RB") is None
```

```python
# tests/test_engine_vor.py
import polars as pl
import pytest

from ffdraft.engine import types, vor


def test_vor_is_points_above_the_position_baseline():
    pts = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "WR"],
                        "points": [200.0, 150.0]})
    b = types.Baselines(strategy="worst_starter",
                        by_position={"RB": 120.0, "WR": 100.0},
                        flex_allocation={"RB": 8, "WR": 14, "TE": 2})
    out = vor.compute(pts, b)
    got = {r["player_uid"]: r["vor"] for r in out.iter_rows(named=True)}
    assert got["a"] == pytest.approx(80.0)
    assert got["b"] == pytest.approx(50.0)


def test_a_position_with_a_null_baseline_yields_null_vor_not_the_raw_points():
    pts = pl.DataFrame({"player_uid": ["a"], "position": ["K"], "points": [120.0]})
    b = types.Baselines(strategy="worst_starter", by_position={"K": None},
                        flex_allocation={})
    out = vor.compute(pts, b)
    assert out["vor"][0] is None


def test_vor_can_be_negative_for_a_below_replacement_player():
    """A bench player is genuinely worth less than replacement; clamping at
    zero would hide that."""
    pts = pl.DataFrame({"player_uid": ["a"], "position": ["RB"], "points": [80.0]})
    b = types.Baselines(strategy="worst_starter", by_position={"RB": 120.0},
                        flex_allocation={})
    out = vor.compute(pts, b)
    assert out["vor"][0] == pytest.approx(-40.0)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_engine_baseline.py tests/test_engine_vor.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.baseline'`

- [ ] **Step 3: Implement `baseline.py` and `vor.py`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_engine_baseline.py tests/test_engine_vor.py -v`
Expected: 7 + 3 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/baseline.py ffdraft/engine/vor.py tests/test_engine_baseline.py tests/test_engine_vor.py
git commit -m "feat: replacement-level baselines with iterative flex allocation, and VOR"
```

---

## Task 7: Outcome distribution

**Files:**
- Create: `ffdraft/engine/distribution.py`
- Test: `tests/test_engine_distribution.py`

**Interfaces:**
- Consumes: `types.MilestoneModel` (for `residual_sd` only — **not** `milestone.fit`; the contract is frozen in Task 2, which is why this task runs concurrently with Task 4).
- Produces:
```python
def build(ensemble_dispersion: pl.DataFrame, historical_residuals: pl.DataFrame,
          milestone_residual_sd: dict[tuple[str, str], float]) -> pl.DataFrame
def position_residual_variance(historical: pl.DataFrame,
                               projections: pl.DataFrame) -> pl.DataFrame
```
`build` returns `player_uid, spread, skew` — the per-player outcome spread.

Three inputs (spec §5.6): Phase 1 cross-source `stddev`, position-level historical residual variance, and the milestone model's residual SD. **Skewed, not Gaussian**, per parent spec §5.2 — fantasy outcomes have a long right tail, and a symmetric distribution understates upside.

A player with only one source has **null** dispersion, and the spread must fall back to the position-level historical residual rather than being treated as certain.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_distribution.py
import polars as pl
import pytest

from ffdraft.engine import distribution


def test_a_single_source_player_gets_the_position_residual_not_zero_spread():
    """Null dispersion means unknown, not certain. A zero spread would claim
    a one-source projection is perfectly reliable."""
    disp = pl.DataFrame({"player_uid": ["p1"], "position": ["RB"],
                         "dispersion": [None], "source_count": [1]},
                        schema_overrides={"dispersion": pl.Float64})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    out = distribution.build(disp, resid, {("rushing", "RB"): 1.41})
    assert out["spread"][0] is not None
    assert out["spread"][0] > 0.0


def test_more_sources_disagreeing_widens_the_spread():
    disp = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "RB"],
                         "dispersion": [5.0, 50.0], "source_count": [3, 3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    out = distribution.build(disp, resid, {})
    got = {r["player_uid"]: r["spread"] for r in out.iter_rows(named=True)}
    assert got["b"] > got["a"]


def test_the_distribution_is_right_skewed():
    """Fantasy outcomes have a long right tail; a symmetric spread understates
    upside, which is exactly what late-round picks are bought for."""
    disp = pl.DataFrame({"player_uid": ["a"], "position": ["RB"],
                         "dispersion": [20.0], "source_count": [3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    out = distribution.build(disp, resid, {})
    assert out["skew"][0] > 0.0


def test_milestone_residual_widens_the_spread_for_affected_positions():
    disp = pl.DataFrame({"player_uid": ["a"], "position": ["RB"],
                         "dispersion": [20.0], "source_count": [3]})
    resid = pl.DataFrame({"position": ["RB"], "residual_sd": [40.0]})
    narrow = distribution.build(disp, resid, {})
    wide = distribution.build(disp, resid, {("rushing", "RB"): 25.0})
    assert wide["spread"][0] > narrow["spread"][0]


def test_position_residual_variance_is_computed_per_position():
    hist = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "WR"],
                         "actual": [200.0, 150.0]})
    proj = pl.DataFrame({"player_uid": ["a", "b"], "projected": [180.0, 190.0]})
    out = distribution.position_residual_variance(hist, proj)
    assert set(out["position"]) == {"RB", "WR"}
    assert (out["residual_sd"] >= 0).all()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_distribution.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.distribution'`

- [ ] **Step 3: Implement `distribution.py`**

Combine the three variance sources in quadrature, falling back to the position residual when dispersion is null. Emit a positive `skew` constant per position derived from the historical residual distribution's third moment; document that a fixed positive skew is a deliberate simplification pending Phase 5.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_engine_distribution.py -v`
Expected: 5 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/distribution.py tests/test_engine_distribution.py
git commit -m "feat: per-player outcome distribution"
```

---

## WAVE C — Tasks 8 and 9

**Dispatch both simultaneously.** Neither reads the other's output; both consume contracts frozen in Task 2.

---

## Task 8: Uncertainty and round-dependent risk

**Files:**
- Create: `ffdraft/engine/uncertainty.py`
- Test: `tests/test_engine_uncertainty.py`

**Interfaces:**
- Consumes: `types.RiskProfile`.
- Produces:
```python
def score(distribution: pl.DataFrame, rank_disagreement: pl.DataFrame) -> pl.DataFrame
def apply_risk(vor_frame: pl.DataFrame, profile: types.RiskProfile,
               *, picks_per_round: int) -> pl.DataFrame
```
`apply_risk` adds `adjusted_vor` and the `round` each player's rank implies.

**λ is fit by the backtest, never asserted here** (spec §5.6). `RiskProfile.enabled is False` must produce `adjusted_vor == vor` exactly — that is the ship-λ=0 path and it must be exercised by a test.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_uncertainty.py
import polars as pl
import pytest

from ffdraft.engine import types, uncertainty


def _vor(n=24):
    return pl.DataFrame({
        "player_uid": [f"p{i}" for i in range(n)],
        "vor": [float(100 - i) for i in range(n)],
        "spread": [10.0] * n,
    })


def test_a_disabled_profile_leaves_vor_exactly_unchanged():
    """The ship-lambda=0 path. If the backtest cannot show the risk term
    helps, the board must be byte-identical to unadjusted VOR."""
    p = types.RiskProfile(lambda_early=-0.5, lambda_late=0.5, rounds=15,
                          enabled=False)
    out = uncertainty.apply_risk(_vor(), p, picks_per_round=12)
    assert out["adjusted_vor"].to_list() == out["vor"].to_list()


def test_early_rounds_are_penalised_and_late_rounds_rewarded():
    p = types.RiskProfile(lambda_early=-1.0, lambda_late=1.0, rounds=15)
    out = uncertainty.apply_risk(_vor(), p, picks_per_round=12)
    first = out.filter(pl.col("round") == 1)
    assert (first["adjusted_vor"] < first["vor"]).all()


def test_lambda_interpolates_linearly_across_rounds():
    p = types.RiskProfile(lambda_early=-1.0, lambda_late=1.0, rounds=11)
    assert p.lambda_for_round(1) == pytest.approx(-1.0)
    assert p.lambda_for_round(11) == pytest.approx(1.0)
    assert p.lambda_for_round(6) == pytest.approx(0.0)


def test_round_is_derived_from_rank_and_picks_per_round():
    out = uncertainty.apply_risk(_vor(24),
                                 types.RiskProfile(-0.5, 0.5, 15), picks_per_round=12)
    rounds = out.sort("vor", descending=True)["round"].to_list()
    assert rounds[0] == 1
    assert rounds[12] == 2


def test_a_null_spread_leaves_vor_unadjusted_rather_than_raising():
    """No dispersion information is not a reason to drop a player."""
    frame = pl.DataFrame({"player_uid": ["a"], "vor": [50.0], "spread": [None]},
                         schema_overrides={"spread": pl.Float64})
    out = uncertainty.apply_risk(frame, types.RiskProfile(-1.0, 1.0, 15),
                                 picks_per_round=12)
    assert out["adjusted_vor"][0] == pytest.approx(50.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_uncertainty.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.uncertainty'`

- [ ] **Step 3: Implement `uncertainty.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_engine_uncertainty.py -v`
Expected: 5 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/uncertainty.py tests/test_engine_uncertainty.py
git commit -m "feat: uncertainty score and round-dependent risk posture"
```

---

## Task 9: Tiers

**Files:**
- Create: `ffdraft/engine/tiers.py`
- Test: `tests/test_engine_tiers.py`

**Interfaces:**
- Consumes: nothing from Wave B beyond a frame carrying `player_uid, position, vor`.
- Produces:
```python
def assign(vor_frame: pl.DataFrame, *, min_tiers: int = 3, max_tiers: int = 8,
           seed: int = 0) -> pl.DataFrame
```
Adds a `tier` column, 1-indexed, 1 being the most valuable.

GMM on **VOR within position** (spec §5.7, D6), tier count by BIC, bounded to `[min_tiers, max_tiers]`.

**Invariant: tiers must be contiguous in VOR order within a position.** A tiering that interleaves is a defect. This is checked, not assumed.

`scikit-learn` is a new dependency — add it with `uv add scikit-learn`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_tiers.py
import polars as pl
import pytest

from ffdraft.engine import tiers


def _clustered():
    """Three obvious clusters -- 200s, 100s, 20s -- within one position."""
    vals = [205.0, 200.0, 198.0, 105.0, 100.0, 98.0, 95.0, 25.0, 20.0, 18.0, 15.0, 12.0]
    return pl.DataFrame({"player_uid": [f"p{i}" for i in range(len(vals))],
                         "position": ["RB"] * len(vals), "vor": vals})


def test_tiers_are_contiguous_in_vor_order_within_a_position():
    """A tiering that interleaves is a defect: tier 1 must be the top block,
    not a scatter."""
    out = tiers.assign(_clustered()).sort("vor", descending=True)
    seen, order = set(), []
    for t in out["tier"].to_list():
        if t not in seen:
            seen.add(t); order.append(t)
    assert order == sorted(order)


def test_tier_one_is_the_most_valuable_block():
    out = tiers.assign(_clustered())
    top = out.filter(pl.col("tier") == 1)["vor"].min()
    rest = out.filter(pl.col("tier") > 1)["vor"].max()
    assert top > rest


def test_tier_count_stays_within_bounds():
    out = tiers.assign(_clustered(), min_tiers=2, max_tiers=4)
    assert 2 <= out["tier"].n_unique() <= 4


def test_positions_are_tiered_independently():
    """An RB and a WR of equal VOR are not necessarily the same tier -- tiers
    express scarcity within a position."""
    frame = pl.concat([_clustered(),
                       _clustered().with_columns(pl.lit("WR").alias("position"))])
    out = tiers.assign(frame)
    assert out.filter(pl.col("position") == "RB")["tier"].n_unique() >= 2
    assert out.filter(pl.col("position") == "WR")["tier"].n_unique() >= 2


def test_assignment_is_deterministic_under_a_fixed_seed():
    a = tiers.assign(_clustered(), seed=7)["tier"].to_list()
    b = tiers.assign(_clustered(), seed=7)["tier"].to_list()
    assert a == b


def test_a_position_with_fewer_players_than_min_tiers_gets_one_tier_each():
    """Fail soft here rather than raising: two kickers is a real state."""
    frame = pl.DataFrame({"player_uid": ["a", "b"], "position": ["K", "K"],
                          "vor": [10.0, 5.0]})
    out = tiers.assign(frame, min_tiers=3, max_tiers=8)
    assert out["tier"].n_unique() <= 2


def test_players_with_null_vor_are_left_untiered_not_dropped():
    frame = pl.DataFrame({"player_uid": ["a", "b"], "position": ["RB", "RB"],
                          "vor": [100.0, None]},
                         schema_overrides={"vor": pl.Float64})
    out = tiers.assign(frame)
    assert out.height == 2
    assert out.filter(pl.col("player_uid") == "b")["tier"][0] is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_tiers.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.tiers'`

- [ ] **Step 3: Add the dependency and implement `tiers.py`**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv add scikit-learn
```

Fit `GaussianMixture` per position over the 1-D VOR values for `n` in `[min_tiers, max_tiers]`, choose `n` by lowest BIC, then **relabel clusters by descending mean VOR** so tier 1 is the top block — raw GMM component indices are arbitrary and using them directly is what would produce interleaving.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_engine_tiers.py -v`
Expected: 7 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/engine/tiers.py tests/test_engine_tiers.py pyproject.toml uv.lock
git commit -m "feat: GMM tiering on VOR within position"
```

---

## Task 10: Board assembly and CLI

**END OF WAVE C.** Composes Tasks 4–9 and is the only task here touching `pipeline.py` and `cli.py`.

**Files:**
- Create: `ffdraft/engine/board.py`
- Modify: `ffdraft/pipeline.py`, `ffdraft/cli.py`
- Test: `tests/test_engine_board.py`

**Interfaces:**
- Consumes: `milestone`, `returns`, `baseline`, `vor`, `distribution`, `uncertainty`, `tiers`, `engine.score_board`, `rules.load_rules`.
- Produces:
```python
def build(con, r: ScoringRules, *, season: int, as_of: datetime,
          strategy: str, profile: types.RiskProfile) -> pl.DataFrame
```
Writes `player_value` and returns the ranked frame.

**`strategy` and `profile` are REQUIRED** (spec §6.1). Task 10 records **no default** — Task 15 does that after the backtest reports.

**Return-yards guard:** if `ReturnsModel.beat_naive` is False, `build` uses the naive prior-season projection and records that choice. Return-yard contributions are marked on the export as **modeled**, not projected (spec §5.3).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_engine_board.py
import pytest

from ffdraft.data import db
from ffdraft.engine import board, types
from ffdraft.scoring import rules


def test_build_requires_an_explicit_strategy(cfg):
    """Spec 6.1: no silent default until the backtest reports."""
    con = db.connect(cfg)
    r = rules.load_rules("league.toml")
    with pytest.raises(TypeError):
        board.build(con, r, season=2026, as_of=None)


def test_an_unknown_strategy_raises(cfg):
    con = db.connect(cfg)
    r = rules.load_rules("league.toml")
    from datetime import datetime, timezone
    with pytest.raises(ValueError, match="nonsense"):
        board.build(con, r, season=2026, as_of=datetime.now(timezone.utc),
                    strategy="nonsense",
                    profile=types.RiskProfile(0.0, 0.0, 15, enabled=False))
```

> **Note to the implementer:** extend this file with tests that seed `projection_ensemble` and `historical_stats` via `db.connect(cfg)`, then assert (a) every seeded player receives a non-null `vor`, (b) `player_value.baseline_strategy` matches the strategy passed in, and (c) a disabled `RiskProfile` makes `adjusted_vor` equal `vor`. Write the inserts explicitly per test rather than sharing a helper that hides which rows an assertion depends on. **Do not delete the two tests above.**

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_engine_board.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.engine.board'`

- [ ] **Step 3: Implement `board.py` and wire the CLI**

`build` calls `engine.score_board` for base points, applies `milestone.apply` and the returns projection, computes baselines and VOR, builds the distribution, applies risk, assigns tiers, and writes `player_value`.

Add `ffdraft board value --strategy STRATEGY` to `cli.py`. Because no default exists yet, the flag is **required**; the help text says the backtest selects it (Task 15). Print the row count and the next command.

- [ ] **Step 4: Run tests and the full suite**

Run: `uv run pytest -q`

- [ ] **Step 5: Commit**

```bash
git add ffdraft/engine/board.py ffdraft/pipeline.py ffdraft/cli.py tests/test_engine_board.py
git commit -m "feat: assemble the valued draft board"
```

---

## Task 11: Backtest historical data ingestion

**Files:**
- Modify: `ffdraft/pipeline.py`, `ffdraft/cli.py`
- Test: `tests/test_pipeline_backtest_data.py`

**Interfaces:**
- Consumes: the Phase 1 `fantasypros_proj` adapter and `fantasypros.rankings_to_adp`, called with historical seasons.
- Produces: `pipeline.pull_backtest_data(cfg, con, *, client, seasons, api_key, limiter) -> list[PullResult]`.

Pull FantasyPros preseason projections and ADP for **2022–2025** (verified available; see Verified upstream facts). Store projections in `player_projections` under the historical season with `as_of` set to that season's pull, and ADP as snapshots exactly as Phase 1 does.

**The `as_of` lesson from Phase 1 applies:** one `as_of` per (season, run), stamped once, or the ensemble cannot group across sources. Reuse `pull_projections`'s pattern rather than reimplementing it.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pipeline_backtest_data.py
from ffdraft import pipeline


def test_backtest_seasons_are_the_four_verified_ones():
    assert pipeline.BACKTEST_SEASONS == (2022, 2023, 2024, 2025)


def test_each_season_gets_exactly_one_as_of(cfg, monkeypatch):
    """The Phase 1 defect: per-source timestamps made the ensemble silently
    single-source. Historical pulls must not reintroduce it."""
    ...
```

> **Note to the implementer:** complete the second test by monkeypatching each adapter's `fetch`/`to_records` (NO NETWORK), running `pull_backtest_data` for one season, and asserting `SELECT count(DISTINCT as_of) FROM player_projections WHERE season = ?` is 1. **Do not delete it** — it guards the exact defect that made Phase 1's ensemble single-source.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_pipeline_backtest_data.py -v`
Expected: FAIL — `BACKTEST_SEASONS` not defined

- [ ] **Step 3: Implement and add `ffdraft backtest pull`**

- [ ] **Step 4: Run the operator pull (network is fine — operator action)**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python -m ffdraft.cli history pull
uv run python -m ffdraft.cli backtest pull
```

Report row counts per season.

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/pipeline.py ffdraft/cli.py tests/test_pipeline_backtest_data.py
git commit -m "feat: historical projection and ADP ingestion for the backtest"
```

---

## WAVE D — Tasks 12 and 13

**Dispatch both simultaneously.** They meet only at `types.Roster`, frozen in Task 2.

---

## Task 12: Draft simulator

**Files:**
- Create: `ffdraft/backtest/__init__.py`, `ffdraft/backtest/draft_sim.py`
- Test: `tests/test_backtest_draft_sim.py`

**Interfaces:**
- Consumes: `types.Roster`, `ScoringRules`.
- Produces:
```python
def simulate(board: pl.DataFrame, adp: pl.DataFrame, *, draft_slot: int,
             r: ScoringRules, seed: int, adp_noise_sd: float) -> types.Roster
```
`board` carries `player_uid, position, adjusted_vor`; `adp` carries `player_uid, adp`.

**Opponents** pick the best available by `adp + N(0, adp_noise_sd)`. **Own picks** take the highest `adjusted_vor` among players who fit a still-unfilled roster slot, respecting flex eligibility (`types.FLEX_POSITIONS`).

Snake order across `r.teams` teams and `sum(r.roster.values()) + r.bench_slots` rounds.

**Determinism is mandatory** — a backtest that cannot be replayed cannot be debugged.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_backtest_draft_sim.py
import polars as pl
import pytest

from ffdraft.backtest import draft_sim
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _board(n=250):
    rows = []
    for i in range(n):
        pos = ["RB", "WR", "TE", "QB", "K", "DEF"][i % 6]
        rows.append((f"p{i}", pos, float(n - i)))
    return pl.DataFrame({"player_uid": [x[0] for x in rows],
                         "position": [x[1] for x in rows],
                         "adjusted_vor": [x[2] for x in rows]})


def _adp(board):
    return board.select(["player_uid"]).with_columns(
        pl.arange(1, board.height + 1).cast(pl.Float64).alias("adp"))


def test_simulation_is_deterministic_under_a_fixed_seed(r):
    b = _board()
    a = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=42, adp_noise_sd=6.0)
    c = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=42, adp_noise_sd=6.0)
    assert a.all_uids() == c.all_uids()


def test_a_different_seed_produces_a_different_draft(r):
    b = _board()
    a = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=1, adp_noise_sd=6.0)
    c = draft_sim.simulate(b, _adp(b), draft_slot=3, r=r, seed=2, adp_noise_sd=6.0)
    assert a.all_uids() != c.all_uids()


def test_the_roster_fills_every_required_slot(r):
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=1, r=r, seed=0, adp_noise_sd=6.0)
    for pos, count in r.roster.items():
        if pos == "FLEX":
            continue
        assert len(roster.slots.get(pos, ())) >= count, pos


def test_no_player_is_drafted_twice(r):
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=7, r=r, seed=0, adp_noise_sd=6.0)
    uids = roster.all_uids()
    assert len(uids) == len(set(uids))


def test_flex_slots_accept_only_flex_eligible_positions(r):
    b = _board()
    roster = draft_sim.simulate(b, _adp(b), draft_slot=5, r=r, seed=0, adp_noise_sd=6.0)
    by_uid = {row["player_uid"]: row["position"] for row in b.iter_rows(named=True)}
    for uid in roster.slots.get("FLEX", ()):
        assert by_uid[uid] in ("RB", "WR", "TE")


def test_draft_slot_changes_who_you_get(r):
    b = _board()
    first = draft_sim.simulate(b, _adp(b), draft_slot=1, r=r, seed=0, adp_noise_sd=6.0)
    last = draft_sim.simulate(b, _adp(b), draft_slot=12, r=r, seed=0, adp_noise_sd=6.0)
    assert first.all_uids()[0] != last.all_uids()[0]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_backtest_draft_sim.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.backtest'`

- [ ] **Step 3: Implement `draft_sim.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_backtest_draft_sim.py -v`
Expected: 6 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/backtest/__init__.py ffdraft/backtest/draft_sim.py tests/test_backtest_draft_sim.py
git commit -m "feat: deterministic draft simulator"
```

---

## Task 13: Roster scorer

**Files:**
- Create: `ffdraft/backtest/roster_score.py`
- Test: `tests/test_backtest_roster_score.py`

**Interfaces:**
- Consumes: `types.Roster`, `ScoringRules`, `ffdraft.scoring.engine.score_stat_line`.
- Produces:
```python
def score(roster: types.Roster, actuals: pl.DataFrame, r: ScoringRules) -> float
```
`actuals` is long format from `historical_stats` (`player_uid, season, week, stat, value`).

**Scores under COMPLETE league rules** (spec D7): actuals carry milestone thresholds, return yards and FG tiers, so rosters are evaluated under the rules actually played rather than the subset we can project. **Milestone bonuses here are computed from real per-game rows, not from the regression** — the regression exists to predict the future, but the backtest knows the past exactly.

Only **starters** score. A roster is scored by its best legal starting lineup each week, which is what actually happens in a season.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_backtest_roster_score.py
import polars as pl
import pytest

from ffdraft.backtest import roster_score
from ffdraft.engine import types
from ffdraft.scoring import rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


def _actuals(rows, season=2024):
    return pl.DataFrame({
        "player_uid": [x[0] for x in rows], "season": [season] * len(rows),
        "week": [x[1] for x in rows], "stat": [x[2] for x in rows],
        "value": [float(x[3]) for x in rows]})


def test_only_starters_score(r):
    """A bench player's points do not count; a roster is worth its lineup."""
    roster = types.Roster(slots={"QB": ("qb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("qb1", 1, "pass_yds", 300), ("bench", 1, "pass_yds", 400)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(300 * 0.04)


def test_milestone_bonuses_are_computed_from_real_per_game_rows(r):
    """The backtest knows the past exactly -- it must not use the regression."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "rush_yds", 120)])
    got = roster_score.score(roster, actuals, r)
    # 120 yds * 0.1 = 12.0, plus 1 (>=50) + 1 (>=100) = 2 bonus
    assert got == pytest.approx(12.0 + 2.0)


def test_return_yards_score_at_the_league_rate(r):
    roster = types.Roster(slots={"WR": ("wr1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("wr1", 1, "ret_yds", 100)])
    assert roster_score.score(roster, actuals, r) == pytest.approx(5.0)


def test_a_lost_fumble_costs_three_because_the_penalties_stack(r):
    """Confirmed intentional in this league -- do not 'fix' it."""
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = _actuals([("rb1", 1, "fumbles", 1), ("rb1", 1, "fumbles_lost", 1)])
    assert roster_score.score(roster, actuals, r) == pytest.approx(-3.0)


def test_a_player_with_no_actuals_scores_zero_rather_than_raising(r):
    """A drafted player who never played is a real outcome -- and a real cost."""
    roster = types.Roster(slots={"RB": ("ghost",)}, draft_slot=1, season=2024)
    assert roster_score.score(roster, _actuals([]), r) == pytest.approx(0.0)


def test_only_the_requested_season_is_scored(r):
    roster = types.Roster(slots={"RB": ("rb1",)}, draft_slot=1, season=2024)
    actuals = pl.concat([_actuals([("rb1", 1, "rush_yds", 100)], season=2024),
                         _actuals([("rb1", 1, "rush_yds", 999)], season=2023)])
    got = roster_score.score(roster, actuals, r)
    assert got == pytest.approx(10.0 + 2.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_backtest_roster_score.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.backtest.roster_score'`

- [ ] **Step 3: Implement `roster_score.py`**

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_backtest_roster_score.py -v`
Expected: 6 passed

- [ ] **Step 5: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/backtest/roster_score.py tests/test_backtest_roster_score.py
git commit -m "feat: roster scorer using complete league rules"
```

---

## Task 14: Backtest runner

**END OF WAVE D.**

**Files:**
- Create: `ffdraft/backtest/runner.py`
- Modify: `ffdraft/cli.py`
- Test: `tests/test_backtest_runner.py`

**Interfaces:**
- Consumes: `draft_sim.simulate`, `roster_score.score`, `board.build`.
- Produces: `runner.run(con, r, *, seasons, strategies, profiles, seeds) -> str` (the `run_id`), writing `backtest_results`.

Sweep **seasons × 12 draft slots × strategies × λ grid × seeds**. Write one row per combination. Deterministic under a fixed seed set.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_backtest_runner.py
import pytest

from ffdraft.backtest import runner
from ffdraft.data import db


def test_run_sweeps_every_draft_slot(cfg):
    """A single-slot result is noise: baselines interact with draft position."""
    ...


def test_results_are_written_with_the_run_id_and_seed(cfg):
    ...


def test_rerunning_with_the_same_seed_reproduces_the_same_results(cfg):
    """A backtest that cannot be replayed cannot be debugged."""
    ...
```

> **Note to the implementer:** complete these against the real signature. Seed `projection_ensemble` and `historical_stats` for one small synthetic season so the sweep is fast, then assert (1) `SELECT count(DISTINCT draft_slot)` is 12, (2) every row carries the returned `run_id` and its seed, and (3) two runs with identical seeds produce identical `roster_points`. **Do not delete any of the three.**

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_backtest_runner.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `runner.py` and add `ffdraft backtest run`**

- [ ] **Step 4: Run the tests and the full suite**

Run: `uv run pytest -q`

- [ ] **Step 5: Commit**

```bash
git add ffdraft/backtest/runner.py ffdraft/cli.py tests/test_backtest_runner.py
git commit -m "feat: backtest sweep runner"
```

---

## Task 15: Backtest analysis and the three decisions

**Files:**
- Create: `ffdraft/backtest/analysis.py`
- Modify: `ffdraft/cli.py`
- Test: `tests/test_backtest_analysis.py`

**Interfaces:**
- Consumes: `backtest_results`.
- Produces:
```python
def select_baseline(con, run_id) -> tuple[str, pl.DataFrame]
def evaluate_risk(con, run_id) -> types.RiskProfile
def ensemble_vs_single_source(con, run_id) -> pl.DataFrame
```

**This task makes the three decisions the phase exists to answer.**

**`evaluate_risk` enforces the guard** (spec §5.6): fit λ on three seasons, evaluate on the fourth, rotated. **If the fitted λ does not beat λ=0 out of sample, return `RiskProfile(..., enabled=False)`** and say so. A tuning parameter that cannot demonstrate value is a liability.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_backtest_analysis.py
import pytest

from ffdraft.backtest import analysis
from ffdraft.engine import types


def test_risk_is_disabled_when_the_fit_does_not_beat_lambda_zero(cfg):
    """The ship-lambda=0 guard. With four seasons this fit can overfit, and an
    unvalidated tuning parameter is a liability, not a feature."""
    ...


def test_risk_is_enabled_when_it_beats_lambda_zero_out_of_sample(cfg):
    ...


def test_select_baseline_picks_the_highest_mean_roster_points(cfg):
    ...


def test_baseline_selection_reports_spread_not_just_the_mean(cfg):
    """A strategy that wins on average but is wildly variable across draft
    slots is not obviously better."""
    ...


def test_ensemble_vs_single_source_reports_every_source(cfg):
    """Parent spec open question 3. A negative result changes the design and
    must be reportable, not swallowed."""
    ...
```

> **Note to the implementer:** complete each body by inserting synthetic `backtest_results` rows via `db.connect(cfg)` so the expected winner is unambiguous, then asserting the selection. For the two risk tests, construct one result set where λ≠0 wins out of sample and one where it does not. **Do not delete any test.**

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_backtest_analysis.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `analysis.py` and add `ffdraft backtest report`**

- [ ] **Step 4: Run the real backtest (operator action)**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python -m ffdraft.cli backtest run
uv run python -m ffdraft.cli backtest report
```

**Report to the user:** the winning baseline and its margin, whether λ shipped or was disabled, and the ensemble-versus-single-source answer. **If the ensemble loses, say so** — the parent spec is explicit that a negative result changes the design.

- [ ] **Step 5: Record the validated defaults**

Write the winning strategy and the `RiskProfile` into `league.toml` under a new `[valuation]` section, with a comment recording the `run_id` and date that produced them. This is the first point at which a default legitimately exists (spec §6.1).

- [ ] **Step 6: Run the full suite and commit**

```bash
uv run pytest -q
git add ffdraft/backtest/analysis.py ffdraft/cli.py league.toml tests/test_backtest_analysis.py
git commit -m "feat: backtest analysis and validated valuation defaults"
```

---

## Task 16: Final board, invariants, and documentation

**Files:**
- Modify: `ffdraft/scoring/export.py`, `docs/DEFERRED.md`, `.superpowers/sdd/progress.md`
- Test: `tests/test_scoring_export.py` (extend)

- [ ] **Step 1: Extend the export with the valuation columns**

Add `vor`, `tier`, `uncertainty`, `adjusted_vor` and `baseline_strategy` to the cheat sheet, and a `ret_yds_modeled` declaration column marking return-yard contributions as **modeled rather than projected** (spec §5.3). Follow the existing declaration-column pattern exactly. Write a failing test first.

- [ ] **Step 2: Run the full pipeline live**

```bash
export PATH="$HOME/.local/bin:$PATH"
uv run python -m ffdraft.cli projections pull
uv run python -m ffdraft.cli projections ensemble
uv run python -m ffdraft.cli history pull
uv run python -m ffdraft.cli board value --strategy <winner>
uv run python -m ffdraft.cli board export --out board.csv
```

- [ ] **Step 3: Verify the live-data invariants (exit criterion 7)**

Assert against the real database, not fixtures:
- every projected player has a baseline and a non-null `vor`
- tier counts are within `[3, 8]` per position and **contiguous in VOR order**
- no null `adjusted_vor` where dispersion exists
- the backtest reproduces identically under its recorded seed

Report each as pass/fail with the actual number.

- [ ] **Step 4: Run the expert-consensus check (exit criterion 5)**

Recompute the correlation from the Phase 1 sanity check against the live FantasyPros expert consensus, now using the VOR board. Phase 1 measured **0.804 overall / 0.970 within-position**.

**The VOR board should correlate BETTER overall**, because experts implicitly price scarcity. **If it is worse, the baseline is wrong — investigate before declaring the phase done.** Report both numbers.

- [ ] **Step 5: Answer the G3/G4 revisit check (exit criterion 8)**

Compare K and DST **VOR** spread against their raw-points spread (Phase 1 measured DST at 24.8 points best-to-12th). If VOR reveals materially larger spread, the under-40 FG and DST points-allowed gaps are reopened; if not, they stay accepted. **Record the number either way.**

- [ ] **Step 6: Update the record**

Add a Phase 2 section to `docs/DEFERRED.md` with the measured numbers, the three backtest decisions, the invariant results, and any adapter quirks found live. Append the outcome to `.superpowers/sdd/progress.md`.

- [ ] **Step 7: Commit**

```bash
git add ffdraft/scoring/export.py tests/test_scoring_export.py docs/DEFERRED.md
git commit -m "docs: Phase 2 outcome and measured board validation"
```

**CHECKPOINT — report the numbers to the user before closing the phase.** State plainly: the winning baseline and margin, whether λ shipped, the ensemble-versus-single-source answer, the before/after expert correlation, and the top 20 of the new board. **A board that looks wrong is more useful than a number that looks right.**

---

## Self-Review

**Spec coverage:** §1.1 milestone evidence → Task 4; §1.2 four seasons → Task 11; §1.3 nflverse path → Task 1; §1.4 ret_yds/FG history → Tasks 1, 5; §2 flex shape → Task 2 `starter_slots`, Task 6 `allocate_flex`; §3 module layout → File Structure; §5.1 → Tasks 1, 3; §5.2 → Task 4; §5.3 → Task 5 (+ naive guard in Task 10); §5.4 → Task 6; §5.5 → Task 6; §5.6 → Tasks 7, 8, 15; §5.7 → Task 9; §5.8 → Tasks 12, 13, 14; §5.9 declines G3/G4 → Task 16 Step 5 revisit check; §6 data model → Task 3; §6.1 build order → Tasks 6, 10, 15 (`strategy` required, default recorded only in Task 15); §7 all eight exit criteria → Task 16 Steps 2–5; §8 risks R1 → Task 15 guard, R4 → Task 5 guard; §9 constraints → Global Constraints.

**Placeholders:** four tasks (10, 11, 14, 15) carry explicitly-marked implementer notes where a test body depends on a signature built in that same task. Each names the exact assertion required and forbids deleting the test. Every other step carries complete code.

**Type consistency:** `types.MilestoneModel`, `ReturnsModel`, `Baselines`, `RiskProfile`, `Roster` are defined once in Task 2 and used with identical field names in Tasks 4–15. `strategy: str` is required in `baseline.compute` (Task 6) and `board.build` (Task 10). `RiskProfile.lambda_for_round` is defined in Task 2 and consumed in Task 8. `types.Roster.all_uids()` is defined in Task 2 and used in Tasks 12 and 13. `historical` frames are long format (`player_uid, season, week, stat, value`) in Tasks 1, 3, 4, 5 and 13 alike.
