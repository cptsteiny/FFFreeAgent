import shutil
from pathlib import Path

import pytest

from ffdraft.config import Config, load_config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """An isolated Config rooted in a temp dir, seeded with the repo's lookup tables.

    Only the hand-maintained lookup tables are copied. `player_registry.csv` is
    GENERATED state, and copying it made every test inherit whatever a real
    `ffdraft identity resolve` run happened to leave in the working tree -- one
    such run seeded 32 DSTs and broke 10 unrelated tests. Test isolation must not
    depend on the repo's data directory being pristine.
    """
    c = load_config(root=tmp_path)
    repo_registry = Path(__file__).resolve().parents[1] / "data" / "registry"
    for name in ("teams.csv", "aliases.csv", "manual_overrides.csv"):
        src = repo_registry / name
        if src.is_file():
            shutil.copy(src, c.registry_dir / name)
    return c


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"
