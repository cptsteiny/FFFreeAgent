from pathlib import Path

import pytest

from ffdraft.config import Config, load_config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """An isolated Config rooted in a temp dir. Never touches the real data dir."""
    return load_config(root=tmp_path)


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"
