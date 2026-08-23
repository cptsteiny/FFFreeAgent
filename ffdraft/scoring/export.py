"""The Phase 1 deliverable: a ranked CSV cheat sheet a human drafts from.

This module is the last hop before a person acts on the number. Everything
upstream can be re-run and re-inspected; this file is read once, at a draft
table, under time pressure. So it is written to make its own limitations
visible ON THE ARTIFACT rather than in documentation nobody opens mid-draft.

WHAT THE COLUMNS MEAN
---------------------
`points`
    Season-total projected fantasy points under this league's real scoring
    rules (`league.toml`), from `engine.score_board`.

`source_count`
    THE NUMBER OF DISTINCT PROJECTION SOURCES behind this player -- computed
    as `max(source_count)` over the player's `projection_ensemble` rows. This
    is the honest-thinness signal required by design spec section 4: a
    one-source player must be visibly thinner than a four-source consensus,
    not silently equal to it.

    It is deliberately NOT `score_board`'s `stat_source_count`, which counts
    ensembled STAT ROWS (how many distinct stats were projected), a different
    number entirely. Both are exported, under names that say which is which;
    `stat_source_count` is carried through as `stat_count` so the raw signal
    is not lost.

    `max` rather than `min` or a mean: a player is backed by three sources if
    three sources projected them at all. Individual stats legitimately vary
    in coverage (one source may omit `two_pt`), and taking the min would
    misreport a well-covered player as single-source because of one thin
    stat.

`stddev_points`
    Points-level dispersion, computed as the CONSERVATIVE UPPER BOUND

        stddev_points = sum over scored stats of |rate_s * stddev_s|

    where `rate_s` is the league's points-per-unit for stat `s` and
    `stddev_s` is the ensemble's cross-source sample standard deviation.

    THE ASSUMPTION, STATED PLAINLY: this is the perfectly-correlated case.
    It assumes every stat's disagreement moves together, which is not exactly
    true, so this OVERSTATES dispersion rather than understating it.

    The alternative -- adding in quadrature, `sqrt(sum((rate_s*stddev_s)^2))`
    -- assumes the stats are INDEPENDENT, which is flatly false: when sources
    disagree about a running back's workload they disagree about his carries,
    his rushing yards, AND his touchdowns in the same direction. Task 9
    flagged exactly this. Independence would understate the real spread, and
    it would understate it most for the correlated-upside players where the
    number matters most. Between a bound that errs wide and one that errs
    narrow in a way that hides risk, this picks the one that errs wide.

    Read it as "roughly how far apart the sources are on this player, at the
    pessimistic end", NOT as a calibrated forecast interval. It is a
    RELATIVE comparison tool between players, not an absolute confidence
    band.

    It is BLANK (never 0.0) when no scored stat has a dispersion -- most
    commonly a single-source player, where a sample stddev does not exist.
    Null is not zero: writing 0.0 would claim perfect certainty about the
    thinnest projections on the board, inverting the truth.

    The tiered stats `def_pa` / `def_ya` contribute NOTHING here. Their
    scoring is a non-linear tier lookup, so a per-unit `rate_s` does not
    exist for them and there is no defensible way to scale a stat-level
    stddev into points. Their dispersion is silently absent rather than
    approximated -- see the DST declaration below, which is the honest
    surface for that gap.

THREE DECLARED OMISSIONS, ON EVERY ROW
---------------------------------------
All three are emitted per-row, not as a file header comment, because the first
thing anyone does with a cheat sheet is open it in a spreadsheet and re-sort
it -- which destroys a header and leaves the caveats behind.

`milestone_bonuses_excluded` (design spec section 1)
    This league pays per-game yardage milestone bonuses (passing 1pt@200 /
    2@300 / 3@400; rushing and receiving 1@50 / 2@100 / 3@150). They CANNOT
    be derived from season totals -- 1000 yards as 62.5/game scores no
    bonuses, the same 1000 as four 250-yard games scores several -- so
    Phase 1 does not model them. The bias is systematic and directional: it
    UNDERRATES high-volume RB/WR.

`dst_points_allowed_unprojected`
    No source reliably projects `def_pa`. FantasyPros' `def_pa_a..g` fields
    are literally 0 for all 32 teams, ESPN gives only a bucket ladder, and
    Sleeper only a partial. Rather than invent a value -- which would be
    catastrophic here, since `engine` reads a coerced 0.0 as a SHUTOUT and
    would award the top tier to every defense nobody projected -- it is left
    null and declared. This league scores that tier 10/7/3/1/0/-1/-3, so
    every DST on this board is systematically UNDERRATED by roughly a full
    tier's worth of points.

`fg_under_40_unprojected`
    No source projects field goals made from under 40 yards as separate
    distance tiers. ESPN emits one combined under-40 bucket, Sleeper emits
    only `fgm_40_49` and `fgm_50p`, and FantasyPros emits only an aggregate.
    Per an explicit user decision, `fg_0_19` / `fg_20_29` / `fg_30_39` are
    left null rather than splitting an aggregate -- splitting invents data.
    Under-40 makes are worth 3.0 points each in this league and are a
    kicker's most common scoring play, so every kicker on this board is
    systematically UNDERRATED, and low-volume kickers can fall BELOW the
    board cutoff entirely -- a required roster position can be absent from
    the cheat sheet with no other visible signal why.

FAIL CLOSED
-----------
An empty board raises rather than writing a valid-looking header-only CSV. A
zero-row cheat sheet is indistinguishable at a glance from a real one, and
the failure would be discovered at the draft. A uid the registry does not
know is likewise a hard error: this module never invents an identity, and
never guesses a name.
"""
from __future__ import annotations

import csv
from datetime import datetime
from os import PathLike
from pathlib import Path

import duckdb

from ffdraft.config import Config
from ffdraft.identity.registry import Registry
from ffdraft.scoring import engine
from ffdraft.scoring.rules import ScoringRules

#: Column order of the exported cheat sheet. Declared once so the header and
#: every row are written from the same list and cannot drift apart.
COLUMNS: tuple[str, ...] = (
    "rank",
    "player_uid",
    "display_name",
    "position",
    "team",
    "points",
    "stddev_points",
    "source_count",
    "stat_count",
    "milestone_bonuses_excluded",
    "dst_points_allowed_unprojected",
    "fg_under_40_unprojected",
)

#: Constant text of the three per-row declarations. Wording lives here rather
#: than inline so the artifact cannot say two different things on two rows.
_MILESTONE_DECLARATION = "TRUE: per-game yardage milestone bonuses not modeled"
_DST_PA_DECLARATION = "TRUE: def_pa unprojected, DSTs underrated"
_DST_PA_NOT_APPLICABLE = "n/a (not a DST)"
_FG_UNDER_40_DECLARATION = (
    "TRUE: under-40 FG makes unprojected, kickers underrated and may be"
    " absent from the board entirely"
)
_FG_UNDER_40_NOT_APPLICABLE = "n/a (not a K)"

#: The tiered stats. Scored by lookup table, not a per-unit rate, so they
#: cannot contribute to the linear points-level dispersion. Mirrors
#: engine.TIERED_STATS, imported rather than re-listed.
_TIERED = frozenset(engine.TIERED_STATS)


def _points_stddev(
    stat_rows: list[tuple[str, float | None]], r: ScoringRules
) -> float | None:
    """Conservative (perfectly-correlated) points-level dispersion.

    `sum(|rate_s * stddev_s|)` over scored, non-tiered stats with a non-null
    stddev. Returns None -- never 0.0 -- when no such stat exists, because an
    absent dispersion is unknown, not zero. See the module docstring for the
    assumption this carries and why the independence alternative was rejected.
    """
    total = 0.0
    contributed = False
    for stat, stddev in stat_rows:
        if stddev is None or stat in _TIERED:
            continue
        rate = r.points_per_unit.get(stat)
        if rate is None:
            # Projected but unscored in this league (e.g. pass_att). Its
            # dispersion is real but worth zero points, so it must not inflate
            # the number.
            continue
        total += abs(float(stddev) * rate)
        contributed = True
    return total if contributed else None


def write_cheat_sheet(
    con: duckdb.DuckDBPyConnection,
    r: ScoringRules,
    path: str | PathLike[str],
    *,
    season: int,
    as_of: datetime,
    cfg: Config,
    limit: int | None = None,
) -> int:
    """Write the ranked cheat sheet for snapshot `(season, as_of)`. Returns rows written.

    Ranked by `points` descending, rank 1 best. `limit` caps the rows written
    (the CLI passes `r.draft_pool_size()`); None writes the whole board.

    Display name, position, and team come from the Phase 0 registry -- the
    audited canonical identity source -- which is READ-ONLY here. No uid is
    ever assigned.

    Raises ValueError if the snapshot is empty, or if a scored uid is absent
    from the registry. Both are fail-closed: a header-only CSV and a nameless
    row are each worse than an error, because both look survivable.
    """
    board = engine.score_board(con, r, season=season, as_of=as_of)
    if board.height == 0:
        raise ValueError(
            f"no scored players for season={season} as_of={as_of.isoformat()} --"
            " refusing to write an empty cheat sheet. Run `ffdraft projections"
            " pull` and the ensemble step first."
        )

    # Per-player distinct source count and the raw stat rows the dispersion
    # needs, in one pass over the same snapshot the board was scored from.
    ensemble_rows = con.execute(
        """
        SELECT player_uid, stat, stddev, source_count
        FROM projection_ensemble
        WHERE season = ? AND as_of = ?
        """,
        [season, as_of],
    ).fetchall()

    source_counts: dict[str, int] = {}
    stats_by_uid: dict[str, list[tuple[str, float | None]]] = {}
    for player_uid, stat, stddev, source_count in ensemble_rows:
        stats_by_uid.setdefault(player_uid, []).append((stat, stddev))
        if source_count is not None:
            prior = source_counts.get(player_uid)
            source_counts[player_uid] = (
                source_count if prior is None else max(prior, source_count)
            )

    reg = Registry.load(cfg)

    ranked = board.sort("points", descending=True)
    records = ranked.to_dicts()
    if limit is not None:
        records = records[:limit]

    missing = [rec["player_uid"] for rec in records if rec["player_uid"] not in reg.by_uid]
    if missing:
        raise ValueError(
            f"{len(missing)} scored player_uid(s) are absent from the registry"
            f" (e.g. {', '.join(missing[:5])}) -- refusing to emit a row with an"
            " invented or blank identity. Re-run `ffdraft identity resolve`."
        )

    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    written = 0
    # newline="" is required by the csv module: without it, Windows writes
    # \r\r\n and every other line of the file is blank.
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(COLUMNS)
        for rank, rec in enumerate(records, start=1):
            uid = rec["player_uid"]
            entry = reg.by_uid[uid]
            stddev_points = _points_stddev(stats_by_uid.get(uid, []), r)
            is_dst = entry.kind == "DST"
            is_k = entry.position == "K"
            writer.writerow(
                [
                    rank,
                    uid,
                    entry.display_name,
                    entry.position or "",
                    entry.team_abbr or "",
                    f"{rec['points']:.2f}",
                    # Blank, not 0.0, when unknown -- null is not zero.
                    "" if stddev_points is None else f"{stddev_points:.2f}",
                    source_counts.get(uid, ""),
                    rec["stat_source_count"],
                    _MILESTONE_DECLARATION,
                    _DST_PA_DECLARATION if is_dst else _DST_PA_NOT_APPLICABLE,
                    _FG_UNDER_40_DECLARATION if is_k else _FG_UNDER_40_NOT_APPLICABLE,
                ]
            )
            written += 1

    return written
