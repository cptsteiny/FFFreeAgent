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
    ],
)
def test_normalize_team(raw, expected):
    assert nz.normalize_team(raw) == expected


def test_alias_applies_before_matching(cfg):
    aliases = nz.load_aliases(cfg)
    assert nz.apply_alias("hollywoodbrown", aliases) == "marquisebrown"


def test_alias_passthrough_when_unknown(cfg):
    aliases = nz.load_aliases(cfg)
    assert nz.apply_alias("joshallen", aliases) == "joshallen"
