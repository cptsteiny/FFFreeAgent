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

HISTORICAL_COLUMNS: list[str] = [
    "player_uid", "source_player_id", "season", "week", "stat", "value",
]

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


def fetch(client: httpx.Client, season: int) -> tuple[pl.DataFrame, bytes]:
    resp = client.get(STATS_URL.format(season=season), timeout=180.0)
    resp.raise_for_status()
    df = pl.read_parquet(io.BytesIO(resp.content))
    return df, resp.content


def validate_season(df: pl.DataFrame, season: int) -> None:
    """Fail closed: a moved release path or a bad filter must never silently
    produce a thin season that quietly corrupts the backtest/milestone fit."""
    if df.height < MIN_ROWS_PER_SEASON:
        raise ValueError(
            f"nflverse stats for season {season}: too few rows "
            f"({df.height} < {MIN_ROWS_PER_SEASON}); the release path may "
            f"have moved or the filter is wrong"
        )


def _sum_present(row: dict, keys: tuple[str, ...]) -> float | None:
    """Sum whichever of `keys` are present (and non-null) in `row`; None if none are."""
    present = [row[k] for k in keys if k in row and row[k] is not None]
    if not present:
        return None
    return float(sum(present))


def to_records(payload: pl.DataFrame, season: int) -> pl.DataFrame:
    df = payload.filter(
        (pl.col("season_type") == "REG") & (pl.col("season") == season)
    )

    rows: list[dict] = []
    for row in df.iter_rows(named=True):
        week = row["week"]
        source_player_id = row["player_id"]

        for native_key, canonical_key in _DIRECT_MAP.items():
            if native_key not in row:
                continue
            value = row[native_key]
            if value is None:
                continue
            rows.append({
                "player_uid": None,
                "source_player_id": source_player_id,
                "season": season,
                "week": week,
                "stat": canonical_key,
                "value": float(value),
            })

        for canonical_key, native_keys in _SUMMED_MAP.items():
            value = _sum_present(row, native_keys)
            if value is None:
                continue
            rows.append({
                "player_uid": None,
                "source_player_id": source_player_id,
                "season": season,
                "week": week,
                "stat": canonical_key,
                "value": value,
            })

    if not rows:
        return pl.DataFrame(
            schema={
                "player_uid": pl.Utf8, "source_player_id": pl.Utf8,
                "season": pl.Int64, "week": pl.Int64,
                "stat": pl.Utf8, "value": pl.Float64,
            }
        ).select(HISTORICAL_COLUMNS)

    return pl.DataFrame(rows).select(HISTORICAL_COLUMNS)
