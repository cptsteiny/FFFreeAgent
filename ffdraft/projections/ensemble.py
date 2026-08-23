"""Cross-source ensemble: unweighted mean + sample stddev over player_projections.

Four rules from the approved design spec Sec 4, all load-bearing:

1. Unweighted mean over the sources that have each stat.
2. Missing is skipped, never zeroed -- a stat 2 of 3 sources projected is the
   mean of those 2. Treating absence as a zero projection would bury exactly
   the deep sleepers where a late-round edge lives.
3. No trimming -- at n=2-4 dropping the high and low discards most (or all)
   of the evidence.
4. No weights -- Phase 2's backtest fits them; inventing weights now would
   bake unvalidated guesses into every downstream number and prejudge the
   very question the backtest exists to answer.

This is why the whole thing is one DuckDB INSERT ... SELECT grouped by
(player_uid, season, stat): player_projections is long format, so a stat a
source did not project is an ABSENT ROW, never a value of 0.0 (see
pipeline._load_projections and db.SCHEMA_SQL). `avg()` and `count()` already
skip absent rows for free -- that is the entire payoff of long format, and
this function must not reintroduce null/zero handling on top of it.

`stddev` is DuckDB's `stddev_samp` -- the SAMPLE standard deviation -- and is
NULL (not 0.0) whenever `source_count == 1`, because DuckDB's stddev_samp
already returns NULL for a single-row group. A single observation has no
dispersion; emitting 0.0 there would falsely claim certainty.
"""
from __future__ import annotations

from datetime import datetime

import duckdb


def aggregate(con: duckdb.DuckDBPyConnection, *, season: int, as_of: datetime) -> int:
    """Aggregate player_projections into projection_ensemble for one (season, as_of).

    Unweighted mean and sample stddev, grouped by (player_uid, season, stat),
    over exactly the sources that projected each stat -- no trimming, no
    weighting, no treating a missing source as a zero. Returns the number of
    rows written.
    """
    cursor = con.execute(
        """
        INSERT INTO projection_ensemble
            (player_uid, season, as_of, stat, mean, stddev, source_count)
        SELECT
            player_uid,
            season,
            ? AS as_of,
            stat,
            avg(value) AS mean,
            stddev_samp(value) AS stddev,
            count(*) AS source_count
        FROM player_projections
        WHERE season = ? AND as_of = ?
        GROUP BY player_uid, season, stat
        """,
        [as_of, season, as_of],
    )
    result = cursor.fetchone()
    return result[0] if result else 0
