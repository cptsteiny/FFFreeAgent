"""The review list. An unresolved player must cost sixty seconds, not a research task."""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass

from ffdraft.identity.resolve import FUZZY_MIN_MARGIN, FUZZY_MIN_SCORE, Decision

#: Resolved fuzzy matches below this confidence are surfaced for audit.
#:
#: A fuzzy decision only reaches "resolved" once best_score >= FUZZY_MIN_SCORE
#: (88.0), so confidence (best_score / 100.0, uncapped -- see resolve.py Tier 5)
#: is always in [0.88, 1.00] here. 0.80 made this branch unreachable. 0.90 is
#: the midpoint of that reachable band and matches METHOD_CONFIDENCE["exact"],
#: so it reads as "a fuzzy match trusted less than an exact one." Measured
#: against the 2026-08-21 live run's 15 accepted fuzzy merges (min 88.00,
#: median 90.91, max 96.00), this flags 6/15 -- the bottom ~40%, all correct
#: nickname-expansion merges, which is exactly the population this tier exists
#: to surface for a human to eyeball.
LOW_CONFIDENCE_THRESHOLD = 0.90

_SEVERITY_ORDER = {"blocking": 0, "ambiguous": 1, "low_confidence": 2, "informational": 3}


@dataclass(frozen=True)
class ReviewItem:
    severity: str
    source: str
    source_player_id: str
    source_name: str
    reason: str
    override_line: str


def _override_line(d: Decision) -> str:
    """Emit one `manual_overrides.csv` row, quoted by the csv module.

    Names are not safe to interpolate: suffix-comma names ("Smith, Jr.") are common
    on real rosters and split the row into five fields. That currently corrupts only
    the trailing `note` column -- load-bearing `player_uid` precedes it -- so it
    survives by column order alone, which is not something to rely on.
    """
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(
        [d.source, d.source_player_id, "<player_uid>", d.source_name or ""]
    )
    return buf.getvalue()


def build_review(
    decisions: list[Decision],
    draft_relevant_ids: set[tuple[str, str]] | None = None,
) -> list[ReviewItem]:
    """Group escalated Decisions into a human-actionable review list.

    `draft_relevant_ids=None` means "no relevance data available yet" -- e.g. before
    Task 16 supplies real ADP data. Treated the same as an empty set: nothing is
    draft-relevant, so unresolved players fall to `informational` rather than
    `blocking`. This is deliberate -- `blocking` is the exit criterion `ffdraft doctor`
    gates on, and defaulting every unresolved player to blocking (with no ADP data to
    tell relevant from irrelevant) would make the gate permanently unpassable. Until
    relevance data exists, the review list is informational-only for unresolved
    players; ambiguous and low_confidence items still surface regardless, since those
    severities do not depend on draft relevance.
    """
    relevant = draft_relevant_ids if draft_relevant_ids is not None else set()
    items: list[ReviewItem] = []

    for d in decisions:
        key = (d.source, d.source_player_id)
        override = _override_line(d)

        if d.outcome == "unresolved":
            severity = "blocking" if key in relevant else "informational"
            # `confidence` is 0.0 on an unresolved decision, so printing it reads as
            # a threshold the reader might mistake for the real floor. Name the floor.
            if d.runner_up_score is not None:
                reason = (
                    f"best candidate {d.runner_up_uid} scored "
                    f"{d.runner_up_score:.1f}, below the {FUZZY_MIN_SCORE:.0f} floor"
                )
            else:
                reason = f"no candidate reached the {FUZZY_MIN_SCORE:.0f} score floor"
        elif d.outcome == "ambiguous":
            severity = "ambiguous"
            if d.runner_up_score is not None:
                # Both are rapidfuzz 0-100 scores. Do not rescale one of them to a
                # 0-1 confidence: printing "best 0.00 vs runner-up 0.90" reads as if
                # the runner-up won.
                reason = (
                    f"near-tie within the {FUZZY_MIN_MARGIN:.0f}-point margin: "
                    f"runner-up {d.runner_up_uid} scored {d.runner_up_score:.1f}"
                )
            else:
                reason = (
                    f"name/position tie: candidates include {d.runner_up_uid}"
                    if d.runner_up_uid
                    else "name/position tie: no candidate recorded"
                )
        elif (
            d.outcome == "resolved"
            and d.method == "fuzzy"
            and d.confidence < LOW_CONFIDENCE_THRESHOLD
        ):
            severity = "low_confidence"
            reason = f"fuzzy accepted at {d.confidence:.2f} -> {d.chosen_uid}"
        else:
            continue

        items.append(
            ReviewItem(severity, d.source, d.source_player_id, d.source_name, reason, override)
        )

    items.sort(key=lambda i: (_SEVERITY_ORDER[i.severity], i.source, i.source_player_id))
    return items


def render_review(items: list[ReviewItem]) -> str:
    if not items:
        return "Review list is empty -- every player resolved confidently."

    lines: list[str] = []
    current: str | None = None
    for item in items:
        if item.severity != current:
            current = item.severity
            count = sum(1 for i in items if i.severity == current)
            lines.append(f"\n=== {item.severity} ({count}) ===")
        lines.append(f"  [{item.source}:{item.source_player_id}] {item.source_name} -- {item.reason}")
        lines.append(f"      override: {item.override_line}")
    return "\n".join(lines).strip()
