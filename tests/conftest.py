import shutil
from pathlib import Path

import pytest

from ffdraft.config import Config, load_config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """An isolated Config rooted in a temp dir, seeded with the repo's registry CSVs."""
    c = load_config(root=tmp_path)
    repo_registry = Path(__file__).resolve().parents[1] / "data" / "registry"
    if repo_registry.is_dir():
        for f in repo_registry.glob("*.csv"):
            shutil.copy(f, c.registry_dir / f.name)
    return c


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"
