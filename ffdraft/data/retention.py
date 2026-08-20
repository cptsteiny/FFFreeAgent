"""Retention policy. Yahoo *user* data is purged after 24h; player data is not (design 4.8)."""
from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb

from ffdraft.config import Config

RETENTION_CLASSES: frozenset[str] = frozenset({"yahoo_user", "reference", "derived"})

#: Yahoo Developer API Terms of Use (REV 3-2022) -- user data only, not player data.
YAHOO_USER_TTL = timedelta(hours=24)


def require_aware(dt: datetime, name: str) -> None:
    """Raise ValueError if dt is a naive datetime.

    A naive value stored as purge_after compares FALSE against an aware `now`
    even when it is chronologically earlier, which silently under-purges
    Yahoo user data past its legally-required 24h TTL. Reject naive input
    loudly instead of ever storing it.
    """
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(
            f"{name} must be a timezone-aware datetime, got naive: {dt!r}"
        )


def compute_purge_after(pulled_at: datetime, retention_class: str) -> datetime | None:
    """Return the instant this snapshot must be gone, or None if it may be retained."""
    require_aware(pulled_at, "pulled_at")
    if retention_class not in RETENTION_CLASSES:
        raise ValueError(f"unknown retention_class: {retention_class!r}")
    if retention_class == "yahoo_user":
        return pulled_at + YAHOO_USER_TTL
    return None


def purge_expired(
    cfg: Config, con: duckdb.DuckDBPyConnection, now: datetime | None = None
) -> list[str]:
    """Delete expired snapshot directories. Returns the snapshot_ids removed."""
    now = now or datetime.now(timezone.utc)
    require_aware(now, "now")
    rows = con.execute(
        "SELECT snapshot_id, path FROM snapshot_log"
        " WHERE purge_after IS NOT NULL AND purge_after <= ? AND status <> 'purged'",
        [now],
    ).fetchall()

    purged: list[str] = []
    for snapshot_id, rel_path in rows:
        target = Path(cfg.root) / rel_path
        if target.exists():
            shutil.rmtree(target)
        con.execute(
            "UPDATE snapshot_log SET status = 'purged' WHERE snapshot_id = ?", [snapshot_id]
        )
        purged.append(snapshot_id)
    return purged
