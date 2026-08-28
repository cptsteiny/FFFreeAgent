"""Roster state -> marginal value per position.

THIS IS WHAT DISTINGUISHES THE TOOL FROM A CHEAT SHEET (parent spec 5.2). A
cheat sheet ranks players by value in the abstract. A draft tool ranks them
by value TO THIS ROSTER: a fourth WR is worth his flex-marginal contribution,
not his raw VOR, and the second QB in a one-QB league is a backup no matter
how good he is.

THE MULTIPLIER, and why it is not binary. Positions do not go from "needed"
to "worthless" -- they step down:

  * a DEDICATED starting slot open        -> 1.0  (full value)
  * only FLEX open, and eligible          -> 0.85 (a real starter, slightly
                                             discounted: flex competes across
                                             three positions, so the marginal
                                             flex starter is weaker than the
                                             marginal dedicated one)
  * nothing but bench                     -> 0.25 (injuries and byes are real
                                             in a 15-round, 6-bench league --
                                             0.0 would drop him off the board)

The three constants are judgment, not measurement, and they are named
constants precisely so that is visible. They are also the natural thing for
a Phase 5 Monte Carlo to replace with a measured quantity.
"""
from __future__ import annotations

from ffdraft.engine import types
from ffdraft.scoring.rules import ScoringRules

#: See the module docstring. Judgment, not measurement.
DEDICATED_VALUE = 1.0
FLEX_VALUE = 0.85
BENCH_VALUE = 0.25


def open_slots(
    state: types.DraftState,
    r: ScoringRules,
    *,
    positions: dict[str, str] | None = None,
) -> dict[str, int]:
    """Unfilled STARTING slots by position, after my picks so far.

    `positions` maps player_uid -> canonical position. It is a parameter
    rather than a lookup because this module stays pure -- the registry read
    belongs to the caller, which already holds it.

    Keys are canonical (`DST`, not `DEF`) because `ScoringRules` normalizes
    at construction (Task 1). FLEX is counted separately in `_flex_open`.

    RAISES on a uid I hold whose position the caller could not supply. Null
    is not zero: skipping the unknown player would return an
    empty-but-valid-looking count that OVERSTATES my remaining need, and the
    caller would go on drafting for a slot that is already full. A degraded
    mapping is a caller bug, and it fails closed here rather than quietly
    mispricing the board.
    """
    positions = positions or {}
    remaining = {
        slot: count
        for slot, count in r.roster.items()
        if slot not in types.NON_POSITION_SLOTS
    }
    for uid in state.my_uids:
        pos = positions.get(uid)
        if not pos:
            raise ValueError(
                f"no position for drafted player {uid!r}; `positions` must "
                f"cover every uid in `state.my_uids` -- a missing entry would "
                f"silently overstate the roster's remaining need"
            )
        if remaining.get(pos, 0) > 0:
            remaining[pos] -= 1
    return remaining


def _flex_open(
    state: types.DraftState,
    r: ScoringRules,
    positions: dict[str, str],
) -> int:
    """Unfilled FLEX slots: total flex minus flex-eligible players who have
    already overflowed their dedicated slots.

    The flex pool is LEAGUEWIDE, not per position: an RB and a WR who have
    each overflowed their own slots consume both flex spots between them, so
    a TE that then overflows is a bench player.

    Both subtractions clamp at 0 on purpose. `open_slots` never decrements
    past zero, so `started` cannot exceed the position's slot count; and five
    WRs in a WR2+FLEX2 league overflow by three against a pool of two, which
    must read as 0 open flex rather than -1.
    """
    total_flex = r.roster.get("FLEX", 0)
    dedicated = open_slots(state, r, positions=positions)
    overflow = 0
    counts: dict[str, int] = {}
    for uid in state.my_uids:
        pos = positions.get(uid)
        if pos in types.FLEX_POSITIONS:
            counts[pos] = counts.get(pos, 0) + 1
    for pos, n in counts.items():
        started = r.roster.get(pos, 0) - dedicated.get(pos, 0)
        overflow += max(0, n - started)
    return max(0, total_flex - overflow)


def marginal_multiplier(
    state: types.DraftState,
    r: ScoringRules,
    position: str,
    *,
    positions: dict[str, str] | None = None,
) -> float:
    """How much a player at `position` is worth to THIS roster, in [0, 1]."""
    positions = positions or {}
    if open_slots(state, r, positions=positions).get(position, 0) > 0:
        return DEDICATED_VALUE
    if position in types.FLEX_POSITIONS and _flex_open(state, r, positions) > 0:
        return FLEX_VALUE
    return BENCH_VALUE
