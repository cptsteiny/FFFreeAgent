import json
from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft.data import db, snapshot


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def test_write_snapshot_round_trips(cfg, con):
    df = pl.DataFrame({"player_id": ["1", "2"], "name": ["A", "B"]})
    meta = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df, retention_class="reference"
    )
    back = snapshot.read_snapshot(cfg.root / meta.path / "data.parquet")
    assert back.equals(df)
    assert meta.row_count == 2


def test_write_snapshot_records_meta_json(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df, retention_class="reference"
    )
    meta_json = json.loads((cfg.root / meta.path / "meta.json").read_text())
    assert meta_json["source"] == "sleeper"
    assert meta_json["retention_class"] == "reference"
    assert meta_json["sha256"] == meta.sha256


def test_write_snapshot_persists_raw_body(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", df, retention_class="yahoo_user", raw=b'{"ok":1}'
    )
    assert (cfg.root / meta.path / "raw.json").read_bytes() == b'{"ok":1}'


def test_write_snapshot_logs_to_db(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df, retention_class="reference"
    )
    row = con.execute(
        "SELECT source, entity, row_count, retention_class FROM snapshot_log WHERE snapshot_id = ?",
        [meta.snapshot_id],
    ).fetchone()
    assert row == ("sleeper", "players", 1, "reference")


def test_write_snapshot_rejects_unknown_retention_class(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    with pytest.raises(ValueError, match="retention_class"):
        snapshot.write_snapshot(cfg, con, "sleeper", "players", df, retention_class="forever")


def test_yahoo_user_snapshot_gets_purge_after(cfg, con):
    df = pl.DataFrame({"x": ["1"]})
    now = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", df, retention_class="yahoo_user", now=now
    )
    assert meta.purge_after == datetime(2026, 8, 19, 12, 0, tzinfo=timezone.utc)


def test_reference_snapshot_has_no_purge_after(cfg, con):
    df = pl.DataFrame({"x": ["1"]})
    meta = snapshot.write_snapshot(
        cfg, con, "nflverse", "playerids", df, retention_class="reference"
    )
    assert meta.purge_after is None


def test_two_writes_same_second_do_not_collide(cfg, con):
    """Regression: two snapshots written within the same wall-clock second must
    land in different directories, and each must remain independently readable
    with its own row_count/sha256 matching its own file on disk."""
    now = datetime(2026, 8, 18, 12, 0, 0, tzinfo=timezone.utc)
    df1 = pl.DataFrame({"player_id": ["1", "2"]})
    df2 = pl.DataFrame({"player_id": ["1", "2", "3"]})

    meta1 = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df1, retention_class="reference", now=now
    )
    meta2 = snapshot.write_snapshot(
        cfg, con, "sleeper", "players", df2, retention_class="reference", now=now
    )

    assert meta1.path != meta2.path

    back1 = snapshot.read_snapshot(cfg.root / meta1.path / "data.parquet")
    back2 = snapshot.read_snapshot(cfg.root / meta2.path / "data.parquet")
    assert back1.height == meta1.row_count == 2
    assert back2.height == meta2.row_count == 3

    import hashlib
    assert hashlib.sha256((cfg.root / meta1.path / "data.parquet").read_bytes()).hexdigest() == meta1.sha256
    assert hashlib.sha256((cfg.root / meta2.path / "data.parquet").read_bytes()).hexdigest() == meta2.sha256


def test_write_snapshot_rejects_naive_now(cfg, con):
    df = pl.DataFrame({"player_id": ["1"]})
    with pytest.raises(ValueError, match="naive|tzinfo|timezone"):
        snapshot.write_snapshot(
            cfg, con, "sleeper", "players", df, retention_class="reference",
            now=datetime(2026, 8, 18, 12, 0),
        )
