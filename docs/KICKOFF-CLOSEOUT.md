# Kickoff — Phase 0 closeout (the non-Yahoo remainder)

Close out Phase 0 of FFFreeAgent except for the Yahoo-blocked tasks. The point of this
session is one number: **the real identity-resolution coverage against live full-universe
pulls**, measured honestly, plus the cleanup that makes Phase 0 defensible.

Read these first, in this order:
  1. `docs/superpowers/plans/2026-08-21-phase-0-closeout.md` — THE PLAN for this session.
     Tasks, sequencing, checkpoints, and the uncertainties each task exists to reduce.
  2. `docs/DEFERRED.md` — the live list. §2.3 is the headline item; §4 and §5 hold the 8
     open hygiene items; §1 is Yahoo and stays blocked.
  3. `docs/superpowers/plans/2026-08-18-phase-0-foundations.md` — only if you need the
     "why" behind a component. Sections carry `> **AS BUILT**` callouts where the sample
     code turned out wrong. **WHERE A CALLOUT AND THE CODE DISAGREE, THE CALLOUT IS
     CORRECT.**

Use the `superpowers:subagent-driven-development` skill — one fresh subagent per task,
review between them.

## State of play as of 2026-08-21

**Repo:** https://github.com/cptsteiny/FFFreeAgent — public, MIT, branch `master`.
Base commit `cb3115d`. **299 tests pass. Working tree clean.**

The previous session wired the last two thin-shell commands and made the exit criterion
measurable. `ffdraft players pull` → `ffdraft identity resolve` → `ffdraft doctor` →
`ffdraft identity review` all run end to end.

| Exit criterion | Status |
|---|---|
| 1 Auth works | Blocked on Yahoo |
| 2 League rules | Blocked on Yahoo |
| 3 Coverage ≥98% | **Measurable but UNMEASURED — this session's job** |
| 4 Remainder visible | Done — 137 blocking items with paste-ready override lines |
| 5 `doctor` exit 0 | Exits 1, correctly, because 3 fails |
| 6 Reproducible | Done — byte-identical registry on re-run |
| 7 Terms captured | Blocked on Yahoo |

## The number you are replacing, and why it is not real

Coverage against the committed unit fixtures is **20.35% (35/172, 137 blocking)**. That is
**a sample artifact, not a resolver result** — do not treat it as a baseline to beat.

Each fixture was sampled independently, so they barely overlap:

| pairing | overlap |
|---|---|
| nflverse ↔ sleeper | **0** — on both native ids *and* `(merge_name, position)` |
| nflverse ↔ espn / fantasypros | 26/202 |
| **FantasyPros ↔ ESPN** | **193/202 (95.5%)** |

Compounding it, the `ffb_ids` fixture has no `mfl_id`/position/team columns, so it seeds
nothing. Your job is to replace this with a real measurement from live full-universe pulls.

## Hard constraints — settled, do not relitigate

- Python 3.12 via uv. Windows-native, no WSL. `uv` is NOT on the default PATH: in the Bash
  tool start with `export PATH="$HOME/.local/bin:$PATH"`.
- **Strict TDD** for any code change: write the failing test, RUN it, confirm it fails for
  the stated reason, then implement. Never implementation first.
- **NO NETWORK IN ANY TEST.** The live pulls in this plan are *operator actions*, never
  tests. No test may gain a network dependency. The repo has a real `.env` with a live
  `FANTASYPROS_API_KEY` — a test that failed to monkeypatch it previously made a real API
  call during the suite. Any test touching an env-sourced Config field must control it.
- **Never commit `.env` or any credential. Never `git add -A` / `git add .`. Never print an
  API key or token value.**
- **Fail closed.** The resolver escalates what it cannot decide rather than guessing. Tune
  toward MORE escalation, never less. **Do NOT change `FUZZY_MIN_SCORE=88.0` /
  `FUZZY_MIN_MARGIN=5.0` to improve a coverage number** — if live data argues for a change,
  that is a finding to report to me, not an edit to make.
- **The registry is APPEND-ONLY.** A `player_uid` once assigned is never reassigned or
  reused; a wrong merge is unrecoverable. This component has shipped that bug three times.
- Registry access ONLY via `Registry.load()` / `.entries` / `.by_uid`. The CSV holds a
  reserved `p00000,_HIGH_WATER_MARK` row a direct reader would treat as a player.
- Retention: player universes are `reference`; raw Yahoo bodies are `yahoo_user`, purged
  24h after pull. Legal requirement, not a preference. No `yahoo_user` snapshot exists yet.
- Commit after each unit of work.

## Yahoo is still blocked — do not attempt Tasks 12–15

`YAHOO_CLIENT_ID` and `YAHOO_CLIENT_SECRET` are genuinely unset in `.env` (verified
2026-08-21). Tasks 12–15 are deliberately skipped, NOT stubbed. The CLI imports them
lazily so they slot in unchanged when they land. **If you find yourself writing anything
under `ffdraft/auth/` or `ffdraft/league/`, stop and tell me.**

`FANTASYPROS_API_KEY` and `YAHOO_LEAGUE_ID` ARE set. FantasyPros must be `tier=premium` —
the free tier returns sample data and cannot satisfy criterion 3.

## Interfaces and facts that will bite you

- `ffdraft players pull` has **no CLI flags at all** — no `--season`, no `--data-dir`.
- `load_config(root=...)` accepts a root, but `cli._ctx()` never passes one — it uses
  `Path.cwd()`. **This is how you get a scratch run with no code change:** run the CLI from
  a different working directory containing `.env` and the lookup tables.
- `season = datetime.now(timezone.utc).year` → 2026. Used for the ESPN universe and the
  FantasyPros consensus-rankings endpoint. **Task 1 verifies this before anything else.**
- `espn.to_records(payload, pro_teams)` — second arg REQUIRED; the ESPN payload has no team
  abbreviation, only `proTeamId`.
- `rankings_to_adp(rankings_payload, players_payload)` — second arg REQUIRED; real ADP is
  `rank_adp_ppr` on `/nfl/players`.
- `player_attributes.player_uid` carries `unresolved:{source}:{source_player_id}` until
  resolution fills it. Find those with `LIKE 'unresolved:%'`, **NOT** `IS NULL` — DuckDB
  enforces NOT NULL on primary-key columns.
- `_SEED_SOURCES` iteration order is a **load-bearing invariant**: a seed source carrying
  birthdates must register before one that does not, or two distinct players merge into one
  uid. `ffb_ids` supplies 0/200 birthdates; nflverse 179/180. There is a guard test —
  swapping the dict fails it.
- `draft_relevant_ids(adp, n)` deliberately returns MORE than `n` — every K and DST is
  included regardless of ADP. Plan-mandated; not a bug.

## Checkpoints — stop and ask me

1. **After Task 1**, if season 2026 looks wrong. Do not pull on a guessed season.
2. **After Task 3**, report the coverage number before acting on it.
3. **Before Task 5** — committing the real registry is the one irreversible step in this
   plan. Every uid assigned there is permanent. Get my go-ahead.

## What "done" looks like

Real coverage measured against live pulls and reported honestly; the registry audited for
bad merges and idempotent at scale; if short of 98%, a written diagnosis naming causes and
the cheapest path to close; the verified registry committed with my go-ahead; all 8 open
hygiene items closed; docs matching reality; Yahoo work untouched.

**Tell me the measured coverage when you get there — the real number, not a claim, and not
one massaged by loosening thresholds. An honest 91% is useful. A flattering number is worse
than useless.**
