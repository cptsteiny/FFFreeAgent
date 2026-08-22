import pytest

from ffdraft.identity import normalize as nz


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Josh Allen", "joshallen"),
        ("Marquise Brown", "marquisebrown"),
        ("Michael Pittman Jr.", "michaelpittman"),
        ("Odell Beckham Jr", "odellbeckham"),
        ("Robert Griffin III", "robertgriffin"),
        ("Ken Walker III", "kenwalker"),
        ("A.J. Brown", "ajbrown"),
        ("D'Andre Swift", "dandreswift"),
        ("Amon-Ra St. Brown", "amonrastbrown"),
        ("  Extra   Spaces  ", "extraspaces"),
    ],
)
def test_merge_name(raw, expected):
    assert nz.merge_name(raw) == expected


def test_strip_accents():
    assert nz.strip_accents("José") == "Jose"


@pytest.mark.parametrize(
    "raw,expected",
    [("DEF", "DST"), ("D/ST", "DST"), ("DST", "DST"), ("PK", "K"), ("K", "K"), ("qb", "QB")],
)
def test_normalize_position(raw, expected):
    assert nz.normalize_position(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("WSH", "WAS"), ("WAS", "WAS"),
        ("JAC", "JAX"), ("JAX", "JAX"),
        ("LA", "LAR"), ("LAR", "LAR"),
        ("ARZ", "ARI"), ("ARI", "ARI"),
        ("kc", "KC"),
        ("STL", "LAR"),
    ],
)
def test_normalize_team(raw, expected):
    assert nz.normalize_team(raw) == expected


def _write_teams_csv(cfg, rows: dict[str, str]) -> None:
    path = cfg.registry_dir / "teams.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        fh.write("variant,canonical\n")
        for variant, canonical in rows.items():
            fh.write(f"{variant},{canonical}\n")


def test_normalize_team_honors_cfg_registry(cfg):
    _write_teams_csv(cfg, {"ZZZ": "QQQ"})
    nz._clear_team_map_cache()
    assert nz.normalize_team("ZZZ", cfg) == "QQQ"


def test_normalize_team_cache_isolated_between_cfgs(cfg, tmp_path):
    from ffdraft.config import load_config

    _write_teams_csv(cfg, {"ZZZ": "QQQ"})
    nz._clear_team_map_cache()

    other_root = tmp_path / "other"
    other_root.mkdir()
    other_cfg = load_config(root=other_root)
    _write_teams_csv(other_cfg, {"ZZZ": "YYY"})
    nz._clear_team_map_cache()

    assert nz.normalize_team("ZZZ", cfg) == "QQQ"
    assert nz.normalize_team("ZZZ", other_cfg) == "YYY"


def test_normalize_team_no_cfg_backward_compatible():
    nz._clear_team_map_cache()
    assert nz.normalize_team("OAK") == "LV"


def test_normalize_team_missing_csv_passthrough(cfg):
    (cfg.registry_dir / "teams.csv").unlink(missing_ok=True)
    nz._clear_team_map_cache()
    assert nz.normalize_team("ZZZ", cfg) == "ZZZ"


def test_alias_applies_before_matching(cfg):
    aliases = nz.load_aliases(cfg)
    assert nz.apply_alias("hollywoodbrown", aliases) == "marquisebrown"


def test_alias_passthrough_when_unknown(cfg):
    aliases = nz.load_aliases(cfg)
    assert nz.apply_alias("joshallen", aliases) == "joshallen"


def test_load_aliases_missing_file_returns_empty_dict(cfg):
    """Missing aliases.csv is not an error -- load_aliases returns {}.

    This pins the primary path's own missing-file handling (`if path.exists()`
    guards the whole read) independently of the now-deleted unreachable
    fallback branch that used to also check cfg.root / "data" / "registry" --
    a path that was always identical to cfg.registry_dir, so it could never
    fire and deleting it must not change this behavior.
    """
    (cfg.registry_dir / "aliases.csv").unlink(missing_ok=True)
    assert nz.load_aliases(cfg) == {}
