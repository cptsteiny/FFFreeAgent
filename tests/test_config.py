from pathlib import Path

import pytest

from ffdraft.config import load_config


def test_load_config_derives_paths_from_root(tmp_path: Path, clean_config_env):
    cfg = load_config(root=tmp_path)
    assert cfg.root == tmp_path
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.snapshots_dir == tmp_path / "data" / "snapshots"
    assert cfg.registry_dir == tmp_path / "data" / "registry"
    assert cfg.db_path == tmp_path / "data" / "ffdraft.duckdb"
    assert cfg.league_toml == tmp_path / "league.toml"


def test_load_config_creates_directories(tmp_path: Path, clean_config_env):
    cfg = load_config(root=tmp_path)
    assert cfg.snapshots_dir.is_dir()
    assert cfg.registry_dir.is_dir()


def test_load_config_reads_env(tmp_path: Path, clean_config_env, monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", "abc123")
    monkeypatch.setenv("YAHOO_LEAGUE_ID", "99999")
    cfg = load_config(root=tmp_path)
    assert cfg.yahoo_client_id == "abc123"
    assert cfg.yahoo_league_id == "99999"


def test_load_config_missing_env_is_none(tmp_path: Path, clean_config_env):
    cfg = load_config(root=tmp_path)
    assert cfg.fantasypros_api_key is None


@pytest.fixture
def _ambient_leak(monkeypatch):
    """Simulates an ambient shell var already present before test setup runs --
    fixture finalizers/setup order in pytest means a var set here, in a fixture
    that clean_config_env depends on via requested-before ordering, is in place
    before clean_config_env's own delenv calls execute."""
    for var in ("YAHOO_CLIENT_ID", "YAHOO_CLIENT_SECRET", "YAHOO_LEAGUE_ID", "FANTASYPROS_API_KEY"):
        monkeypatch.setenv(var, "ambient-leak")


def test_clean_config_env_fixture_clears_all_four_vars(_ambient_leak, clean_config_env, tmp_path):
    """An ambient shell var for ANY of the four Config env fields must not leak into
    a test that did not explicitly set it.

    This reproduces the real incident: an unrelated ambient FANTASYPROS_API_KEY
    previously flowed into a test and caused a live API call during the suite.
    _ambient_leak simulates values already present in the environment (as they
    would be, inherited from the surrounding shell) before clean_config_env
    runs its delenv calls -- pytest resolves fixture dependencies in request
    order, so _ambient_leak's setenv calls execute first.
    """
    cfg = load_config(root=tmp_path)

    assert cfg.yahoo_client_id is None
    assert cfg.yahoo_client_secret is None
    assert cfg.yahoo_league_id is None
    assert cfg.fantasypros_api_key is None


def test_clean_config_env_fixture_closes_the_real_dotenv_hole(clean_config_env, tmp_path):
    """Clearing os.environ alone is not sufficient: load_config() calls
    load_dotenv(root / ".env", override=False), so a real .env in the target
    root re-populates os.environ regardless of what the fixture cleared. This
    is the exact shape of the repo-root .env (see docs/DEFERRED.md #4.2) --
    the fixture must be paired with a root that has no .env, not rely on
    env-clearing alone.
    """
    (tmp_path / ".env").write_text(
        "FANTASYPROS_API_KEY=from-a-real-dotenv-file\n", encoding="utf-8"
    )

    cfg = load_config(root=tmp_path)

    # This documents the known limitation named in the brief: clean_config_env
    # clears ambient shell vars, but a .env file in root is loaded regardless.
    # Tests using clean_config_env must use a root with no .env (tmp_path
    # alone qualifies, as in every other test in this file).
    assert cfg.fantasypros_api_key == "from-a-real-dotenv-file"


def test_cfg_fixture_does_not_inherit_an_ambient_api_key(_ambient_leak, cfg):
    """The `cfg` fixture -- the one nearly every test in the suite uses -- must
    not carry an ambient shell credential into Config.

    load_config() roots at tmp_path, which stops the repo `.env` from being
    read, but it still calls os.getenv("FANTASYPROS_API_KEY") unconditionally
    (ffdraft/config.py). Without structural isolation an exported shell key
    flows straight into cfg.fantasypros_api_key, and any test that then passes
    `cfg` to an adapter makes a REAL API call -- the exact incident
    clean_config_env's docstring records. Isolation must be structural, not
    remembered per test, so `cfg` itself depends on clean_config_env.

    _ambient_leak is requested FIRST so its setenv calls execute before the
    cfg fixture's own setup, exactly as an inherited shell export would be.
    """
    assert cfg.fantasypros_api_key is None
    assert cfg.yahoo_client_id is None
    assert cfg.yahoo_client_secret is None
    assert cfg.yahoo_league_id is None
