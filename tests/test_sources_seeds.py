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
