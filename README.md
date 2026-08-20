# FFFreeAgent

A personal fantasy football draft assistant for a single Yahoo Fantasy Sports league.

**Status:** Phase 0 foundations in progress. Tasks 1–11, 16 and 17 are complete and
reviewed (259 tests). Tasks 12–15 — Yahoo OAuth and league settings — are blocked on a
Yahoo developer app registration and deliberately left unimplemented rather than stubbed.
Open work is tracked in [docs/DEFERRED.md](docs/DEFERRED.md).

---

## What it does

FFFreeAgent helps one person make better picks in their own snake-redraft fantasy football
league. It aggregates publicly available player projections from several sources, prices every
player under that specific league's scoring rules, and produces a ranked recommendation that
accounts for positional scarcity and the current state of the draft board.

The tool **watches and recommends. It does not act.** Every pick is made by the human, in
Yahoo's own draft room.

## How it uses the Yahoo Fantasy Sports API

This project is built to stay comfortably inside sanctioned API use. Specifically:

- **Read-only.** The application reads league settings, scoring rules, the player universe,
  and — during a draft — draft results. It performs no writes of any kind.
- **Personal, single-league use.** One user, one league. Not a service, not multi-tenant, and
  never operated on behalf of anyone else.
- **Not monetized.** No income is derived from the API or from anything built on it.
- **Conservative rate limiting.** Requests are throttled to roughly one every 1.5 seconds with
  a hard ceiling of 600/hour — deliberately well below any published figure, because Yahoo
  reserves rate limits to its own discretion. Backoff is exponential with jitter, and
  connection resets are treated as throttling rather than retried immediately.
- **Yahoo user data is not retained.** Raw Yahoo API responses carry league and manager
  identifiers, and are purged 24 hours after retrieval per the Yahoo Developer API Terms of
  Use. Player reference data (names, positions, teams, cross-platform ids) is not user data and
  is retained.
- **No redistribution.** Nothing retrieved from Yahoo is republished, shared, or served to
  third parties. All data stays on one machine.

Attribution follows the Yahoo Developer Network Attribution Policy wherever a user-facing
surface exists.

## Other data sources

Projections and reference data come from publicly documented or publicly accessible sources,
each behind an isolated adapter so that one unavailable source degrades coverage rather than
breaking the tool:

| Source | Use |
|---|---|
| [FantasyPros](https://www.fantasypros.com/api-data/) | Projections, consensus rankings, ADP, tiers, player ids (licensed API key) |
| [nflverse / nflreadpy](https://github.com/nflverse/nflreadpy) | Historical actuals and cross-platform player id crosswalk |
| [DynastyProcess player ids](https://nflreadr.nflverse.com/reference/load_ff_playerids.html) | Player id crosswalk |
| [ffb_ids](https://github.com/mayscopeland/ffb_ids) | Secondary player id crosswalk |
| Sleeper, ESPN | Player universes and projections |
| [Fantasy Football Calculator](https://help.fantasyfootballcalculator.com/article/42-adp-rest-api) | ADP with standard deviation |

## Design

The full design is in this repository:

- [Overall design spec](docs/superpowers/specs/2026-08-17-fantasy-football-draft-agent-design.md) — architecture, research findings, and seven-phase plan
- [Phase 0 design](docs/superpowers/specs/2026-08-18-phase-0-foundations-design.md) — authentication, league configuration, player identity
- [Phase 0 implementation plan](docs/superpowers/plans/2026-08-18-phase-0-foundations.md) — task-by-task build, with `AS BUILT` callouts where reality differed
- [Deferred work](docs/DEFERRED.md) — open items, blocked items, and accepted trade-offs
- [Kickoff](docs/KICKOFF.md) — the prompt for resuming work in a fresh session

Architecture in brief: Python 3.12 over DuckDB, fed by immutable Parquet snapshots. The
valuation engine is pure functions with no I/O, which keeps it testable and lets the same
engine back both a local dashboard and a conversational interface without the two ever
disagreeing.

## Tech stack

Python 3.12 (uv), DuckDB, Polars, httpx, typer, rapidfuzz, pytest.

## License

[MIT](LICENSE).

This project is not affiliated with, endorsed by, or sponsored by Yahoo, the NFL, or any data
provider listed above.
