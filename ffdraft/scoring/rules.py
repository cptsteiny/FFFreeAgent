"""League scoring rules loader.

`league.toml` (repo root) is a hand-transcribed record of one real Yahoo
league's scoring settings (league 512030, "All the Marbles"). This module
loads and validates that file into a `ScoringRules` object that the scoring
engine (a later task) applies to ensembled projections.

Fail closed: any `[scoring]` key that is not part of the frozen canonical
stat vocabulary (`ffdraft.projections.vocabulary.CANONICAL_STATS`) raises
`ValueError` naming the offending key. A typo'd stat name must never be
silently ignored -- that would score nothing for that stat, forever, with
no signal that anything was wrong.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from os import PathLike

from ffdraft.projections.vocabulary import CANONICAL_STATS

#: Sub-tables inside [scoring] that are tiered lookup tables, not flat stat
#: names. They must not be validated against CANONICAL_STATS.
_TIER_TABLE_KEYS = ("dst_points_allowed", "dst_yards_allowed")


@dataclass(frozen=True)
class ScoringRules:
    """Validated scoring rules for one league."""

    league_id: str
    name: str
    teams: int
    bench_slots: int
    roster: dict[str, int]
    points_per_unit: dict[str, float]
    fg_tiers: dict[str, float] = field(default_factory=dict)
    dst_points_allowed: dict[int, float] = field(default_factory=dict)
    dst_yards_allowed: dict[int, float] = field(default_factory=dict)

    def draft_pool_size(self) -> int:
        """Total roster spots leaguewide: teams * (starters + bench)."""
        starters = sum(self.roster.values())
        return self.teams * (starters + self.bench_slots)

    def dst_points_allowed_value(self, points: float) -> float:
        """Points scored for a DST allowing `points`.

        Tier keys are inclusive lower bounds; selects the highest key that
        is <= `points`.
        """
        return _tier_lookup(self.dst_points_allowed, points)

    def dst_yards_allowed_value(self, yards: float) -> float:
        """Points scored for a DST allowing `yards`.

        Tier keys are inclusive lower bounds; selects the highest key that
        is <= `yards`.
        """
        return _tier_lookup(self.dst_yards_allowed, yards)


def _tier_lookup(tiers: dict[int, float], value: float) -> float:
    eligible = [k for k in tiers if k <= value]
    if not eligible:
        raise ValueError(
            f"no tier bound <= {value!r} in tiers {sorted(tiers)}"
        )
    return tiers[max(eligible)]


def _canonical_roster(roster: dict[str, object]) -> dict[str, int]:
    """Roster slots keyed by CANONICAL position codes.

    `league.toml` spells the defense slot `DEF`; `identity.normalize` maps
    DEF/D-ST to `DST`, which is what the registry, every board and every
    `player_value` row carry. Normalizing HERE, once, is what stops the seam
    that has already produced four separate defects -- each one a consumer
    that read this dict and forgot to normalize:

      * bench slots filed under "BN" made 40% of every roster unscoreable
      * draft_sim's `DEF` made all 32 defenses undraftable (raised at pick
        169 of 180)
      * roster_score's `DEF` would have scored a drafted defense 0 all season
      * starter_slots' `DEF` made the DST replacement level the BEST defense,
        so 31 of 32 defenses priced negative

    `FLEX` (and `BN`) are SLOTS, not positions: `normalize_position` has no
    business mapping them, and mapping them would lose the flex slot count.
    """
    from ffdraft.engine.types import NON_POSITION_SLOTS
    from ffdraft.identity.normalize import normalize_position

    out: dict[str, int] = {}
    for slot, count in roster.items():
        key = slot if slot in NON_POSITION_SLOTS else normalize_position(slot)
        if key in out:
            raise ValueError(
                f"roster slots {slot!r} and another entry both normalize to"
                f" {key!r}; league.toml must not name the same position twice"
            )
        out[key] = int(count)
    return out


def load_rules(path: str | PathLike[str]) -> ScoringRules:
    """Load and validate a `league.toml` scoring rules file.

    Raises ValueError if a [scoring] key (excluding the tiered sub-tables
    dst_points_allowed / dst_yards_allowed) is not in
    vocabulary.CANONICAL_STATS.
    """
    with open(path, "rb") as f:
        data = tomllib.load(f)

    league = data["league"]
    roster = data["roster"]
    scoring = data.get("scoring", {})

    points_per_unit: dict[str, float] = {}
    dst_points_allowed: dict[int, float] = {}
    dst_yards_allowed: dict[int, float] = {}

    for key, value in scoring.items():
        if key == "dst_points_allowed":
            dst_points_allowed = {int(k): float(v) for k, v in value.items()}
            continue
        if key == "dst_yards_allowed":
            dst_yards_allowed = {int(k): float(v) for k, v in value.items()}
            continue
        if key not in CANONICAL_STATS:
            raise ValueError(
                f"unknown stat name in [scoring]: {key!r} is not in "
                "vocabulary.CANONICAL_STATS"
            )
        points_per_unit[key] = float(value)

    fg_tiers = {k: v for k, v in points_per_unit.items() if k.startswith("fg_")}

    return ScoringRules(
        league_id=str(league["league_id"]),
        name=str(league["name"]),
        teams=int(league["teams"]),
        bench_slots=int(league["bench_slots"]),
        roster=_canonical_roster(roster),
        points_per_unit=points_per_unit,
        fg_tiers=fg_tiers,
        dst_points_allowed=dst_points_allowed,
        dst_yards_allowed=dst_yards_allowed,
    )
