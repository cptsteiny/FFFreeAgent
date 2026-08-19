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
