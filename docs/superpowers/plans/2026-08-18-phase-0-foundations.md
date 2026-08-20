# Phase 0 Foundations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the `ffdraft` foundation — Yahoo OAuth, this league's exact scoring rules in a file we own, and a player identity system that resolves ≥98% of draft-relevant players across six sources.

**Architecture:** A Python CLI over a DuckDB cache fed by immutable Parquet snapshots. Source adapters are isolated so one rotting endpoint degrades coverage rather than breaking the pull. Player identity is a tiered resolver — four seed crosswalks, then exact match, then margin-tested fuzzy — writing to an append-only registry whose uid assignments are git-tracked and never reassigned.

**Tech Stack:** Python 3.12 (uv), DuckDB, Polars, httpx, typer, rapidfuzz, keyring, filelock, nflreadpy, pytest + respx.

**Design spec:** [2026-08-18-phase-0-foundations-design.md](../specs/2026-08-18-phase-0-foundations-design.md). Section references below (§4.2, §4.8, etc.) point into it.

## Status (updated 2026-08-20)

**Tasks 1–11, 16, 17 are complete, reviewed, and committed. 259 tests pass.**
Tasks 12–15 are **not started** — blocked on the Yahoo developer app, and deliberately
skipped rather than stubbed.

Sections below carry `> **AS BUILT**` callouts wherever the sample code turned out to be
wrong against a real payload or its own stated invariant. **Where a callout and the sample
code disagree, the callout is correct** — the code below it is preserved as the original
plan text. Every deviation was reviewed and approved before it was made.

Open work — the two thin-shell commands, remaining gaps, and accepted trade-offs — is
tracked in [`docs/DEFERRED.md`](../../DEFERRED.md), which is the live list. This plan is the
historical record of intent.

## Global Constraints

- **Python 3.12**, managed with `uv`. Windows-native; no WSL.
- **No network in any test.** Every HTTP interaction is a recorded fixture served via `respx`. A test that touches the network is a failed test.
- **Yahoo rate limit:** 1 request / 1.5s sustained, burst 5, hard ceiling 600/hour. Undocumented upstream, so this is deliberately conservative.
- **Connection reset is throttling**, not a transport error. `httpx.RemoteProtocolError` and friends trigger backoff, never immediate retry.
- **Retention (§4.8):** `retention_class` is one of `yahoo_user` | `reference` | `derived`. `yahoo_user` is purged 24h after pull. `reference` and `derived` retain indefinitely.
- **`player_uid` format is `p00001`** — zero-padded 5-digit sequence, assigned once, **never reassigned or reused**.
- **Fuzzy matches require a margin test.** Best candidate must beat runner-up by `FUZZY_MIN_MARGIN`. Near-ties escalate to review, never resolve.
- **Parquet is truth, DuckDB is a cache.** Every DuckDB table must be rebuildable from snapshots.
- **Never commit secrets.** `.env` is gitignored and holds the Yahoo consumer secret and FantasyPros key.
- **Personal single-league use only** — Yahoo ToS prohibits deriving income from the API or competing with Yahoo products.

---

## File Structure

| File | Responsibility |
|---|---|
| `ffdraft/config.py` | Paths, `.env` loading, the `Config` object every other module takes |
| `ffdraft/data/db.py` | DuckDB connection + idempotent DDL for all 9 tables |
| `ffdraft/data/snapshot.py` | Write/read immutable Parquet snapshots + `meta.json` + `snapshot_log` |
| `ffdraft/data/retention.py` | `purge_after` computation and the purge runner (§4.8) |
| `ffdraft/data/ratelimit.py` | Token bucket, backoff, `api_call_log` |
| `ffdraft/data/sources/nflverse.py` | `load_ff_playerids()`, `load_players()` |
| `ffdraft/data/sources/ffb_ids.py` | `mayscopeland/ffb_ids` CSV |
| `ffdraft/data/sources/sleeper.py` | `GET /v1/players/nfl` |
| `ffdraft/data/sources/espn.py` | `kona_player_info` universe |
| `ffdraft/data/sources/yahoo.py` | game_key, settings, stat_categories, paginated player universe |
| `ffdraft/data/sources/fantasypros.py` | `/nfl/players`, `/nfl/{season}/consensus-rankings` |
| `ffdraft/identity/normalize.py` | Names, accents, suffixes, aliases, teams, positions |
| `ffdraft/identity/dst.py` | The 32-row team-defense table |
| `ffdraft/identity/registry.py` | uid assignment, natural keys, git-tracked CSV |
| `ffdraft/identity/resolve.py` | Tiered matching + margin test + `resolution_log` |
| `ffdraft/identity/review.py` | The review list with paste-ready override lines |
| `ffdraft/auth/token_store.py` | keyring + cross-process filelock |
| `ffdraft/auth/yahoo_oauth.py` | oob flow, refresh, scope probe |
| `ffdraft/league/stat_vocab.py` | Canonical stat vocabulary stub generator + loader |
| `ffdraft/league/settings.py` | Yahoo settings → `league.toml`, diff/accept |
| `ffdraft/cli.py` | typer entry point, including `doctor` |

**Dependency order:** config → db → snapshot → retention → normalize/dst → registry → adapters → resolve → review → ratelimit → token_store → oauth → yahoo/fantasypros adapters → league.toml → cli.

---

## Task 0: Manual gates — start these before writing any code

**These are human actions with unbounded lead time (§2.2 Finding B). Start them on day 1; every code task below is unblocked by them.**

**Files:**
- Create: `docs/reference/` (directory)
- Create: `.env.example`

- [ ] **Step 1: Submit the Yahoo developer app registration**

Try self-serve first: `https://developer.yahoo.com/apps/create/`

| Field | Value |
|---|---|
| Application Name | `ffdraft-personal` |
| Description | "Personal, single-league, read-only fantasy football draft assistant." |
| Homepage URL | any URL you control |
| Redirect URI(s) | **both** `oob` **and** `https://localhost:8000` |
| OAuth Client Type | Confidential Client |
| API Permissions | Fantasy Sports → **Read/Write** |

Read/Write is requested so the scope probe in Task 13 can observe whether Yahoo still grants
`fspt-w` (§4.1.4). **No write is ever performed.**

If self-serve is unavailable, fall back to `https://sports.yahoo.com/developer/access/` and expect a review delay.

- [ ] **Step 2: Capture the API Access and Use Agreement**

Copy the agreement text shown during registration verbatim into
`docs/reference/yahoo-api-terms-2026-08-18.md`. This is the only opportunity to read any
Fantasy-specific additions to the general YDN terms (§2.3) — in particular whether any data is
"explicitly identified as being storable indefinitely," which would relax §4.8.

- [ ] **Step 3: Buy FantasyPros Premium and request an API key**

Request at `https://secure.fantasypros.com/api-keys/request/`. Premium is $8.99/mo bundled with
HOF. The free tier returns sample data only and cannot satisfy the exit criterion.

- [ ] **Step 4: Create `.env.example` and your real `.env`**

Create `.env.example` (committed):

```bash
# Yahoo developer app -- https://developer.yahoo.com/apps/create/
YAHOO_CLIENT_ID=
YAHOO_CLIENT_SECRET=
# Numeric league id from your Yahoo league URL
YAHOO_LEAGUE_ID=
# https://secure.fantasypros.com/api-keys/request/
FANTASYPROS_API_KEY=
```

Copy to `.env` and fill in real values. `.env` is already gitignored.

- [ ] **Step 5: Commit**

```bash
git add .env.example docs/reference/
git commit -m "docs: add env template and captured Yahoo API terms"
```

---

## Task 1: Project scaffold and config

**Files:**
- Create: `pyproject.toml`, `ffdraft/__init__.py`, `ffdraft/config.py`
- Create: `tests/conftest.py`, `tests/test_config.py`

**Interfaces:**
- Consumes: nothing
- Produces: `Config` frozen dataclass with fields `root`, `data_dir`, `snapshots_dir`, `registry_dir`, `db_path`, `league_toml`, `yahoo_client_id`, `yahoo_client_secret`, `yahoo_league_id`, `fantasypros_api_key`; and `load_config(root: Path | None = None) -> Config`. **Every subsequent task takes `cfg: Config` as its first argument.**

- [ ] **Step 1: Initialise the project**

```bash
uv init --name ffdraft --python 3.12 --no-workspace
uv add duckdb polars httpx typer rapidfuzz keyring filelock nflreadpy python-dotenv tomli-w
uv add --dev pytest respx pytest-cov
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_config.py`:

```python
from pathlib import Path
from ffdraft.config import load_config


def test_load_config_derives_paths_from_root(tmp_path: Path):
    cfg = load_config(root=tmp_path)
    assert cfg.root == tmp_path
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.snapshots_dir == tmp_path / "data" / "snapshots"
    assert cfg.registry_dir == tmp_path / "data" / "registry"
    assert cfg.db_path == tmp_path / "data" / "ffdraft.duckdb"
    assert cfg.league_toml == tmp_path / "league.toml"


def test_load_config_creates_directories(tmp_path: Path):
    cfg = load_config(root=tmp_path)
    assert cfg.snapshots_dir.is_dir()
    assert cfg.registry_dir.is_dir()


def test_load_config_reads_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", "abc123")
    monkeypatch.setenv("YAHOO_LEAGUE_ID", "99999")
    cfg = load_config(root=tmp_path)
    assert cfg.yahoo_client_id == "abc123"
    assert cfg.yahoo_league_id == "99999"


def test_load_config_missing_env_is_none(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("FANTASYPROS_API_KEY", raising=False)
    cfg = load_config(root=tmp_path)
    assert cfg.fantasypros_api_key is None
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.config'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/__init__.py` (empty file), then `ffdraft/config.py`:

```python
"""Paths and environment for ffdraft. Every module takes a Config."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    root: Path
    data_dir: Path
    snapshots_dir: Path
    registry_dir: Path
    db_path: Path
    league_toml: Path
    yahoo_client_id: str | None
    yahoo_client_secret: str | None
    yahoo_league_id: str | None
    fantasypros_api_key: str | None


def load_config(root: Path | None = None) -> Config:
    """Build a Config, creating data directories if absent."""
    root = Path(root) if root is not None else Path.cwd()
    load_dotenv(root / ".env", override=False)

    data_dir = root / "data"
    snapshots_dir = data_dir / "snapshots"
    registry_dir = data_dir / "registry"
    for d in (data_dir, snapshots_dir, registry_dir):
        d.mkdir(parents=True, exist_ok=True)

    return Config(
        root=root,
        data_dir=data_dir,
        snapshots_dir=snapshots_dir,
        registry_dir=registry_dir,
        db_path=data_dir / "ffdraft.duckdb",
        league_toml=root / "league.toml",
        yahoo_client_id=os.getenv("YAHOO_CLIENT_ID") or None,
        yahoo_client_secret=os.getenv("YAHOO_CLIENT_SECRET") or None,
        yahoo_league_id=os.getenv("YAHOO_LEAGUE_ID") or None,
        fantasypros_api_key=os.getenv("FANTASYPROS_API_KEY") or None,
    )
```

- [ ] **Step 5: Add the shared test fixture**

Create `tests/conftest.py`:

```python
from pathlib import Path

import pytest

from ffdraft.config import Config, load_config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """An isolated Config rooted in a temp dir. Never touches the real data dir."""
    return load_config(root=tmp_path)


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_config.py -v`
Expected: 4 passed

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock ffdraft/ tests/
git commit -m "feat: project scaffold and config"
```

---

## Task 2: DuckDB schema

**Files:**
- Create: `ffdraft/data/__init__.py`, `ffdraft/data/db.py`
- Create: `tests/test_db.py`

**Interfaces:**
- Consumes: `Config` from Task 1
- Produces: `connect(cfg: Config) -> duckdb.DuckDBPyConnection` and `apply_schema(con) -> None`. `TABLES: tuple[str, ...]` lists all 9 table names for verification elsewhere.

- [ ] **Step 1: Write the failing test**

Create `tests/test_db.py`:

```python
import duckdb
import pytest

from ffdraft.data import db


def test_apply_schema_creates_all_tables(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    found = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert set(db.TABLES) == found


def test_apply_schema_is_idempotent(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    db.apply_schema(con)  # must not raise
    found = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert set(db.TABLES) == found


def test_player_registry_rejects_duplicate_uid(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    con.execute(
        "INSERT INTO player_registry (player_uid, kind, display_name, first_seen_at)"
        " VALUES ('p00001', 'PLAYER', 'Josh Allen', now())"
    )
    with pytest.raises(duckdb.ConstraintException):
        con.execute(
            "INSERT INTO player_registry (player_uid, kind, display_name, first_seen_at)"
            " VALUES ('p00001', 'PLAYER', 'Someone Else', now())"
        )


```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_db.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.data'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/data/__init__.py` (empty), then `ffdraft/data/db.py`:

```python
"""DuckDB connection and idempotent schema. The DB is a cache; Parquet is truth."""
from __future__ import annotations

import duckdb

from ffdraft.config import Config

TABLES: tuple[str, ...] = (
    "player_registry",
    "player_xref",
    "player_attributes",
    "league_settings",
    "scoring_rules",
    "roster_slots",
    "snapshot_log",
    "resolution_log",
    "api_call_log",
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS player_registry (
  player_uid     VARCHAR PRIMARY KEY,
  kind           VARCHAR NOT NULL,
  display_name   VARCHAR NOT NULL,
  merge_name     VARCHAR,
  position       VARCHAR,
  birthdate      DATE,
  gsis_id        VARCHAR,
  mfl_id         VARCHAR,
  team_abbr      VARCHAR,
  first_seen_at  TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS player_xref (
  player_uid       VARCHAR NOT NULL,
  source           VARCHAR NOT NULL,
  source_player_id VARCHAR NOT NULL,
  confidence       DOUBLE  NOT NULL,
  method           VARCHAR NOT NULL,
  first_seen_at    TIMESTAMP NOT NULL,
  last_seen_at     TIMESTAMP NOT NULL,
  PRIMARY KEY (source, source_player_id)
);

CREATE TABLE IF NOT EXISTS player_attributes (
  player_uid VARCHAR, source VARCHAR, as_of TIMESTAMP,
  position VARCHAR, team_abbr VARCHAR, status VARCHAR, bye_week INTEGER,
  PRIMARY KEY (player_uid, source, as_of)
);

CREATE TABLE IF NOT EXISTS league_settings (
  key VARCHAR PRIMARY KEY, value VARCHAR, pulled_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS scoring_rules (
  stat_id INTEGER PRIMARY KEY, canonical_stat VARCHAR, display_name VARCHAR,
  points_per_unit DOUBLE, applies_to VARCHAR, pulled_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS roster_slots (position VARCHAR PRIMARY KEY, count INTEGER);

CREATE TABLE IF NOT EXISTS snapshot_log (
  snapshot_id VARCHAR PRIMARY KEY, source VARCHAR, entity VARCHAR,
  pulled_at TIMESTAMP, row_count BIGINT, path VARCHAR, sha256 VARCHAR,
  retention_class VARCHAR, purge_after TIMESTAMP, status VARCHAR
);

CREATE TABLE IF NOT EXISTS resolution_log (
  run_id VARCHAR, source VARCHAR, source_player_id VARCHAR, source_name VARCHAR,
  chosen_uid VARCHAR, method VARCHAR, confidence DOUBLE,
  runner_up_uid VARCHAR, runner_up_score DOUBLE, outcome VARCHAR, decided_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS api_call_log (
  called_at TIMESTAMP, source VARCHAR, endpoint VARCHAR,
  status_code INTEGER, latency_ms INTEGER, error_kind VARCHAR, retry_count INTEGER
);
"""


def connect(cfg: Config) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(cfg.db_path))


def apply_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(SCHEMA_SQL)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_db.py -v`
Expected: 3 passed

- [ ] **Step 5: Commit**

```bash
git add ffdraft/data/ tests/test_db.py
git commit -m "feat: duckdb schema with idempotent DDL"
```

---

## Task 3: Snapshot writer and retention

**Files:**
- Create: `ffdraft/data/snapshot.py`, `ffdraft/data/retention.py`
- Create: `tests/test_snapshot.py`, `tests/test_retention.py`

**Interfaces:**
- Consumes: `Config` (Task 1), `db.connect`/`apply_schema` (Task 2)
- Produces:
  - `RETENTION_CLASSES: frozenset[str]` = `{"yahoo_user", "reference", "derived"}`
  - `SnapshotMeta` frozen dataclass: `snapshot_id, source, entity, pulled_at, row_count, path, sha256, retention_class, purge_after`
  - `write_snapshot(cfg, con, source: str, entity: str, df: pl.DataFrame, *, retention_class: str, raw: bytes | None = None, params: dict | None = None, now: datetime | None = None) -> SnapshotMeta`
  - `read_snapshot(path: Path) -> pl.DataFrame`
  - `compute_purge_after(pulled_at: datetime, retention_class: str) -> datetime | None`
  - `purge_expired(cfg, con, now: datetime | None = None) -> list[str]`

- [ ] **Step 1: Write the failing snapshot test**

Create `tests/test_snapshot.py`:

```python
import json
from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft.data import db, snapshot


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def test_write_snapshot_round_trips(cfg, con):
    df = pl.DataFrame({"player_id": ["1", "2"], "name": ["A", "B"]})
    meta = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df, retention_class="reference"
    )
    back = snapshot.read_snapshot(cfg.root / meta.path / "data.parquet")
    assert back.equals(df)
    assert meta.row_count == 2


def test_write_snapshot_records_meta_json(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df, retention_class="reference"
    )
    meta_json = json.loads((cfg.root / meta.path / "meta.json").read_text())
    assert meta_json["source"] == "sleeper"
    assert meta_json["retention_class"] == "reference"
    assert meta_json["sha256"] == meta.sha256


def test_write_snapshot_persists_raw_body(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", df, retention_class="yahoo_user", raw=b'{"ok":1}'
    )
    assert (cfg.root / meta.path / "raw.json").read_bytes() == b'{"ok":1}'


def test_write_snapshot_logs_to_db(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df, retention_class="reference"
    )
    row = con.execute(
        "SELECT source, entity, row_count, retention_class FROM snapshot_log WHERE snapshot_id = ?",
        [meta.snapshot_id],
    ).fetchone()
    assert row == ("sleeper", "players", 1, "reference")


def test_write_snapshot_rejects_unknown_retention_class(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    with pytest.raises(ValueError, match="retention_class"):
        snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="forever")


def test_yahoo_user_snapshot_gets_purge_after(cfg, con):
    df = pl.DataFrame({"x": ["1"]})
    now = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", df, retention_class="yahoo_user", now=now
    )
    assert meta.purge_after == datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)


def test_reference_snapshot_has_no_purge_after(cfg, con):
    df = pl.DataFrame({"x": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "nflverse", "playerids", df, retention_class="reference"
    )
    assert meta.purge_after is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_snapshot.py -v`
Expected: FAIL with `ImportError: cannot import name 'snapshot'`

- [ ] **Step 3: Write retention.py**

Create `ffdraft/data/retention.py`:

```python
"""Retention policy. Yahoo *user* data is purged after 24h; player data is not (design 4.8)."""
from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb

from ffdraft.config import Config

RETENTION_CLASSES: frozenset[str] = frozenset({"yahoo_user", "reference", "derived"})

#: Yahoo Developer API Terms of Use (REV 3-2022) -- user data only, not player data.
YAHOO_USER_TTL = timedelta(hours=24)


def compute_purge_after(pulled_at: datetime, retention_class: str) -> datetime | None:
    """Return the instant this snapshot must be gone, or None if it may be retained."""
    if retention_class not in RETENTION_CLASSES:
        raise ValueError(f"unknown retention_class: {retention_class!r}")
    if retention_class == "yahoo_user":
        return pulled_at + YAHOO_USER_TTL
    return None


def purge_expired(
    cfg: Config, con: duckdb.DuckDBPyConnection, now: datetime | None = None
) -> list[str]:
    """Delete expired snapshot directories. Returns the snapshot_ids removed."""
    now = now or datetime.now(timezone.utc)
    rows = con.execute(
        "SELECT snapshot_id, path FROM snapshot_log"
        " WHERE purge_after IS NOT NULL AND purge_after <= ? AND status <> 'purged'",
        [now],
    ).fetchall()

    purged: list[str] = []
    for snapshot_id, rel_path in rows:
        target = Path(cfg.root) / rel_path
        if target.exists():
            shutil.rmtree(target)
        con.execute(
            "UPDATE snapshot_log SET status = 'purged' WHERE snapshot_id = ?", [snapshot_id]
        )
        purged.append(snapshot_id)
    return purged
```

- [ ] **Step 4: Write snapshot.py**

Create `ffdraft/data/snapshot.py`:

```python
"""Immutable Parquet snapshots. Parquet is truth; DuckDB is a cache."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import polars as pl

from ffdraft.config import Config
from ffdraft.data.retention import RETENTION_CLASSES, compute_purge_after

__all__ = ["SnapshotMeta", "write_snapshot", "read_snapshot", "RETENTION_CLASSES"]


@dataclass(frozen=True)
class SnapshotMeta:
    snapshot_id: str
    source: str
    entity: str
    pulled_at: datetime
    row_count: int
    path: str  # relative to cfg.root, POSIX separators
    sha256: str
    retention_class: str
    purge_after: datetime | None


def write_snapshot(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    source: str,
    entity: str,
    df: pl.DataFrame,
    *,
    retention_class: str,
    raw: bytes | None = None,
    params: dict | None = None,
    now: datetime | None = None,
) -> SnapshotMeta:
    if retention_class not in RETENTION_CLASSES:
        raise ValueError(f"unknown retention_class: {retention_class!r}")

    pulled_at = now or datetime.now(timezone.utc)
    stamp = pulled_at.strftime("%Y%m%dT%H%M%SZ")
    rel = Path("data") / "snapshots" / source / entity / stamp
    outdir = Path(cfg.root) / rel
    outdir.mkdir(parents=True, exist_ok=True)

    parquet_path = outdir / "data.parquet"
    df.write_parquet(parquet_path)
    sha256 = hashlib.sha256(parquet_path.read_bytes()).hexdigest()

    if raw is not None:
        (outdir / "raw.json").write_bytes(raw)

    meta = SnapshotMeta(
        snapshot_id=str(uuid.uuid4()),
        source=source,
        entity=entity,
        pulled_at=pulled_at,
        row_count=df.height,
        path=rel.as_posix(),
        sha256=sha256,
        retention_class=retention_class,
        purge_after=compute_purge_after(pulled_at, retention_class),
    )

    payload = asdict(meta)
    payload["pulled_at"] = meta.pulled_at.isoformat()
    payload["purge_after"] = meta.purge_after.isoformat() if meta.purge_after else None
    payload["params"] = params or {}
    (outdir / "meta.json").write_text(json.dumps(payload, indent=2))

    con.execute(
        "INSERT INTO snapshot_log (snapshot_id, source, entity, pulled_at, row_count,"
        " path, sha256, retention_class, purge_after, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok')",
        [
            meta.snapshot_id, meta.source, meta.entity, meta.pulled_at, meta.row_count,
            meta.path, meta.sha256, meta.retention_class, meta.purge_after,
        ],
    )
    return meta


def read_snapshot(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path)
```

- [ ] **Step 5: Run snapshot tests**

Run: `uv run pytest tests/test_snapshot.py -v`
Expected: 7 passed

- [ ] **Step 6: Write the retention test**

Create `tests/test_retention.py`:

```python
from datetime import datetime, timedelta, timezone

import polars as pl
import pytest

from ffdraft.data import db, retention, snapshot


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def test_purge_removes_expired_yahoo_user_snapshot(cfg, con):
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", pl.DataFrame({"x": ["1"]}),
        retention_class="yahoo_user", raw=b"{}", now=t0,
    )
    assert (cfg.root / meta.path).exists()

    purged = retention.purge_expired(cfg, con, now=t0 + timedelta(hours=25))

    assert purged == [meta.snapshot_id]
    assert not (cfg.root / meta.path).exists()
    status = con.execute(
        "SELECT status FROM snapshot_log WHERE snapshot_id = ?", [meta.snapshot_id]
    ).fetchone()[0]
    assert status == "purged"


def test_purge_keeps_yahoo_user_snapshot_inside_window(cfg, con):
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", pl.DataFrame({"x": ["1"]}),
        retention_class="yahoo_user", now=t0,
    )
    assert retention.purge_expired(cfg, con, now=t0 + timedelta(hours=23)) == []
    assert (cfg.root / meta.path).exists()


def test_purge_never_touches_reference_or_derived(cfg, con):
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    ref = snapshot.write_snapshot(
        cfg, con, "nflverse", "playerids", pl.DataFrame({"x": ["1"]}),
        retention_class="reference", now=t0,
    )
    der = snapshot.write_snapshot(
        cfg, con, "ffdraft", "xref", pl.DataFrame({"x": ["1"]}),
        retention_class="derived", now=t0,
    )
    assert retention.purge_expired(cfg, con, now=t0 + timedelta(days=3650)) == []
    assert (cfg.root / ref.path).exists()
    assert (cfg.root / der.path).exists()


def test_compute_purge_after_rejects_unknown_class():
    with pytest.raises(ValueError, match="retention_class"):
        retention.compute_purge_after(datetime.now(timezone.utc), "forever")
```

- [ ] **Step 7: Run retention tests**

Run: `uv run pytest tests/test_retention.py -v`
Expected: 4 passed

- [ ] **Step 8: Commit**

```bash
git add ffdraft/data/snapshot.py ffdraft/data/retention.py tests/test_snapshot.py tests/test_retention.py
git commit -m "feat: parquet snapshots with retention classes"
```

---

## Task 4: Name, team, and position normalization

**Files:**
- Create: `ffdraft/identity/__init__.py`, `ffdraft/identity/normalize.py`
- Create: `data/registry/aliases.csv`, `data/registry/teams.csv`
- Create: `tests/test_normalize.py`

**Interfaces:**
- Consumes: `Config` (Task 1)
- Produces: `strip_accents(s) -> str`, `merge_name(s) -> str`, `normalize_position(s) -> str`, `normalize_team(s, cfg: Config | None = None) -> str`, `load_aliases(cfg) -> dict[str, str]`, `apply_alias(name: str, aliases: dict[str, str]) -> str`

> **AS BUILT — `normalize_team` takes an optional `cfg`.** The sample code below reads a
> hardcoded repo path via `parents[2]` and caches with `lru_cache(maxsize=1)`, so a
> test-supplied `teams.csv` in an isolated `cfg.registry_dir` was silently ignored, and the
> map never refreshed in a long-running process. `cfg` is **optional by design**: tasks 5, 7,
> 8, 14 and 16 all call `normalize_team(x)` with one argument, mostly inside Polars
> `map_elements` lambdas. Making it required would break every one of those.

`merge_name` output is the join key against DynastyProcess's own `merge_name` column, so its
rules must stay stable once adapters depend on it.

- [ ] **Step 1: Write the failing test**

Create `tests/test_normalize.py`:

```python
import pytest

from ffdraft.identity import normalize as nz


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Josh Allen", "joshallen"),
        ("Marquise Brown", "marquisebrown"),
        ("Michael Pittman Jr.", "michaelpittman"),
        ("Odell Beckham Jr", "odellbeckham"),
        ("Robert Griffin III", "robertgriffin"),
        ("Ken Walker III", "kenwalker"),
        ("A.J. Brown", "ajbrown"),
        ("D'Andre Swift", "dandreswift"),
        ("Amon-Ra St. Brown", "amonrastbrown"),
        ("  Extra   Spaces  ", "extraspaces"),
    ],
)
def test_merge_name(raw, expected):
    assert nz.merge_name(raw) == expected


def test_strip_accents():
    assert nz.strip_accents("José") == "Jose"


@pytest.mark.parametrize(
    "raw,expected",
    [("DEF", "DST"), ("D/ST", "DST"), ("DST", "DST"), ("PK", "K"), ("K", "K"), ("qb", "QB")],
)
def test_normalize_position(raw, expected):
    assert nz.normalize_position(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("WSH", "WAS"), ("WAS", "WAS"),
        ("JAC", "JAX"), ("JAX", "JAX"),
        ("LA", "LAR"), ("LAR", "LAR"),
        ("ARZ", "ARI"), ("ARI", "ARI"),
        ("kc", "KC"),
    ],
)
def test_normalize_team(raw, expected):
    assert nz.normalize_team(raw) == expected


def test_alias_applies_before_matching(cfg):
    aliases = nz.load_aliases(cfg)
    assert nz.apply_alias("hollywoodbrown", aliases) == "marquisebrown"


def test_alias_passthrough_when_unknown(cfg):
    aliases = nz.load_aliases(cfg)
    assert nz.apply_alias("joshallen", aliases) == "joshallen"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_normalize.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.identity'`

- [ ] **Step 3: Create the data files**

Create `data/registry/teams.csv` — every variant maps to one canonical abbreviation:

```csv
variant,canonical
ARI,ARI
ARZ,ARI
JAX,JAX
JAC,JAX
LAR,LAR
LA,LAR
LAC,LAC
SD,LAC
LV,LV
OAK,LV
WAS,WAS
WSH,WAS
NE,NE
NWE,NE
NO,NO
NOR,NO
SF,SF
SFO,SF
TB,TB
TAM,TB
GB,GB
GNB,GB
KC,KC
KAN,KC
```

Create `data/registry/aliases.csv` — merge_name form on both sides:

```csv
alias_merge_name,canonical_merge_name,note
hollywoodbrown,marquisebrown,Hollywood Brown
chigokonkwo,chigozieokonkwo,Chig Okonkwo
gabedavis,gabrieldavis,Gabe Davis
joshuapalmer,joshpalmer,Josh Palmer
cameronward,camward,Cam Ward
```

- [ ] **Step 4: Write the implementation**

Create `ffdraft/identity/__init__.py` (empty), then `ffdraft/identity/normalize.py`:

```python
"""Name, team, and position normalization. Rules must stay stable once adapters depend on them."""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache

from ffdraft.config import Config

_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
_NON_ALNUM = re.compile(r"[^a-z0-9\s]")
_WS = re.compile(r"\s+")

_POSITION_MAP = {"DEF": "DST", "D/ST": "DST", "DST": "DST", "PK": "K", "K": "K"}


def strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    )


def merge_name(s: str) -> str:
    """Lowercase, de-accent, drop punctuation and generational suffixes, remove whitespace."""
    s = strip_accents(s).lower()
    s = _NON_ALNUM.sub(" ", s)
    tokens = [t for t in _WS.sub(" ", s).strip().split(" ") if t]
    while tokens and tokens[-1] in _SUFFIXES:
        tokens.pop()
    return "".join(tokens)


def normalize_position(s: str) -> str:
    key = s.strip().upper()
    return _POSITION_MAP.get(key, key)


@lru_cache(maxsize=1)
def _team_map() -> dict[str, str]:
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "data" / "registry" / "teams.csv"
    mapping: dict[str, str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                mapping[row["variant"].strip().upper()] = row["canonical"].strip().upper()
    return mapping


def normalize_team(s: str) -> str:
    key = s.strip().upper()
    return _team_map().get(key, key)


def load_aliases(cfg: Config) -> dict[str, str]:
    """Load alias -> canonical merge_name pairs. Missing file is not an error."""
    path = cfg.registry_dir / "aliases.csv"
    if not path.exists():
        path = cfg.root / "data" / "registry" / "aliases.csv"
    aliases: dict[str, str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                aliases[row["alias_merge_name"].strip()] = row["canonical_merge_name"].strip()
    return aliases


def apply_alias(name: str, aliases: dict[str, str]) -> str:
    return aliases.get(name, name)
```

- [ ] **Step 5: Make the alias fixture available to the isolated test Config**

The `cfg` fixture roots in `tmp_path`, so the repo's registry CSVs must be copied into it.
**Replace the whole of `tests/conftest.py`** with:

```python
import shutil
from pathlib import Path

import pytest

from ffdraft.config import Config, load_config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """An isolated Config rooted in a temp dir, seeded with the repo's registry CSVs."""
    c = load_config(root=tmp_path)
    repo_registry = Path(__file__).resolve().parents[1] / "data" / "registry"
    if repo_registry.is_dir():
        for f in repo_registry.glob("*.csv"):
            shutil.copy(f, c.registry_dir / f.name)
    return c


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/test_normalize.py -v`
Expected: 21 passed

- [ ] **Step 7: Commit**

```bash
git add ffdraft/identity/ data/registry/ tests/test_normalize.py tests/conftest.py
git commit -m "feat: name, team, and position normalization"
```

---

## Task 5: The 32-row DST table

**Files:**
- Create: `ffdraft/identity/dst.py`
- Create: `tests/test_dst.py`

**Interfaces:**
- Consumes: `normalize_team`, `merge_name` (Task 4)
- Produces: `DstTeam` frozen dataclass (`team_abbr`, `display_name`), `DST_TEAMS: tuple[DstTeam, ...]` (exactly 32), `lookup_dst(text: str) -> DstTeam | None`

DSTs bypass the resolver entirely (§4.4.3). The exit criterion demands **every** DST resolve, so
this is a hand table rather than a match.

- [ ] **Step 1: Write the failing test**

Create `tests/test_dst.py`:

```python
import pytest

from ffdraft.identity import dst


def test_there_are_exactly_32_teams():
    assert len(dst.DST_TEAMS) == 32


def test_team_abbrs_are_unique():
    abbrs = [t.team_abbr for t in dst.DST_TEAMS]
    assert len(set(abbrs)) == 32


@pytest.mark.parametrize(
    "text,expected",
    [
        ("New York Giants", "NYG"),
        ("NYG", "NYG"),
        ("Giants D/ST", "NYG"),
        ("New York Giants DST", "NYG"),
        ("Kansas City Chiefs", "KC"),
        ("KAN", "KC"),
        ("Washington Commanders", "WAS"),
        ("WSH", "WAS"),
        ("Jacksonville Jaguars", "JAX"),
        ("JAC", "JAX"),
        ("Los Angeles Rams", "LAR"),
        ("LA", "LAR"),
    ],
)
def test_lookup_dst_handles_source_variants(text, expected):
    found = dst.lookup_dst(text)
    assert found is not None
    assert found.team_abbr == expected


def test_lookup_dst_returns_none_for_a_real_player():
    assert dst.lookup_dst("Josh Allen") is None


def test_every_team_resolves_from_its_own_display_name():
    for team in dst.DST_TEAMS:
        assert dst.lookup_dst(team.display_name) is team
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_dst.py -v`
Expected: FAIL with `ImportError: cannot import name 'dst'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/identity/dst.py`:

```python
"""The 32 team defenses. A hand table, because the exit criterion demands all 32 resolve."""
from __future__ import annotations

from dataclasses import dataclass

from ffdraft.identity.normalize import merge_name, normalize_team


@dataclass(frozen=True)
class DstTeam:
    team_abbr: str
    display_name: str


DST_TEAMS: tuple[DstTeam, ...] = (
    DstTeam("ARI", "Arizona Cardinals"),
    DstTeam("ATL", "Atlanta Falcons"),
    DstTeam("BAL", "Baltimore Ravens"),
    DstTeam("BUF", "Buffalo Bills"),
    DstTeam("CAR", "Carolina Panthers"),
    DstTeam("CHI", "Chicago Bears"),
    DstTeam("CIN", "Cincinnati Bengals"),
    DstTeam("CLE", "Cleveland Browns"),
    DstTeam("DAL", "Dallas Cowboys"),
    DstTeam("DEN", "Denver Broncos"),
    DstTeam("DET", "Detroit Lions"),
    DstTeam("GB", "Green Bay Packers"),
    DstTeam("HOU", "Houston Texans"),
    DstTeam("IND", "Indianapolis Colts"),
    DstTeam("JAX", "Jacksonville Jaguars"),
    DstTeam("KC", "Kansas City Chiefs"),
    DstTeam("LAC", "Los Angeles Chargers"),
    DstTeam("LAR", "Los Angeles Rams"),
    DstTeam("LV", "Las Vegas Raiders"),
    DstTeam("MIA", "Miami Dolphins"),
    DstTeam("MIN", "Minnesota Vikings"),
    DstTeam("NE", "New England Patriots"),
    DstTeam("NO", "New Orleans Saints"),
    DstTeam("NYG", "New York Giants"),
    DstTeam("NYJ", "New York Jets"),
    DstTeam("PHI", "Philadelphia Eagles"),
    DstTeam("PIT", "Pittsburgh Steelers"),
    DstTeam("SEA", "Seattle Seahawks"),
    DstTeam("SF", "San Francisco 49ers"),
    DstTeam("TB", "Tampa Bay Buccaneers"),
    DstTeam("TEN", "Tennessee Titans"),
    DstTeam("WAS", "Washington Commanders"),
)

_BY_ABBR = {t.team_abbr: t for t in DST_TEAMS}
_BY_MERGE_NAME = {merge_name(t.display_name): t for t in DST_TEAMS}
#: Last word of each display name, e.g. "giants" -> NYG. Unique across all 32.
_BY_NICKNAME = {merge_name(t.display_name.split()[-1]): t for t in DST_TEAMS}

#: Tokens sources append to a defense name; stripped before nickname lookup.
_DST_TOKENS = ("dst", "def", "d st", "defense", "special teams")


def lookup_dst(text: str) -> DstTeam | None:
    """Resolve any source's rendering of a team defense to its canonical entry."""
    if not text or not text.strip():
        return None

    abbr = normalize_team(text)
    if abbr in _BY_ABBR:
        return _BY_ABBR[abbr]

    stripped = text.lower()
    for token in _DST_TOKENS:
        stripped = stripped.replace(token, " ")

    key = merge_name(stripped)
    if key in _BY_MERGE_NAME:
        return _BY_MERGE_NAME[key]
    if key in _BY_NICKNAME:
        return _BY_NICKNAME[key]
    return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_dst.py -v`
Expected: 17 passed

If `_BY_NICKNAME` raises a collision assertion, add the offending team to `_BY_MERGE_NAME`
handling explicitly — all 32 current nicknames are unique, so a collision means a typo.

- [ ] **Step 5: Commit**

```bash
git add ffdraft/identity/dst.py tests/test_dst.py
git commit -m "feat: 32-row DST table bypassing the resolver"
```

---

## Task 6: Player registry and uid assignment

**Files:**
- Create: `ffdraft/identity/registry.py`
- Create: `tests/test_registry.py`

**Interfaces:**
- Consumes: `Config` (Task 1), `merge_name` (Task 4), `DST_TEAMS` (Task 5)
- Produces:
  - `RegistryEntry` dataclass: `player_uid, kind, display_name, merge_name, position, birthdate, gsis_id, mfl_id, team_abbr, first_seen_at`
  - `Registry` class with `load(cfg) -> Registry` (classmethod), `save(cfg) -> None`, `get_or_assign(*, kind, display_name, merge_name=None, position=None, birthdate=None, gsis_id=None, mfl_id=None, team_abbr=None, now=None) -> str`, `entries: list[RegistryEntry]`, `by_uid: dict[str, RegistryEntry]`
  - `seed_dst_entries(reg: Registry, now=None) -> None`

uids are `p00001`, assigned once, **never reassigned**. Persisted to a git-tracked CSV so new
assignments are a reviewable diff.

- [ ] **Step 1: Write the failing test**

Create `tests/test_registry.py`:

```python
from datetime import date, datetime, timezone

from ffdraft.identity.registry import Registry, seed_dst_entries


def test_first_uid_is_p00001(cfg):
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    assert uid == "p00001"


def test_uids_increment(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    b = reg.get_or_assign(kind="PLAYER", display_name="Ja'Marr Chase", gsis_id="00-0036900")
    assert (a, b) == ("p00001", "p00002")


def test_same_gsis_id_returns_same_uid(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    b = reg.get_or_assign(kind="PLAYER", display_name="Joshua Allen", gsis_id="00-0034857")
    assert a == b
    assert len(reg.entries) == 1


def test_falls_back_to_name_position_birthdate(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(
        kind="PLAYER", display_name="Rookie Guy", merge_name="rookieguy",
        position="WR", birthdate=date(2004, 1, 1),
    )
    b = reg.get_or_assign(
        kind="PLAYER", display_name="Rookie Guy", merge_name="rookieguy",
        position="WR", birthdate=date(2004, 1, 1),
    )
    assert a == b


def test_same_name_different_position_gets_different_uid(cfg):
    """Josh Allen QB BUF and Josh Allen LB JAX are different people."""
    reg = Registry.load(cfg)
    qb = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    lb = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="LB", team_abbr="JAX",
    )
    assert qb != lb


def test_dst_natural_key_is_team_abbr(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="DST", display_name="New York Giants", team_abbr="NYG")
    b = reg.get_or_assign(kind="DST", display_name="NY Giants", team_abbr="NYG")
    assert a == b


def test_round_trip_through_csv(cfg):
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    reg.save(cfg)

    reloaded = Registry.load(cfg)
    assert reloaded.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857"
    ) == uid
    assert len(reloaded.entries) == 1


def test_assignment_is_idempotent_across_runs(cfg):
    """Resolving twice must produce a byte-identical registry (exit criterion 6)."""
    names = [("Josh Allen", "00-0034857"), ("Ja'Marr Chase", "00-0036900")]

    reg = Registry.load(cfg)
    for name, gsis in names:
        reg.get_or_assign(kind="PLAYER", display_name=name, gsis_id=gsis)
    reg.save(cfg)
    first = (cfg.registry_dir / "player_registry.csv").read_bytes()

    reg2 = Registry.load(cfg)
    for name, gsis in names:
        reg2.get_or_assign(kind="PLAYER", display_name=name, gsis_id=gsis)
    reg2.save(cfg)
    second = (cfg.registry_dir / "player_registry.csv").read_bytes()

    assert first == second


def test_seed_dst_entries_creates_all_32(cfg):
    reg = Registry.load(cfg)
    seed_dst_entries(reg, now=datetime(2026, 8, 18, tzinfo=timezone.utc))
    assert sum(1 for e in reg.entries if e.kind == "DST") == 32


def test_seed_dst_entries_is_idempotent(cfg):
    reg = Registry.load(cfg)
    seed_dst_entries(reg)
    seed_dst_entries(reg)
    assert sum(1 for e in reg.entries if e.kind == "DST") == 32
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_registry.py -v`
Expected: FAIL with `ImportError: cannot import name 'Registry'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/identity/registry.py`:

```python
"""player_uid assignment. Assigned once, never reassigned, git-tracked as a reviewable diff."""
from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timezone

from ffdraft.config import Config
from ffdraft.identity.dst import DST_TEAMS
from ffdraft.identity.normalize import merge_name as _merge_name

REGISTRY_FILENAME = "player_registry.csv"

NaturalKey = tuple[str, ...]


@dataclass
class RegistryEntry:
    player_uid: str
    kind: str  # 'PLAYER' | 'DST'
    display_name: str
    merge_name: str | None = None
    position: str | None = None
    birthdate: date | None = None
    gsis_id: str | None = None
    mfl_id: str | None = None
    team_abbr: str | None = None
    first_seen_at: datetime | None = None


def _natural_keys(
    kind: str,
    merge_name: str | None,
    position: str | None,
    birthdate: date | None,
    gsis_id: str | None,
    mfl_id: str | None,
    team_abbr: str | None,
) -> list[NaturalKey]:
    """Candidate identity keys, most authoritative first."""
    if kind == "DST":
        return [("dst", (team_abbr or "").upper())]
    keys: list[NaturalKey] = []
    if gsis_id:
        keys.append(("gsis", gsis_id))
    if mfl_id:
        keys.append(("mfl", str(mfl_id)))
    if merge_name and position:
        keys.append(("nmp", merge_name, position, birthdate.isoformat() if birthdate else ""))
    return keys


class Registry:
    def __init__(self, entries: list[RegistryEntry] | None = None) -> None:
        self.entries: list[RegistryEntry] = entries or []
        self.by_uid: dict[str, RegistryEntry] = {e.player_uid: e for e in self.entries}
        self._index: dict[NaturalKey, str] = {}
        for e in self.entries:
            for k in _natural_keys(
                e.kind, e.merge_name, e.position, e.birthdate, e.gsis_id, e.mfl_id, e.team_abbr
            ):
                self._index.setdefault(k, e.player_uid)

    @classmethod
    def load(cls, cfg: Config) -> "Registry":
        path = cfg.registry_dir / REGISTRY_FILENAME
        if not path.exists():
            return cls([])
        entries: list[RegistryEntry] = []
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                entries.append(
                    RegistryEntry(
                        player_uid=row["player_uid"],
                        kind=row["kind"],
                        display_name=row["display_name"],
                        merge_name=row["merge_name"] or None,
                        position=row["position"] or None,
                        birthdate=date.fromisoformat(row["birthdate"]) if row["birthdate"] else None,
                        gsis_id=row["gsis_id"] or None,
                        mfl_id=row["mfl_id"] or None,
                        team_abbr=row["team_abbr"] or None,
                        first_seen_at=(
                            datetime.fromisoformat(row["first_seen_at"])
                            if row["first_seen_at"] else None
                        ),
                    )
                )
        return cls(entries)

    def save(self, cfg: Config) -> None:
        """Write sorted by uid so the diff is stable and reviewable."""
        path = cfg.registry_dir / REGISTRY_FILENAME
        cols = [f.name for f in fields(RegistryEntry)]
        rows = sorted(self.entries, key=lambda e: e.player_uid)
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=cols, lineterminator="\n")
            writer.writeheader()
            for e in rows:
                d = asdict(e)
                d["birthdate"] = e.birthdate.isoformat() if e.birthdate else ""
                d["first_seen_at"] = e.first_seen_at.isoformat() if e.first_seen_at else ""
                writer.writerow({k: ("" if v is None else v) for k, v in d.items()})

    def _next_uid(self) -> str:
        return f"p{len(self.entries) + 1:05d}"

    def get_or_assign(
        self,
        *,
        kind: str,
        display_name: str,
        merge_name: str | None = None,
        position: str | None = None,
        birthdate: date | None = None,
        gsis_id: str | None = None,
        mfl_id: str | None = None,
        team_abbr: str | None = None,
        now: datetime | None = None,
    ) -> str:
        if merge_name is None and kind == "PLAYER":
            merge_name = _merge_name(display_name)

        keys = _natural_keys(kind, merge_name, position, birthdate, gsis_id, mfl_id, team_abbr)
        for k in keys:
            if k in self._index:
                uid = self._index[k]
                # Backfill newly-learned keys onto the existing identity.
                for k2 in keys:
                    self._index.setdefault(k2, uid)
                entry = self.by_uid[uid]
                entry.gsis_id = entry.gsis_id or gsis_id
                entry.mfl_id = entry.mfl_id or mfl_id
                return uid

        uid = self._next_uid()
        entry = RegistryEntry(
            player_uid=uid,
            kind=kind,
            display_name=display_name,
            merge_name=merge_name,
            position=position,
            birthdate=birthdate,
            gsis_id=gsis_id,
            mfl_id=mfl_id,
            team_abbr=team_abbr,
            first_seen_at=now or datetime.now(timezone.utc),
        )
        self.entries.append(entry)
        self.by_uid[uid] = entry
        for k in keys:
            self._index.setdefault(k, uid)
        return uid


def seed_dst_entries(reg: Registry, now: datetime | None = None) -> None:
    """Ensure all 32 defenses exist. Idempotent."""
    for team in DST_TEAMS:
        reg.get_or_assign(
            kind="DST",
            display_name=team.display_name,
            merge_name=_merge_name(team.display_name),
            position="DST",
            team_abbr=team.team_abbr,
            now=now,
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_registry.py -v`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add ffdraft/identity/registry.py tests/test_registry.py
git commit -m "feat: player registry with stable uid assignment"
```

---

## Task 7: Seed crosswalk adapters (nflverse + ffb_ids)

**Files:**
- Create: `ffdraft/data/sources/__init__.py`, `ffdraft/data/sources/nflverse.py`, `ffdraft/data/sources/ffb_ids.py`
- Create: `tests/fixtures/ff_playerids.parquet`, `tests/fixtures/ffb_player_ids.csv`
- Create: `tests/test_sources_seeds.py`

**Interfaces:**
- Consumes: `Config`, `snapshot.write_snapshot`, `normalize`
- Produces:
  - `nflverse.fetch_playerids() -> pl.DataFrame` (raw upstream shape)
  - `nflverse.to_records(df: pl.DataFrame) -> pl.DataFrame` with columns `source_player_id, display_name, merge_name, position, team_abbr, birthdate, gsis_id, mfl_id, yahoo_id, sleeper_id, espn_id, fantasypros_id`
  - `ffb_ids.fetch() -> pl.DataFrame`, `ffb_ids.to_records(df) -> pl.DataFrame` (same output columns; ids absent upstream are null)

`to_records` is the **canonical seed shape** every seed adapter emits. Task 9 consumes only this.

- [ ] **Step 1: Capture the fixtures**

> **AS BUILT — two traps in this command, both hit.** (1) nflverse labels kickers **`PK`**,
> not `K`, so the original filter captured **zero kickers** (corrected below). (2) A bare
> `head(200)` returns only the newest draft class: `yahoo_id` coverage is 0/141 for 2026 and
> 0/171 for 2025 versus ~75% for established players, so the committed fixture had **0/200
> `yahoo_id`** and left the Yahoo crosswalk — this project's primary source — entirely
> unexercised. Capture **stratified**: veterans across every position plus some rookies, so
> both the populated and missing-id paths are covered. `tests/test_sources_seeds.py` now
> asserts that coverage so the fixture cannot silently regress.

Run once against the live sources, then commit the small files:

```bash
uv run python -c "
import nflreadpy as nfl, polars as pl
df = nfl.load_ff_playerids()
df.filter(pl.col('position').is_in(['QB','RB','WR','TE','PK'])).head(200).write_parquet('tests/fixtures/ff_playerids.parquet')
print(df.columns)
"
```

```bash
curl -sL https://raw.githubusercontent.com/mayscopeland/ffb_ids/main/player_ids.csv \
  | head -201 > tests/fixtures/ffb_player_ids.csv
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_sources_seeds.py`:

```python
import polars as pl

from ffdraft.data.sources import ffb_ids, nflverse

SEED_COLUMNS = {
    "source_player_id", "display_name", "merge_name", "position", "team_abbr",
    "birthdate", "gsis_id", "mfl_id", "yahoo_id", "sleeper_id", "espn_id", "fantasypros_id",
}


def test_nflverse_to_records_has_canonical_columns(fixtures_dir):
    raw = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")
    out = nflverse.to_records(raw)
    assert SEED_COLUMNS.issubset(set(out.columns))


def test_nflverse_to_records_normalizes_names_and_teams(fixtures_dir):
    raw = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")
    out = nflverse.to_records(raw)
    assert out["merge_name"].str.contains(r"[^a-z0-9]").sum() == 0
    assert out["source_player_id"].null_count() == 0


def test_ffb_ids_to_records_has_canonical_columns(fixtures_dir):
    raw = pl.read_csv(fixtures_dir / "ffb_player_ids.csv", infer_schema_length=0)
    out = ffb_ids.to_records(raw)
    assert SEED_COLUMNS.issubset(set(out.columns))


def test_ffb_ids_tolerates_missing_id_columns():
    raw = pl.DataFrame({"name": ["Josh Allen"], "position": ["QB"], "team": ["BUF"]})
    out = ffb_ids.to_records(raw)
    assert out["yahoo_id"].null_count() == 1
    assert out["merge_name"][0] == "joshallen"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_sources_seeds.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.data.sources'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/data/sources/__init__.py` (empty), then `ffdraft/data/sources/nflverse.py`:

```python
"""nflverse / DynastyProcess crosswalk. The richest seed; no auth, no rate limit."""
from __future__ import annotations

import polars as pl

from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

SEED_COLUMNS = [
    "source_player_id", "display_name", "merge_name", "position", "team_abbr",
    "birthdate", "gsis_id", "mfl_id", "yahoo_id", "sleeper_id", "espn_id", "fantasypros_id",
]


def fetch_playerids() -> pl.DataFrame:
    import nflreadpy as nfl

    return nfl.load_ff_playerids()


def _col(df: pl.DataFrame, name: str) -> pl.Expr:
    """Reference a column, or a typed null literal when the source omits it."""
    if name in df.columns:
        return pl.col(name).cast(pl.Utf8)
    return pl.lit(None, dtype=pl.Utf8).alias(name)


def to_records(df: pl.DataFrame) -> pl.DataFrame:
    out = df.select(
        _col(df, "mfl_id").alias("source_player_id"),
        _col(df, "name").alias("display_name"),
        _col(df, "position").alias("position"),
        _col(df, "team").alias("team_abbr"),
        _col(df, "birthdate").alias("birthdate"),
        _col(df, "gsis_id").alias("gsis_id"),
        _col(df, "mfl_id").alias("mfl_id"),
        _col(df, "yahoo_id").alias("yahoo_id"),
        _col(df, "sleeper_id").alias("sleeper_id"),
        _col(df, "espn_id").alias("espn_id"),
        _col(df, "fantasypros_id").alias("fantasypros_id"),
    ).filter(pl.col("source_player_id").is_not_null())

    return out.with_columns(
        pl.col("display_name")
        .map_elements(lambda s: merge_name(s or ""), return_dtype=pl.Utf8)
        .alias("merge_name"),
        pl.col("position")
        .map_elements(lambda s: normalize_position(s or ""), return_dtype=pl.Utf8)
        .alias("position"),
        pl.col("team_abbr")
        .map_elements(lambda s: normalize_team(s or ""), return_dtype=pl.Utf8)
        .alias("team_abbr"),
    ).select(SEED_COLUMNS)
```

Create `ffdraft/data/sources/ffb_ids.py`:

```python
"""mayscopeland/ffb_ids -- a draft-focused second seed, often fresher on rookies."""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.sources.nflverse import SEED_COLUMNS, _col
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

CSV_URL = "https://raw.githubusercontent.com/mayscopeland/ffb_ids/main/player_ids.csv"


def fetch() -> pl.DataFrame:
    resp = httpx.get(CSV_URL, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()
    return pl.read_csv(resp.content, infer_schema_length=0)


def to_records(df: pl.DataFrame) -> pl.DataFrame:
    id_col = "mfl_id" if "mfl_id" in df.columns else "yahoo_id"
    out = df.select(
        _col(df, id_col).alias("source_player_id"),
        _col(df, "name").alias("display_name"),
        _col(df, "position").alias("position"),
        _col(df, "team").alias("team_abbr"),
        _col(df, "birthdate").alias("birthdate"),
        _col(df, "gsis_id").alias("gsis_id"),
        _col(df, "mfl_id").alias("mfl_id"),
        _col(df, "yahoo_id").alias("yahoo_id"),
        _col(df, "sleeper_id").alias("sleeper_id"),
        _col(df, "espn_id").alias("espn_id"),
        _col(df, "fantasypros_id").alias("fantasypros_id"),
    )

    return out.with_columns(
        pl.col("display_name")
        .map_elements(lambda s: merge_name(s or ""), return_dtype=pl.Utf8)
        .alias("merge_name"),
        pl.col("position")
        .map_elements(lambda s: normalize_position(s or ""), return_dtype=pl.Utf8)
        .alias("position"),
        pl.col("team_abbr")
        .map_elements(lambda s: normalize_team(s or ""), return_dtype=pl.Utf8)
        .alias("team_abbr"),
    ).select(SEED_COLUMNS)
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_sources_seeds.py -v`
Expected: 4 passed

- [ ] **Step 6: Commit**

```bash
git add ffdraft/data/sources/ tests/fixtures/ tests/test_sources_seeds.py
git commit -m "feat: nflverse and ffb_ids seed crosswalk adapters"
```

---

## Task 8: Free universe adapters (Sleeper + ESPN)

**Files:**
- Create: `ffdraft/data/sources/sleeper.py`, `ffdraft/data/sources/espn.py`
- Create: `tests/fixtures/sleeper_players.json`, `tests/fixtures/espn_players.json`
- Create: `tests/test_sources_universe.py`

**Interfaces:**
- Consumes: `normalize`, `SEED_COLUMNS` shape from Task 7
- Produces:
  - `sleeper.fetch(client: httpx.Client) -> dict`, `sleeper.to_records(payload: dict) -> pl.DataFrame`
  - `espn.fetch(client: httpx.Client, season: int) -> dict`, `espn.to_records(payload: dict) -> pl.DataFrame`
  - Both emit `UNIVERSE_COLUMNS = ["source_player_id", "display_name", "merge_name", "position", "team_abbr"]`

- [ ] **Step 1: Capture the fixtures**

```bash
uv run python -c "
import httpx, json, itertools
d = httpx.get('https://api.sleeper.app/v1/players/nfl', timeout=60).json()
sub = dict(itertools.islice(d.items(), 200))
json.dump(sub, open('tests/fixtures/sleeper_players.json','w'), indent=1)
"
```

For ESPN, capture the `kona_player_info` response and truncate to 200 entries under `players`:

```bash
uv run python -c "
import httpx, json
url='https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/players?view=players_wl'
d = httpx.get(url, timeout=60, headers={'x-fantasy-filter':'{\"filterActive\":{\"value\":true}}'}).json()
json.dump(d[:200], open('tests/fixtures/espn_players.json','w'), indent=1)
"
```

If the ESPN shape differs from a bare list, save what comes back and adjust `espn.to_records`
to match — the fixture is the contract.

> **AS BUILT — the ESPN shape does differ, materially.** The response *is* a bare list, but
> each record carries **no `proTeamAbbreviation` field at all** — only numeric
> `defaultPositionId` and `proTeamId`. The sample `espn.to_records` below reads
> `p.get("proTeamAbbreviation")`, which yields an **empty team for every player**. Two
> consequences:
>
> - Position ids are numeric, verified empirically against real names:
>   `1=QB, 2=RB, 3=WR, 4=TE, 5=K, 16=D/ST`.
> - Team abbreviations need a second fixture from
>   `.../seasons/2026?view=proTeamSchedules_wl` → `settings.proTeams[].{id,abbrev}`, captured
>   to `tests/fixtures/espn_pro_teams.json` (33 entries; id `0` = `FA`). `to_records` takes
>   it as a **required** second argument.
>
> Also capture **all 32 DSTs** deliberately rather than taking a bare slice — both this and
> the Sleeper fixture were stratified so every team defense is present, since "all 32 DSTs
> resolve" is an exit criterion. Note Sleeper's DEF rows have `full_name: None` and use the
> team abbreviation as `player_id`.

- [ ] **Step 2: Write the failing test**

Create `tests/test_sources_universe.py`:

```python
import json

from ffdraft.data.sources import espn, sleeper

UNIVERSE_COLUMNS = ["source_player_id", "display_name", "merge_name", "position", "team_abbr"]


def test_sleeper_to_records_shape(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    out = sleeper.to_records(payload)
    assert out.columns == UNIVERSE_COLUMNS
    assert out.height > 0
    assert out["source_player_id"].null_count() == 0


def test_sleeper_normalizes_position_and_team(fixtures_dir):
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text())
    out = sleeper.to_records(payload)
    assert set(out["position"].unique()) <= {
        "QB", "RB", "WR", "TE", "K", "DST", "LB", "DB", "DL", "OL", "", "NA",
    }


def test_sleeper_maps_defense_entries_to_dst():
    payload = {"BUF": {"player_id": "BUF", "position": "DEF", "team": "BUF",
                       "first_name": "Buffalo", "last_name": "Bills"}}
    out = sleeper.to_records(payload)
    assert out["position"][0] == "DST"


def test_espn_to_records_shape(fixtures_dir):
    payload = json.loads((fixtures_dir / "espn_players.json").read_text())
    out = espn.to_records(payload)
    assert out.columns == UNIVERSE_COLUMNS
    assert out.height > 0
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_sources_universe.py -v`
Expected: FAIL with `ImportError: cannot import name 'sleeper'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/data/sources/sleeper.py`:

```python
"""Sleeper player universe. Undocumented and explicitly unstable -- never the only leg."""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

PLAYERS_URL = "https://api.sleeper.app/v1/players/nfl"
UNIVERSE_COLUMNS = ["source_player_id", "display_name", "merge_name", "position", "team_abbr"]


def fetch(client: httpx.Client) -> dict:
    resp = client.get(PLAYERS_URL, timeout=60.0)
    resp.raise_for_status()
    return resp.json()


def to_records(payload: dict) -> pl.DataFrame:
    rows = []
    for pid, p in payload.items():
        if not isinstance(p, dict):
            continue
        name = p.get("full_name") or " ".join(
            x for x in (p.get("first_name"), p.get("last_name")) if x
        )
        if not name:
            continue
        rows.append(
            {
                "source_player_id": str(pid),
                "display_name": name,
                "merge_name": merge_name(name),
                "position": normalize_position(p.get("position") or ""),
                "team_abbr": normalize_team(p.get("team") or ""),
            }
        )
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in UNIVERSE_COLUMNS})
```

Create `ffdraft/data/sources/espn.py`:

```python
"""ESPN player universe via the unofficial but historically stable players endpoint."""
from __future__ import annotations

import json

import httpx
import polars as pl

from ffdraft.data.sources.sleeper import UNIVERSE_COLUMNS
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

BASE = "https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons"

#: ESPN position ids -> our normalized positions.
_POSITION_BY_ID = {1: "QB", 2: "RB", 3: "WR", 4: "TE", 5: "K", 16: "DST"}
_PRO_TEAM_UNKNOWN = ""


def fetch(client: httpx.Client, season: int) -> list[dict]:
    resp = client.get(
        f"{BASE}/{season}/players",
        params={"view": "players_wl"},
        headers={"x-fantasy-filter": json.dumps({"filterActive": {"value": True}})},
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.json()


def _entries(payload) -> list[dict]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("players") or []
    return []


def to_records(payload, pro_teams: dict[str, str]) -> pl.DataFrame:
    rows = []
    for item in _entries(payload):
        p = item.get("player", item) if isinstance(item, dict) else {}
        pid = p.get("id") or item.get("id")
        name = p.get("fullName") or " ".join(
            x for x in (p.get("firstName"), p.get("lastName")) if x
        )
        if pid is None or not name:
            continue
        pos = _POSITION_BY_ID.get(p.get("defaultPositionId"), "")
        rows.append(
            {
                "source_player_id": str(pid),
                "display_name": name,
                "merge_name": merge_name(name),
                "position": normalize_position(pos),
                "team_abbr": normalize_team(p.get("proTeamAbbreviation") or _PRO_TEAM_UNKNOWN),
            }
        )
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in UNIVERSE_COLUMNS})
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_sources_universe.py -v`
Expected: 4 passed

- [ ] **Step 6: Commit**

```bash
git add ffdraft/data/sources/sleeper.py ffdraft/data/sources/espn.py tests/fixtures/ tests/test_sources_universe.py
git commit -m "feat: sleeper and espn universe adapters"
```

---

## Task 9: Tiered resolver with margin test

**Files:**
- Create: `ffdraft/identity/resolve.py`
- Create: `data/registry/manual_overrides.csv`
- Create: `tests/test_resolve.py`

**Interfaces:**
- Consumes: `Registry` (Task 6), `normalize` (Task 4), `lookup_dst` (Task 5), seed/universe record frames (Tasks 7–8)
- Produces:
  - `FUZZY_MIN_SCORE = 88.0`, `FUZZY_MIN_MARGIN = 5.0`
  - `METHOD_CONFIDENCE: dict[str, float]`
  - `Decision` frozen dataclass: `source, source_player_id, source_name, chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome` where `outcome ∈ {"resolved", "ambiguous", "unresolved"}`
  - `load_overrides(cfg) -> dict[tuple[str, str], str]`
  - `build_seed_index(reg, seeds: dict[str, pl.DataFrame]) -> dict[tuple[str, str], SeedMatch]` — maps `(source, native_id) -> SeedMatch(chosen_uid, method, confidence, conflict, conflicting_uids)`

> **AS BUILT — seeds are tagged by name, and tier rank decides conflicts.** The sample code
> below collapses the spec's three seed tiers (§4.4.4: `seed_dynastyprocess` 0.99,
> `seed_ffb_ids` 0.95, `seed_fantasypros` 0.95) into one undifferentiated `"seed"` at 0.99,
> and builds a flat index with `setdefault` — so two seeds disagreeing about the same native
> id resolved by **concat order, not tier rank**. Seeds are now passed as
> `{seed_name: frame}`; the higher tier always wins, and a genuine disagreement between the
> two equal-confidence seeds fails closed to `ambiguous` rather than picking one.
  - `resolve_source(reg, records: pl.DataFrame, *, source: str, overrides, aliases, seed_index: dict[tuple[str, str], str] | None = None) -> list[Decision]`
  - `write_resolution_log(con, run_id: str, decisions: list[Decision]) -> None`

**How the seed tier works.** Seed frames (Task 7, and FantasyPros in Task 16) carry
`yahoo_id`, `sleeper_id`, `espn_id`, `fantasypros_id` alongside `mfl_id`. `build_seed_index`
walks those columns once and produces a direct `(source, native_id) -> uid` lookup. Universe
frames (Tasks 8, 14) carry only `UNIVERSE_COLUMNS`, so they resolve through that index rather
than through any id column of their own.

**This task is the project's highest-risk component. Fail closed: a near-tie is `ambiguous`,
never a guess.**

- [ ] **Step 1: Create the (initially header-only) overrides file**

Create `data/registry/manual_overrides.csv`:

```csv
source,source_player_id,player_uid,note
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_resolve.py`:

```python
import polars as pl
import pytest

from ffdraft.identity import resolve
from ffdraft.identity.normalize import load_aliases
from ffdraft.identity.registry import Registry, seed_dst_entries

COLS = ["source_player_id", "display_name", "merge_name", "position", "team_abbr"]


def _records(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in COLS})


@pytest.fixture
def reg(cfg):
    r = Registry.load(cfg)
    r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", gsis_id="00-0034857",
    )
    r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="LB", team_abbr="JAX", gsis_id="00-0035707",
    )
    r.get_or_assign(
        kind="PLAYER", display_name="Marquise Brown", merge_name="marquisebrown",
        position="WR", team_abbr="KC",
    )
    seed_dst_entries(r)
    return r


def test_exact_match_resolves(reg, cfg):
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    d = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "exact"
    assert reg.by_uid[d.chosen_uid].position == "QB"


def test_position_collision_does_not_cross_resolve(reg, cfg):
    """Josh Allen QB BUF must never resolve to Josh Allen LB JAX."""
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "LB", "team_abbr": "JAX",
    }])
    d = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})[0]
    assert reg.by_uid[d.chosen_uid].position == "LB"


def test_alias_resolves_hollywood_brown(reg, cfg):
    aliases = load_aliases(cfg)
    recs = _records([{
        "source_player_id": "9", "display_name": "Hollywood Brown",
        "merge_name": "hollywoodbrown", "position": "WR", "team_abbr": "KC",
    }])
    d = resolve.resolve_source(reg, recs, source="espn", overrides={}, aliases=aliases)[0]
    assert d.outcome == "resolved"
    assert reg.by_uid[d.chosen_uid].display_name == "Marquise Brown"


def test_dst_resolves_without_fuzzy(reg, cfg):
    recs = _records([{
        "source_player_id": "NYG", "display_name": "New York Giants D/ST",
        "merge_name": "newyorkgiantsdst", "position": "DST", "team_abbr": "NYG",
    }])
    d = resolve.resolve_source(reg, recs, source="sleeper", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "dst"
    assert reg.by_uid[d.chosen_uid].team_abbr == "NYG"


def test_near_tie_escalates_as_ambiguous(cfg):
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Mike Williams", merge_name="mikewilliams",
                    position="WR", team_abbr="NYJ")
    r.get_or_assign(kind="PLAYER", display_name="Mike Willians", merge_name="mikewillians",
                    position="WR", team_abbr="LAC")
    recs = _records([{
        "source_player_id": "5", "display_name": "Mike Willianms",
        "merge_name": "mikewillianms", "position": "WR", "team_abbr": "",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_low_score_is_unresolved(reg, cfg):
    recs = _records([{
        "source_player_id": "7", "display_name": "Completely Different Person",
        "merge_name": "completelydifferentperson", "position": "WR", "team_abbr": "SEA",
    }])
    d = resolve.resolve_source(reg, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "unresolved"
    assert d.chosen_uid is None


def test_manual_override_beats_everything(reg, cfg):
    target = reg.get_or_assign(kind="PLAYER", display_name="Someone Else",
                               merge_name="someoneelse", position="WR", team_abbr="SEA")
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    overrides = {("yahoo", "1"): target}
    d = resolve.resolve_source(reg, recs, source="yahoo", overrides=overrides, aliases={})[0]
    assert d.method == "manual"
    assert d.chosen_uid == target
    assert d.confidence == 1.0


def test_resolution_is_deterministic(reg, cfg):
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    a = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    b = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    assert a == b


def test_build_seed_index_maps_native_ids_to_uids(cfg):
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", mfl_id="13593",
    )
    seeds = pl.DataFrame(
        {"mfl_id": ["13593"], "yahoo_id": ["30977"], "sleeper_id": ["4984"],
         "espn_id": ["3918298"], "fantasypros_id": ["17298"]}
    )
    index = resolve.build_seed_index(r, seeds)
    assert index[("yahoo", "30977")] == uid
    assert index[("sleeper", "4984")] == uid
    assert index[("espn", "3918298")] == uid


def test_seed_index_beats_fuzzy_and_wins_on_a_misspelled_name(cfg):
    """A native id hit must resolve even when the source spells the name wrong."""
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", mfl_id="13593",
    )
    seeds = pl.DataFrame({"mfl_id": ["13593"], "yahoo_id": ["30977"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    index = resolve.build_seed_index(r, seeds)

    recs = _records([{
        "source_player_id": "30977", "display_name": "Joshua Allenn",
        "merge_name": "joshuaallenn", "position": "QB", "team_abbr": "BUF",
    }])
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides={}, aliases={}, seed_index=index
    )[0]
    assert d.method == "seed"
    assert d.chosen_uid == uid


def test_seed_index_ignores_unknown_mfl_ids(cfg):
    r = Registry.load(cfg)
    seeds = pl.DataFrame({"mfl_id": ["99999"], "yahoo_id": ["1"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    assert resolve.build_seed_index(r, seeds) == {}
```

**Threshold note (MEASURED 2026-08-20):** `FUZZY_MIN_SCORE = 88.0` and `FUZZY_MIN_MARGIN =
5.0` began as starting values. First real measurement, once Task 16 supplied a source that
actually overlaps the universes (FantasyPros↔ESPN: 193/202 on `(merge_name, position)`):
resolving 202 ESPN records against a FantasyPros-seeded registry gave **193 resolved (95.5%)
— 161 `exact`, 32 `dst`, 0 fuzzy, 0 ambiguous, 9 unresolved**. The 9 scored 32–52, far below
the 88 floor, so they are genuine absences rather than threshold misses. Keep 88.0/5.0.
Caveat: fuzzy never actually fired, so the thresholds remain untested in the case they exist
for — re-measure when Yahoo (Task 14) adds a source with different name conventions.
Original starting-value note follows.
If `test_near_tie_escalates_as_ambiguous` does not escalate, print the two `token_sort_ratio`
scores and widen the margin. Tune toward **more** escalation, never less — an over-eager fuzzy
match is the failure mode this whole tier exists to prevent.

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_resolve.py -v`
Expected: FAIL with `ImportError: cannot import name 'resolve'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/identity/resolve.py`:

```python
"""Tiered identity resolution. Fails closed: a near-tie escalates, never guesses."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone

import duckdb
import polars as pl
from rapidfuzz import fuzz, process

from ffdraft.config import Config
from ffdraft.identity.dst import lookup_dst
from ffdraft.identity.normalize import apply_alias
from ffdraft.identity.registry import Registry

#: A fuzzy candidate must clear this absolute score...
FUZZY_MIN_SCORE = 88.0
#: ...and beat the runner-up by this margin, or it escalates as ambiguous.
FUZZY_MIN_MARGIN = 5.0

METHOD_CONFIDENCE: dict[str, float] = {
    "manual": 1.00,
    "seed": 0.99,
    "dst": 1.00,
    "exact": 0.90,
}

SEED_ID_COLUMNS = {
    "yahoo": "yahoo_id",
    "sleeper": "sleeper_id",
    "espn": "espn_id",
    "fantasypros": "fantasypros_id",
}


@dataclass(frozen=True)
class Decision:
    source: str
    source_player_id: str
    source_name: str
    chosen_uid: str | None
    method: str
    confidence: float
    runner_up_uid: str | None
    runner_up_score: float | None
    outcome: str  # 'resolved' | 'ambiguous' | 'unresolved'


def load_overrides(cfg: Config) -> dict[tuple[str, str], str]:
    path = cfg.registry_dir / "manual_overrides.csv"
    out: dict[tuple[str, str], str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                out[(row["source"].strip(), row["source_player_id"].strip())] = row[
                    "player_uid"
                ].strip()
    return out


def build_seed_index(reg: Registry, seed_records: pl.DataFrame) -> dict[tuple[str, str], str]:
    """Map (source, native_id) -> player_uid from a seed frame's cross-platform id columns.

    Seed frames carry mfl_id plus yahoo/sleeper/espn/fantasypros ids. Universe frames do not,
    so this index is how a universe record finds its identity without any matching at all.
    """
    by_mfl = {e.mfl_id: e.player_uid for e in reg.entries if e.mfl_id}
    index: dict[tuple[str, str], str] = {}

    for row in seed_records.iter_rows(named=True):
        uid = by_mfl.get(row.get("mfl_id"))
        if not uid:
            continue
        for source, column in SEED_ID_COLUMNS.items():
            native = row.get(column)
            if native:
                index.setdefault((source, str(native)), uid)
    return index


def resolve_source(
    reg: Registry,
    records: pl.DataFrame,
    *,
    source: str,
    overrides: dict[tuple[str, str], str],
    aliases: dict[str, str],
    seed_index: dict[tuple[str, str], str] | None = None,
) -> list[Decision]:
    """Resolve one source's records to player_uids. Order is stable and deterministic."""
    # Candidate pool, keyed by (merge_name, position) so a position mismatch cannot cross-match.
    pool: dict[str, list[str]] = {}
    for e in reg.entries:
        if e.kind != "PLAYER" or not e.merge_name:
            continue
        pool.setdefault(e.position or "", []).append(e.merge_name)

    by_name_pos: dict[tuple[str, str], str] = {}
    for e in reg.entries:
        if e.kind == "PLAYER" and e.merge_name:
            by_name_pos.setdefault((e.merge_name, e.position or ""), e.player_uid)

    decisions: list[Decision] = []
    for row in records.iter_rows(named=True):
        spid = str(row["source_player_id"])
        name = row.get("display_name") or ""
        position = (row.get("position") or "").strip()
        mname = apply_alias(row.get("merge_name") or "", aliases)

        # Tier 1 -- manual override wins over everything.
        if (source, spid) in overrides:
            decisions.append(Decision(source, spid, name, overrides[(source, spid)],
                                      "manual", 1.0, None, None, "resolved"))
            continue

        # Tier 2 -- DSTs bypass matching entirely.
        if position == "DST":
            team = lookup_dst(name) or lookup_dst(row.get("team_abbr") or "")
            uid = None
            if team:
                uid = next(
                    (e.player_uid for e in reg.entries
                     if e.kind == "DST" and e.team_abbr == team.team_abbr), None
                )
            if uid:
                decisions.append(Decision(source, spid, name, uid, "dst", 1.0,
                                          None, None, "resolved"))
            else:
                decisions.append(Decision(source, spid, name, None, "dst", 0.0,
                                          None, None, "unresolved"))
            continue

        # Tier 3 -- direct hit on a seed crosswalk id for this source.
        seed_uid = seed_index.get((source, spid)) if seed_index else None
        if seed_uid:
            decisions.append(Decision(source, spid, name, seed_uid, "seed",
                                      METHOD_CONFIDENCE["seed"], None, None, "resolved"))
            continue

        # Tier 4 -- exact match on normalized name + position.
        exact = by_name_pos.get((mname, position))
        if exact:
            decisions.append(Decision(source, spid, name, exact, "exact",
                                      METHOD_CONFIDENCE["exact"], None, None, "resolved"))
            continue

        # Tier 5 -- fuzzy, position-gated and margin-tested.
        candidates = pool.get(position, [])
        if not mname or not candidates:
            decisions.append(Decision(source, spid, name, None, "fuzzy", 0.0,
                                      None, None, "unresolved"))
            continue

        matches = process.extract(mname, candidates, scorer=fuzz.token_sort_ratio, limit=2)
        best_name, best_score = matches[0][0], float(matches[0][1])
        runner_name = matches[1][0] if len(matches) > 1 else None
        runner_score = float(matches[1][1]) if len(matches) > 1 else None
        best_uid = by_name_pos.get((best_name, position))
        runner_uid = by_name_pos.get((runner_name, position)) if runner_name else None

        if best_score < FUZZY_MIN_SCORE:
            decisions.append(Decision(source, spid, name, None, "fuzzy", best_score / 100.0,
                                      runner_uid, runner_score, "unresolved"))
        elif runner_score is not None and (best_score - runner_score) < FUZZY_MIN_MARGIN:
            decisions.append(Decision(source, spid, name, None, "fuzzy", best_score / 100.0,
                                      runner_uid, runner_score, "ambiguous"))
        else:
            decisions.append(Decision(source, spid, name, best_uid, "fuzzy",
                                      min(best_score / 100.0, 0.85),
                                      runner_uid, runner_score, "resolved"))

    return decisions


def write_resolution_log(
    con: duckdb.DuckDBPyConnection, run_id: str, decisions: list[Decision]
) -> None:
    now = datetime.now(timezone.utc)
    con.executemany(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome, decided_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            [run_id, d.source, d.source_player_id, d.source_name, d.chosen_uid, d.method,
             d.confidence, d.runner_up_uid, d.runner_up_score, d.outcome, now]
            for d in decisions
        ],
    )
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_resolve.py -v`
Expected: 11 passed

- [ ] **Step 6: Commit**

```bash
git add ffdraft/identity/resolve.py data/registry/manual_overrides.csv tests/test_resolve.py
git commit -m "feat: tiered resolver with margin-tested fuzzy matching"
```

---

## Task 10: Review list

**Files:**
- Create: `ffdraft/identity/review.py`
- Create: `tests/test_review.py`

**Interfaces:**
- Consumes: `Decision` (Task 9)
- Produces: `ReviewItem` frozen dataclass (`severity, source, source_player_id, source_name, reason, override_line`), `build_review(decisions, draft_relevant_ids: set[tuple[str, str]] | None = None) -> list[ReviewItem]`, `render_review(items) -> str`

Severity order: `blocking` (unresolved and draft-relevant) → `ambiguous` → `low_confidence`
(resolved fuzzy below 0.80) → `informational`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_review.py`:

```python
from ffdraft.identity.resolve import Decision
from ffdraft.identity.review import build_review, render_review


def _d(**kw):
    base = dict(source="espn", source_player_id="1", source_name="Some Guy",
                chosen_uid=None, method="fuzzy", confidence=0.0,
                runner_up_uid=None, runner_up_score=None, outcome="unresolved")
    base.update(kw)
    return Decision(**base)


def test_unresolved_draft_relevant_is_blocking():
    items = build_review([_d()], draft_relevant_ids={("espn", "1")})
    assert items[0].severity == "blocking"


def test_unresolved_outside_draft_relevant_is_informational():
    items = build_review([_d()], draft_relevant_ids=set())
    assert items[0].severity == "informational"


def test_ambiguous_is_reported():
    items = build_review([_d(outcome="ambiguous", confidence=0.9)])
    assert items[0].severity == "ambiguous"


def test_low_confidence_resolved_is_flagged():
    items = build_review([_d(outcome="resolved", chosen_uid="p00001", confidence=0.70)])
    assert items[0].severity == "low_confidence"


def test_confident_resolution_is_not_listed():
    items = build_review([_d(outcome="resolved", chosen_uid="p00001", confidence=0.99)])
    assert items == []


def test_override_line_is_paste_ready():
    items = build_review([_d()], draft_relevant_ids={("espn", "1")})
    assert items[0].override_line == "espn,1,<player_uid>,Some Guy"


def test_render_sorts_blocking_first():
    items = build_review(
        [
            _d(source_player_id="2", outcome="ambiguous", confidence=0.9),
            _d(source_player_id="1"),
        ],
        draft_relevant_ids={("espn", "1")},
    )
    out = render_review(items)
    assert out.index("blocking") < out.index("ambiguous")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_review.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.identity.review'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/identity/review.py`:

```python
"""The review list. An unresolved player must cost sixty seconds, not a research task."""
from __future__ import annotations

from dataclasses import dataclass

from ffdraft.identity.resolve import Decision

#: Resolved fuzzy matches below this confidence are surfaced for audit.
LOW_CONFIDENCE_THRESHOLD = 0.80

_SEVERITY_ORDER = {"blocking": 0, "ambiguous": 1, "low_confidence": 2, "informational": 3}


@dataclass(frozen=True)
class ReviewItem:
    severity: str
    source: str
    source_player_id: str
    source_name: str
    reason: str
    override_line: str


def build_review(
    decisions: list[Decision],
    draft_relevant_ids: set[tuple[str, str]] | None = None,
) -> list[ReviewItem]:
    relevant = draft_relevant_ids if draft_relevant_ids is not None else set()
    items: list[ReviewItem] = []

    for d in decisions:
        key = (d.source, d.source_player_id)
        override = f"{d.source},{d.source_player_id},<player_uid>,{d.source_name}"

        if d.outcome == "unresolved":
            severity = "blocking" if key in relevant else "informational"
            reason = f"no match above {d.confidence:.2f}"
        elif d.outcome == "ambiguous":
            severity = "ambiguous"
            reason = (
                f"near-tie: best {d.confidence:.2f} vs runner-up "
                f"{(d.runner_up_score or 0) / 100:.2f}"
            )
        elif d.outcome == "resolved" and d.method == "fuzzy" and d.confidence < LOW_CONFIDENCE_THRESHOLD:
            severity = "low_confidence"
            reason = f"fuzzy accepted at {d.confidence:.2f} -> {d.chosen_uid}"
        else:
            continue

        items.append(ReviewItem(severity, d.source, d.source_player_id, d.source_name,
                                reason, override))

    items.sort(key=lambda i: (_SEVERITY_ORDER[i.severity], i.source, i.source_player_id))
    return items


def render_review(items: list[ReviewItem]) -> str:
    if not items:
        return "Review list is empty -- every player resolved confidently."

    lines: list[str] = []
    current = None
    for item in items:
        if item.severity != current:
            current = item.severity
            lines.append(f"\n=== {item.severity} ({sum(1 for i in items if i.severity == current)}) ===")
        lines.append(f"  [{item.source}:{item.source_player_id}] {item.source_name} -- {item.reason}")
        lines.append(f"      override: {item.override_line}")
    return "\n".join(lines).strip()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_review.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add ffdraft/identity/review.py tests/test_review.py
git commit -m "feat: review list with paste-ready override lines"
```

---

## Task 11: Rate limiter with connection-reset backoff

**Files:**
- Create: `ffdraft/data/ratelimit.py`
- Create: `tests/test_ratelimit.py`

**Interfaces:**
- Consumes: `db` (Task 2)
- Produces:
  - `YAHOO_RATE = 1 / 1.5`, `YAHOO_BURST = 5`, `YAHOO_HOURLY_CAP = 600`
  - `THROTTLE_EXCEPTIONS: tuple[type[Exception], ...]`
  - `RateLimiter(rate_per_sec, burst, hourly_cap, sleep=time.sleep, clock=time.monotonic)` with `.acquire() -> None`
  - `request_with_backoff(client, method, url, *, limiter, con=None, source="yahoo", max_retries=5, sleep=time.sleep, **kwargs) -> httpx.Response`

**Connection reset is throttling, not a transport error.** This is the single most commonly
mis-handled behaviour of the Yahoo API.

- [ ] **Step 1: Write the failing test**

Create `tests/test_ratelimit.py`:

```python
import httpx
import pytest
import respx

from ffdraft.data import db, ratelimit


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_burst_is_allowed_without_sleeping():
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1 / 1.5, burst=5, hourly_cap=600,
                                sleep=clock.sleep, clock=clock)
    for _ in range(5):
        lim.acquire()
    assert clock.now == 0.0


def test_sixth_request_waits():
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1 / 1.5, burst=5, hourly_cap=600,
                                sleep=clock.sleep, clock=clock)
    for _ in range(6):
        lim.acquire()
    assert clock.now == pytest.approx(1.5, abs=0.01)


def test_hourly_cap_is_enforced():
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=3,
                                sleep=clock.sleep, clock=clock)
    for _ in range(3):
        lim.acquire()
    lim.acquire()
    assert clock.now > 0


@respx.mock
def test_connection_reset_triggers_backoff_not_immediate_retry():
    """RemoteProtocolError is Yahoo's real throttle symptom -- it must back off."""
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return httpx.Response(200, json={"ok": True})

    respx.get("https://example.test/x").mock(side_effect=responder)

    slept: list[float] = []
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000,
                                sleep=clock.sleep, clock=clock)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/x",
            limiter=lim, sleep=slept.append,
        )

    assert resp.status_code == 200
    assert calls["n"] == 2
    assert slept and slept[0] > 0


@respx.mock
def test_429_triggers_backoff():
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        return httpx.Response(429 if calls["n"] == 1 else 200, json={})

    respx.get("https://example.test/y").mock(side_effect=responder)
    clock = FakeClock()
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=clock.sleep, clock=clock)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/y", limiter=lim, sleep=lambda s: None
        )
    assert resp.status_code == 200
    assert calls["n"] == 2


@respx.mock
def test_gives_up_after_max_retries():
    respx.get("https://example.test/z").mock(return_value=httpx.Response(429))
    clock = FakeClock()
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=clock.sleep, clock=clock)

    with httpx.Client() as client:
        with pytest.raises(ratelimit.RateLimitExceeded):
            ratelimit.request_with_backoff(
                client, "GET", "https://example.test/z",
                limiter=lim, max_retries=2, sleep=lambda s: None,
            )


@respx.mock
def test_calls_are_logged(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    respx.get("https://example.test/w").mock(return_value=httpx.Response(200, json={}))
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        ratelimit.request_with_backoff(
            client, "GET", "https://example.test/w", limiter=lim, con=con, source="yahoo"
        )

    n = con.execute("SELECT count(*) FROM api_call_log WHERE source = 'yahoo'").fetchone()[0]
    assert n == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_ratelimit.py -v`
Expected: FAIL with `ImportError: cannot import name 'ratelimit'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/data/ratelimit.py`:

```python
"""Token bucket and backoff. Connection reset is throttling, not a transport error."""
from __future__ import annotations

import random
import time
from collections import deque
from datetime import datetime, timezone

import duckdb
import httpx

#: Deliberately conservative: Yahoo publishes no limit anywhere.
YAHOO_RATE = 1 / 1.5
YAHOO_BURST = 5
YAHOO_HOURLY_CAP = 600

#: Yahoo throttles by closing the connection, not by returning 429.
THROTTLE_EXCEPTIONS: tuple[type[Exception], ...] = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ConnectError,
    httpx.ReadTimeout,
)

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class RateLimitExceeded(RuntimeError):
    """Raised when backoff is exhausted."""


class RateLimiter:
    def __init__(
        self,
        rate_per_sec: float = YAHOO_RATE,
        burst: int = YAHOO_BURST,
        hourly_cap: int = YAHOO_HOURLY_CAP,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self.rate = rate_per_sec
        self.burst = burst
        self.hourly_cap = hourly_cap
        self._sleep = sleep
        self._clock = clock
        self._tokens = float(burst)
        self._last = clock()
        self._hour: deque[float] = deque()

    def acquire(self) -> None:
        now = self._clock()
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now

        if self._tokens < 1.0:
            wait = (1.0 - self._tokens) / self.rate
            self._sleep(wait)
            now = self._clock()
            self._tokens = min(self.burst, self._tokens + wait * self.rate)
            self._last = now
        self._tokens -= 1.0

        while self._hour and now - self._hour[0] > 3600:
            self._hour.popleft()
        if len(self._hour) >= self.hourly_cap:
            wait = 3600 - (now - self._hour[0]) + 0.001
            self._sleep(wait)
            now = self._clock()
            while self._hour and now - self._hour[0] > 3600:
                self._hour.popleft()
        self._hour.append(now)


def _log(con, source, url, status, latency_ms, error_kind, retry_count) -> None:
    if con is None:
        return
    con.execute(
        "INSERT INTO api_call_log (called_at, source, endpoint, status_code,"
        " latency_ms, error_kind, retry_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [datetime.now(timezone.utc), source, str(url), status, latency_ms,
         error_kind, retry_count],
    )


def request_with_backoff(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    limiter: RateLimiter,
    con: duckdb.DuckDBPyConnection | None = None,
    source: str = "yahoo",
    max_retries: int = 5,
    sleep=time.sleep,
    **kwargs,
) -> httpx.Response:
    last_error: str | None = None

    for attempt in range(max_retries + 1):
        limiter.acquire()
        started = time.monotonic()
        try:
            resp = client.request(method, url, **kwargs)
        except THROTTLE_EXCEPTIONS as exc:
            latency = int((time.monotonic() - started) * 1000)
            last_error = type(exc).__name__
            _log(con, source, url, None, latency, last_error, attempt)
        else:
            latency = int((time.monotonic() - started) * 1000)
            if resp.status_code not in RETRY_STATUS:
                _log(con, source, url, resp.status_code, latency, None, attempt)
                return resp
            last_error = f"HTTP {resp.status_code}"
            _log(con, source, url, resp.status_code, latency, last_error, attempt)

        if attempt == max_retries:
            break
        backoff = min(60.0, (2**attempt)) * random.random()
        sleep(backoff)

    raise RateLimitExceeded(f"{method} {url} failed after {max_retries} retries: {last_error}")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_ratelimit.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add ffdraft/data/ratelimit.py tests/test_ratelimit.py
git commit -m "feat: rate limiter treating connection reset as throttling"
```

---

## Task 12: Token store with cross-process lock

**Files:**
- Create: `ffdraft/auth/__init__.py`, `ffdraft/auth/token_store.py`
- Create: `tests/test_token_store.py`

**Interfaces:**
- Consumes: `Config` (Task 1)
- Produces:
  - `TokenBundle` dataclass: `access_token, refresh_token, token_type, expires_at (float epoch), granted_scope, obtained_at, yahoo_guid` with `.is_expired(skew: int = 300, now: float | None = None) -> bool`, `.to_json() -> str`, `.from_json(s) -> TokenBundle` (classmethod)
  - `TokenStore(cfg, service="ffdraft", username="yahoo_token")` with `.load() -> TokenBundle | None`, `.save(b) -> None`, `.clear() -> None`, `.lock()` (context manager), `.refresh_if_needed(refresher: Callable[[TokenBundle], TokenBundle]) -> TokenBundle`

**The lock is the point.** Yahoo rotates refresh tokens; from Phase 3 the dashboard and MCP
server share this credential. `refresh_if_needed` re-reads *inside* the lock so a second
process never refreshes a token the first already rotated.

- [ ] **Step 1: Write the failing test**

Create `tests/test_token_store.py`:

```python
import json

import pytest

from ffdraft.auth.token_store import TokenBundle, TokenStore


@pytest.fixture(autouse=True)
def fake_keyring(monkeypatch):
    """In-memory keyring so tests never touch Windows Credential Manager."""
    store: dict[tuple[str, str], str] = {}

    def set_password(service, username, password):
        store[(service, username)] = password

    def get_password(service, username):
        return store.get((service, username))

    def delete_password(service, username):
        store.pop((service, username), None)

    import keyring

    monkeypatch.setattr(keyring, "set_password", set_password)
    monkeypatch.setattr(keyring, "get_password", get_password)
    monkeypatch.setattr(keyring, "delete_password", delete_password)
    return store


def _bundle(**kw) -> TokenBundle:
    base = dict(access_token="at", refresh_token="rt", token_type="bearer",
                expires_at=10_000.0, granted_scope="fspt-w", obtained_at=6_400.0,
                yahoo_guid="GUID")
    base.update(kw)
    return TokenBundle(**base)


def test_save_and_load_round_trip(cfg):
    store = TokenStore(cfg)
    store.save(_bundle())
    loaded = store.load()
    assert loaded == _bundle()


def test_load_returns_none_when_absent(cfg):
    assert TokenStore(cfg).load() is None


def test_clear_removes_bundle(cfg):
    store = TokenStore(cfg)
    store.save(_bundle())
    store.clear()
    assert store.load() is None


def test_is_expired_respects_skew():
    b = _bundle(expires_at=1000.0)
    assert b.is_expired(skew=300, now=800.0) is True
    assert b.is_expired(skew=300, now=600.0) is False


def test_refresh_is_skipped_when_token_is_fresh(cfg):
    store = TokenStore(cfg)
    store.save(_bundle(expires_at=1e12))
    calls = {"n": 0}

    def refresher(old):
        calls["n"] += 1
        return _bundle(access_token="new")

    result = store.refresh_if_needed(refresher)
    assert calls["n"] == 0
    assert result.access_token == "at"


def test_refresh_runs_when_expired(cfg):
    store = TokenStore(cfg)
    store.save(_bundle(expires_at=0.0))

    def refresher(old):
        return _bundle(access_token="new", refresh_token="rt2", expires_at=1e12)

    result = store.refresh_if_needed(refresher)
    assert result.access_token == "new"
    assert store.load().refresh_token == "rt2"


def test_second_process_does_not_double_refresh(cfg):
    """Simulates the dashboard and MCP server racing. Exactly one refresh may occur."""
    store = TokenStore(cfg)
    store.save(_bundle(expires_at=0.0))
    calls = {"n": 0}

    def refresher(old):
        calls["n"] += 1
        return _bundle(access_token="new", refresh_token="rt2", expires_at=1e12)

    first = store.refresh_if_needed(refresher)
    # A separate TokenStore instance stands in for the second process.
    second = TokenStore(cfg).refresh_if_needed(refresher)

    assert calls["n"] == 1
    assert first.access_token == second.access_token == "new"


def test_refresh_raises_when_no_bundle(cfg):
    with pytest.raises(RuntimeError, match="no stored token"):
        TokenStore(cfg).refresh_if_needed(lambda old: _bundle())


def test_bundle_json_is_stable(cfg):
    b = _bundle()
    assert json.loads(b.to_json())["granted_scope"] == "fspt-w"
    assert TokenBundle.from_json(b.to_json()) == b
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_token_store.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.auth'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/auth/__init__.py` (empty), then `ffdraft/auth/token_store.py`:

```python
"""Token persistence. The cross-process lock is the load-bearing part (design 4.2)."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Callable

import keyring
from filelock import FileLock

from ffdraft.config import Config

SERVICE = "ffdraft"
USERNAME = "yahoo_token"
LOCK_TIMEOUT = 30.0
#: Refresh this many seconds before actual expiry.
DEFAULT_SKEW = 300


@dataclass(frozen=True)
class TokenBundle:
    access_token: str
    refresh_token: str
    token_type: str
    expires_at: float
    granted_scope: str
    obtained_at: float
    yahoo_guid: str | None = None

    def is_expired(self, skew: int = DEFAULT_SKEW, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) >= (self.expires_at - skew)

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, s: str) -> "TokenBundle":
        return cls(**json.loads(s))


class TokenStore:
    def __init__(self, cfg: Config, service: str = SERVICE, username: str = USERNAME) -> None:
        self.cfg = cfg
        self.service = service
        self.username = username
        self._lock_path = cfg.data_dir / "token.lock"

    @contextmanager
    def lock(self):
        with FileLock(str(self._lock_path), timeout=LOCK_TIMEOUT):
            yield

    def load(self) -> TokenBundle | None:
        raw = keyring.get_password(self.service, self.username)
        return TokenBundle.from_json(raw) if raw else None

    def save(self, bundle: TokenBundle) -> None:
        keyring.set_password(self.service, self.username, bundle.to_json())

    def clear(self) -> None:
        keyring.delete_password(self.service, self.username)

    def refresh_if_needed(
        self, refresher: Callable[[TokenBundle], TokenBundle]
    ) -> TokenBundle:
        """Read-modify-write under the lock, re-reading inside so we never double-refresh."""
        with self.lock():
            bundle = self.load()
            if bundle is None:
                raise RuntimeError("no stored token -- run `ffdraft auth login`")
            if not bundle.is_expired():
                return bundle
            refreshed = refresher(bundle)
            self.save(refreshed)
            return refreshed
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_token_store.py -v`
Expected: 9 passed

- [ ] **Step 5: Commit**

```bash
git add ffdraft/auth/ tests/test_token_store.py
git commit -m "feat: token store with cross-process refresh lock"
```

---

## Task 13: Yahoo OAuth (oob flow, refresh, scope probe)

**Files:**
- Create: `ffdraft/auth/yahoo_oauth.py`
- Create: `tests/test_yahoo_oauth.py`

**Interfaces:**
- Consumes: `Config` (Task 1), `TokenBundle`/`TokenStore` (Task 12)
- Produces:
  - `AUTH_URL`, `TOKEN_URL`, `REDIRECT_OOB = "oob"`, `REQUESTED_SCOPE = "fspt-w"`
  - `build_authorize_url(client_id: str, state: str) -> str`
  - `exchange_code(client_id, client_secret, code, *, client: httpx.Client, now: float | None = None) -> TokenBundle`
  - `refresh_token(client_id, client_secret, bundle, *, client, now=None) -> TokenBundle`
  - `ensure_token(cfg, store, *, client) -> TokenBundle`
  - `has_write_scope(bundle) -> bool`

**Scope probe (§4.1.4):** we request `fspt-w` and record what Yahoo *granted*. **No write is
ever issued.**

- [ ] **Step 1: Write the failing test**

Create `tests/test_yahoo_oauth.py`:

```python
import base64
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from ffdraft.auth import yahoo_oauth as yo
from ffdraft.auth.token_store import TokenBundle, TokenStore

TOKEN_RESPONSE = {
    "access_token": "AT", "refresh_token": "RT", "token_type": "bearer",
    "expires_in": 3600, "xoauth_yahoo_guid": "GUID", "scope": "fspt-w",
}


def test_authorize_url_uses_oob_and_requests_write():
    url = yo.build_authorize_url("CID", state="nonce123")
    q = parse_qs(urlparse(url).query)
    assert q["redirect_uri"] == ["oob"]
    assert q["response_type"] == ["code"]
    assert q["client_id"] == ["CID"]
    assert q["state"] == ["nonce123"]


@respx.mock
def test_exchange_code_sends_basic_auth():
    route = respx.post(yo.TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN_RESPONSE))
    with httpx.Client() as client:
        bundle = yo.exchange_code("CID", "SECRET", "THECODE", client=client, now=1000.0)

    sent = route.calls[0].request
    expected = base64.b64encode(b"CID:SECRET").decode()
    assert sent.headers["authorization"] == f"Basic {expected}"
    body = parse_qs(sent.content.decode())
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["THECODE"]
    assert body["redirect_uri"] == ["oob"]
    assert bundle.access_token == "AT"
    assert bundle.expires_at == 4600.0


@respx.mock
def test_exchange_code_records_granted_scope():
    respx.post(yo.TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN_RESPONSE))
    with httpx.Client() as client:
        bundle = yo.exchange_code("CID", "SECRET", "C", client=client, now=0.0)
    assert bundle.granted_scope == "fspt-w"
    assert yo.has_write_scope(bundle) is True


@respx.mock
def test_read_only_grant_is_detected():
    """Design 2.2 Finding A -- Yahoo may now grant read only."""
    payload = dict(TOKEN_RESPONSE, scope="fspt-r")
    respx.post(yo.TOKEN_URL).mock(return_value=httpx.Response(200, json=payload))
    with httpx.Client() as client:
        bundle = yo.exchange_code("CID", "SECRET", "C", client=client, now=0.0)
    assert bundle.granted_scope == "fspt-r"
    assert yo.has_write_scope(bundle) is False


@respx.mock
def test_refresh_discards_rotated_refresh_token():
    payload = dict(TOKEN_RESPONSE, access_token="AT2", refresh_token="RT2")
    respx.post(yo.TOKEN_URL).mock(return_value=httpx.Response(200, json=payload))
    old = TokenBundle("AT", "RT", "bearer", 0.0, "fspt-w", 0.0, "GUID")
    with httpx.Client() as client:
        new = yo.refresh_token("CID", "SECRET", old, client=client, now=100.0)
    assert new.access_token == "AT2"
    assert new.refresh_token == "RT2"


@respx.mock
def test_refresh_keeps_old_refresh_token_when_not_rotated():
    payload = {k: v for k, v in TOKEN_RESPONSE.items() if k != "refresh_token"}
    respx.post(yo.TOKEN_URL).mock(return_value=httpx.Response(200, json=payload))
    old = TokenBundle("AT", "RT", "bearer", 0.0, "fspt-w", 0.0, "GUID")
    with httpx.Client() as client:
        new = yo.refresh_token("CID", "SECRET", old, client=client, now=0.0)
    assert new.refresh_token == "RT"


@respx.mock
def test_invalid_grant_raises_reauth_error():
    respx.post(yo.TOKEN_URL).mock(
        return_value=httpx.Response(400, json={"error": "invalid_grant"})
    )
    old = TokenBundle("AT", "RT", "bearer", 0.0, "fspt-w", 0.0, "GUID")
    with httpx.Client() as client:
        with pytest.raises(yo.ReauthRequired):
            yo.refresh_token("CID", "SECRET", old, client=client)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_yahoo_oauth.py -v`
Expected: FAIL with `ImportError: cannot import name 'yahoo_oauth'`

- [ ] **Step 3: Write the implementation**

Create `ffdraft/auth/yahoo_oauth.py`:

```python
"""Yahoo OAuth2 via the oob flow -- no listener, no TLS cert, no browser warning."""
from __future__ import annotations

import base64
import time
from urllib.parse import urlencode

import httpx

from ffdraft.auth.token_store import TokenBundle, TokenStore
from ffdraft.config import Config

AUTH_URL = "https://api.login.yahoo.com/oauth2/request_auth"
TOKEN_URL = "https://api.login.yahoo.com/oauth2/get_token"
REDIRECT_OOB = "oob"
#: We request write purely to observe what Yahoo grants. No write is ever issued.
REQUESTED_SCOPE = "fspt-w"


class ReauthRequired(RuntimeError):
    """The grant was revoked or expired. A human must re-run `ffdraft auth login`."""


def build_authorize_url(client_id: str, state: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT_OOB,
        "response_type": "code",
        "state": state,
        "scope": REQUESTED_SCOPE,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def _basic_auth(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def _post_token(client, client_id, client_secret, data) -> dict:
    resp = client.post(
        TOKEN_URL,
        data=data,
        headers={
            "Authorization": _basic_auth(client_id, client_secret),
            "Content-Type": "application/x-www-form-urlencoded",
        },
        timeout=30.0,
    )
    if resp.status_code == 400 and "invalid_grant" in resp.text:
        raise ReauthRequired(
            "Yahoo rejected the grant (invalid_grant). Run `ffdraft auth login` again."
        )
    resp.raise_for_status()
    return resp.json()


def _to_bundle(payload: dict, *, fallback_refresh: str | None, now: float) -> TokenBundle:
    return TokenBundle(
        access_token=payload["access_token"],
        # Yahoo may rotate; if it does, the old token must be discarded.
        refresh_token=payload.get("refresh_token") or fallback_refresh or "",
        token_type=payload.get("token_type", "bearer"),
        expires_at=now + float(payload.get("expires_in", 3600)),
        granted_scope=payload.get("scope", ""),
        obtained_at=now,
        yahoo_guid=payload.get("xoauth_yahoo_guid"),
    )


def exchange_code(
    client_id: str,
    client_secret: str,
    code: str,
    *,
    client: httpx.Client,
    now: float | None = None,
) -> TokenBundle:
    now = time.time() if now is None else now
    payload = _post_token(client, client_id, client_secret, {
        "grant_type": "authorization_code",
        "redirect_uri": REDIRECT_OOB,
        "code": code,
    })
    return _to_bundle(payload, fallback_refresh=None, now=now)


def refresh_token(
    client_id: str,
    client_secret: str,
    bundle: TokenBundle,
    *,
    client: httpx.Client,
    now: float | None = None,
) -> TokenBundle:
    now = time.time() if now is None else now
    payload = _post_token(client, client_id, client_secret, {
        "grant_type": "refresh_token",
        "redirect_uri": REDIRECT_OOB,
        "refresh_token": bundle.refresh_token,
    })
    return _to_bundle(payload, fallback_refresh=bundle.refresh_token, now=now)


def has_write_scope(bundle: TokenBundle) -> bool:
    """Scope probe result (design 4.1.4). Observation only -- never acted on."""
    return "fspt-w" in (bundle.granted_scope or "")


def ensure_token(cfg: Config, store: TokenStore, *, client: httpx.Client) -> TokenBundle:
    if not cfg.yahoo_client_id or not cfg.yahoo_client_secret:
        raise RuntimeError("YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET missing from .env")
    return store.refresh_if_needed(
        lambda old: refresh_token(cfg.yahoo_client_id, cfg.yahoo_client_secret, old, client=client)
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_yahoo_oauth.py -v`
Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add ffdraft/auth/yahoo_oauth.py tests/test_yahoo_oauth.py
git commit -m "feat: yahoo oauth oob flow with write-scope probe"
```

---

## Task 14: Yahoo adapter — game key, settings, stat categories, player universe

**Files:**
- Create: `ffdraft/data/sources/yahoo.py`
- Create: `tests/fixtures/yahoo_game.json`, `tests/fixtures/yahoo_stat_categories.json`, `tests/fixtures/yahoo_league_settings.json`, `tests/fixtures/yahoo_players_page1.json`, `tests/fixtures/yahoo_players_page2.json`
- Create: `tests/test_sources_yahoo.py`

**Interfaces:**
- Consumes: `RateLimiter`/`request_with_backoff` (Task 11), `normalize` (Task 4)
- Produces:
  - `BASE = "https://fantasysports.yahooapis.com/fantasy/v2"`, `PAGE_SIZE = 25`
  - `get_game_key(client, *, limiter, con=None) -> str`
  - `get_stat_categories(client, game_key, *, limiter, con=None) -> tuple[pl.DataFrame, bytes]`
  - `get_league_settings(client, league_key, *, limiter, con=None) -> tuple[dict, bytes]`
  - `iter_league_players(client, league_key, *, limiter, con=None, max_pages=200) -> Iterator[dict]`
  - `players_to_records(players: list[dict]) -> pl.DataFrame` emitting the Task 8 `UNIVERSE_COLUMNS`

**Pagination caps at 25 per request.** Stop when a page returns fewer than 25.

- [ ] **Step 1: Capture the fixtures**

After Task 13 gives you a token, run each request once and save the raw JSON. Scrub manager
names and guids from the settings fixture before committing (design §10).

```bash
uv run python - <<'PY'
import httpx, json, os
from ffdraft.config import load_config
from ffdraft.auth.token_store import TokenStore
cfg = load_config()
tok = TokenStore(cfg).load()
h = {"Authorization": f"Bearer {tok.access_token}"}
B = "https://fantasysports.yahooapis.com/fantasy/v2"
with httpx.Client(headers=h) as c:
    for name, url in [
        ("yahoo_game", f"{B}/game/nfl?format=json"),
    ]:
        json.dump(c.get(url).json(), open(f"tests/fixtures/{name}.json","w"), indent=1)
PY
```

Repeat for `stat_categories`, `league_settings`, and two pages of `players` once `game_key`
and `league_key` are known.

- [ ] **Step 2: Write the failing test**

Create `tests/test_sources_yahoo.py`:

```python
import json

import httpx
import pytest
import respx

from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources import yahoo


@pytest.fixture
def limiter():
    return RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000, sleep=lambda s: None)


@respx.mock
def test_get_game_key_is_discovered_not_hardcoded(fixtures_dir, limiter):
    payload = json.loads((fixtures_dir / "yahoo_game.json").read_text())
    respx.get(f"{yahoo.BASE}/game/nfl").mock(return_value=httpx.Response(200, json=payload))
    with httpx.Client() as client:
        key = yahoo.get_game_key(client, limiter=limiter)
    assert key.isdigit()


@respx.mock
def test_stat_categories_parsed(fixtures_dir, limiter):
    payload = json.loads((fixtures_dir / "yahoo_stat_categories.json").read_text())
    respx.get(url__startswith=f"{yahoo.BASE}/game/").mock(
        return_value=httpx.Response(200, json=payload)
    )
    with httpx.Client() as client:
        df, raw = yahoo.get_stat_categories(client, "999", limiter=limiter)
    assert {"stat_id", "display_name"}.issubset(set(df.columns))
    assert df.height > 0
    assert isinstance(raw, bytes)


@respx.mock
def test_league_settings_returns_dict_and_raw(fixtures_dir, limiter):
    payload = json.loads((fixtures_dir / "yahoo_league_settings.json").read_text())
    respx.get(url__startswith=f"{yahoo.BASE}/league/").mock(
        return_value=httpx.Response(200, json=payload)
    )
    with httpx.Client() as client:
        settings, raw = yahoo.get_league_settings(client, "999.l.1", limiter=limiter)
    assert isinstance(settings, dict)
    assert isinstance(raw, bytes)


@respx.mock
def test_player_pagination_stops_on_short_page(fixtures_dir, limiter):
    page1 = json.loads((fixtures_dir / "yahoo_players_page1.json").read_text())
    page2 = json.loads((fixtures_dir / "yahoo_players_page2.json").read_text())
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        return httpx.Response(200, json=page1 if calls["n"] == 1 else page2)

    respx.get(url__startswith=f"{yahoo.BASE}/league/").mock(side_effect=responder)
    with httpx.Client() as client:
        players = list(yahoo.iter_league_players(client, "999.l.1", limiter=limiter))

    assert len(players) > 0
    # Page 2 is short, so exactly two requests should have been made.
    assert calls["n"] == 2


def test_players_to_records_shape():
    players = [{"player_id": "12345", "name": {"full": "Josh Allen"},
                "display_position": "QB", "editorial_team_abbr": "BUF"}]
    out = yahoo.players_to_records(players)
    assert out.columns == ["source_player_id", "display_name", "merge_name",
                           "position", "team_abbr"]
    assert out["merge_name"][0] == "joshallen"


def test_players_to_records_normalizes_defense():
    players = [{"player_id": "100024", "name": {"full": "New York Giants"},
                "display_position": "DEF", "editorial_team_abbr": "NYG"}]
    out = yahoo.players_to_records(players)
    assert out["position"][0] == "DST"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_sources_yahoo.py -v`
Expected: FAIL with `ImportError: cannot import name 'yahoo'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/data/sources/yahoo.py`:

```python
"""Yahoo Fantasy adapter. Read-only. Player collection pages cap at 25."""
from __future__ import annotations

from typing import Iterator

import duckdb
import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.data.sources.sleeper import UNIVERSE_COLUMNS
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

BASE = "https://fantasysports.yahooapis.com/fantasy/v2"
#: Yahoo caps the players collection at 25 records per request.
PAGE_SIZE = 25


def _get(client, url, *, limiter, con, params=None) -> httpx.Response:
    return request_with_backoff(
        client, "GET", url, limiter=limiter, con=con, source="yahoo",
        params={**(params or {}), "format": "json"},
    )


def _walk(node, key: str):
    """Yahoo's JSON alternates dicts and integer-keyed dicts. Find every value for `key`."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                yield v
            yield from _walk(v, key)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item, key)


def get_game_key(
    client: httpx.Client, *, limiter: RateLimiter, con: duckdb.DuckDBPyConnection | None = None
) -> str:
    """Discover the current NFL game_key at runtime. Never hardcode it -- it changes yearly."""
    resp = _get(client, f"{BASE}/game/nfl", limiter=limiter, con=con)
    for value in _walk(resp.json(), "game_key"):
        if isinstance(value, str) and value.isdigit():
            return value
    raise RuntimeError("could not discover NFL game_key from /game/nfl")


def get_stat_categories(
    client: httpx.Client, game_key: str, *, limiter: RateLimiter, con=None
) -> tuple[pl.DataFrame, bytes]:
    resp = _get(client, f"{BASE}/game/{game_key}/stat_categories", limiter=limiter, con=con)
    rows = []
    for stat in _walk(resp.json(), "stat"):
        if isinstance(stat, dict) and "stat_id" in stat:
            rows.append(
                {
                    "stat_id": int(stat["stat_id"]),
                    "name": stat.get("name", ""),
                    "display_name": stat.get("display_name", ""),
                    "position_types": ",".join(
                        str(p) for p in _walk(stat, "position_type") if isinstance(p, str)
                    ),
                }
            )
    schema = {"stat_id": pl.Int64, "name": pl.Utf8, "display_name": pl.Utf8,
              "position_types": pl.Utf8}
    return pl.DataFrame(rows, schema=schema), resp.content


def get_league_settings(
    client: httpx.Client, league_key: str, *, limiter: RateLimiter, con=None
) -> tuple[dict, bytes]:
    """Returns (parsed settings dict, raw body). Raw is retention_class='yahoo_user'."""
    resp = _get(client, f"{BASE}/league/{league_key}/settings", limiter=limiter, con=con)
    payload = resp.json()
    settings = next(iter(_walk(payload, "settings")), {})
    if isinstance(settings, list) and settings:
        settings = settings[0]
    return (settings if isinstance(settings, dict) else {}), resp.content


def iter_league_players(
    client: httpx.Client,
    league_key: str,
    *,
    limiter: RateLimiter,
    con=None,
    max_pages: int = 200,
) -> Iterator[dict]:
    start = 0
    for _ in range(max_pages):
        resp = _get(
            client,
            f"{BASE}/league/{league_key}/players;start={start};count={PAGE_SIZE}",
            limiter=limiter, con=con,
        )
        page = [p for p in _walk(resp.json(), "player") if isinstance(p, dict) and "player_id" in p]
        # Yahoo nests each player as a list of fragments; flatten defensively.
        if not page:
            page = [
                frag
                for group in _walk(resp.json(), "player")
                if isinstance(group, list)
                for frag in group
                if isinstance(frag, dict) and "player_id" in frag
            ]
        yield from page
        if len(page) < PAGE_SIZE:
            return
        start += PAGE_SIZE


def players_to_records(players: list[dict]) -> pl.DataFrame:
    rows = []
    for p in players:
        name = p.get("name", {})
        full = name.get("full") if isinstance(name, dict) else None
        if not full:
            continue
        rows.append(
            {
                "source_player_id": str(p["player_id"]),
                "display_name": full,
                "merge_name": merge_name(full),
                "position": normalize_position(p.get("display_position") or ""),
                "team_abbr": normalize_team(p.get("editorial_team_abbr") or ""),
            }
        )
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in UNIVERSE_COLUMNS})
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_sources_yahoo.py -v`
Expected: 6 passed

If `_walk` does not find players in your captured fixture, print the fixture's top-level keys
and adjust — Yahoo's nesting varies by resource, and **the fixture is the contract**.

- [ ] **Step 6: Commit**

```bash
git add ffdraft/data/sources/yahoo.py tests/fixtures/yahoo_*.json tests/test_sources_yahoo.py
git commit -m "feat: yahoo adapter with 25-per-page player pagination"
```

---

## Task 15: league.toml generation with diff/accept

**Files:**
- Create: `ffdraft/league/__init__.py`, `ffdraft/league/stat_vocab.py`, `ffdraft/league/settings.py`
- Create: `data/registry/stat_vocab.csv`
- Create: `tests/test_league_settings.py`

**Interfaces:**
- Consumes: Yahoo settings dict + stat categories frame (Task 14)
- Produces:
  - `stat_vocab.generate_stub(stat_cats: pl.DataFrame) -> str` (CSV text)
  - `stat_vocab.load_vocab(cfg) -> dict[int, str]`
  - `settings.build_league_toml(league_key, settings, stat_cats, vocab, *, generated_at) -> str`
  - `settings.diff_toml(existing: str, generated: str) -> str`
  - `settings.write_generated(cfg, text) -> Path`

**Never invent `stat_id` values.** The vocabulary is seeded from the live pull and
hand-annotated; unmapped stats stay unmapped and are reported.

- [ ] **Step 1: Write the failing test**

Create `tests/test_league_settings.py`:

```python
import tomllib

import polars as pl

from ffdraft.league import settings as ls
from ffdraft.league import stat_vocab

STAT_CATS = pl.DataFrame(
    {
        "stat_id": [4, 5, 9999],
        "name": ["Passing Yards", "Passing Touchdowns", "Obscure Stat"],
        "display_name": ["Pass Yds", "Pass TD", "Obs"],
        "position_types": ["O", "O", "O"],
    }
)

YAHOO_SETTINGS = {
    "num_teams": "12",
    "scoring_type": "head",
    "uses_fractional_points": "1",
    "uses_negative_points": "1",
    "roster_positions": [
        {"roster_position": {"position": "QB", "count": 1}},
        {"roster_position": {"position": "RB", "count": 2}},
        {"roster_position": {"position": "W/R/T", "count": 1}},
        {"roster_position": {"position": "DEF", "count": 1}},
    ],
    "stat_modifiers": {
        "stats": [
            {"stat": {"stat_id": "4", "value": "0.04"}},
            {"stat": {"stat_id": "5", "value": "4"}},
        ]
    },
}


def test_generate_stub_lists_every_stat():
    csv_text = stat_vocab.generate_stub(STAT_CATS)
    assert "stat_id,canonical_stat,display_name" in csv_text
    assert csv_text.count("\n") >= 4  # header + 3 stats


def test_load_vocab_reads_annotated_entries(cfg):
    (cfg.registry_dir / "stat_vocab.csv").write_text(
        "stat_id,canonical_stat,display_name\n4,pass_yds,Pass Yds\n5,,Pass TD\n",
        encoding="utf-8",
    )
    vocab = stat_vocab.load_vocab(cfg)
    assert vocab == {4: "pass_yds"}  # blank canonical_stat is skipped


def test_build_league_toml_is_valid_toml():
    text = ls.build_league_toml(
        "461.l.12345", YAHOO_SETTINGS, STAT_CATS, {4: "pass_yds", 5: "pass_td"},
        generated_at="2026-08-18T14:02:11Z",
    )
    parsed = tomllib.loads(text)
    assert parsed["league"]["league_key"] == "461.l.12345"
    assert parsed["league"]["num_teams"] == 12


def test_scoring_carries_both_stat_id_and_canonical_name():
    text = ls.build_league_toml(
        "461.l.12345", YAHOO_SETTINGS, STAT_CATS, {4: "pass_yds", 5: "pass_td"},
        generated_at="2026-08-18T14:02:11Z",
    )
    scoring = {s["stat_id"]: s for s in tomllib.loads(text)["scoring"]}
    assert scoring[4]["canonical_stat"] == "pass_yds"
    assert scoring[4]["points_per_unit"] == 0.04
    assert scoring[5]["display_name"] == "Pass TD"


def test_unmapped_stat_is_marked_not_dropped():
    text = ls.build_league_toml(
        "461.l.12345", YAHOO_SETTINGS, STAT_CATS, {4: "pass_yds"},
        generated_at="2026-08-18T14:02:11Z",
    )
    scoring = {s["stat_id"]: s for s in tomllib.loads(text)["scoring"]}
    assert scoring[5]["canonical_stat"] == ""


def test_roster_slots_parsed():
    text = ls.build_league_toml(
        "461.l.12345", YAHOO_SETTINGS, STAT_CATS, {}, generated_at="2026-08-18T14:02:11Z"
    )
    slots = {s["position"]: s["count"] for s in tomllib.loads(text)["roster_slots"]}
    assert slots == {"QB": 1, "RB": 2, "W/R/T": 1, "DST": 1}


def test_diff_is_empty_for_identical_documents():
    text = ls.build_league_toml(
        "461.l.12345", YAHOO_SETTINGS, STAT_CATS, {}, generated_at="2026-08-18T14:02:11Z"
    )
    assert ls.diff_toml(text, text) == ""


def test_diff_reports_a_changed_scoring_value():
    a = ls.build_league_toml("461.l.12345", YAHOO_SETTINGS, STAT_CATS, {},
                             generated_at="2026-08-18T14:02:11Z")
    changed = {**YAHOO_SETTINGS,
               "stat_modifiers": {"stats": [{"stat": {"stat_id": "4", "value": "0.05"}},
                                            {"stat": {"stat_id": "5", "value": "4"}}]}}
    b = ls.build_league_toml("461.l.12345", changed, STAT_CATS, {},
                             generated_at="2026-08-18T14:02:11Z")
    assert "0.05" in ls.diff_toml(a, b)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_league_settings.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.league'`

- [ ] **Step 3: Write stat_vocab.py**

Create `ffdraft/league/__init__.py` (empty), then `ffdraft/league/stat_vocab.py`:

```python
"""Canonical stat vocabulary. Seeded from the live pull -- stat_ids are never invented.

Phase 1 EXTENDS this vocabulary; it must not redefine it (design 4.3).
"""
from __future__ import annotations

import csv
import io

import polars as pl

from ffdraft.config import Config

VOCAB_FILENAME = "stat_vocab.csv"


def generate_stub(stat_cats: pl.DataFrame) -> str:
    """Emit an unmapped CSV stub for hand-annotation."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["stat_id", "canonical_stat", "display_name"])
    for row in stat_cats.sort("stat_id").iter_rows(named=True):
        writer.writerow([row["stat_id"], "", row.get("display_name", "")])
    return buf.getvalue()


def load_vocab(cfg: Config) -> dict[int, str]:
    """Load stat_id -> canonical_stat. Blank annotations are skipped, not defaulted."""
    path = cfg.registry_dir / VOCAB_FILENAME
    vocab: dict[int, str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                canonical = (row.get("canonical_stat") or "").strip()
                if canonical:
                    vocab[int(row["stat_id"])] = canonical
    return vocab
```

- [ ] **Step 4: Write settings.py**

Create `ffdraft/league/settings.py`:

```python
"""Yahoo settings -> league.toml. Regeneration diffs; it never clobbers hand edits."""
from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

import polars as pl

from ffdraft.config import Config
from ffdraft.identity.normalize import normalize_position

GENERATED_FILENAME = "league.generated.toml"


def _iter_wrapped(items: Any, key: str) -> list[dict]:
    """Yahoo wraps list entries as [{'roster_position': {...}}, ...]."""
    out = []
    for item in items or []:
        if isinstance(item, dict):
            out.append(item.get(key, item))
    return out


def _quote(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_league_toml(
    league_key: str,
    settings: dict,
    stat_cats: pl.DataFrame,
    vocab: dict[int, str],
    *,
    generated_at: str,
) -> str:
    names = {
        int(r["stat_id"]): r.get("display_name", "")
        for r in stat_cats.iter_rows(named=True)
    }

    lines = [
        "[league]",
        f"league_key = {_quote(league_key)}",
        f"name = {_quote(settings.get('name', ''))}",
        f"num_teams = {int(settings.get('num_teams', 0))}",
        f"scoring_type = {_quote(settings.get('scoring_type', ''))}",
        f"fractional_points = {str(settings.get('uses_fractional_points') == '1').lower()}",
        f"negative_points = {str(settings.get('uses_negative_points') == '1').lower()}",
        f"generated_at = {_quote(generated_at)}",
        "",
    ]

    for rp in _iter_wrapped(settings.get("roster_positions"), "roster_position"):
        position = normalize_position(str(rp.get("position", "")))
        lines += ["[[roster_slots]]", f"position = {_quote(position)}",
                  f"count = {int(rp.get('count', 0))}", ""]

    modifiers = settings.get("stat_modifiers", {}) or {}
    for st in _iter_wrapped(modifiers.get("stats"), "stat"):
        stat_id = int(st.get("stat_id"))
        lines += [
            "[[scoring]]",
            f"stat_id = {stat_id}",
            f"canonical_stat = {_quote(vocab.get(stat_id, ''))}",
            f"display_name = {_quote(names.get(stat_id, ''))}",
            f"points_per_unit = {float(st.get('value', 0))}",
            "",
        ]

    return "\n".join(lines).rstrip() + "\n"


def diff_toml(existing: str, generated: str) -> str:
    """Unified diff. Empty string means nothing changed."""
    delta = difflib.unified_diff(
        existing.splitlines(keepends=True),
        generated.splitlines(keepends=True),
        fromfile="league.toml",
        tofile="league.generated.toml",
    )
    return "".join(delta)


def write_generated(cfg: Config, text: str) -> Path:
    path = cfg.root / GENERATED_FILENAME
    path.write_text(text, encoding="utf-8")
    return path
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_league_settings.py -v`
Expected: 8 passed

- [ ] **Step 6: Commit**

```bash
git add ffdraft/league/ tests/test_league_settings.py
git commit -m "feat: league.toml generation with diff/accept and dual-keyed scoring"
```

---

## Task 16: FantasyPros adapter

**Files:**
- Create: `ffdraft/data/sources/fantasypros.py`
- Create: `tests/fixtures/fp_players.json`, `tests/fixtures/fp_consensus_rankings.json`
- Create: `tests/test_sources_fantasypros.py`

**Interfaces:**
- Consumes: `RateLimiter` (Task 11), `normalize` (Task 4)
- Produces:
  - `BASE = "https://api.fantasypros.com/public/v2/json"`
  - `fetch_players(client, api_key, *, limiter, con=None) -> tuple[dict, bytes]`
  - `fetch_consensus_rankings(client, api_key, season, *, limiter, con=None, position="ALL", scoring="PPR") -> tuple[dict, bytes]`
  - `players_to_records(payload) -> pl.DataFrame` with the Task 7 `SEED_COLUMNS`
  - `rankings_to_adp(rankings_payload, players_payload) -> pl.DataFrame` with `["fantasypros_id", "display_name", "merge_name", "position", "team_abbr", "adp", "ecr", "tier"]`

> **AS BUILT — `rankings_to_adp` needs BOTH payloads.** The live `consensus-rankings`
> response carries **no `adp` field of any kind**; real ADP lives on `/nfl/players` as
> `rank_adp_ppr`. The two are genuinely different metrics (Ja'Marr Chase: adp 3, ecr 1), so
> aliasing `rank_ecr` as `adp` would have been silently wrong. The second argument is
> required, following the Task 8 precedent where an optional lookup produced 170/170 empty
> values with no error.
  - `draft_relevant_ids(adp: pl.DataFrame, n: int) -> set[str]`

`draft_relevant_ids` is what makes exit criterion 3 computable — FantasyPros is Phase 0's only
ADP source.

- [ ] **Step 1: Capture the fixtures**

```bash
uv run python - <<'PY'
import httpx, json, os
key = os.environ["FANTASYPROS_API_KEY"]
B = "https://api.fantasypros.com/public/v2/json"
with httpx.Client(headers={"x-api-key": key}) as c:
    json.dump(c.get(f"{B}/nfl/players").json(), open("tests/fixtures/fp_players.json","w"), indent=1)
    r = c.get(f"{B}/nfl/2026/consensus-rankings", params={"position":"ALL","scoring":"PPR","type":"draft"})
    json.dump(r.json(), open("tests/fixtures/fp_consensus_rankings.json","w"), indent=1)
PY
```

Truncate both fixtures to ~200 entries before committing.

- [ ] **Step 2: Write the failing test**

Create `tests/test_sources_fantasypros.py`:

```python
import json

import httpx
import polars as pl
import pytest
import respx

from ffdraft.data.ratelimit import RateLimiter
from ffdraft.data.sources import fantasypros as fp


@pytest.fixture
def limiter():
    return RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000, sleep=lambda s: None)


@respx.mock
def test_fetch_players_sends_api_key(limiter):
    route = respx.get(f"{fp.BASE}/nfl/players").mock(
        return_value=httpx.Response(200, json={"players": []})
    )
    with httpx.Client() as client:
        fp.fetch_players(client, "KEY", limiter=limiter)
    assert route.calls[0].request.headers["x-api-key"] == "KEY"


def test_players_to_records_emits_seed_columns(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_players.json").read_text())
    out = fp.players_to_records(payload)
    assert {"source_player_id", "merge_name", "fantasypros_id"}.issubset(set(out.columns))
    assert out.height > 0


def test_rankings_to_adp_extracts_adp_and_tier(fixtures_dir):
    payload = json.loads((fixtures_dir / "fp_consensus_rankings.json").read_text())
    out = fp.rankings_to_adp(payload)
    assert {"fantasypros_id", "adp", "ecr", "tier"}.issubset(set(out.columns))
    assert out.height > 0


def test_draft_relevant_takes_top_n_by_adp():
    adp = pl.DataFrame(
        {
            "fantasypros_id": ["a", "b", "c", "d"],
            "adp": [1.0, 2.0, 3.0, 4.0],
            "position": ["RB", "WR", "QB", "TE"],
        }
    )
    assert fp.draft_relevant_ids(adp, n=2) == {"a", "b"}


def test_draft_relevant_always_includes_k_and_dst():
    """Exit criterion 3 requires every K and DST regardless of ADP."""
    adp = pl.DataFrame(
        {
            "fantasypros_id": ["a", "b", "kk", "dd"],
            "adp": [1.0, 2.0, 300.0, 400.0],
            "position": ["RB", "WR", "K", "DST"],
        }
    )
    assert fp.draft_relevant_ids(adp, n=2) == {"a", "b", "kk", "dd"}


def test_null_adp_sorts_last():
    adp = pl.DataFrame(
        {"fantasypros_id": ["a", "b"], "adp": [None, 5.0], "position": ["RB", "WR"]}
    )
    assert fp.draft_relevant_ids(adp, n=1) == {"b"}
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_sources_fantasypros.py -v`
Expected: FAIL with `ImportError: cannot import name 'fantasypros'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/data/sources/fantasypros.py`:

```python
"""FantasyPros adapter. Provides crosswalk ids AND the only ADP source in Phase 0."""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.ratelimit import RateLimiter, request_with_backoff
from ffdraft.data.sources.nflverse import SEED_COLUMNS
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

BASE = "https://api.fantasypros.com/public/v2/json"

ADP_COLUMNS = [
    "fantasypros_id", "display_name", "merge_name", "position", "team_abbr",
    "adp", "ecr", "tier",
]


def _get(client, url, api_key, *, limiter, con, params=None) -> httpx.Response:
    return request_with_backoff(
        client, "GET", url, limiter=limiter, con=con, source="fantasypros",
        headers={"x-api-key": api_key}, params=params or {},
    )


def fetch_players(
    client: httpx.Client, api_key: str, *, limiter: RateLimiter, con=None
) -> tuple[dict, bytes]:
    resp = _get(client, f"{BASE}/nfl/players", api_key, limiter=limiter, con=con)
    return resp.json(), resp.content


def fetch_consensus_rankings(
    client: httpx.Client,
    api_key: str,
    season: int,
    *,
    limiter: RateLimiter,
    con=None,
    position: str = "ALL",
    scoring: str = "PPR",
) -> tuple[dict, bytes]:
    resp = _get(
        client, f"{BASE}/nfl/{season}/consensus-rankings", api_key,
        limiter=limiter, con=con,
        params={"position": position, "scoring": scoring, "type": "draft"},
    )
    return resp.json(), resp.content


def _entries(payload, *keys) -> list[dict]:
    if isinstance(payload, list):
        return [p for p in payload if isinstance(p, dict)]
    for key in keys:
        value = payload.get(key) if isinstance(payload, dict) else None
        if isinstance(value, list):
            return [p for p in value if isinstance(p, dict)]
    return []


def _first(d: dict, *names, default=None):
    for n in names:
        if d.get(n) not in (None, ""):
            return d[n]
    return default


def players_to_records(payload) -> pl.DataFrame:
    rows = []
    for p in _entries(payload, "players", "data"):
        pid = _first(p, "player_id", "fpid", "id")
        name = _first(p, "name", "player_name", "fullName", default="")
        if pid is None or not name:
            continue
        rows.append(
            {
                "source_player_id": str(pid),
                "display_name": name,
                "merge_name": merge_name(name),
                "position": normalize_position(str(_first(p, "position_id", "position", default=""))),
                "team_abbr": normalize_team(str(_first(p, "team_id", "team", default=""))),
                "birthdate": None,
                "gsis_id": None,
                "mfl_id": None,
                "yahoo_id": _opt(p, "yahoo_id"),
                "sleeper_id": _opt(p, "sleeper_id"),
                "espn_id": _opt(p, "espn_id"),
                "fantasypros_id": str(pid),
            }
        )
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in SEED_COLUMNS})


def _opt(d: dict, key: str) -> str | None:
    v = d.get(key)
    return str(v) if v not in (None, "") else None


def rankings_to_adp(payload) -> pl.DataFrame:
    rows = []
    for p in _entries(payload, "players", "data"):
        pid = _first(p, "player_id", "fpid", "id")
        name = _first(p, "player_name", "name", default="")
        if pid is None or not name:
            continue
        rows.append(
            {
                "fantasypros_id": str(pid),
                "display_name": name,
                "merge_name": merge_name(name),
                "position": normalize_position(
                    str(_first(p, "player_position_id", "position", default=""))
                ),
                "team_abbr": normalize_team(str(_first(p, "player_team_id", "team", default=""))),
                "adp": _as_float(_first(p, "rank_ave", "adp")),
                "ecr": _as_float(_first(p, "rank_ecr", "ecr")),
                "tier": _as_float(p.get("tier")),
            }
        )
    schema = {c: (pl.Float64 if c in {"adp", "ecr", "tier"} else pl.Utf8) for c in ADP_COLUMNS}
    return pl.DataFrame(rows, schema=schema)


def _as_float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def draft_relevant_ids(adp: pl.DataFrame, n: int) -> set[str]:
    """Top n by ADP, plus every K and DST (exit criterion 3)."""
    ranked = adp.filter(pl.col("adp").is_not_null()).sort("adp").head(n)
    ids = set(ranked["fantasypros_id"].to_list())
    kdst = adp.filter(pl.col("position").is_in(["K", "DST"]))
    ids |= set(kdst["fantasypros_id"].to_list())
    return ids
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_sources_fantasypros.py -v`
Expected: 6 passed

If the live payload keys differ from the `_first(...)` candidates, add the real key name to the
candidate list — the committed fixture is the contract.

- [ ] **Step 6: Commit**

```bash
git add ffdraft/data/sources/fantasypros.py tests/fixtures/fp_*.json tests/test_sources_fantasypros.py
git commit -m "feat: fantasypros adapter with ADP-based draft relevance"
```

---

## Task 17: CLI and doctor

**Files:**
- Create: `ffdraft/cli.py`
- Modify: `pyproject.toml` (add the `ffdraft` console script)
- Create: `tests/test_cli.py`

**Interfaces:**
- Consumes: every prior task
- Produces: `app` (typer.Typer), sub-apps `auth`, `league`, `players`, `identity`, `data`; commands `auth login`, `auth status`, `league pull`, `league show`, `players pull`, `identity resolve`, `identity review`, `data purge`, `doctor`
- Produces: `coverage_report(con) -> dict` with keys `total`, `resolved`, `pct`, `blocking`

`doctor` is the pre-draft preflight. It exists from day one so it is battle-tested by the time
it matters.

- [ ] **Step 1: Add the console script**

In `pyproject.toml`:

```toml
[project.scripts]
ffdraft = "ffdraft.cli:app"
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_cli.py`:

```python
import pytest
from typer.testing import CliRunner

from ffdraft.cli import app, coverage_report
from ffdraft.data import db

runner = CliRunner()


@pytest.fixture(autouse=True)
def in_tmp_root(cfg, monkeypatch):
    monkeypatch.chdir(cfg.root)
    return cfg


def test_help_lists_every_command_group():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for group in ("auth", "league", "players", "identity", "data", "doctor"):
        assert group in result.stdout


def test_doctor_runs_without_credentials_and_reports_problems():
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "YAHOO_CLIENT_ID" in result.stdout


def test_auth_status_without_token_is_clear():
    result = runner.invoke(app, ["auth", "status"])
    assert "no stored token" in result.stdout.lower()


def test_data_purge_reports_zero_when_nothing_expired():
    result = runner.invoke(app, ["data", "purge"])
    assert result.exit_code == 0
    assert "0" in result.stdout


def test_coverage_report_computes_percentage(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    con.executemany(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome, decided_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())",
        [
            ["r1", "yahoo", "1", "A", "p00001", "exact", 0.9, None, None, "resolved"],
            ["r1", "yahoo", "2", "B", "p00002", "exact", 0.9, None, None, "resolved"],
            ["r1", "yahoo", "3", "C", None, "fuzzy", 0.0, None, None, "unresolved"],
        ],
    )
    rep = coverage_report(con)
    assert rep["total"] == 3
    assert rep["resolved"] == 2
    assert rep["pct"] == pytest.approx(66.67, abs=0.01)
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ffdraft.cli'`

- [ ] **Step 4: Write the implementation**

Create `ffdraft/cli.py`:

```python
"""ffdraft CLI. `doctor` is the pre-draft preflight and exists from day one."""
from __future__ import annotations

import secrets
import uuid
import webbrowser

import httpx
import typer

from ffdraft.auth import yahoo_oauth as yo
from ffdraft.auth.token_store import TokenStore
from ffdraft.config import load_config
from ffdraft.data import db, retention
from ffdraft.data.ratelimit import RateLimiter
from ffdraft.identity import resolve as rz
from ffdraft.identity.normalize import load_aliases
from ffdraft.identity.registry import Registry, seed_dst_entries
from ffdraft.identity.review import build_review, render_review

app = typer.Typer(help="Fantasy football draft agent -- Phase 0 foundations.")
auth_app = typer.Typer(help="Yahoo authentication.")
league_app = typer.Typer(help="League settings and scoring.")
players_app = typer.Typer(help="Player universe pulls.")
identity_app = typer.Typer(help="Player identity resolution.")
data_app = typer.Typer(help="Snapshot and retention management.")

app.add_typer(auth_app, name="auth")
app.add_typer(league_app, name="league")
app.add_typer(players_app, name="players")
app.add_typer(identity_app, name="identity")
app.add_typer(data_app, name="data")


def _ctx():
    cfg = load_config()
    con = db.connect(cfg)
    db.apply_schema(con)
    # Retention runs on every invocation so the 24h rule holds without anyone remembering it.
    retention.purge_expired(cfg, con)
    return cfg, con


def coverage_report(con) -> dict:
    row = con.execute(
        "SELECT count(*), sum(CASE WHEN outcome = 'resolved' THEN 1 ELSE 0 END)"
        " FROM resolution_log"
    ).fetchone()
    total = row[0] or 0
    resolved = row[1] or 0
    blocking = con.execute(
        "SELECT count(*) FROM resolution_log WHERE outcome IN ('unresolved', 'ambiguous')"
    ).fetchone()[0]
    return {
        "total": total,
        "resolved": resolved,
        "pct": (resolved / total * 100) if total else 0.0,
        "blocking": blocking,
    }


@auth_app.command("login")
def auth_login() -> None:
    """Run the oob flow: open the consent page, then paste the code back."""
    cfg, _ = _ctx()
    if not cfg.yahoo_client_id or not cfg.yahoo_client_secret:
        typer.echo("YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET missing from .env")
        raise typer.Exit(1)

    state = secrets.token_urlsafe(16)
    url = yo.build_authorize_url(cfg.yahoo_client_id, state)
    typer.echo(f"Opening:\n  {url}\n")
    webbrowser.open(url)
    code = typer.prompt("Paste the authorization code Yahoo displayed").strip()

    with httpx.Client() as client:
        bundle = yo.exchange_code(cfg.yahoo_client_id, cfg.yahoo_client_secret, code, client=client)
    TokenStore(cfg).save(bundle)

    typer.echo(f"Saved. Granted scope: {bundle.granted_scope or '(none reported)'}")
    typer.echo(f"Write scope granted: {yo.has_write_scope(bundle)}")


@auth_app.command("status")
def auth_status() -> None:
    """Token validity, expiry, and the granted scope (the Phase 6 scope probe)."""
    cfg, _ = _ctx()
    bundle = TokenStore(cfg).load()
    if bundle is None:
        typer.echo("no stored token -- run `ffdraft auth login`")
        raise typer.Exit(1)
    typer.echo(f"expired:      {bundle.is_expired()}")
    typer.echo(f"granted_scope: {bundle.granted_scope or '(none reported)'}")
    typer.echo(f"write_scope:   {yo.has_write_scope(bundle)}")


@league_app.command("show")
def league_show() -> None:
    """Print this league's exact scoring rules (exit criterion 2)."""
    cfg, _ = _ctx()
    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- run `ffdraft league pull` first")
        raise typer.Exit(1)
    typer.echo(cfg.league_toml.read_text(encoding="utf-8"))


@identity_app.command("resolve")
def identity_resolve() -> None:
    """Build player_xref from every configured source and log every decision."""
    cfg, con = _ctx()
    reg = Registry.load(cfg)
    seed_dst_entries(reg)
    reg.save(cfg)

    aliases = load_aliases(cfg)
    overrides = rz.load_overrides(cfg)
    run_id = str(uuid.uuid4())
    typer.echo(f"run_id={run_id} registry={len(reg.entries)} overrides={len(overrides)}")
    typer.echo("Pull sources with `ffdraft players pull`, then re-run to resolve.")
    _ = aliases


@identity_app.command("review")
def identity_review() -> None:
    """The review list: blocking, ambiguous, low-confidence, informational."""
    _, con = _ctx()
    rows = con.execute(
        "SELECT source, source_player_id, source_name, chosen_uid, method, confidence,"
        " runner_up_uid, runner_up_score, outcome FROM resolution_log"
    ).fetchall()
    decisions = [
        rz.Decision(source=r[0], source_player_id=r[1], source_name=r[2], chosen_uid=r[3],
                    method=r[4], confidence=r[5], runner_up_uid=r[6], runner_up_score=r[7],
                    outcome=r[8])
        for r in rows
    ]
    typer.echo(render_review(build_review(decisions)))


@data_app.command("purge")
def data_purge() -> None:
    """Apply the retention policy (design 4.8). Also runs on every invocation."""
    cfg, con = _ctx()
    purged = retention.purge_expired(cfg, con)
    typer.echo(f"purged {len(purged)} expired snapshot(s)")


@app.command("doctor")
def doctor() -> None:
    """Pre-draft preflight: credentials, token, DB, retention, resolution coverage."""
    cfg, con = _ctx()
    problems: list[str] = []

    for name, value in [
        ("YAHOO_CLIENT_ID", cfg.yahoo_client_id),
        ("YAHOO_CLIENT_SECRET", cfg.yahoo_client_secret),
        ("YAHOO_LEAGUE_ID", cfg.yahoo_league_id),
        ("FANTASYPROS_API_KEY", cfg.fantasypros_api_key),
    ]:
        status = "ok" if value else "MISSING"
        typer.echo(f"  {name:<22} {status}")
        if not value:
            problems.append(name)

    bundle = TokenStore(cfg).load()
    if bundle is None:
        typer.echo("  token                  MISSING (run `ffdraft auth login`)")
        problems.append("token")
    else:
        typer.echo(f"  token                  expired={bundle.is_expired()} "
                   f"scope={bundle.granted_scope or '(none)'}")

    typer.echo(f"  league.toml            {'ok' if cfg.league_toml.exists() else 'MISSING'}")
    if not cfg.league_toml.exists():
        problems.append("league.toml")

    snaps = con.execute("SELECT count(*) FROM snapshot_log WHERE status = 'ok'").fetchone()[0]
    typer.echo(f"  live snapshots         {snaps}")

    rep = coverage_report(con)
    typer.echo(f"  resolution coverage    {rep['pct']:.2f}% ({rep['resolved']}/{rep['total']})")
    typer.echo(f"  needing review         {rep['blocking']}")
    if rep["total"] and rep["pct"] < 98.0:
        problems.append("coverage<98%")

    if problems:
        typer.echo(f"\nNOT READY: {', '.join(problems)}")
        raise typer.Exit(1)
    typer.echo("\nAll checks passed.")


if __name__ == "__main__":
    app()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli.py -v`
Expected: 5 passed

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -v`
Expected: all tests pass, no network access

- [ ] **Step 7: Commit**

```bash
git add ffdraft/cli.py pyproject.toml tests/test_cli.py
git commit -m "feat: cli with doctor preflight"
```

---

## Wiring note for the executing engineer

Tasks 1–17 build every component and test it in isolation. Two commands are intentionally left
as thin shells because they can only be wired once real fixtures exist:

- `players pull` — call each adapter's `fetch`/`to_records`, pass the frame to
  `snapshot.write_snapshot` with the right `retention_class` (`reference` for every player
  universe, `yahoo_user` for raw Yahoo bodies), then load into `player_attributes`.
- `identity resolve` — read the newest snapshot per source, call
  `rz.resolve_source(...)` per source, `rz.write_resolution_log(...)`, and upsert accepted
  decisions into `player_xref`.

Wire both after Task 17, once your captured fixtures confirm the real payload shapes. Add a
test for each that drives the command end-to-end against fixtures with `respx` active — the
no-network constraint still applies.

> **STATUS (2026-08-20):** both remain thin shells and are now the next actionable work —
> every payload shape they need is confirmed by a committed fixture. Tracked as
> `docs/DEFERRED.md` §3. Note `identity resolve` must reach the registry through
> `Registry.load()` / `.entries` / `.by_uid` and must **never** read
> `data/registry/player_registry.csv` directly: that file carries a reserved `p00000`
> `_HIGH_WATER_MARK` sentinel row a direct reader would treat as a player.

---

## Exit criteria verification

Run these in order once every task is complete. This is the definition of "Phase 0 is done."

| # | Criterion | Command | Pass condition |
|---|---|---|---|
| 1 | Auth works | `ffdraft auth status` | valid token, scope reported |
| 2 | League rules are ours | `ffdraft league show` | scoring rules print, hand-verified against the Yahoo UI |
| 3 | Identity resolves | `ffdraft doctor` | coverage ≥ 98% of draft-relevant |
| 4 | Remainder is visible | `ffdraft identity review` | every unresolved player listed with a paste-ready override |
| 5 | Preflight clean | `ffdraft doctor` | exit code 0 |
| 6 | Reproducible | `ffdraft identity resolve && git diff --stat data/registry/player_registry.csv` | empty diff on the second run |
| 7 | Terms captured and enforced | `ls docs/reference/` and `ffdraft data purge` | agreement committed; expired `yahoo_user` snapshots removed |

**Record the Task 13 scope-probe result** (`write_scope: true|false`) in the parent spec's open
questions table. That answers design §2.2 Finding A and determines whether Phase 6 remains
viable as specified.
