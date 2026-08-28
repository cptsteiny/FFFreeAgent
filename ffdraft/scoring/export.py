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

`vor` / `adjusted_vor` / `tier` / `uncertainty` / `baseline_strategy`
    Phase 2's valuation, read back from `player_value` FOR THE ONE STRATEGY
    THIS EXPORT NAMES.

    THE `rank` COLUMN IS ORDERED BY `vor`, NOT BY `points` (user ruling
    2026-08-27; DEFERRED 9.7). Ranking by points is the Phase 1 board, and
    carrying `vor` merely as a column while ranking on points would deliver
    Phase 2's correction only to a drafter who thought to re-sort the sheet
    themselves. The practical difference is large and was measured on the real
    2026 board: ranked by points the top 20 holds 10 QBs and the top 180 holds
    19 DSTs -- the two distortions Phase 2 exists to fix -- and the
    expert-consensus correlation does not improve at all, because that
    ordering IS Phase 1's. Ranked by VOR the same board holds 0 QBs in the top
    20 and correlates better overall (0.8547 against 0.7938).

    `points` is still exported, unchanged, as its own column: a drafter who
    wants the raw-points view can sort on it, and seeing a QB high on points
    yet low on `vor` is precisely the scarcity lesson the board is trying to
    teach.

    `player_value` holds `worst_starter`, `man_games` and
    `adp_cutoff` side by side for the same `(season, as_of)`; the three price
    the board very differently, so `strategy` is a required argument with no
    default (spec 6.1) and every row carries the label of the strategy its
    own numbers came from. A CSV that has been mailed around, re-sorted, and
    reopened three weeks later still says which replacement level it used.

    `vor` is projected points above this league's replacement level for the
    player's position. It goes NEGATIVE below replacement and that sign is
    kept, never clipped: "below replacement" is the single most actionable
    fact a cheat sheet can carry. `adjusted_vor` is `vor` after the risk
    posture; with lambda disabled -- the shipped configuration, measured and
    chosen in Task 15 -- it equals `vor` on every row, which is the expected
    state and not a defect. `tier` is 1-indexed with 1 the most valuable
    block, assigned per position. `uncertainty` is the descriptive
    cross-source disagreement score.

    All four are BLANK, never 0.0, for a player carrying no priced row under
    this strategy. A `vor` of 0.0 says "exactly at replacement level" -- a
    real and quite different claim from "could not be priced at all".
    `baseline_strategy` is still named on such a row, because which strategy
    failed to price a player is itself information.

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

FOUR DECLARATIONS, ON EVERY ROW
-------------------------------
All four are emitted per-row, not as a file header comment, because the first
thing anyone does with a cheat sheet is open it in a spreadsheet and re-sort
it -- which destroys a header and leaves the caveats behind. The first three
declare an OMISSION; the fourth declares a PROVENANCE.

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

`ret_yds_modeled` (design spec 5.3)
    NOT an omission -- a provenance warning, and the only declaration here
    that describes something the board DOES rather than something it skips.
    Return yardage is worth 0.05/yd in this league and no projection source
    emits it usefully, so `returns` fits its own model on four seasons of
    real `ret_yds` history. The grid search chose `shrink_weight = 1.000`,
    which IS the naive prior-season baseline, so the shipped number is last
    season's return yardage carried forward (DEFERRED 8.3). Those points are
    a MODEL'S OUTPUT. A drafter who read them as projected would believe
    three sources stood behind a number none of them ever emitted.

    The word "modeled" is interpolated from `board.RET_YDS_MODELED` -- the
    same constant every board row's `ret_yds_source` carries -- rather than
    written out a second time here, so the artifact and the frame that
    produced it cannot drift into two spellings of one fact.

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
from ffdraft.engine import board
import polars as pl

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
    "vor",
    "adjusted_vor",
    "tier",
    "uncertainty",
    "baseline_strategy",
    "stddev_points",
    "source_count",
    "stat_count",
    "milestone_bonuses_excluded",
    "dst_points_allowed_unprojected",
    "fg_under_40_unprojected",
    "ret_yds_modeled",
)

#: Constant text of the three per-row declarations. Wording lives here rather
#: than inline so the artifact cannot say two different things on two rows.
#: Phase 2 MODELS the per-game milestone bonuses Phase 1 could not, so this
#: declaration flipped from an OMISSION to a PROVENANCE. It must never again
#: read "not modeled": `board.build` folds `milestone_points` into `points`,
#: and 268 of the live board's 703 players carry a non-zero bonus (up to
#: 24.05). A drafter reading the old text would hand-adjust RB/WR upward for
#: value ALREADY in the number, double-counting exactly the players the old
#: declaration named. A false declaration is worse than none: it gets acted on.
_MILESTONE_INCLUDED = (
    "FALSE: per-game yardage milestone bonuses ARE modeled and included in"
    " points ({bonus:.2f} for this player, ESTIMATED from season totals)"
)
_MILESTONE_UNPRICED = (
    "n/a: this player carries no priced row under this strategy, so no"
    " milestone bonus was estimated"
)
_DST_PA_DECLARATION = "TRUE: def_pa unprojected, DSTs underrated"
_DST_PA_NOT_APPLICABLE = "n/a (not a DST)"
_FG_UNDER_40_DECLARATION = (
    "TRUE: under-40 FG makes unprojected, kickers underrated and may be"
    " absent from the board entirely"
)
_FG_UNDER_40_NOT_APPLICABLE = "n/a (not a K)"
#: Return-yardage points are the output of `returns`' own naive prior-season
#: MODEL, not any source's projection (spec 5.3, exit criterion 6). The word
#: "modeled" is interpolated from `board.RET_YDS_MODELED` -- the same constant
#: every board row's `ret_yds_source` carries -- rather than spelled a second
#: time here, so the artifact and the board frame cannot drift into saying
#: two different things about the same number.
_RET_YDS_MODELED_DECLARATION = (
    f"TRUE: ret_yds points are {board.RET_YDS_MODELED} (naive prior-season"
    " model), not projected by any source"
)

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
    strategy: str,
    limit: int | None = None,
) -> int:
    """Write the ranked cheat sheet for snapshot `(season, as_of)`. Returns rows written.

    Ranked by `points` descending, rank 1 best. `limit` caps the rows written
    (the CLI passes `r.draft_pool_size()`); None writes the whole board.

    `strategy` is REQUIRED and has no default, for the same reason
    `board.build`'s is (spec 6.1): `player_value` holds all three
    replacement-level strategies for the same `(season, as_of)` at once, and
    they price the board very differently. A default here would let an
    unvalidated strategy silently become the numbers on the artifact a human
    drafts from, under a label saying otherwise. Every exported row NAMES the
    strategy its `vor` came from, so the CSV can never be read out of context.

    THE VALUATION COLUMNS ARE BLANK, NEVER 0.0, when the player has no
    `player_value` row for this strategy or the row could not be priced. A
    `vor` of 0.0 is a real and quite specific claim -- exactly replacement
    level -- and is not the same statement as "we could not price this
    player". `baseline_strategy` is still named on such a row: which strategy
    failed to price a player is itself information.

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

    # The valuation columns, for THIS strategy only. `player_value` is keyed
    # (player_uid, season, as_of, baseline_strategy) and holds every strategy
    # side by side, so the filter is load-bearing: without it a player would
    # match three rows and the export would take whichever the join emitted
    # first -- a board silently mixing strategies under one label.
    value_rows = con.execute(
        """
        SELECT player_uid, vor, adjusted_vor, tier, uncertainty,
               points, milestone_points
        FROM player_value
        WHERE season = ? AND as_of = ? AND baseline_strategy = ?
        """,
        [season, as_of, strategy],
    ).fetchall()
    values_by_uid = {row[0]: row[1:] for row in value_rows}

    reg = Registry.load(cfg)

    # RANKED BY VOR, NOT POINTS (user ruling 2026-08-27, DEFERRED 9.7).
    #
    # Ranking by points is the Phase 1 board, and shipping it while merely
    # CARRYING `vor` as a column delivers the correction only to a drafter who
    # thinks to re-sort the sheet themselves. Measured on the real 2026 board,
    # points order puts 10 QBs in the top 20 and 19 DSTs in the top 180 -- the
    # two distortions Phase 2 exists to fix -- and the expert-consensus
    # correlation does not improve at all, because that ordering IS Phase 1's
    # (0.7938 vs 0.8547 for VOR order; DEFERRED 9.3).
    #
    # THE KEYS MIRROR `engine.board._rank` EXACTLY, and deliberately so: that
    # function carries a standing user ruling about this precise ordering
    # (`risk_unadjusted` ascending at key 2, so an UNMEASURED player can never
    # outrank an equally-valued measured one), and a second, subtly different
    # sort here would silently discard it. `player_uid` last makes the order
    # total, so re-exporting the same board is byte-identical.
    #
    # `nulls_last` keeps an unvalued player -- one with no `player_value` row
    # for this strategy -- at the BOTTOM rather than at the top, which is where
    # a null would otherwise sort under `descending=True`. Absent VOR is
    # unknown, never "best".
    #
    # `risk_unadjusted` is NOT in this module's SELECT, so key 2 of _rank's
    # four is unavailable here. It is not re-added: with lambda disabled
    # (Task 15) `adjusted_vor == vor` on every row, so key 2 could not change
    # any comparison today, and widening the query to carry a column solely to
    # reproduce an inert tiebreak would be motion without effect. `vor` then
    # `adjusted_vor` then `player_uid` still yields a TOTAL order, so the
    # export stays byte-identical across re-runs. If lambda is ever enabled,
    # this SELECT must add `risk_unadjusted` and this sort must restore it at
    # key 2 -- otherwise an unmeasured player could outrank an equally-valued
    # measured one, which is exactly what _rank's standing ruling forbids.
    uids = board["player_uid"].to_list()
    ranked = board.with_columns(
        pl.Series(
            "_vor",
            [
                values_by_uid[uid][0] if uid in values_by_uid else None
                for uid in uids
            ],
            dtype=pl.Float64,
        ),
        pl.Series(
            "_adjusted_vor",
            [
                values_by_uid[uid][1] if uid in values_by_uid else None
                for uid in uids
            ],
            dtype=pl.Float64,
        ),
    ).sort(
        ["_vor", "_adjusted_vor", "player_uid"],
        descending=[True, True, False],
        nulls_last=True,
    )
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
            (
                vor,
                adjusted_vor,
                tier,
                uncertainty,
                valuation_points,
                milestone_points,
            ) = values_by_uid.get(uid, (None,) * 6)
            writer.writerow(
                [
                    rank,
                    uid,
                    entry.display_name,
                    entry.position or "",
                    entry.team_abbr or "",
                    # THE VALUATION'S points, not `score_board`'s base-only
                    # figure. `board.build` computes
                    # points = base + milestone_points + ret_yds_points and
                    # derives `vor`, `tier` and the RANKING from that total, so
                    # printing the base here made every row refute itself:
                    # measured on the shipped board, 174 of 180 rows disagreed
                    # and the WR implied baseline (points - vor, necessarily
                    # ONE constant per position) took 72 distinct values. Falls
                    # back to the base only for a player with no priced row,
                    # who has no `vor` to reconcile against anyway.
                    f"{(valuation_points if valuation_points is not None else rec['points']):.2f}",
                    # All four blank, never 0.0, when the player carries no
                    # priced row for this strategy -- null is not zero, and a
                    # 0.0 vor claims "exactly replacement level".
                    "" if vor is None else f"{float(vor):.2f}",
                    "" if adjusted_vor is None else f"{float(adjusted_vor):.2f}",
                    "" if tier is None else int(tier),
                    "" if uncertainty is None else f"{float(uncertainty):.4f}",
                    # Named even on an unpriced row: which strategy failed to
                    # price a player is itself information.
                    strategy,
                    # Blank, not 0.0, when unknown -- null is not zero.
                    "" if stddev_points is None else f"{stddev_points:.2f}",
                    source_counts.get(uid, ""),
                    rec["stat_source_count"],
                    (
                        _MILESTONE_UNPRICED
                        if milestone_points is None
                        else _MILESTONE_INCLUDED.format(bonus=milestone_points)
                    ),
                    _DST_PA_DECLARATION if is_dst else _DST_PA_NOT_APPLICABLE,
                    _FG_UNDER_40_DECLARATION if is_k else _FG_UNDER_40_NOT_APPLICABLE,
                    _RET_YDS_MODELED_DECLARATION,
                ]
            )
            written += 1

    return written
