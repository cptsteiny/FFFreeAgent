"""Frozen contracts shared across the valuation engine.

This module is the seam that lets the valuation modules be built in
PARALLEL: each one implements or consumes a dataclass defined here, so no
module needs another's code to exist. Treat it as frozen once Task 2 lands.

Every dataclass is frozen because these are read concurrently and a mutable
model invites in-place mutation of shared state.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ffdraft.scoring.rules import ScoringRules

#: The three replacement-level strategies the spec names. No default is
#: exported: until the backtest reports (Task 15), a caller must choose
#: explicitly, so an unvalidated strategy cannot silently become the board.
BASELINE_STRATEGIES: tuple[str, ...] = ("worst_starter", "man_games", "adp_cutoff")

#: Positions eligible for this league's W/R/T flex slots.
FLEX_POSITIONS: tuple[str, ...] = ("RB", "WR", "TE")

#: Roster keys that are SLOTS, not positions, and so must never be passed
#: through `normalize_position`. Named here rather than inlined because three
#: modules make the same distinction (`starter_slots`, `draft_sim._open_slots`,
#: `roster_score._starting_slots`) and a fourth spelling of it is how the
#: DEF/DST seam kept recurring.
NON_POSITION_SLOTS: frozenset[str] = frozenset({"FLEX", "BN"})

#: Milestone stat groups. Passing is separate because its thresholds are
#: 200/300/400 where rushing and receiving are 50/100/150.
MILESTONE_GROUPS: tuple[str, ...] = ("rushing", "receiving", "passing")

MILESTONE_THRESHOLDS: dict[str, tuple[int, ...]] = {
    "rushing": (50, 100, 150),
    "receiving": (50, 100, 150),
    "passing": (200, 300, 400),
}


def validate_strategy(strategy: str) -> str:
    """Raise on an unknown strategy rather than silently producing a board."""
    if strategy not in BASELINE_STRATEGIES:
        raise ValueError(
            f"unknown baseline strategy {strategy!r}; "
            f"expected one of {BASELINE_STRATEGIES}"
        )
    return strategy


def starter_slots(r: ScoringRules) -> dict[str, int]:
    """Leaguewide starter slots per position, derived from league.toml.

    Derived, never hardcoded: this league is QB1/WR2/RB1/TE1/FLEX2/K1/DST1,
    which is ONE dedicated RB and TWO flex spots. A hardcoded conventional
    shape would misprice every RB on the board.

    POSITION KEYS ARRIVE ALREADY CANONICAL, and that is load-bearing rather
    than tidy. `league.toml` spells the defense slot `DEF`; `ScoringRules`
    normalizes it to `DST` at construction (see `rules._canonical_roster`),
    which is what the registry, every built board and every `player_value`
    row actually carry. `baseline.compute` looks the slot count up as
    `slots.get("DST", 0)`, so a raw `DEF` dict returns **0** and
    `_nth_best(points, "DST", 0)` then takes the BEST defense as replacement
    level instead of the 12th.

    MEASURED on the real 2026 board before this was fixed: under
    `worst_starter` and `man_games` the top DST had `vor` exactly 0.00 -- it
    was its own baseline -- and 31 of 32 defenses came out negative. The two
    strategies were bit-identical for DST, because `man_games`' 1.15 inflation
    multiplied a zero index (`ceil(0 * 1.15) == 0`). `adp_cutoff` was spared
    only because it returns early on a different code path that never consults
    these slots.

    `FLEX` survives as its own key on purpose: it is a slot, not a position,
    and `normalize_position` has no business mapping it. `_canonical_roster`
    exempts it via `NON_POSITION_SLOTS`, so the flex slot count is preserved
    here without this function having to know about the distinction -- which
    is the point of normalizing once, at construction, rather than in each of
    the four consumers that previously had to remember.
    """
    # Keys are ALREADY canonical -- `ScoringRules` normalizes at construction
    # (see `rules._canonical_roster` for the four defects that motivated it).
    # Do NOT re-normalize here: a second site is how the two spellings drift
    # apart again.
    return {slot: count * r.teams for slot, count in r.roster.items()}


@dataclass(frozen=True)
class MilestoneModel:
    """Linear fit of realized per-game milestone bonus onto season total.

    coefficients / residual_sd are keyed by (stat_group, position).
    residual_sd is consumed by `distribution` -- freezing it here is what
    lets milestone and distribution be built concurrently.
    """
    coefficients: dict[tuple[str, str], tuple[float, float]]
    residual_sd: dict[tuple[str, str], float]
    seasons_fit: tuple[int, ...]


@dataclass(frozen=True)
class ReturnsModel:
    """Return-yardage projection from historical usage.

    `naive_baseline_mae` and `model_mae` are recorded so Task 5 can enforce
    the spec rule: if the model does not beat the naive prior-season
    baseline, the naive version ships.
    """
    yards_by_uid: dict[str, float]
    shrink_weight: float
    seasons_fit: tuple[int, ...]
    naive_baseline_mae: float
    model_mae: float

    @property
    def beat_naive(self) -> bool:
        return self.model_mae < self.naive_baseline_mae


@dataclass(frozen=True)
class Baselines:
    """Replacement level per position, and the flex split that produced it.

    by_position values may be None: a position with too few players to
    reach replacement level has NO baseline. Null is not zero, anywhere --
    a 0.0 baseline would make every player at that position look
    replacement-level-good.
    """
    strategy: str
    by_position: dict[str, float | None]
    flex_allocation: dict[str, int]


@dataclass(frozen=True)
class RiskProfile:
    """Round-dependent risk posture. lambda_early is expected negative
    (protect foundation picks), lambda_late positive (chase upside).

    BOTH are fit by the backtest, never asserted. `enabled` is False when
    the fit failed to beat lambda=0 out of sample, in which case the board
    ships unadjusted -- see spec 5.6.
    """
    lambda_early: float
    lambda_late: float
    rounds: int
    enabled: bool = True

    def lambda_for_round(self, rnd: int) -> float:
        if not self.enabled or self.rounds <= 1:
            return 0.0
        t = (rnd - 1) / (self.rounds - 1)
        return self.lambda_early + (self.lambda_late - self.lambda_early) * t


@dataclass(frozen=True)
class Roster:
    """A finished simulated roster: position -> list of player_uid."""
    slots: dict[str, tuple[str, ...]]
    draft_slot: int
    season: int

    def all_uids(self) -> tuple[str, ...]:
        return tuple(u for v in self.slots.values() for u in v)


@dataclass(frozen=True)
class DraftState:
    """Who has been picked, and whose turn it is.

    `picked` is every drafted uid in PICK ORDER -- the ordering is what makes
    `overall_pick` derivable rather than separately tracked state that could
    disagree with it. `my_uids` is the subset on my roster.
    """
    teams: int
    rounds: int
    draft_slot: int
    picked: tuple[str, ...]
    my_uids: tuple[str, ...]

    @property
    def overall_pick(self) -> int:
        """1-indexed overall pick currently on the clock."""
        return len(self.picked) + 1

    def pick_number(self, rnd: int) -> int:
        """My overall pick in round `rnd`, 1-indexed, SNAKE order.

        Odd rounds run 1..teams, even rounds run teams..1. Getting this wrong
        computes survival against the wrong pick, which is the most
        load-bearing input in the whole engine.
        """
        if rnd % 2 == 1:
            seat = self.draft_slot
        else:
            seat = self.teams - self.draft_slot + 1
        return (rnd - 1) * self.teams + seat

    def my_next_picks(self, *, count: int = 3) -> tuple[int, ...]:
        """My next `count` picks that have not happened yet."""
        upcoming = [
            self.pick_number(rnd)
            for rnd in range(1, self.rounds + 1)
            if self.pick_number(rnd) >= self.overall_pick
        ]
        return tuple(upcoming[:count])


@dataclass(frozen=True)
class Recommendation:
    """One ranked suggestion, carrying the sentence that justifies it."""
    player_uid: str
    display_name: str
    position: str
    vor: float
    vona: float
    survival_next: float
    tier: int | None
    reason: str
