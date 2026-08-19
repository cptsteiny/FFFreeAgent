# Kickoff — starting Phase 0 implementation in a fresh session

Paste the prompt below into a new Claude Code session opened at
`c:\Users\jdrst\AIAgents\FFFreeAgent`.

---

## The prompt

```
Implement Phase 0 of FFFreeAgent, following the plan at
docs/superpowers/plans/2026-08-18-phase-0-foundations.md.

Use the superpowers:subagent-driven-development skill — one fresh subagent per
task, and stop for my review between tasks.

Start at Task 1. Task 0 is manual work I handle myself (Yahoo developer app
registration and the FantasyPros API key) — do not attempt it.

Execution order matters. Tasks 1-11 and 16 need no Yahoo credential and should
be built first. Tasks 12-15 do need one. If .env is missing YAHOO_CLIENT_ID,
skip those and tell me rather than stubbing them out.

Hold to the plan's Global Constraints, especially:
- Python 3.12 via uv. Windows-native, no WSL.
- Strict TDD: write the failing test, RUN it, confirm it fails for the stated
  reason, then implement. Do not write implementation first.
- No network in any test. All HTTP is respx against committed fixtures.
- Never commit .env or any real credential.
- Commit after each task, as the plan's steps specify.

Tasks 7, 8, 14 and 16 begin by capturing live API fixtures. Those steps need
network, and 14/16 need real keys. If a fixture cannot be captured, say so and
move on — never invent fixture data, since the fixture is the contract that
defines the payload shape.

Design rationale lives in
docs/superpowers/specs/2026-08-18-phase-0-foundations-design.md. Consult it
whenever the plan's "why" matters — particularly §4.4 (identity resolution) and
§4.8 (retention).
```

---

## State of play as of 2026-08-18

**Repo:** https://github.com/cptsteiny/FFFreeAgent — public, MIT, branch `master`.
Docs only; no implementation yet.

**Blocked on a human, not on code:**

| Gate | Status | Blocks |
|---|---|---|
| Yahoo developer app registration | Not submitted | Tasks 12-15 |
| FantasyPros Premium + API key | Not purchased | Task 16 fixtures |

Yahoo registration may go through a human review of unknown duration, which is
why the plan is ordered so that nothing waits on it. Tasks 1-11 are roughly
two-thirds of Phase 0 and need no credentials at all.

**Two things to record when the Yahoo app is approved:**

1. **The granted scope.** The plan requests `fspt-w` purely to observe whether
   Yahoo still grants write access. `ffdraft auth status` reports it. Yahoo's
   access portal now says the API is read-only, which contradicts the parent
   spec and would undermine Phase 6 entirely. Record the answer in the parent
   spec's open-questions table.
2. **The API Access and Use Agreement text.** Capture it verbatim to
   `docs/reference/`. The Fantasy-specific terms URL 404s publicly, so
   registration is the only way to read them. If they contradict the compliance
   claims in README.md, the README needs correcting.

**Known soft spots in the plan, flagged honestly:**

- `FUZZY_MIN_SCORE = 88.0` and `FUZZY_MIN_MARGIN = 5.0` (Task 9) are starting
  values, not verified ones. Tune toward *more* escalation to the review list,
  never less.
- The Yahoo JSON `_walk` helper (Task 14) is written against Yahoo's documented
  nesting, not a captured response. Expect to adjust it once a real fixture
  exists.
- `players pull` and `identity resolve` are deliberately left as thin shells in
  Task 17. See the plan's "Wiring note for the executing engineer" — wire them
  after Task 17, once fixtures confirm the real payload shapes.
