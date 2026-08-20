# Kickoff — wiring the Phase 0 pull-and-resolve pipeline

Paste the prompt below into a new Claude Code session opened at
`c:\Users\jdrst\AIAgents\FFFreeAgent`.

> Supersedes the original "start Phase 0" kickoff. Tasks 1–11, 16 and 17 are complete,
> reviewed and committed; 259 tests pass. This picks up at the two commands the plan
> deliberately left as thin shells.

---

## The prompt

```
Wire the two thin-shell commands in FFFreeAgent: `players pull` and `identity resolve`.
They are tracked as docs/DEFERRED.md §3 and described in the implementation plan's
"Wiring note for the executing engineer".

Read these first, in this order:
  1. docs/DEFERRED.md            — the live list of open work and accepted trade-offs
  2. docs/superpowers/plans/2026-08-18-phase-0-foundations.md — the plan's Status
     section, then its "Wiring note". Sections carry `> **AS BUILT**` callouts where the
     sample code turned out to be wrong; WHERE A CALLOUT AND THE CODE DISAGREE, THE
     CALLOUT IS CORRECT.
  3. docs/superpowers/specs/2026-08-18-phase-0-foundations-design.md — §4.4 (identity)
     and §4.8 (retention), when the "why" matters.

Use the superpowers:subagent-driven-development skill — one fresh subagent per unit of
work, and stop for my review between them.

## What to build

`players pull` — call each adapter's fetch/to_records, write each frame via
snapshot.write_snapshot with the right retention_class, then load into player_attributes.

`identity resolve` — read the newest snapshot per source, call rz.resolve_source per
source, rz.write_resolution_log, and upsert accepted decisions into player_xref.

Then make `ffdraft doctor` report real coverage against the ≥98% exit criterion, using
fantasypros.draft_relevant_ids to define the draft-relevant set.

## Hard constraints — these are settled, do not relitigate

- Python 3.12 via uv. Windows-native, no WSL. `uv` is NOT on the default PATH: in the
  Bash tool start with `export PATH="$HOME/.local/bin:$PATH"`.
- Strict TDD: write the failing test, RUN it, confirm it fails for the stated reason,
  then implement. Never write implementation first.
- NO NETWORK IN ANY TEST. Every payload shape is already captured in tests/fixtures/.
  Use respx. Tests must not really sleep — inject fakes into RateLimiter.
- Never commit .env or any credential. Never `git add -A` / `git add .`. Never print an
  API key or token value.
- Retention: player universes are `reference`; raw Yahoo response bodies are
  `yahoo_user` and purge 24h after pull. This is a legal requirement, not a preference.
- Fail closed. The resolver escalates anything it cannot decide to the review list
  rather than guessing. Tune toward MORE escalation, never less.
- Commit after each unit of work.

## Interfaces that differ from the plan's sample code

- `espn.to_records(payload, pro_teams)` — second arg REQUIRED. The ESPN payload carries
  no team abbreviation at all, only proTeamId. Use tests/fixtures/espn_pro_teams.json.
- `rankings_to_adp(rankings_payload, players_payload)` — second arg REQUIRED. The
  consensus-rankings payload has no adp field; real ADP is rank_adp_ppr on /nfl/players.
- `build_seed_index(reg, seeds: dict[str, pl.DataFrame]) -> dict[..., SeedMatch]` —
  seeds are tagged by name so tier rank, not argument order, decides conflicts.
- `normalize_team(s, cfg=None)` — cfg is optional BY DESIGN; most callers pass one arg.
- Registry access ONLY via Registry.load() / .entries / .by_uid. The registry CSV holds a
  reserved `p00000,_HIGH_WATER_MARK` row that a direct reader would treat as a player.
- Registry.get_or_assign requires kind to be exactly "PLAYER" or "DST"; a DST requires
  team_abbr. Both raise ValueError otherwise. Do not work around that validation.
- All four source adapters emit one identical 12-column schema. Keep it that way.

## Yahoo is still blocked — do not attempt Tasks 12-15

There is no YAHOO_CLIENT_ID in .env. Tasks 12-15 (token store, OAuth, Yahoo adapter,
league.toml) are deliberately skipped, NOT stubbed. The CLI already imports them lazily,
so they slot in unchanged when they land. If you find yourself writing anything under
ffdraft/auth/ or ffdraft/league/, stop and tell me.

## What "done" looks like

`ffdraft players pull` then `ffdraft identity resolve` then `ffdraft doctor` runs end to
end against fixtures, doctor reports a real coverage percentage, and `ffdraft identity
review` lists whatever did not resolve with a paste-ready manual_overrides.csv line.

Update docs/DEFERRED.md as items close or new ones appear.

Tell me the measured coverage when you get there — the ≥98% exit criterion is the point
of all of this, and I want the real number, not a claim.
```

---

## State of play as of 2026-08-20

**Repo:** https://github.com/cptsteiny/FFFreeAgent — public, MIT, branch `master`.
259 tests pass. Working tree clean.

| Task | Status |
|---|---|
| 1–11 | Complete, reviewed |
| 12–15 | **Blocked on Yahoo** — not started, not stubbed |
| 16 (FantasyPros) | Complete, reviewed |
| 17 (CLI + doctor) | Complete, reviewed |

**Blocked on a human, not on code:** the Yahoo developer app registration. Two things to
record when it is approved — the granted OAuth scope (does Yahoo still issue `fspt-w`?
parent spec §9 question 9), and the API Access and Use Agreement text, captured verbatim
to `docs/reference/`.

**Identity resolution, first real measurement (2026-08-20):** resolving 202 ESPN records
against a FantasyPros-seeded registry gave 193/202 (95.5%) — 161 `exact`, 32 `dst`, 0
fuzzy, 0 ambiguous. The 9 misses scored 32–52, far below the 88 floor, so they are genuine
absences rather than threshold misses. All 32 DSTs resolve from every source tested. This
is not yet the ≥98% exit criterion, which needs the full pull wired.

**A note on the plan's sample code.** Five of its listings were wrong against real payloads
or against their own stated invariants, and three tasks needed fixes after review. Each is
now marked with an `> **AS BUILT**` callout in place. Trust the callouts, the fixtures, and
the tests over the sample code — the fixture is the contract.
