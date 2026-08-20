from ffdraft.identity.resolve import Decision, load_overrides
from ffdraft.identity.review import build_review, render_review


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
    items = build_review([_d(outcome="resolved", chosen_uid="p00001", confidence=0.79)])
    assert items[0].severity == "low_confidence"


def test_resolved_fuzzy_at_threshold_is_not_low_confidence():
    items = build_review([_d(outcome="resolved", chosen_uid="p00001", confidence=0.80)])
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
