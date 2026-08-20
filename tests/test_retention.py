from datetime import datetime, timedelta, timezone

import polars as pl
import pytest

from ffdraft.data import db, retention, snapshot


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def test_purge_removes_expired_yahoo_user_snapshot(cfg, con):
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", pl.DataFrame({"x": ["1"]}),
        retention_class="yahoo_user", raw=b"{}", now=t0,
    )
    assert (cfg.root / meta.path).exists()

    purged = retention.purge_expired(cfg, con, now=t0 + timedelta(hours=25))

    assert purged == [meta.snapshot_id]
    assert not (cfg.root / meta.path).exists()
    status = con.execute(
        "SELECT status FROM snapshot_log WHERE snapshot_id = ?", [meta.snapshot_id]
    ).fetchone()[0]
    assert status == "purged"


def test_purge_keeps_yahoo_user_snapshot_inside_window(cfg, con):
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", pl.DataFrame({"x": ["1"]}),
        retention_class="yahoo_user", now=t0,
    )
    assert retention.purge_expired(cfg, con, now=t0 + timedelta(hours=23)) == []
    assert (cfg.root / meta.path).exists()


def test_purge_never_touches_reference_or_derived(cfg, con):
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    ref = snapshot.write_snapshot(
        cfg, con, "nflverse", "playerids", pl.DataFrame({"x": ["1"]}),
        retention_class="reference", now=t0,
    )
    der = snapshot.write_snapshot(
        cfg, con, "ffdraft", "xref", pl.DataFrame({"x": ["1"]}),
        retention_class="derived", now=t0,
    )
    assert retention.purge_expired(cfg, con, now=t0 + timedelta(days=3650)) == []
    assert (cfg.root / ref.path).exists()
    assert (cfg.root / der.path).exists()


def test_compute_purge_after_rejects_unknown_class():
    with pytest.raises(ValueError, match="retention_class"):
        retention.compute_purge_after(datetime.now(timezone.utc), "forever")


def test_compute_purge_after_rejects_naive_datetime():
    with pytest.raises(ValueError, match="naive|tzinfo|timezone"):
        retention.compute_purge_after(datetime(2026, 8, 18, 12, 0), "yahoo_user")


def test_purge_expired_rejects_naive_now(cfg, con):
    with pytest.raises(ValueError, match="naive|tzinfo|timezone"):
        retention.purge_expired(cfg, con, now=datetime(2026, 8, 18, 12, 0))


def test_purge_removes_yahoo_user_snapshot_at_exact_24h_boundary(cfg, con):
    """Yahoo API ToS: the 24h limit is a legal requirement. Pin the exact
    boundary instant so purge_after <= now (not <) stays correct on purpose."""
    t0 = datetime(2026, 8, 18, 12, 0, tzinfo=timezone.utc)
    meta = snapshot.write_snapshot(
        cfg, con, "yahoo", "settings", pl.DataFrame({"x": ["1"]}),
        retention_class="yahoo_user", now=t0,
    )
    purged = retention.purge_expired(cfg, con, now=t0 + timedelta(hours=24))

    assert purged == [meta.snapshot_id]
    assert not (cfg.root / meta.path).exists()
