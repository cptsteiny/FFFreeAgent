# Evidence-gated fuzzy merging

**Written:** 2026-08-21
**Status:** approved, pending implementation
**Motivating evidence:** the first live full-universe resolve run (2026-08-21), in which
the fuzzy tier fired for the first time in the project's history and produced false merges
into the append-only registry.

---

## 1. The problem, in evidence

Until 2026-08-21 the fuzzy tier had **never once fired on real data**. Every prior
measurement ran against committed fixtures whose cross-source overlap was too poor to
reach Tier 5. DEFERRED.md §2.1 recorded this honestly ("fuzzy never actually fired here")
and deferred the calibration question.

The first live run answered it. Resolving 39,140 records across five sources against a
12,404-entry registry, the fuzzy tier produced **86 resolved and 11 ambiguous** decisions.
Hand-inspecting all 86 found that **many are merges of two different human beings**:

```
'Jordan Faison'    -> 'Jordan Addison'      <- and this one is DRAFT-RELEVANT
'Michael Hill'     -> 'Michael Hall Jr.'
'Damon Payne'      -> "Da'Ron Payne"
'Justin Jones'     -> 'Austin Jones'
'Cedric Johnson'   -> 'Eric Johnson'
'Blace Brown'      -> 'Lance Brown'
'Jordan Williams'  -> 'Dan Williams'
'Mikel Jones' AND 'Mike Jones Jr.' -> BOTH to 'Mike A. Jones'
```

A registry merge audit found **88 (uid, source) pairs where one uid absorbed two or more
source ids from the same source, across 77 distinct uids. Fuzzy caused 42 of the 88
(33 uids).** The remaining 46 are benign suffix duplicates from the exact/seed tiers
(`Mike Smith` / `Mike Smith Jr.`), a known and accepted trade-off (DEFERRED.md §6.3).

**Why this is severe rather than merely wrong:** the registry is append-only by design
(§4.4.1). A `player_uid` once assigned is never reassigned, so a wrong merge is
permanent and unrecoverable. This component has shipped a merge bug three times.

**Why the thresholds are not the fix.** `FUZZY_MIN_SCORE = 88.0` and
`FUZZY_MIN_MARGIN = 5.0` applied correctly — every one of the 86 cleared both. The
failure is not a mis-set number; it is that **`token_sort_ratio` on a name is not
sufficient evidence that two records are the same person.** `Jordan Faison` and
`Jordan Addison` are genuinely similar strings. No threshold both admits
`Wesly Mallard -> Wesley Mallard` and rejects `Jordan Faison -> Jordan Addison`.

### A log artifact that hid the problem

`resolve.py:287` writes `confidence = min(best_score / 100.0, 0.85)` for a **resolved**
fuzzy decision, but the raw `best_score / 100.0` for an **ambiguous** one. All 86 accepted
rows therefore logged `0.85` while the 11 escalated rows logged 0.88-0.97 — the accepted
set *appears lower-scoring than the escalated set*. The gate itself ran on the uncapped
`best_score` and was correct; only the logged value is capped, which makes
`resolution_log.confidence` misleading for exactly this kind of audit. Out of scope for
this change; recorded so a future auditor is not misled by it.

---

## 2. The rule

After a fuzzy candidate clears `FUZZY_MIN_SCORE` and `FUZZY_MIN_MARGIN`, it may resolve
**only if a discriminator positively agrees.** Otherwise it escalates as `ambiguous`.

| source birthdate | registry birthdate | outcome |
|---|---|---|
| present | present, equal | `resolved` — evidence corroborates |
| present | present, differs | `ambiguous` — positive contradiction |
| absent | any | `ambiguous` — no evidence, fail closed |
| any | absent | `ambiguous` — no evidence, fail closed |

Compared as normalized `YYYY-MM-DD` strings (first 10 characters), with empty/`"none"`/
`"null"` treated as absent.

**The existing thresholds are not modified.** This is a new, stricter condition layered
after them. It can only move an outcome from `resolved` toward `ambiguous`, never the
reverse — consistent with the standing instruction to tune toward *more* escalation.

### Why birthdate, and only birthdate

Measured availability at the decision point:

| field | registry (12,404) | fantasypros | sleeper | espn |
|---|---|---|---|---|
| birthdate | 90.7% | 82.0% | 89.7% | **0%** |
| team_abbr | 100% | 100% | 26.6% | 100% |
| position | 100% | 100% | 98.0% | 39.3% |

- **Team is rejected as a discriminator.** On the 86 observed merges it was 90%
  unknown-or-`FA` (these are mostly retired/free-agent players) and agreed in only 2
  cases. It would add a second rule that can disagree with the first, for almost no gain.
- **Position adds nothing.** It is already a hard gate upstream — the fuzzy candidate
  pool is keyed by `(merge_name, position)`, so a position mismatch can never cross-match.
- **Birthdate discriminates cleanly.** Across the 45 decidable cases of the 86, it
  misclassified **zero**.

---

## 3. Measured effect on the live run

The 86 auto-merges become **15 resolved / 71 escalated**:

- **15 pass** (birthdates match) — every one a genuine typo or nickname fix:
  `Wesly Mallard -> Wesley Mallard`, `Matt Hatchette -> Matthew Hatchette`,
  `Kahlil McKenzie- DUP -> Kahlil McKenzie`, `Dan Campbell -> Daniel Campbell`.
- **30 rejected on conflict** — every one two different people:
  `Cedric Johnson` b.2002-09-06 vs `Eric Johnson` b.1976-04-30;
  `John Mitchell` b.1998-04-03 vs `Johnny Mitchell` b.1971-01-20.
- **41 rejected for no evidence** — this bucket contains *both* genuine fixes
  (`Dont'e Thorton -> Dont'e Thornton`) *and* false merges
  (`Jordan Williams -> Dan Williams`), which is precisely why it cannot be auto-decided
  in either direction. **`Jordan Faison -> Jordan Addison` lives here**, because Faison
  carries no birthdate — so only the require-evidence rule catches it. Reject-on-conflict
  alone would leave the merge that motivated this entire change in place.

**Expected coverage impact: none.** Zero of the 86 fuzzy merges were draft-relevant, so
98.77% (322/326) should reproduce. This is a prediction to *verify*, not assume; a
movement in either direction is a finding to report.

**Escalated matches are not lost.** They surface in `ffdraft identity review` with a
paste-ready `manual_overrides.csv` line — the intended human path, and exit criterion 4,
already working.

---

## 4. Accepted cost

**Fuzzy becomes nearly inert for ESPN,** which carries 0% birthdates: every ESPN fuzzy
candidate will escalate. This is a real narrowing, accepted deliberately:

- ESPN resolved 314/314 draft-relevant players via the seed and exact tiers in the live
  run, so the measurable cost today is zero.
- Escalation is the fail-closed direction. An ESPN fuzzy match with no corroborating
  evidence is exactly the kind of guess this design exists to prevent.
- If a future source needs fuzzy and carries no birthdate, that is an argument for
  giving it a different discriminator — not for lowering this bar.

**Not addressed here** (recorded, not fixed): the 46 non-fuzzy suffix-duplicate merges
from the exact/seed tiers (DEFERRED.md §6.3), and the capped-confidence logging artifact
in §1.

---

## 5. Implementation

Both inputs already exist at the decision point — no new plumbing:
- source birthdate: `records` carries `birthdate` (part of `SEED_COLUMNS`)
- registry birthdate: `RegistryEntry.birthdate`

The change is confined to Tier 5 in `ffdraft/identity/resolve.py::resolve_source`, plus a
normalization helper and a named constant for the minimum-evidence rule.

### Tests (strict TDD — failing test first, RUN it, confirm the failure reason)

1. Birthdates agree → `resolved`.
2. Birthdates conflict → `ambiguous`, not `resolved`.
3. Source birthdate absent → `ambiguous`.
4. Registry birthdate absent → `ambiguous`.
5. **Regression, named for the real case:** a `Jordan Faison` / `Jordan Addison` shape —
   high name similarity, registry entry has a birthdate, source row does not — escalates
   rather than merging.
6. The gate runs *after* the existing threshold checks: a candidate below
   `FUZZY_MIN_SCORE` still reports `unresolved` (not `ambiguous`), so the new rule does
   not swallow the existing distinction.

No test may gain a network dependency.
