"""Immutable Parquet snapshots. Parquet is truth; DuckDB is a cache."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import polars as pl

from ffdraft.config import Config
from ffdraft.data.retention import RETENTION_CLASSES, compute_purge_after, require_aware

__all__ = ["SnapshotMeta", "write_snapshot", "read_snapshot", "RETENTION_CLASSES"]


@dataclass(frozen=True)
class SnapshotMeta:
    snapshot_id: str
    source: str
    entity: str
    pulled_at: datetime
    row_count: int
    path: str  # relative to cfg.root, POSIX separators
    sha256: str
    retention_class: str
    purge_after: datetime | None


def write_snapshot(
    cfg: Config,
    con: duckdb.DuckDBPyConnection,
    source: str,
    entity: str,
    df: pl.DataFrame,
    *,
    retention_class: str,
    raw: bytes | None = None,
    params: dict | None = None,
    now: datetime | None = None,
) -> SnapshotMeta:
    if retention_class not in RETENTION_CLASSES:
        raise ValueError(f"unknown retention_class: {retention_class!r}")

    pulled_at = now or datetime.now(timezone.utc)
    require_aware(pulled_at, "now")
    snapshot_id = str(uuid.uuid4())
    stamp = pulled_at.strftime("%Y%m%dT%H%M%SZ")
    rel = Path("data") / "snapshots" / source / entity / f"{stamp}-{snapshot_id[:8]}"
    outdir = Path(cfg.root) / rel
    if outdir.exists():
        raise FileExistsError(
            f"snapshot directory already exists, refusing to overwrite: {outdir}"
        )
    outdir.mkdir(parents=True)

    parquet_path = outdir / "data.parquet"
    df.write_parquet(parquet_path)
    sha256 = hashlib.sha256(parquet_path.read_bytes()).hexdigest()

    if raw is not None:
        (outdir / "raw.json").write_bytes(raw)

    meta = SnapshotMeta(
        snapshot_id=snapshot_id,
        source=source,
        entity=entity,
        pulled_at=pulled_at,
        row_count=df.height,
        path=rel.as_posix(),
        sha256=sha256,
        retention_class=retention_class,
        purge_after=compute_purge_after(pulled_at, retention_class),
    )

    payload = asdict(meta)
    payload["pulled_at"] = meta.pulled_at.isoformat()
    payload["purge_after"] = meta.purge_after.isoformat() if meta.purge_after else None
    payload["params"] = params or {}
    (outdir / "meta.json").write_text(json.dumps(payload, indent=2))

    con.execute(
        "INSERT INTO snapshot_log (snapshot_id, source, entity, pulled_at, row_count,"
        " path, sha256, retention_class, purge_after, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ok')",
        [
            meta.snapshot_id, meta.source, meta.entity, meta.pulled_at, meta.row_count,
            meta.path, meta.sha256, meta.retention_class, meta.purge_after,
        ],
    )
    return meta


def read_snapshot(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path)
