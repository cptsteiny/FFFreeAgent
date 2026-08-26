"""Deterministic snake-draft simulator for the backtest.

The backtest asks a counterfactual question -- "what roster would this board
have produced from draft slot 7?" -- and the only honest way to answer it is
to actually run the draft. This module runs it.

DETERMINISM IS THE POINT. A backtest that cannot be replayed cannot be
debugged: if a strategy scores badly you must be able to re-run the exact
same draft and watch where it went wrong. So every random draw here comes
from a `numpy.random.Generator` seeded explicitly by the caller. Global
`numpy.random` / `random` state is never touched, because any other test or
module that drew a number first would silently change our results.

Two agents sit at the table:

* **Opponents** draft to consensus. They take the best player left by
  `adp + N(0, adp_noise_sd)` -- ADP with a wobble, which is what a room of
  humans approximately does. The wobble is drawn ONCE PER PLAYER at the top
  of the draft rather than per pick, so a player the room has soured on stays
  soured on for the whole draft. Re-rolling every pick would average the
  noise away to nothing and the sim would collapse back to straight ADP.

* **You** draft to value. You take the highest `adjusted_vor` among players
  who still fit an unfilled slot on your roster -- so need constrains value,
  and you cannot end the draft with five quarterbacks and no kicker.
"""
from __future__ import annotations

import numpy as np
import polars as pl

from ffdraft.engine import types
from ffdraft.identity.normalize import normalize_position
from ffdraft.scoring.rules import ScoringRules

#: CAPACITY key for bench spots, used only to count how many bench picks
#: remain. league.toml names only the 9 starting slots, but the draft runs
#: 15 rounds, so the 6 bench spots need a capacity bucket; it accepts any
#: position.
#:
#: This key NEVER appears in the returned `Roster.slots` -- a bench pick is
#: filed under the player's real position (see `simulate`). `Roster.slots`
#: is a position -> uids map that overflows the starting requirement, which
#: is what lets `roster_score` start a bench player who outproduces a
#: starter that week.
BENCH_SLOT = "BN"


def pick_numbers(*, draft_slot: int, teams: int, rounds: int) -> tuple[int, ...]:
    """Overall pick numbers belonging to `draft_slot` in a snake draft.

    Odd rounds run 1..teams, even rounds run teams..1, so the slot at either
    end of the order picks back-to-back at the turn. Returned 1-indexed.
    """
    if not 1 <= draft_slot <= teams:
        raise ValueError(f"draft_slot {draft_slot} outside 1..{teams}")
    picks = []
    for rnd in range(1, rounds + 1):
        offset = draft_slot if rnd % 2 == 1 else teams - draft_slot + 1
        picks.append((rnd - 1) * teams + offset)
    return tuple(picks)


def _open_slots(r: ScoringRules) -> dict[str, int]:
    """Remaining capacity per slot, starters from league.toml plus bench.

    Roster KEYS are normalised to canonical position codes, because
    league.toml and the registry disagree on one of them: league.toml names
    the defense slot "DEF", while `identity.normalize` maps DEF/D/ST -> "DST"
    and the registry therefore stores "DST". Reusing `normalize_position`
    rather than hardcoding the pair keeps one source of truth for the mapping.

    Without this, `_slot_for("DST", ...)` matched no slot, every defense on
    the board was undraftable, and the 2024 backtest board ran out of players
    at overall pick 169 of 180 -- raising rather than silently short-drafting,
    which is how it was caught. FLEX and the bench key are not positions and
    pass through untouched.
    """
    capacity = {
        (slot if slot == "FLEX" else normalize_position(slot)): n
        for slot, n in r.roster.items()
    }
    capacity[BENCH_SLOT] = r.bench_slots
    return capacity


def _slot_for(position: str, remaining: dict[str, int]) -> str | None:
    """Which slot a player of `position` should fill, or None if no room.

    Dedicated slot first, then FLEX (if the position is flex-eligible),
    then bench. Filling the dedicated slot first matters: taking a WR into
    FLEX while the WR slot is open would strand the FLEX spot and leave a
    starting slot that only a WR can fill.
    """
    if remaining.get(position, 0) > 0:
        return position
    if position in types.FLEX_POSITIONS and remaining.get("FLEX", 0) > 0:
        return "FLEX"
    if remaining.get(BENCH_SLOT, 0) > 0:
        return BENCH_SLOT
    return None


def simulate(
    board: pl.DataFrame,
    adp: pl.DataFrame,
    *,
    draft_slot: int,
    r: ScoringRules,
    seed: int,
    adp_noise_sd: float,
) -> types.Roster:
    """Run one full snake draft and return the roster drafted at `draft_slot`.

    `board` carries player_uid, position, adjusted_vor.
    `adp` carries player_uid, adp.

    Only players present in BOTH frames can be drafted: a player with no ADP
    has no place in the opponents' queue, and one with no board row has no
    value to us. Dropping them is deliberate -- inventing an ADP would let a
    player the market has never heard of go undrafted-but-available forever.
    """
    rounds = sum(r.roster.values()) + r.bench_slots
    total_picks = r.teams * rounds

    joined = board.join(adp, on="player_uid", how="inner")
    if joined.height < total_picks:
        raise ValueError(
            f"board has {joined.height} players with ADP but the draft needs "
            f"{total_picks}; a draft that runs out of players is not a draft"
        )

    uids = joined.get_column("player_uid").to_list()
    # Normalised on BOTH sides of the comparison -- the roster keys in
    # `_open_slots` and the board's own position codes here. A board built
    # from the registry already carries canonical codes ("DST"), but a caller
    # passing league-flavoured ones ("DEF") must not silently make an entire
    # position undraftable. Normalising both means the two can never drift.
    positions = [
        normalize_position(p) for p in joined.get_column("position").to_list()
    ]
    vor = joined.get_column("adjusted_vor").to_list()
    adp_values = joined.get_column("adp").to_list()

    rng = np.random.default_rng(seed)
    noise = rng.normal(0.0, adp_noise_sd, size=len(uids)) if adp_noise_sd else np.zeros(len(uids))
    noisy_adp = [a + float(n) for a, n in zip(adp_values, noise)]

    # Opponents consume this queue in order; ties break on player_uid so the
    # result never depends on the join's row order.
    opponent_order = sorted(range(len(uids)), key=lambda i: (noisy_adp[i], uids[i]))
    # Our own preference order, best value first, same deterministic tiebreak.
    own_order = sorted(range(len(uids)), key=lambda i: (-vor[i], uids[i]))

    taken = [False] * len(uids)
    remaining = _open_slots(r)
    slots: dict[str, list[str]] = {}
    my_picks = set(pick_numbers(draft_slot=draft_slot, teams=r.teams, rounds=rounds))

    opp_cursor = 0
    for overall in range(1, total_picks + 1):
        if overall in my_picks:
            chosen = None
            for i in own_order:
                if taken[i]:
                    continue
                slot = _slot_for(positions[i], remaining)
                if slot is not None:
                    chosen = (i, slot)
                    break
            if chosen is None:
                raise ValueError(
                    f"no draftable player fits the roster at overall pick {overall}"
                )
            i, slot = chosen
            taken[i] = True
            remaining[slot] -= 1
            # Capacity is consumed against `slot` (including BENCH_SLOT), but
            # the player is FILED under his real position. `Roster.slots` is a
            # position -> uids map that deliberately OVERFLOWS the starting
            # requirement, which is exactly what roster_score assumes: it picks
            # the best legal lineup week by week, so a bench player who
            # outproduces a starter is correctly startable.
            #
            # USER RULING 2026-08-26. Filing bench picks under a literal "BN"
            # key instead made them unscoreable: roster_score iterates
            # `slots` keys AS POSITIONS, so "BN" matched no dedicated slot and
            # is not in FLEX_POSITIONS. MEASURED before the fix -- a 200-yard
            # rushing week from a bench RB scored 1.0, i.e. only the 10-yard
            # starter counted. Six of every fifteen roster spots (40%) were
            # silently invisible, and the backtest would have understated every
            # strategy equally quietly.
            filed_under = positions[i] if slot == BENCH_SLOT else slot
            slots.setdefault(filed_under, []).append(uids[i])
        else:
            while taken[opponent_order[opp_cursor]]:
                opp_cursor += 1
            taken[opponent_order[opp_cursor]] = True
            opp_cursor += 1

    return types.Roster(
        slots={k: tuple(v) for k, v in slots.items()},
        draft_slot=draft_slot,
        season=0,
    )
