from pathlib import Path
from ffdraft.config import load_config


def test_load_config_derives_paths_from_root(tmp_path: Path):
    cfg = load_config(root=tmp_path)
    assert cfg.root == tmp_path
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.snapshots_dir == tmp_path / "data" / "snapshots"
    assert cfg.registry_dir == tmp_path / "data" / "registry"
    assert cfg.db_path == tmp_path / "data" / "ffdraft.duckdb"
    assert cfg.league_toml == tmp_path / "league.toml"


def test_load_config_creates_directories(tmp_path: Path):
    cfg = load_config(root=tmp_path)
    assert cfg.snapshots_dir.is_dir()
    assert cfg.registry_dir.is_dir()


def test_load_config_reads_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", "abc123")
    monkeypatch.setenv("YAHOO_LEAGUE_ID", "99999")
    cfg = load_config(root=tmp_path)
    assert cfg.yahoo_client_id == "abc123"
    assert cfg.yahoo_league_id == "99999"


def test_load_config_missing_env_is_none(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("FANTASYPROS_API_KEY", raising=False)
    cfg = load_config(root=tmp_path)
    assert cfg.fantasypros_api_key is None
