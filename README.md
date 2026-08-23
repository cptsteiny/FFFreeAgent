# FFFreeAgent

A personal fantasy football draft assistant for a single Yahoo Fantasy Sports league.

**Status:** Phase 0 foundations and Phase 1 (projection ingestion, cross-source ensemble,
and the ranked CSV cheat sheet) are complete and reviewed (445 tests). Tasks 12–15 — Yahoo
OAuth and league settings — are blocked on a Yahoo developer app registration and
deliberately left unimplemented rather than stubbed. Open work and accepted trade-offs are
tracked in [docs/DEFERRED.md](docs/DEFERRED.md).


---

## Usage

The Phase 1 pipeline produces `board.csv`, a ranked cheat sheet priced under this league's
own scoring rules. Run the steps in order — each one depends on the one before it:

```sh
ffdraft players pull           # fetch the player universe from every source
ffdraft identity resolve       # map every source's native ids to one player_uid
ffdraft projections pull       # fetch season projections (fantasypros, sleeper, espn)
ffdraft projections ensemble   # aggregate those into a per-stat mean + stddev
ffdraft board export           # write the ranked cheat sheet to board.csv
```

`ffdraft doctor` is the preflight: run it first to see what is configured and what is
missing. Every command prints a per-source summary and exits non-zero on failure rather
than degrading silently, and each step names the next one when it succeeds.

`projections ensemble` is a separate step rather than a tail on `projections pull` on
purpose: `pull` isolates per-source failures, so a partial pull still loads rows. Building
the ensemble automatically there would quietly price the board off the surviving sources
only, understating thinness on exactly the players whose missing source is the reason to
distrust them. Both `pull` and `ensemble` are safe to re-run — each replaces its own
snapshot rather than double-counting.

**Read the declarations on the board.** Every row carries what is *not* modeled
(`milestone_bonuses_excluded`, `dst_points_allowed_unprojected`, `fg_under_40_unprojected`)
and a `source_count` showing how many sources actually projected that player. A one-source
player is a guess, not a consensus. Notably, **no kicker reaches the board** because
under-40 field goals are unprojected — see [docs/DEFERRED.md](docs/DEFERRED.md) §7.7.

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
