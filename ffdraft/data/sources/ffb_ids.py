"""mayscopeland/ffb_ids -- a draft-focused second seed, often fresher on rookies.

Unlike nflverse, this source has no single canonical `name`, `position`, `team`,
or `birthdate` column -- it's a wide table of id/name pairs, one pair per
upstream source (sleeper_id/sleeper_name, yahoo_id/yahoo_name, ...). We derive
display_name by coalescing across the available `*_name` columns in a fixed
priority order, and emit null for position/team/birthdate since this source
doesn't carry them (never invent values).
"""
from __future__ import annotations

import httpx
import polars as pl

from ffdraft.data.sources.nflverse import SEED_COLUMNS, _col
from ffdraft.identity.normalize import merge_name, normalize_position, normalize_team

CSV_URL = "https://raw.githubusercontent.com/mayscopeland/ffb_ids/main/player_ids.csv"

# Preference order for coalescing display_name across this source's per-source
# name columns. Earlier columns win when present and non-null. A generic `name`
# column is honored first, for callers that pass an already-consolidated frame
# (e.g. tests, or a future generic loader).
_NAME_COLUMN_PRIORITY = [
    "name", "sleeper_name", "yahoo_name", "espn_name", "nfl_name", "fantasypros_name",
    "cbs_name", "nffc_name", "fftoday_name", "footballguys_name", "evanalytics_name",
]


def fetch() -> pl.DataFrame:
    resp = httpx.get(CSV_URL, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()
    return pl.read_csv(resp.content, infer_schema_length=0)


def _display_name(df: pl.DataFrame) -> pl.Expr:
    candidates = [
        pl.col(name).cast(pl.Utf8) for name in _NAME_COLUMN_PRIORITY if name in df.columns
    ]
    if not candidates:
        return pl.lit(None, dtype=pl.Utf8).alias("display_name")
    return pl.coalesce(candidates).alias("display_name")


def to_records(df: pl.DataFrame) -> pl.DataFrame:
    id_col = "mfl_id" if "mfl_id" in df.columns else "yahoo_id"
    out = df.select(
        _col(df, id_col).alias("source_player_id"),
        _display_name(df),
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
