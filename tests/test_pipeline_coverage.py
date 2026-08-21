"""Tests for `pipeline.coverage` -- makes the project's headline exit criterion
(>=98% identity resolution of the draft-relevant set) measurable.

The core correctness question this file exists to pin down: draft-relevant
players that are UNRESOLVED have no `player_xref` row by construction (that is
exactly what "unresolved" means). A coverage computation that walks only
player_xref would silently drop them from the denominator and the number would
look best exactly when resolution is failing worst. Every test below is built
to catch that specific failure mode -- see
test_unresolved_draft_relevant_player_drags_coverage_down in particular.
"""
from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest

from ffdraft import pipeline
from ffdraft.data import db, snapshot


@pytest.fixture
def con(cfg):
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


def _adp_df(rows: list[dict]) -> pl.DataFrame:
    from ffdraft.data.sources.fantasypros import ADP_COLUMNS

    schema = {c: (pl.Float64 if c in {"adp", "ecr", "tier"} else pl.Utf8) for c in ADP_COLUMNS}
    return pl.DataFrame(rows, schema=schema).select(ADP_COLUMNS)


def _adp_row(fp_id: str, adp: float | None, position: str = "WR", name: str | None = None) -> dict:
    return {
        "fantasypros_id": fp_id,
        "display_name": name or f"Player {fp_id}",
        "merge_name": (name or f"player{fp_id}").lower().replace(" ", ""),
        "position": position,
        "team_abbr": "BUF",
        "adp": adp,
        "ecr": adp,
        "tier": 1.0,
    }


def _write_adp_snapshot(cfg, con, rows: list[dict], *, now=None) -> None:
    snapshot.write_snapshot(
        cfg, con, "fantasypros", "adp", _adp_df(rows), retention_class="reference",
        now=now or datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc),
    )


def _insert_xref(con, player_uid: str, source: str, source_player_id: str) -> None:
    now = datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc)
    con.execute(
        "INSERT INTO player_xref (player_uid, source, source_player_id, confidence,"
        " method, first_seen_at, last_seen_at) VALUES (?, ?, ?, 0.9, 'exact', ?, ?)",
        [player_uid, source, source_player_id, now, now],
    )


def _insert_resolution_log(
    con, source: str, source_player_id: str, outcome: str, chosen_uid: str | None = None
) -> None:
    con.execute(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome,"
        " decided_at) VALUES ('r1', ?, ?, 'Some Name', ?, 'fuzzy', 0.0, NULL, NULL, ?, now())",
        [source, source_player_id, chosen_uid, outcome],
    )


def test_no_adp_snapshot_is_not_measurable(cfg, con):
    """No ADP data at all -- must say 'not measurable', never 0% or 100%.
    Both are lies in this state: 0% reads as a resolution failure, 100% is a
    green light nothing earned."""
    report = pipeline.coverage(cfg, con)
    assert report.measurable is False


def test_unresolved_draft_relevant_player_drags_coverage_down(cfg, con):
    """The single most important test in this unit. One draft-relevant
    FantasyPros player resolves (has a player_xref row); a second, equally
    draft-relevant, does NOT resolve -- it has no player_xref row at all,
    which is exactly what "unresolved" means. It must still land in the
    denominator via resolution_log, or coverage would read 100% here, which
    is the worst possible lie: it would look best exactly when resolution is
    failing worst."""
    _write_adp_snapshot(cfg, con, [
        _adp_row("1", adp=1.0),
        _adp_row("2", adp=2.0),
    ])
    # Player 1 resolved.
    _insert_xref(con, "p00001", "fantasypros", "1")
    _insert_resolution_log(con, "fantasypros", "1", "resolved", "p00001")
    # Player 2 is draft-relevant but UNRESOLVED -- no xref row by construction.
    _insert_resolution_log(con, "fantasypros", "2", "unresolved", None)

    report = pipeline.coverage(cfg, con, n=2)

    assert report.measurable is True
    assert report.total == 2
    assert report.resolved == 1
    assert report.blocking == 1
    assert report.pct == pytest.approx(50.0)


def test_dropping_unresolved_from_denominator_would_be_wrong(cfg, con):
    """Explicit regression guard for the trap: if the denominator were built
    only from player_xref (i.e. only resolved players), this exact fixture
    would report 100% coverage with 1 blocking player still outstanding --
    a contradiction that must never happen. This test would PASS incorrectly
    under the naive (xref-only) implementation and is written to fail loudly
    if that regression is reintroduced."""
    _write_adp_snapshot(cfg, con, [_adp_row("1", adp=1.0), _adp_row("2", adp=2.0)])
    _insert_xref(con, "p00001", "fantasypros", "1")
    _insert_resolution_log(con, "fantasypros", "1", "resolved", "p00001")
    _insert_resolution_log(con, "fantasypros", "2", "unresolved", None)

    report = pipeline.coverage(cfg, con, n=2)

    assert report.pct < 100.0, (
        "coverage read 100% with an unresolved draft-relevant player still "
        "outstanding -- the denominator dropped it"
    )
    assert report.blocking >= 1


def test_irrelevant_unresolved_player_does_not_affect_coverage(cfg, con):
    """Coverage is over the draft-relevant set, not the full universe. An
    unresolved player OUTSIDE draft-relevance (not in the ADP top-n, and not
    K/DST) must not appear in the denominator at all."""
    _write_adp_snapshot(cfg, con, [
        _adp_row("1", adp=1.0),
        _adp_row("99", adp=500.0),  # far outside n=1, not K/DST
    ])
    _insert_xref(con, "p00001", "fantasypros", "1")
    _insert_resolution_log(con, "fantasypros", "1", "resolved", "p00001")
    _insert_resolution_log(con, "fantasypros", "99", "unresolved", None)

    report = pipeline.coverage(cfg, con, n=1)

    assert report.total == 1  # only fp_id "1" is draft-relevant at n=1
    assert report.resolved == 1
    assert report.pct == pytest.approx(100.0)


def test_cross_source_expansion_pulls_in_other_sources_relevant_set(cfg, con):
    """A draft-relevant fantasypros player that also resolved an espn record
    (same player_uid) must expand the relevant tuple set to include that espn
    (source, source_player_id) too -- proven via build_review's blocking
    classification, since that is what actually consumes the expanded set."""
    _write_adp_snapshot(cfg, con, [_adp_row("1", adp=1.0)])
    _insert_xref(con, "p00001", "fantasypros", "1")
    _insert_xref(con, "p00001", "espn", "e1")
    _insert_resolution_log(con, "fantasypros", "1", "resolved", "p00001")
    _insert_resolution_log(con, "espn", "e1", "resolved", "p00001")

    report = pipeline.coverage(cfg, con, n=1)

    assert ("fantasypros", "1") in report.relevant_tuples
    assert ("espn", "e1") in report.relevant_tuples
    # The denominator counts draft-relevant PLAYER identities, not expanded
    # (source, source_player_id) tuples -- one player_uid that resolved from
    # two sources must still count once, not twice (coverage's docstring,
    # step 5). This fixture is exactly the one player expanding to two
    # tuples above; a mutant that counted tuples instead of distinct player
    # identities would report total=2/resolved=2 here instead of 1/1.
    assert report.total == 1
    assert report.resolved == 1


def test_coverage_below_threshold_is_reported_honestly(cfg, con):
    """No threshold logic lives in pipeline.coverage itself (that is doctor's
    job) -- this just pins that a genuinely low number is reported as such,
    not clamped or rounded up."""
    _write_adp_snapshot(cfg, con, [_adp_row(str(i), adp=float(i)) for i in range(1, 11)])
    # Only 1 of 10 draft-relevant players resolved.
    _insert_xref(con, "p00001", "fantasypros", "1")
    _insert_resolution_log(con, "fantasypros", "1", "resolved", "p00001")
    for i in range(2, 11):
        _insert_resolution_log(con, "fantasypros", str(i), "unresolved", None)

    report = pipeline.coverage(cfg, con, n=10)

    assert report.total == 10
    assert report.resolved == 1
    assert report.pct == pytest.approx(10.0)
    assert report.blocking == 9


def test_k_and_dst_are_included_regardless_of_adp(cfg, con):
    """draft_relevant_ids deliberately returns more than n -- every K and DST
    is draft-relevant regardless of ADP rank. pipeline.coverage must not
    re-narrow that back down to just the top n."""
    rows = [_adp_row(str(i), adp=float(i)) for i in range(1, 4)]  # top-3 by adp
    rows.append(_adp_row("99", adp=None, position="K", name="Some Kicker"))
    _write_adp_snapshot(cfg, con, rows)
    for fp_id in ("1", "2", "3"):
        _insert_xref(con, f"p0000{fp_id}", "fantasypros", fp_id)
        _insert_resolution_log(con, "fantasypros", fp_id, "resolved", f"p0000{fp_id}")
    _insert_resolution_log(con, "fantasypros", "99", "unresolved", None)

    report = pipeline.coverage(cfg, con, n=3)

    assert report.total == 4  # 3 by adp + the K, even though n=3
    assert report.blocking == 1
