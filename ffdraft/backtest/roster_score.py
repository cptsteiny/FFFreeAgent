"""Score a drafted roster against real historical actuals, under COMPLETE
league rules (spec D7).

This is the backtest's objective function: every strategy comparison in Phase
2 -- which baseline ships, whether the risk posture beats lambda=0, whether
the ensemble beats a single source -- reduces to the number this module
returns. A systematic error here does not raise; it silently ranks the wrong
strategy first, and the whole phase's conclusions inherit it.

Three things separate this from `scoring.engine.score_board`, and each is a
place the obvious implementation is wrong:

1. MILESTONE BONUSES COME FROM REAL PER-GAME ROWS, NOT THE REGRESSION.
   `engine.milestone` fits realized-bonus onto a SEASON TOTAL because a
   projection is a season total and the per-game distribution behind it is
   unknown. The backtest has no such handicap: `historical_stats` is already
   per (player, season, WEEK), so the bonuses are simply counted. This module
   therefore does not import `engine.milestone` at all -- substituting a
   fitted estimate for a measured fact would blur exactly the signal the
   backtest exists to measure.

   The thresholds are PER GAME. A player with 60 rushing yards in each of two
   weeks clears 50 TWICE and earns 2 points. Thresholding the 120-yard season
   total once would instead pay 50 and 100 -- also 2 points, coincidentally,
   which is why this is so easy to ship broken. Four such weeks separate them:
   per game pays 4, a season total caps at the three tiers and pays 3.

2. ONLY STARTERS SCORE, AND THE LINEUP IS CHOSEN WEEK BY WEEK.
   A roster's bench is real -- points scored by a benched player are points
   you did not get. `Roster.slots` is a position -> drafted-uids map that
   OVERFLOWS the league's starting requirement (the draft simulator fills
   bench spots into the same keys), so scoring it means picking a legal
   lineup. Picking one lineup for the whole season understates a roster:
   real managers start whoever produced that week, and two QBs alternating
   6-TD weeks are worth both weeks, not one.

3. NULL IS NEVER ZERO. Delegating the arithmetic to
   `scoring.engine.score_stat_line` is not merely reuse -- it is what keeps
   the tiered `def_pa` / `def_ya` lookups honest. An absent `def_pa` row must
   not be read as a shutout (+10). We build each week's stat line from the
   rows that EXIST and never fill missing stats with 0.0.

Retrospective lineup optimization is deliberate. It measures the roster's
attainable value rather than a manager's start/sit skill, which is the
quantity the baseline comparison is trying to isolate; every strategy under
test gets the same benefit, so the comparison stays fair.
"""
from __future__ import annotations

from collections import defaultdict

import polars as pl

from ffdraft.engine import types
from ffdraft.identity.normalize import normalize_position
from ffdraft.scoring.engine import score_stat_line
from ffdraft.scoring.rules import ScoringRules

#: Canonical yardage stat per milestone group. Mirrors the same mapping in
#: `engine.milestone`, duplicated rather than imported so this module has no
#: dependency on the predictive model (see point 1 above).
_GROUP_STAT: dict[str, str] = {
    "rushing": "rush_yds",
    "receiving": "rec_yds",
    "passing": "pass_yds",
}


def _milestone_bonus(line: dict[str, float]) -> float:
    """Bonus points earned by ONE game's stat line.

    Each group is thresholded on its OWN yardage stat -- pooling rushing and
    receiving would pay a bonus for a 40/40 game that earns nothing in
    reality. Thresholds are inclusive lower bounds, and every cleared tier
    pays: a 120-yard rushing game earns the 50 tier AND the 100 tier.
    """
    total = 0.0
    for group, stat in _GROUP_STAT.items():
        yards = line.get(stat)
        if yards is None:
            continue
        for threshold in types.MILESTONE_THRESHOLDS[group]:
            if yards >= threshold:
                total += 1.0
    return total


def _starting_slots(r: ScoringRules) -> tuple[dict[str, int], int]:
    """(dedicated slots per position, flex count) for ONE team.

    Read off `r.roster` rather than hardcoded: this league is QB1/WR2/RB1/
    TE1/FLEX2/K1/DEF1, and a conventional RB2 assumption would start a
    replacement-level back every week of the backtest.

    Keys are normalised to canonical position codes for the same reason
    `draft_sim._open_slots` does it: league.toml names the defense slot "DEF",
    but `identity.normalize` maps DEF/D/ST -> "DST" and that is what the
    registry stores and what `Roster.slots` is therefore keyed by. Left
    unnormalised, `dedicated` would carry a "DEF" entry that no rostered
    player matches, and a drafted defense would never start -- scoring 0 all
    season while looking like a filled slot.
    """
    dedicated = {
        normalize_position(pos): n
        for pos, n in r.roster.items()
        if pos != "FLEX"
    }
    return dedicated, int(r.roster.get("FLEX", 0))


def _best_lineup_points(
    week_points: dict[str, float],
    roster_positions: dict[str, list[str]],
    dedicated: dict[str, int],
    flex_count: int,
) -> float:
    """Points scored by the best legal lineup for ONE week.

    Greedy, and provably optimal for this slot shape: dedicated slots are
    disjoint by position, so each takes its own position's best, and the flex
    pool is then the union of the leftovers at flex-eligible positions --
    taking the highest-scoring leftovers maximizes the remainder. This holds
    because FLEX is the only multi-position slot; a league with overlapping
    superflex/flex tiers would need a matching, and this function would have
    to change with it.
    """
    total = 0.0
    leftovers: list[float] = []

    for pos, uids in roster_positions.items():
        # A player with no rows this week scored 0.0 -- a real outcome (he was
        # inactive), not a missing value, and starting him is a real cost.
        scores = sorted((week_points.get(u, 0.0) for u in uids), reverse=True)
        n = dedicated.get(pos, 0)
        total += sum(scores[:n])
        if pos in types.FLEX_POSITIONS:
            leftovers.extend(scores[n:])

    if flex_count:
        leftovers.sort(reverse=True)
        total += sum(leftovers[:flex_count])

    return total


def score(roster: types.Roster, actuals: pl.DataFrame, r: ScoringRules) -> float:
    """Points scored by `roster` over `roster.season`, under complete rules.

    `actuals` is the long format of `historical_stats`
    (`player_uid, season, week, stat, value`), which may span several
    seasons; only `roster.season` is read, because a roster drafted for one
    season cannot be credited with another's production.

    Returns the sum over weeks of the best legal starting lineup's points.
    A drafted player with no actuals contributes 0.0 rather than raising:
    he never played, which is a real (and costly) draft outcome.
    """
    dedicated, flex_count = _starting_slots(r)

    # Normalised to match `dedicated`'s keys: a Roster built by hand (or by an
    # older simulator) may carry league-flavoured "DEF" where the canonical
    # code is "DST". Merged rather than overwritten so a roster carrying BOTH
    # spellings keeps every player instead of silently dropping one group.
    roster_positions: dict[str, list[str]] = {}
    for pos, uids in roster.slots.items():
        if uids:
            key = pos if pos == "FLEX" else normalize_position(pos)
            roster_positions.setdefault(key, []).extend(uids)
    rostered = {u for uids in roster_positions.values() for u in uids}
    if not rostered:
        return 0.0

    if actuals.height == 0:
        return 0.0

    rows = (
        actuals.filter(
            (pl.col("season") == roster.season)
            & pl.col("player_uid").is_in(list(rostered))
        )
        .select(["player_uid", "week", "stat", "value"])
        .rows()
    )

    # (week, uid) -> stat line, built ONLY from rows that exist. A NULL value
    # is dropped, never coerced: for the tiered def_pa / def_ya a 0.0 would
    # award the best tier outright (see module docstring point 3).
    lines: dict[tuple[int, str], dict[str, float]] = defaultdict(dict)
    for player_uid, week, stat, value in rows:
        if value is None:
            continue
        lines[(int(week), player_uid)][stat] = float(value)

    if not lines:
        return 0.0

    week_points: dict[int, dict[str, float]] = defaultdict(dict)
    for (week, player_uid), line in lines.items():
        week_points[week][player_uid] = (
            score_stat_line(line, r) + _milestone_bonus(line)
        )

    return float(
        sum(
            _best_lineup_points(points, roster_positions, dedicated, flex_count)
            for points in week_points.values()
        )
    )
