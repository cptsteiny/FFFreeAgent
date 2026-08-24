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
