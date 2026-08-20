import pytest

from ffdraft.identity import dst


def test_there_are_exactly_32_teams():
    assert len(dst.DST_TEAMS) == 32


def test_team_abbrs_are_unique():
    abbrs = [t.team_abbr for t in dst.DST_TEAMS]
    assert len(set(abbrs)) == 32


@pytest.mark.parametrize(
    "text,expected",
    [
        ("New York Giants", "NYG"),
        ("NYG", "NYG"),
        ("Giants D/ST", "NYG"),
        ("New York Giants DST", "NYG"),
        ("Kansas City Chiefs", "KC"),
        ("KAN", "KC"),
        ("Washington Commanders", "WAS"),
        ("WSH", "WAS"),
        ("Jacksonville Jaguars", "JAX"),
        ("JAC", "JAX"),
        ("Los Angeles Rams", "LAR"),
        ("LA", "LAR"),
    ],
)
def test_lookup_dst_handles_source_variants(text, expected):
    found = dst.lookup_dst(text)
    assert found is not None
    assert found.team_abbr == expected


def test_lookup_dst_returns_none_for_a_real_player():
    assert dst.lookup_dst("Josh Allen") is None


def test_every_team_resolves_from_its_own_display_name():
    for team in dst.DST_TEAMS:
        assert dst.lookup_dst(team.display_name) is team


def test_city_nickname_defense_resolves():
    found = dst.lookup_dst("Chicago Bears Defense")
    assert found is not None
    assert found.team_abbr == "CHI"


def test_nickname_defense_resolves():
    found = dst.lookup_dst("Bears Defense")
    assert found is not None
    assert found.team_abbr == "CHI"


def test_city_defense_resolves():
    found = dst.lookup_dst("Chicago Defense")
    assert found is not None
    assert found.team_abbr == "CHI"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("NYG D/ST", "NYG"),
        ("KC DST", "KC"),
        ("SF DEF", "SF"),
        ("CHI D/ST", "CHI"),
    ],
)
def test_abbreviation_plus_suffix_resolves(text, expected):
    found = dst.lookup_dst(text)
    assert found is not None
    assert found.team_abbr == expected


def test_every_team_resolves_from_display_name_plus_defense_suffix():
    for team in dst.DST_TEAMS:
        found = dst.lookup_dst(f"{team.display_name} Defense")
        assert found is not None, f"{team.display_name} Defense failed to resolve"
        assert found.team_abbr == team.team_abbr


@pytest.mark.parametrize(
    "name",
    [
        "Josh Allen",
        "Christian McCaffrey",
        "Saquon Barkley",
        "Aaron Jones",
        "Jayden Daniels",
        "Cam Ward",
    ],
)
def test_lookup_dst_returns_none_for_real_players(name):
    assert dst.lookup_dst(name) is None


@pytest.mark.parametrize(
    "text",
    [
        "New York Defense",
        "New York D/ST",
        "New York",
        "Los Angeles Defense",
        "Los Angeles D/ST",
    ],
)
def test_shared_market_cities_never_guess_a_team(text):
    """NY and LA each host two teams, so a city-only rendering is ambiguous.

    Guessing either one would silently mis-assign a DST. The _BY_CITY index
    derives its exclusions from DST_TEAMS, so this also fails loudly if that
    collision guard is ever removed.
    """
    assert dst.lookup_dst(text) is None
