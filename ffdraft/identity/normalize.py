"""Name, team, and position normalization. Rules must stay stable once adapters depend on them."""
from __future__ import annotations

import csv
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from ffdraft.config import Config

_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
_NON_ALNUM = re.compile(r"[^a-z0-9\s]")
_WS = re.compile(r"\s+")

_POSITION_MAP = {"DEF": "DST", "D/ST": "DST", "DST": "DST", "PK": "K", "K": "K"}


def strip_accents(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    )


def merge_name(s: str) -> str:
    """Lowercase, de-accent, drop punctuation and generational suffixes, remove whitespace."""
    s = strip_accents(s).lower()
    s = _NON_ALNUM.sub(" ", s)
    tokens = [t for t in _WS.sub(" ", s).strip().split(" ") if t]
    while tokens and tokens[-1] in _SUFFIXES:
        tokens.pop()
    return "".join(tokens)


def normalize_position(s: str) -> str:
    key = s.strip().upper()
    return _POSITION_MAP.get(key, key)


@lru_cache(maxsize=1)
def _default_teams_path() -> Path:
    # Cached: Path.resolve() touches the filesystem, and this runs per row
    # inside map_elements lambdas over thousands of players.
    return Path(__file__).resolve().parents[2] / "data" / "registry" / "teams.csv"


@lru_cache(maxsize=None)
def _team_map_for_path(path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                mapping[row["variant"].strip().upper()] = row["canonical"].strip().upper()
    return mapping


def _clear_team_map_cache() -> None:
    """Force a re-read of teams.csv on next lookup. Intended for tests."""
    _team_map_for_path.cache_clear()
    _default_teams_path.cache_clear()


def normalize_team(s: str, cfg: Config | None = None) -> str:
    path = cfg.registry_dir / "teams.csv" if cfg is not None else _default_teams_path()
    key = s.strip().upper()
    return _team_map_for_path(path).get(key, key)


def load_aliases(cfg: Config) -> dict[str, str]:
    """Load alias -> canonical merge_name pairs. Missing file is not an error."""
    path = cfg.registry_dir / "aliases.csv"
    if not path.exists():
        path = cfg.root / "data" / "registry" / "aliases.csv"
    aliases: dict[str, str] = {}
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                aliases[row["alias_merge_name"].strip()] = row["canonical_merge_name"].strip()
    return aliases


def apply_alias(name: str, aliases: dict[str, str]) -> str:
    return aliases.get(name, name)
