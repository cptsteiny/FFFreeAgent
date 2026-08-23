import shutil
from pathlib import Path

import pytest

from ffdraft.config import Config, load_config

#: The four env-sourced Config fields. Kept in one place so a test can never
#: control only some of them -- see clean_config_env below.
_CONFIG_ENV_VARS = (
    "YAHOO_CLIENT_ID",
    "YAHOO_CLIENT_SECRET",
    "YAHOO_LEAGUE_ID",
    "FANTASYPROS_API_KEY",
)


@pytest.fixture
def clean_config_env(monkeypatch):
    """Clear all four Config env vars so an ambient shell value can never leak in.

    A real .env at the repo root holds live credentials (including a real
    FANTASYPROS_API_KEY), and load_config() calls
    load_dotenv(root / ".env", override=False) -- so clearing os.environ alone
    is not enough if a test's root ever resolves to a directory containing a
    real .env. Clearing the environment here closes that hole for the common
    case (isolated tmp_path roots); tests that point load_config() at a
    directory with its own .env must still ensure that file's values are the
    ones under test, not ambient leakage.
    """
    for var in _CONFIG_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def cfg(tmp_path: Path, clean_config_env) -> Config:
    """An isolated Config rooted in a temp dir, seeded with the repo's lookup tables.

    Depends on clean_config_env so credential isolation is STRUCTURAL rather
    than remembered per test. Rooting load_config() at tmp_path stops the repo
    `.env` from being read, but load_config() still calls
    os.getenv("FANTASYPROS_API_KEY") unconditionally (ffdraft/config.py), so an
    ambient shell export otherwise flows straight into cfg.fantasypros_api_key
    -- and one test handing that Config to an adapter is all it takes to make a
    real API call during the suite, which has happened before (see
    clean_config_env's docstring). Every test that takes `cfg` gets the guard
    whether or not its author thought about credentials.

    This does NOT break tests that deliberately set these vars: clean_config_env
    clears them during FIXTURE SETUP, while those tests set their values inside
    the test body (monkeypatch.setenv / os.environ), which runs afterwards.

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
