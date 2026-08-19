"""Paths and environment for ffdraft. Every module takes a Config."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Config:
    root: Path
    data_dir: Path
    snapshots_dir: Path
    registry_dir: Path
    db_path: Path
    league_toml: Path
    yahoo_client_id: str | None
    yahoo_client_secret: str | None
    yahoo_league_id: str | None
    fantasypros_api_key: str | None


def load_config(root: Path | None = None) -> Config:
    """Build a Config, creating data directories if absent."""
    root = Path(root) if root is not None else Path.cwd()
    load_dotenv(root / ".env", override=False)

    data_dir = root / "data"
    snapshots_dir = data_dir / "snapshots"
    registry_dir = data_dir / "registry"
    for d in (data_dir, snapshots_dir, registry_dir):
        d.mkdir(parents=True, exist_ok=True)

    return Config(
        root=root,
        data_dir=data_dir,
        snapshots_dir=snapshots_dir,
        registry_dir=registry_dir,
        db_path=data_dir / "ffdraft.duckdb",
        league_toml=root / "league.toml",
        yahoo_client_id=os.getenv("YAHOO_CLIENT_ID") or None,
        yahoo_client_secret=os.getenv("YAHOO_CLIENT_SECRET") or None,
        yahoo_league_id=os.getenv("YAHOO_LEAGUE_ID") or None,
        fantasypros_api_key=os.getenv("FANTASYPROS_API_KEY") or None,
    )
