"""DuckDB connection and idempotent schema. The DB is a cache; Parquet is truth."""
from __future__ import annotations

import re

import duckdb

from ffdraft.config import Config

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

-- Projections are stored LONG -- one row per (player, source, season, as_of,
-- stat) -- not wide with one column per canonical stat. This is load-bearing,
-- not a style choice:
--
--   (1) NULL IS NOT ZERO. A stat a source does not project is simply an
--       ABSENT ROW here. In a wide table the same fact would have to be a
--       NULL in one of 37 columns, which is one careless COALESCE away from
--       becoming a fabricated 0.0 -- and "projected zero" is a genuinely
--       different fact from "not projected", especially for kickers and DSTs
--       where sources disagree about which tiers they cover at all.
--   (2) The ensemble's source_count then falls out of a GROUP BY
--       (player_uid, season, as_of, stat) instead of requiring a null-count
--       across 37 columns per row.
--   (3) Adding a canonical stat is zero schema churn.
--
-- player_uid here is ALWAYS a real registry uid: rows whose source id has no
-- player_xref entry are skipped and counted upstream (see
-- pipeline._load_projections), never loaded under a placeholder. Phase 1
-- reads the registry; it never assigns.
CREATE TABLE IF NOT EXISTS player_projections (
  player_uid VARCHAR, source VARCHAR, season INTEGER, as_of TIMESTAMP,
  stat VARCHAR, value DOUBLE,
  PRIMARY KEY (player_uid, source, season, as_of, stat)
);

-- Per-stat ensemble across sources, same long shape and same key minus
-- `source`. `source_count` is how many sources actually projected that stat,
-- which is exactly why the absent-row rule above matters: a source that did
-- not project a stat must not be counted as having projected zero.
CREATE TABLE IF NOT EXISTS projection_ensemble (
  player_uid VARCHAR, season INTEGER, as_of TIMESTAMP, stat VARCHAR,
  mean DOUBLE, stddev DOUBLE, source_count INTEGER,
  PRIMARY KEY (player_uid, season, as_of, stat)
);

-- Phase 2. Historical actuals, long format, same shape and same absent-row
-- rule as player_projections above -- a stat a player did not record that
-- week is an ABSENT ROW, never a 0.0. Keyed by (season, week), not
-- (season, as_of): history does not change after the fact the way a
-- projection source's belief does, so no as_of is needed or wanted here.
-- player_uid is ALWAYS a real registry uid: rows whose nflverse
-- source_player_id has no player_xref entry are skipped and counted upstream
-- (see pipeline._load_historical), never loaded under a placeholder. Phase 2
-- reads the registry; it never assigns.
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
"""


def tables_from_schema(schema_sql: str) -> tuple[str, ...]:
    """Extract table names from `CREATE TABLE IF NOT EXISTS <name>` statements,
    in the order they appear. The single source of truth for table names is
    SCHEMA_SQL itself; nothing should hand-maintain a parallel list that could
    drift from it."""
    return tuple(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", schema_sql))


#: Derived from SCHEMA_SQL so the two can never disagree by construction.
TABLES: tuple[str, ...] = tables_from_schema(SCHEMA_SQL)


def connect(cfg: Config) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(cfg.db_path))


def apply_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(SCHEMA_SQL)
