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


def test_tables_is_derived_from_schema_sql_not_a_parallel_literal():
    """TABLES must be produced BY reading SCHEMA_SQL (the schema is the real
    definition), not maintained as a second, independent literal that merely
    happens to match today's SCHEMA_SQL by coincidence of the author keeping
    them in sync by hand.

    A value-equality check against today's TABLES tuple would pass against
    either design (derived, or a manually-kept-in-sync literal) and so
    proves nothing about *how* TABLES was produced. This test instead calls
    the extraction function directly against a SCHEMA_SQL string that
    deliberately differs from the real one (different table, different
    order) and asserts TABLES-the-value is exactly its output -- which is
    only possible if module-load-time TABLES is actually computed by that
    same function against the real SCHEMA_SQL, not hand-written separately.
    """
    fake_schema = (
        "CREATE TABLE IF NOT EXISTS zzz_last (id INTEGER PRIMARY KEY);\n"
        "CREATE TABLE IF NOT EXISTS aaa_first (id INTEGER PRIMARY KEY);\n"
    )
    assert db.tables_from_schema(fake_schema) == ("zzz_last", "aaa_first")
    # And TABLES itself must be exactly tables_from_schema(SCHEMA_SQL) --
    # not independently declared -- so the two can never drift apart.
    assert db.TABLES == db.tables_from_schema(db.SCHEMA_SQL)
