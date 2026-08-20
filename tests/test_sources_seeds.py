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


def test_fixture_covers_the_paths_the_adapter_must_handle(fixtures_dir):
    """The fixture is the contract; guard the coverage it was captured for.

    The plan's capture command filtered on position 'K', but nflverse labels
    kickers 'PK' — so that filter silently yielded zero kickers. It also took a
    bare head(200), which caught only 2026 draft-year rookies, none of whom have
    a yahoo_id yet. Either gap leaves the Yahoo crosswalk and the PK->K mapping
    completely unexercised, and Yahoo is this project's primary source.
    """
    raw = pl.read_parquet(fixtures_dir / "ff_playerids.parquet")

    assert set(raw["position"].unique()) == {"QB", "RB", "WR", "TE", "PK"}

    with_yahoo = raw.height - raw["yahoo_id"].null_count()
    assert with_yahoo > 0, "no yahoo_id rows: the Yahoo crosswalk path is untested"
    assert raw["yahoo_id"].null_count() > 0, "no null yahoo_id rows: the missing-id path is untested"

    out = nflverse.to_records(raw)
    assert "K" in out["position"].to_list()
    assert "PK" not in out["position"].to_list()
