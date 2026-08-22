import csv
import io
from datetime import date

import polars as pl

from ffdraft.identity import resolve
from ffdraft.identity.registry import Registry
from ffdraft.identity.resolve import Decision, load_overrides, load_overrides
from ffdraft.identity.review import LOW_CONFIDENCE_THRESHOLD, build_review, render_review

_COLS = ["source_player_id", "display_name", "merge_name", "position", "team_abbr", "birthdate"]


def _records(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in _COLS})


def _d(**kw):
    base = dict(source="espn", source_player_id="1", source_name="Some Guy",
                chosen_uid=None, method="fuzzy", confidence=0.0,
                runner_up_uid=None, runner_up_score=None, outcome="unresolved")
    base.update(kw)
    return Decision(**base)


def test_unresolved_draft_relevant_is_blocking():
    items = build_review([_d()], draft_relevant_ids={("espn", "1")})
    assert items[0].severity == "blocking"


def test_unresolved_outside_draft_relevant_is_informational():
    items = build_review([_d()], draft_relevant_ids=set())
    assert items[0].severity == "informational"


def test_ambiguous_is_reported():
    items = build_review([_d(outcome="ambiguous", confidence=0.9)])
    assert items[0].severity == "ambiguous"


def test_low_confidence_resolved_is_flagged():
    items = build_review([_d(outcome="resolved", chosen_uid="p00001", confidence=0.70)])
    assert items[0].severity == "low_confidence"


def test_confident_resolution_is_not_listed():
    items = build_review([_d(outcome="resolved", chosen_uid="p00001", confidence=0.99)])
    assert items == []


def test_override_line_is_paste_ready():
    items = build_review([_d()], draft_relevant_ids={("espn", "1")})
    assert items[0].override_line == "espn,1,<player_uid>,Some Guy"


def test_render_sorts_blocking_first():
    items = build_review(
        [
            _d(source_player_id="2", outcome="ambiguous", confidence=0.9),
            _d(source_player_id="1"),
        ],
        draft_relevant_ids={("espn", "1")},
    )
    out = render_review(items)
    assert out.index("blocking") < out.index("ambiguous")


# --- Additional required tests ---


def test_unresolved_same_decision_blocking_vs_informational():
    """The exact same decision is blocking inside the draft-relevant set and
    informational outside it -- severity depends only on draft relevance, not
    on any property of the decision itself."""
    decision = _d()
    blocking = build_review([decision], draft_relevant_ids={("espn", "1")})
    informational = build_review([decision], draft_relevant_ids=set())
    assert blocking[0].severity == "blocking"
    assert informational[0].severity == "informational"


def test_ambiguous_decision_shows_candidate_uids():
    """A human needs to see the candidate uids to decide between them."""
    d = _d(method="fuzzy", outcome="ambiguous", confidence=0.9,
           runner_up_uid="p00099", runner_up_score=86.0)
    items = build_review([d])
    reason = items[0].reason
    assert "p00099" in reason or "p00099" in items[0].override_line


def test_resolved_fuzzy_below_threshold_is_low_confidence():
    items = build_review(
        [_d(outcome="resolved", chosen_uid="p00001", confidence=LOW_CONFIDENCE_THRESHOLD - 0.01)]
    )
    assert items[0].severity == "low_confidence"


def test_resolved_fuzzy_at_threshold_is_not_low_confidence():
    items = build_review(
        [_d(outcome="resolved", chosen_uid="p00001", confidence=LOW_CONFIDENCE_THRESHOLD)]
    )
    assert items == []


def test_ambiguous_exact_tier_with_none_score_renders_without_crashing():
    """An ambiguous exact-tier decision has method='exact', chosen_uid=None,
    runner_up_uid set, and runner_up_score=None (no fuzzy score -- just a
    name/position tie). Rendering must not crash or print 'None' awkwardly."""
    d = _d(method="exact", outcome="ambiguous", confidence=0.90,
           runner_up_uid="p00042", runner_up_score=None)
    items = build_review([d])
    assert items[0].severity == "ambiguous"
    out = render_review(items)
    assert "None" not in out


def test_override_line_round_trips_through_load_overrides(cfg):
    items = build_review([_d()], draft_relevant_ids={("espn", "1")})
    override_line = items[0].override_line.replace("<player_uid>", "p00123")

    overrides_path = cfg.registry_dir / "manual_overrides.csv"
    overrides_path.write_text(
        "source,source_player_id,player_uid,note\n" + override_line + "\n",
        encoding="utf-8",
    )

    loaded = load_overrides(cfg)
    assert loaded[("espn", "1")] == "p00123"


def test_render_severity_order_blocking_first_informational_last():
    items = build_review(
        [
            _d(source_player_id="1"),  # blocking
            _d(source_player_id="2", outcome="ambiguous", confidence=0.9),
            _d(source_player_id="3", outcome="resolved", chosen_uid="p1", confidence=0.7),
            _d(source_player_id="4"),  # informational (not in draft_relevant_ids)
        ],
        draft_relevant_ids={("espn", "1")},
    )
    out = render_review(items)
    assert out.index("blocking") < out.index("ambiguous") < out.index("low_confidence") \
        < out.index("informational")


def test_render_is_deterministic():
    decisions = [
        _d(source="yahoo", source_player_id="9", outcome="ambiguous", confidence=0.9),
        _d(source="espn", source_player_id="1"),
        _d(source="espn", source_player_id="5", outcome="resolved",
           chosen_uid="p1", confidence=0.7),
    ]
    out1 = render_review(build_review(decisions, draft_relevant_ids={("espn", "1")}))
    out2 = render_review(build_review(decisions, draft_relevant_ids={("espn", "1")}))
    assert out1 == out2


def test_reasons_name_the_real_thresholds_and_keep_one_score_scale():
    """Reason text is read under draft-day time pressure; it must not mislead.

    Two earlier bugs: unresolved printed "no match above 0.00" (that is the
    decision's confidence, not a threshold, and reads as one), and the near-tie
    reason printed the 0-100 rapidfuzz runner-up score rescaled to 0-1 next to a
    0.00 "best" -- so the runner-up appeared to have won.
    """
    unresolved = _d(outcome="unresolved", runner_up_uid="p00050", runner_up_score=71.4)
    near_tie = _d(outcome="ambiguous", runner_up_uid="p00042", runner_up_score=89.5)

    reasons = {i.source_player_id: i.reason for i in build_review([unresolved])}
    text = next(iter(reasons.values()))
    assert "0.00" not in text
    assert "88" in text and "71.4" in text

    tie_reason = build_review([near_tie])[0].reason
    assert "89.5" in tie_reason, "runner-up score must stay on the 0-100 scale"
    assert "0.90" not in tie_reason
    assert "5" in tie_reason, "the margin that triggered escalation should be named"


def test_override_line_survives_a_comma_in_the_player_name(cfg):
    """Suffix-comma names ("Smith, Jr.") are common on real rosters.

    Interpolating the name unescaped split the row into five fields. It happened
    to still load, but only because the load-bearing player_uid column precedes
    the note column -- correctness by column order is not correctness.
    """
    item = build_review([_d(source_name="Smith, Jr.", source_player_id="7")])[0]

    fields = next(csv.reader(io.StringIO(item.override_line)))
    assert len(fields) == 4, f"expected 4 CSV fields, got {fields}"
    assert fields[3] == "Smith, Jr."

    path = cfg.registry_dir / "manual_overrides.csv"
    path.write_text(
        "source,source_player_id,player_uid,note\n"
        + item.override_line.replace("<player_uid>", "p00007")
        + "\n",
        encoding="utf-8",
    )
    assert load_overrides(cfg) == {("espn", "7"): "p00007"}


def test_ambiguous_without_a_recorded_candidate_does_not_print_none():
    """An ambiguous decision carrying no runner_up must not render the word None."""
    item = build_review([_d(outcome="ambiguous", method="exact", runner_up_uid=None)])[0]
    assert "None" not in item.reason


# ---------------------------------------------------------------------------
# Task 8: low_confidence must be reachable from the real resolver, not just
# from hand-built Decision objects. The hand-built tests above legitimately
# cover the classifier's own branching logic, but they were also why this
# branch went dead unnoticed -- nothing connected the resolver's real
# confidence output to build_review's threshold. These go through
# resolve_source end to end.
# ---------------------------------------------------------------------------


def test_low_confidence_tier_is_reachable_from_the_real_resolver(cfg):
    """A real fuzzy acceptance scoring between 0.88 and 0.90 must come back from
    build_review as low_confidence -- driven through resolve_source, not a
    hand-built Decision."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Matthew Hatchette",
                     merge_name="matthewhatchette", position="WR", team_abbr="MIN",
                     birthdate=date(1970, 1, 1))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="WR", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Matt Hatchette",
        "merge_name": "matthatchette", "position": "WR", "team_abbr": "MIN",
        "birthdate": "1970-01-01",
    }])
    decisions = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})
    d = decisions[0]
    assert d.outcome == "resolved"
    assert d.method == "fuzzy"
    assert 0.88 <= d.confidence < 0.90, f"fixture drifted off the intended band: {d.confidence}"

    items = build_review(decisions)
    assert len(items) == 1
    assert items[0].severity == "low_confidence"


def test_high_scoring_fuzzy_acceptance_is_not_flagged_low_confidence(cfg):
    """A real fuzzy acceptance scoring above 0.90 must NOT appear on the review
    list as low_confidence -- driven through resolve_source, not a hand-built
    Decision."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    decisions = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})
    d = decisions[0]
    assert d.outcome == "resolved"
    assert d.method == "fuzzy"
    assert d.confidence >= 0.90, f"fixture drifted off the intended band: {d.confidence}"

    items = build_review(decisions)
    assert items == []
