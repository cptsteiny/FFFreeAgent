"""The 32 team defenses. A hand table, because the exit criterion demands all 32 resolve."""
from __future__ import annotations

from dataclasses import dataclass

from ffdraft.identity.normalize import merge_name, normalize_team


@dataclass(frozen=True)
class DstTeam:
    team_abbr: str
    display_name: str


DST_TEAMS: tuple[DstTeam, ...] = (
    DstTeam("ARI", "Arizona Cardinals"),
    DstTeam("ATL", "Atlanta Falcons"),
    DstTeam("BAL", "Baltimore Ravens"),
    DstTeam("BUF", "Buffalo Bills"),
    DstTeam("CAR", "Carolina Panthers"),
    DstTeam("CHI", "Chicago Bears"),
    DstTeam("CIN", "Cincinnati Bengals"),
    DstTeam("CLE", "Cleveland Browns"),
    DstTeam("DAL", "Dallas Cowboys"),
    DstTeam("DEN", "Denver Broncos"),
    DstTeam("DET", "Detroit Lions"),
    DstTeam("GB", "Green Bay Packers"),
    DstTeam("HOU", "Houston Texans"),
    DstTeam("IND", "Indianapolis Colts"),
    DstTeam("JAX", "Jacksonville Jaguars"),
    DstTeam("KC", "Kansas City Chiefs"),
    DstTeam("LAC", "Los Angeles Chargers"),
    DstTeam("LAR", "Los Angeles Rams"),
    DstTeam("LV", "Las Vegas Raiders"),
    DstTeam("MIA", "Miami Dolphins"),
    DstTeam("MIN", "Minnesota Vikings"),
    DstTeam("NE", "New England Patriots"),
    DstTeam("NO", "New Orleans Saints"),
    DstTeam("NYG", "New York Giants"),
    DstTeam("NYJ", "New York Jets"),
    DstTeam("PHI", "Philadelphia Eagles"),
    DstTeam("PIT", "Pittsburgh Steelers"),
    DstTeam("SEA", "Seattle Seahawks"),
    DstTeam("SF", "San Francisco 49ers"),
    DstTeam("TB", "Tampa Bay Buccaneers"),
    DstTeam("TEN", "Tennessee Titans"),
    DstTeam("WAS", "Washington Commanders"),
)

_BY_ABBR = {t.team_abbr: t for t in DST_TEAMS}
_BY_MERGE_NAME = {merge_name(t.display_name): t for t in DST_TEAMS}
#: Last word of each display name, e.g. "giants" -> NYG. Unique across all 32.
_BY_NICKNAME = {merge_name(t.display_name.split()[-1]): t for t in DST_TEAMS}

#: Tokens sources append to a defense name; stripped before nickname lookup.
_DST_TOKENS = ("d/st", "dst", "def", "d st", "defense", "special teams")


def lookup_dst(text: str) -> DstTeam | None:
    """Resolve any source's rendering of a team defense to its canonical entry."""
    if not text or not text.strip():
        return None

    abbr = normalize_team(text)
    if abbr in _BY_ABBR:
        return _BY_ABBR[abbr]

    stripped = text.lower()
    for token in _DST_TOKENS:
        stripped = stripped.replace(token, " ")

    key = merge_name(stripped)
    if key in _BY_MERGE_NAME:
        return _BY_MERGE_NAME[key]
    if key in _BY_NICKNAME:
        return _BY_NICKNAME[key]
    return None
