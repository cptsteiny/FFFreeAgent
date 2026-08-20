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
    # NOTE: we deliberately do NOT select the upstream `merge_name` column.
    # DynastyProcess's precomputed merge_name keeps spaces (e.g. "ty simpson"),
    # while ffdraft.identity.normalize.merge_name strips them (e.g. "tysimpson").
    # Every seed adapter must re-derive merge_name from display_name using our
    # own normalize.merge_name() so there is one normalization rule project-wide.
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
