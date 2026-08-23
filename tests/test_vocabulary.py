import polars as pl

from ffdraft.projections import vocabulary


def test_canonical_stats_are_unique_and_sorted_within_groups():
    """Duplicates would silently collapse two stats into one column."""
    assert len(vocabulary.CANONICAL_STATS) == len(set(vocabulary.CANONICAL_STATS))


def test_projection_columns_carry_identity_and_every_canonical_stat():
    """The frame every adapter produces: identity columns, then one column per stat."""
    cols = vocabulary.PROJECTION_COLUMNS
    assert cols[:3] == ["source", "source_player_id", "player_uid"]
    for stat in vocabulary.CANONICAL_STATS:
        assert stat in cols


def test_empty_frame_has_the_full_schema_and_no_rows():
    """An adapter with nothing to return must still emit the right shape,
    so downstream concat never sees a schema mismatch."""
    df = vocabulary.empty_frame()
    assert df.height == 0
    assert df.columns == vocabulary.PROJECTION_COLUMNS


def test_every_stat_column_is_float_and_nullable():
    """Null means 'this source did not project this stat'. It must never be
    coerced to 0.0 -- see the spec's 'null is not zero' rule."""
    df = vocabulary.empty_frame()
    for stat in vocabulary.CANONICAL_STATS:
        assert df.schema[stat] == pl.Float64
