import duckdb
import pytest

from ffdraft.data import db


def test_apply_schema_creates_all_tables(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    found = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert set(db.TABLES) == found


def test_apply_schema_is_idempotent(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    db.apply_schema(con)  # must not raise
    found = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert set(db.TABLES) == found


def test_player_registry_rejects_duplicate_uid(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    con.execute(
        "INSERT INTO player_registry (player_uid, kind, display_name, first_seen_at)"
        " VALUES ('p00001', 'PLAYER', 'Josh Allen', now())"
    )
    with pytest.raises(duckdb.ConstraintException):
        con.execute(
            "INSERT INTO player_registry (player_uid, kind, display_name, first_seen_at)"
            " VALUES ('p00001', 'PLAYER', 'Someone Else', now())"
        )
