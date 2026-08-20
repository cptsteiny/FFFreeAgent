# Phase 0 — Foundations: Yahoo Auth, League Config, Player Identity

**Date:** 2026-08-18
**Status:** Design approved, not yet implemented
**Parent spec:** [2026-08-17-fantasy-football-draft-agent-design.md](2026-08-17-fantasy-football-draft-agent-design.md) §8, Phase 0
**Effort:** M

---

## 1. Purpose and framing

Phase 0 de-risks everything downstream. It ships no recommendation, no projection, and no
ranking. What it ships is the substrate the other six phases stand on: a working Yahoo
credential, this league's exact scoring rules in a file we own, and a player identity system
that lets six sources talk about the same human being.

The parent spec names player identity resolution as **the single biggest practical risk in
the project** (§5.1, and open question #4). Phase 0 is where that risk is either retired or
discovered. Everything else here is in service of that.

**Guiding invariant for the whole phase:** *a silently dropped or misresolved player is worse
than a loudly unresolved one.* Every design fork below resolves in favor of failing closed
and surfacing the failure.

---

## 2. Research findings

Research performed 2026-08-18. Findings are recorded because several contradict the parent
spec, and the design below will look wrong to a reader who does not have them.

### 2.1 Resolved

| Question | Finding | Consequence |
|---|---|---|
| OAuth redirect URI constraints | Yahoo **still supports `redirect_uri=oob`** — "If your application does not have access to a browser, you must specify the callback as oob (out of band)." Auth endpoint `https://api.login.yahoo.com/oauth2/request_auth`, token endpoint `https://api.login.yahoo.com/oauth2/get_token`, `Authorization: Basic base64(client_id:client_secret)` | The no-localhost / HTTPS-certificate problem the parent spec anticipated is **avoidable entirely**. No TLS cert, no local listener, no browser warning. See §4.1 |
| Token lifetimes | Access token 3600s. Refresh token persists across password changes, but **may be rotated on use** — "the client must discard the old refresh token and replace it with the new refresh token" | Token persistence must be a read-modify-write under a lock, not a naive file write. See §4.2 |
| Player ID crosswalk substrate | `nflreadpy` (Python, returns Polars) exposes `load_ff_playerids()` — DynastyProcess's table, ~12,470 players × 35 columns, `mfl_id` primary key, carrying `yahoo_id`, `sleeper_id`, `espn_id`, `fantasypros_id`, `gsis_id`, `pfr_id`, `cbs_id`, `rotowire_id` and more. Rebuilt weekly. Also exposes `load_players()` | **No R dependency.** The parent spec's concern about `ffanalytics` (R) maintenance does not apply to Phase 0 |
| Second crosswalk | `mayscopeland/ffb_ids` → `player_ids.csv`. Nine platforms (Sleeper, Yahoo, ESPN, NFFC, CBS, FFToday, NFL.com, FantasyPros, Footballguys), explicitly scoped to players "most relevant for 2023-2026 fantasy football drafts", excludes IDPs | Useful as a **second seed**, likely fresher on rookies than a general-purpose table. Not a replacement for DynastyProcess |
| FantasyPros API surface | Base `https://api.fantasypros.com/public/v2/json`, auth via `x-api-key` header. `GET /nfl/players` returns **player metadata with external IDs**. `GET /nfl/{season}/consensus-rankings` returns ECR **and ADP** with tiers. Premium $8.99/mo bundled with HOF; key requested at `secure.fantasypros.com/api-keys/request/`. Free tier returns sample data only | `GET /nfl/players` is a first-class crosswalk seed, not merely a projection source. `consensus-rankings` is what makes the Phase 0 exit criterion computable — see §8 |
| Yahoo players pagination | Players collection caps at **`count=25` per request**; `start` increments by 25. Applied in league context | The player-universe pull is ~100 sequential requests. Rate limiting must exist in Phase 0, not Phase 3. See §4.6 |
| Windows token storage | `keyring` targets Windows Credential Manager, which encrypts via DPAPI scoped to the user SID. Documented caveat: Credential Manager imposes a length limit on stored blobs | Primary mechanism chosen; a DPAPI-file fallback is specified but deliberately not built. See §4.2 |
| Yahoo league key format | `{game_key}.l.{league_id}`. The NFL `game_key` changes each season | `game_key` is **discovered at runtime** via `/game/nfl`, never hardcoded |
| **Yahoo API legal terms** | The **Yahoo Developer API Terms of Use** (REV 3-2022) was located at `legal.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/index.html` and read in full | Confirms the rate-limit posture, and adds a narrow retention rule covering user-identifying fields only. See §2.2 Finding C and §4.8 |

### 2.2 Findings that change the parent spec

**Finding A — Yahoo write access may no longer be available.**

The Yahoo Sports developer access portal states: *"The Yahoo Fantasy Sports API currently
provides read access only. Write access is not available at this time."*

Parent spec §2.1 asserts the opposite, and **the entire premise of Phase 6** rests on it:
"The write endpoints Yahoo withholds for drafting are exactly the ones it provides for
lineups, waivers, and FAAB." If write access is genuinely gone, Phase 6 collapses to a
recommendation-only in-season assistant.

The evidence is contradictory — community documentation still describes a Read/Write
permission checkbox on the self-serve app-creation flow, and the `fspt-w` scope is still
documented. This is **not settled**, and Phase 0 does not need to settle it by writing
anything. See §4.1.4.

**Finding B — app registration may be gated behind human review, and is now the critical path.**

Two registration doors appear to exist:

- **Self-serve:** `https://developer.yahoo.com/apps/create/` — the historical path, instant, permission checkboxes.
- **Reviewed:** `https://sports.yahoo.com/developer/access/` — a three-step *Application Submission → Application Review → Access* process requiring an "Expected Users" estimate and a product description, warning that *"incomplete or insufficiently detailed submissions cannot be evaluated and will be closed without further correspondence."* Turnaround time is unstated.

No Yahoo developer app is currently registered for this project. Registration therefore
sits on the critical path with an **unbounded lead time**, and is Phase 0 step 1, day 1.
Every other Phase 0 workstream is designed to proceed in parallel behind it (§7).

**Finding C — Yahoo *user* data carries a 24-hour retention limit. Player data does not.**

From the Yahoo Developer API Terms of Use (REV 3-2022):

> *"You may not retain or use … any Yahoo user data … that is not explicitly identified as
> being storable indefinitely … within 24 hours after the time at which you obtained the data."*

The clause governs **user data** — manager names, team names, guids, email addresses. It does
not govern player reference data. Player universes, ids, names, positions, teams, and bye
weeks are not user data, so the parent spec's storage invariant (§3.5) holds for them
unchanged, exactly as it does for the five non-Yahoo sources. Nothing about the backtest
substrate or the crosswalk is affected.

The practical scope in Phase 0 is therefore small. The only artifacts touched are the **raw
Yahoo response bodies**, which embed manager and team identifiers alongside the data we
actually want. Every table in §4.5 is `reference` or `derived` and is retained.

Where the clause genuinely bites is **Phase 3**: `draftresults` records which manager drafted
whom, which is user data on any reading. Building the retention mechanism now costs a
`purge_after` column and one command, and means Phase 3 inherits it rather than discovering it
on draft week.

Other binding clauses from the same document:

| Clause | Text | Consequence here |
|---|---|---|
| Rate limits | "Yahoo's APIs may be subject to rate limits at Yahoo's absolute and sole discretion"; prohibits exceeding "reasonable request volume" or "excessive or abusive usage" | No number is given anywhere. Confirms the conservative posture in §4.6 is the only defensible one |
| Commercial use | May not derive "income from the use or provision of the Yahoo APIs … unless the API Documents specifically permit otherwise" | Personal single-league use only. Never monetize, never publish as a product |
| Competing products | May not use the APIs "in a product or service that competes with products or services offered by Yahoo" | A personal draft assistant is fine; a published fantasy tool is not |
| Attribution | Must comply with the Yahoo Developer Network Attribution Policy at `developer.yahoo.com/attribution/` | Attribution appears on the dashboard when it lands in Phase 3 |
| Resale | May not "sell, lease, share, transfer, or sublicense the Yahoo APIs or access or access codes thereto" | The token never leaves this machine |

**Correction to the parent spec:** §2.1 claims "Yahoo's API terms prohibit reverse-engineering
the API." No such clause appears in this document. It may exist in the Fantasy-specific ATOS,
which remains unreachable (§2.3). The claim should be treated as unverified rather than
relied upon.

### 2.3 Unresolved

| Item | Status | Handling |
|---|---|---|
| **Fantasy-Sports-specific ATOS** | The Fantasy-specific terms at `legal.yahoo.com/us/en/yahoo/terms/product-atos/fantasysportsapi/index.html` return **404 to both agent and user** (verified 2026-08-18). The general YDN API Terms (§2.2 Finding C) were retrieved and are binding, but any Fantasy-specific additions — including the "storable indefinitely" carve-outs that Finding C's clause references — are not currently published at that URL | The binding *API Access and Use Agreement* is presented in-flow during registration. Phase 0 step 1 captures its text verbatim to `docs/reference/`. Until then the system operates under the strictest reading (§4.8) |
| **Actual Yahoo rate limit** | Genuinely undocumented; the ToS explicitly leaves it to Yahoo's "absolute and sole discretion." Critically, the observed throttling symptom reported by practitioners is `RemoteDisconnected` (connection reset), **not a clean HTTP 429** | Conservative token bucket plus an `api_call_log` that measures the limit empirically over Phases 0–1. Connection reset is **treated as throttling**. See §4.6 |
| **Whether `ff_playerids` contains DST rows** | Could not confirm from documentation | Made irrelevant by design: DSTs bypass the resolver entirely via a hand-built 32-row table. See §4.4.3 |

---

## 3. Design forks and decisions

Three decisions had real alternatives. Recorded with rationale so they are not relitigated.

### 3.1 `player_uid` scheme — own surrogate key

| Option | Trade-off |
|---|---|
| Reuse `mfl_id` (DynastyProcess primary key) | Free, already the join key of the richest crosswalk. But absent for some players, absent entirely for DSTs, and makes a third party the owner of our primary key |
| Reuse `gsis_id` (nflverse key) | Authoritative for real NFL players. Absent for rookies before their first game, absent for DSTs |
| **Own surrogate, assigned once, never reassigned** ✅ | Small amount of extra machinery. Survives upstream churn, disappearance, or reassignment |

**Decision: own surrogate.** Both foreign-key options are absent for DSTs, so a minting
mechanism is required regardless — at which point maintaining two identity schemes is
strictly worse than maintaining one. The deciding factor is stability: a rookie with no
`gsis_id` in July who acquires one in August must not change identity, or every snapshot
taken before that moment becomes unjoinable.

Format `p00001`, zero-padded sequence, assigned in order of first sighting. Assignments are
persisted to a **git-tracked CSV** so that "we discovered 6 new players today" is a reviewable
diff rather than an invisible database mutation.

### 3.2 Token storage — keyring, with a cross-process lock

| Option | Trade-off |
|---|---|
| Plaintext `oauth2.json` (what every Yahoo wrapper does) | Trivial. Puts a long-lived credential in cleartext on disk, easy to leak into a snapshot or a screen share |
| **`keyring` → Windows Credential Manager → DPAPI** ✅ | Encrypted at rest, scoped to the user SID, no meaningful dependency weight. Documented blob length limit |
| Direct DPAPI via `pywin32` | Full control, no length limit. More code, more to get wrong |

**Decision: `keyring` for the token bundle; gitignored `.env` for client id/secret.**

The part that actually matters is not the storage backend — it is that refresh must be a
**read-modify-write under a cross-process lock**. Research confirmed Yahoo may rotate the
refresh token on use. From Phase 3 onward the dashboard and the MCP server are separate
processes sharing one credential; if both refresh concurrently, one silently invalidates the
other's token. That failure surfaces as a dead board on draft night.

This costs a `filelock` around the refresh path today. Retrofitting it later means
retrofitting it into a system that already has two live consumers.

A DPAPI-encrypted-file fallback is specified in §4.2 for the blob-length limit but is
**deliberately not built** — Phase 0 testing reveals within a day whether it is needed.

### 3.3 Fuzzy matching posture — fail closed

| Option | Trade-off |
|---|---|
| Auto-accept best fuzzy match above a score threshold | Maximizes coverage. Silently produces wrong mappings |
| **Accept only with a margin test; otherwise escalate to review** ✅ | Lower automatic coverage, higher review burden. No silent corruption |

**Decision: fail closed.** A wrong mapping poisons the ensemble invisibly and permanently —
two sources' projections get averaged for two different people. An unresolved player appears
in a review list and costs sixty seconds to fix. These failure modes are not symmetric, and
the asymmetry runs strongly one way.

Concretely: the best candidate must exceed the second-best by a configured margin. Near-ties
are escalated, never guessed. Every fuzzy acceptance is written to `resolution_log` with both
scores, so accepted matches remain auditable after the fact.

---

## 4. Component design

### 4.1 `ffdraft.auth` — Yahoo OAuth2

#### 4.1.1 Registration (manual, one-time, human-performed)

Phase 0 ships a documented checklist, not code, for this step.

1. Attempt self-serve first: `https://developer.yahoo.com/apps/create/`.
2. Form values:
   - **Application Name:** any; e.g. `ffdraft-personal`
   - **Description:** state plainly that it is a personal, single-league, read-only draft assistant
   - **Homepage URL:** any URL you control; not exercised by the `oob` flow
   - **Redirect URI(s):** register **both** `oob` and `https://localhost:8000` — registering both keeps the §4.1.3 fallback available without a second registration round trip
   - **OAuth Client Type:** Confidential Client
   - **API Permissions:** Fantasy Sports → **Read/Write** (see §4.1.4 for why write is requested but never exercised)
3. If self-serve is unavailable, fall back to `https://sports.yahoo.com/developer/access/` and expect a review delay.
4. **Capture the API Access and Use Agreement text presented during this flow** and commit it to `docs/reference/yahoo-api-terms-<date>.md`, alongside the already-retrieved general YDN terms. This is the only opportunity to read any Fantasy-specific additions (§2.3) — in particular, whether any data is "explicitly identified as being storable indefinitely" per §2.2 Finding C.
5. Record Consumer Key and Consumer Secret into `.env` (gitignored).

#### 4.1.2 Authorization flow (`oob`, default)

```
1. Build:  https://api.login.yahoo.com/oauth2/request_auth
             ?client_id=<key>&redirect_uri=oob&response_type=code&state=<nonce>
2. Open in the user's browser; user grants consent.
3. Yahoo displays an authorization code on screen; user pastes it into the CLI prompt.
4. POST https://api.login.yahoo.com/oauth2/get_token
     Authorization: Basic base64(client_id:client_secret)
     grant_type=authorization_code, code=<pasted>, redirect_uri=oob
5. Persist the full token bundle (§4.2), including the granted scope string.
```

`state` is generated and verified even though `oob` has no redirect to tamper with — it costs
one line and keeps the loopback path (§4.1.3) honest if it is ever built.

#### 4.1.3 Loopback fallback — specified, not built

If `oob` is rejected at runtime, the fallback is an HTTPS listener on `https://localhost:8000`
with a self-signed certificate, accepting the documented browser certificate warning. It is
**not implemented in Phase 0.** The registration step pre-registers the URI so building it
later requires no Yahoo-side change. Deferred; see §9.

#### 4.1.4 Write-scope probe — read-only, zero risk

Request the `fspt-w` (read/write) scope. On token receipt, **record the scope string Yahoo
actually granted** into the token bundle and surface it in `ffdraft auth status` and
`ffdraft doctor`.

No write request is ever issued. This is purely an observation of what the authorization
server returned, and it answers Finding A (§2.2) — a question that otherwise ambushes Phase 6
a year from now — at a cost of approximately zero.

If write scope is denied, that is a finding to record against the parent spec's Phase 6
premise, not a Phase 0 failure.

#### 4.1.5 Refresh

Refresh when the access token is within 300 seconds of expiry, under the §4.2 lock. On
refresh, if the response carries a new refresh token, the old one is discarded. On
`invalid_grant`, the token bundle is cleared and the user is instructed to re-run
`ffdraft auth login` — a revoked or expired grant is a human problem and must be reported as
one, not retried silently.

### 4.2 `ffdraft.auth.token_store` — persistence

Token bundle, stored as a single JSON blob:

```json
{
  "access_token": "...", "refresh_token": "...", "token_type": "bearer",
  "expires_at": 1755500000, "granted_scope": "...", "obtained_at": 1755496400,
  "yahoo_guid": "..."
}
```

- **Primary:** `keyring.set_password("ffdraft", "yahoo_token", <blob>)`.
- **Concurrency:** every read-refresh-write is wrapped in a `filelock.FileLock` on
  `%LOCALAPPDATA%\ffdraft\token.lock`, with a 30-second timeout. The critical section is:
  acquire → re-read (another process may have just refreshed) → check expiry → refresh only
  if still needed → write → release. The re-read inside the lock is what prevents a
  thundering-herd refresh.
- **Fallback (specified, not built):** if the blob exceeds the Credential Manager length
  limit, store a DPAPI-encrypted file at `%LOCALAPPDATA%\ffdraft\token.bin` and keep only a
  marker in keyring. Build only if Phase 0 testing shows the limit is hit.

Client id and secret live in `.env`, never in keyring, never in DuckDB, never in a snapshot.

### 4.3 `ffdraft.league` — settings and scoring extraction

**Endpoints** (base `https://fantasysports.yahooapis.com/fantasy/v2/`, `?format=json`):

| Purpose | Path |
|---|---|
| Discover current NFL `game_key` | `/game/nfl` |
| Stat category definitions | `/game/{game_key}/stat_categories` |
| League settings, roster slots, scoring modifiers | `/league/{league_key}/settings` |

`league_key` = `{game_key}.l.{league_id}`. `game_key` is resolved at runtime every time;
`league_id` comes from config.

**`league.toml` generation.** Output is written to `league.generated.toml` and **diffed**
against the existing `league.toml` rather than overwriting it. Regeneration never silently
discards a hand-tuned value. If the diff is non-empty, the CLI prints it and requires an
explicit `--accept` to promote.

This is what operationalizes parent spec §3.2 — "modify and update league scoring is a config
change rather than a rebuild."

**Dual-keyed scoring vector.** Each scoring rule carries **both**:

- `stat_id` — Yahoo's identifier, authoritative, used to verify we have not misread the league
- `canonical_stat` — our own vocabulary name, which is what Phase 1's sources will be priced by

The canonical vocabulary is Phase 1's design responsibility. Phase 0 seeds it by generating a
mapping stub from the live `stat_categories` pull and hand-annotating the stats this league
actually scores, leaving unscored categories unmapped. Phase 1 therefore **extends** the
vocabulary rather than redefining it — which avoids a Phase 1 rewrite of the load-bearing
decision in parent spec §3.2.

Phase 0 does not invent `stat_id` values; they are read from the live API and pinned into a
golden fixture on first successful pull.

`league.toml` shape:

```toml
[league]
league_key = "..."          # game_key.l.league_id
name = "..."
num_teams = 12
scoring_type = "head"
fractional_points = true
negative_points = true
generated_at = "2026-08-18T14:02:11Z"

[[roster_slots]]
position = "QB"
count = 1
# ... WR, RB, TE, W/R/T, K, DEF, BN, IR

[[scoring]]
stat_id = 4
canonical_stat = "pass_yds"
display_name = "Passing Yards"
points_per_unit = 0.04
applies_to = ["QB", "RB", "WR", "TE"]
```

### 4.4 `ffdraft.identity` — the load-bearing component

#### 4.4.1 Registry and uid assignment

`player_uid` is `p00001`-style, assigned once, **never reassigned or reused**.

Re-identification on subsequent runs uses a natural key, in priority order:

1. `gsis_id`, when known
2. `mfl_id`, when known
3. `(merge_name, position, birthdate)`
4. For DSTs: `("DST", team_abbr)`

Assignments persist to `data/registry/player_registry.csv`, git-tracked. Retired players are
never deleted — they simply stop appearing in projections.

> **AS BUILT (2026-08-20) — the CSV carries a reserved sentinel row.** The next uid must
> derive from the highest uid **ever** assigned, not from `len(entries)`: deleting a row
> would otherwise reuse its uid and break the never-reassigned invariant. The high-water
> mark is stored in the registry CSV itself as a reserved first row,
> `p00000,_HIGH_WATER_MARK,<n>,...`. `p00000` is unreachable by assignment (the sequence
> always starts at `p00001`), and `Registry.load()` skips it, so it never appears in
> `entries`, `by_uid`, counts, or natural-key matching.
>
> **Any code reading this file directly must skip that row.** Reach the registry through
> `Registry.load()` / `.entries` / `.by_uid` instead.
>
> Note also that team is deliberately **not** part of the natural key, since players change
> teams — so two distinct players can share `(merge_name, position, team_abbr)` while
> differing on `birthdate`. The exact tier handles that by failing closed rather than
> guessing.

#### 4.4.2 Normalization

`ffdraft.identity.normalize` provides, and is unit-tested on, each of:

- **Names:** lowercase; strip accents; strip punctuation and apostrophes; strip generational
  suffixes (`Jr`, `Sr`, `II`, `III`, `IV`, `V`); collapse whitespace; produce a `merge_name`
  compatible with DynastyProcess's own `merge_name` column so the seed join works directly.

  > **AS BUILT (2026-08-20):** it is **not** directly compatible, and a naive join returns
  > zero rows. DynastyProcess keeps spaces (`'ty simpson'`); ours strips them
  > (`'tysimpson'`) — 0/200 matched. Ours is exactly theirs with spaces removed (verified
  > 200/200), and their rule also deletes apostrophes as ours does. Seed adapters therefore
  > **re-derive `merge_name` from the source's `name` column** using our own function rather
  > than joining on their precomputed column. One normalization rule project-wide.
- **Aliases:** a git-tracked `data/registry/aliases.csv` mapping known problem cases
  (Hollywood Brown → Marquise Brown, and similar). Hand-editable; applied before matching.
- **Teams:** a git-tracked `data/registry/teams.csv` normalizing abbreviation drift
  (WAS/WSH, JAX/JAC, LA/LAR, ARI/ARZ, and similar) to one canonical abbreviation. Required by
  every downstream phase, so it is built here once.
- **Positions:** normalize `DEF`/`DST`/`D/ST` → `DST`, `PK` → `K`, and Yahoo's multi-position
  eligibility strings into a sorted list.

#### 4.4.3 DSTs bypass the resolver entirely

Team defenses are a hand-built 32-row table keyed by canonical team abbreviation, carrying
the per-source naming variant and native id for each configured source.

This is deterministic, tiny, hand-verifiable in ten minutes, and eliminates the most annoying
failure class in the project — the one where "New York Giants," "NYG," "Giants D/ST," and
"NY Giants" are four different players. It also makes §2.3's unresolved question about whether
`ff_playerids` carries DST rows irrelevant.

The parent spec's exit criterion requires **every** DST to resolve. A 32-row hand table is the
only approach that guarantees that rather than hoping for it.

#### 4.4.4 Tiered resolution

Each mapping records the tier that produced it. Higher tiers win.

| Tier | Method | Confidence | Notes |
|---|---|---|---|
| 1 | `manual` | 1.00 | `data/registry/manual_overrides.csv`. **Wins over everything, including seeds** — so a wrong upstream mapping is fixable without forking upstream |
| 2 | `seed_dynastyprocess` | 0.99 | Direct join on native ids via `load_ff_playerids()` |
| 3 | `seed_ffb_ids` | 0.95 | `mayscopeland/ffb_ids`; covers what DynastyProcess misses, likely fresher on rookies |
| 4 | `seed_fantasypros` | 0.95 | `GET /nfl/players` external ids |
| 5 | `exact` | 0.90 | normalized name + position + team, all three matching |
| 6 | `fuzzy` | score-derived, ≤0.85 | `rapidfuzz` token-sort ratio, **position-gated**, **margin-tested** (§3.3) |
| — | unresolved | — | Escalated to the review list. Never dropped, never guessed |

Fuzzy matching is gated: candidates must share a normalized position, must exceed an absolute
score threshold, **and** must beat the runner-up by a configured margin. Near-ties escalate.
Both scores are written to `resolution_log` so every automatic acceptance stays auditable.

#### 4.4.5 Review list

`ffdraft identity review` prints, grouped by severity:

1. Unresolved players inside the draft-relevant set (blocking — these are the exit criterion)
2. Fuzzy matches accepted below a comfort threshold (audit these)
3. Ambiguous near-ties that escalated (decide these)
4. Unresolved players outside the draft-relevant set (informational)

Each row prints the candidate matches and the exact `manual_overrides.csv` line that would
resolve it, so fixing a case is a copy-paste rather than a research task.

### 4.5 `ffdraft.data` — storage

**Invariant: Parquet is truth, DuckDB is a cache.** Holds in full; §4.8 qualifies it only for
raw Yahoo response bodies, which carry user-identifying fields.

Every pull writes an immutable timestamped snapshot **and the raw response body**, then loads
into DuckDB. DuckDB is always fully rebuildable from snapshots.

```
data/snapshots/{source}/{entity}/{pulled_at:%Y%m%dT%H%M%SZ}/
    data.parquet      # normalized records
    raw.json(.gz)     # verbatim response
    meta.json         # source, entity, pulled_at, row_count, sha256, params, retention_class
```

This buys three things that matter under Phase 0's constraints:

- A corrupt or deleted DuckDB file is a non-event — rebuild from disk.
- A parsing bug is fixable **without re-pulling**, which matters when the rate limit is unknown
  and when Sleeper/ESPN endpoints can vanish without notice.
- It is the audit trail and backtest substrate Phases 1–2 require, obtained for free.

**DuckDB schema** (`data/ffdraft.duckdb`). All tables derived; DDL is idempotent.

```sql
CREATE TABLE player_registry (
  player_uid     VARCHAR PRIMARY KEY,   -- 'p00001'
  kind           VARCHAR NOT NULL,      -- 'PLAYER' | 'DST'
  display_name   VARCHAR NOT NULL,
  merge_name     VARCHAR,
  position       VARCHAR,
  birthdate      DATE,
  gsis_id        VARCHAR,
  mfl_id         VARCHAR,
  team_abbr      VARCHAR,               -- canonical; natural key for DSTs
  first_seen_at  TIMESTAMP NOT NULL
);

CREATE TABLE player_xref (
  player_uid       VARCHAR NOT NULL,
  source           VARCHAR NOT NULL,    -- 'yahoo'|'sleeper'|'espn'|'fantasypros'|'nflverse'|'ffb_ids'
  source_player_id VARCHAR NOT NULL,
  confidence       DOUBLE  NOT NULL,
  method           VARCHAR NOT NULL,    -- tier name from 4.4.4
  first_seen_at    TIMESTAMP NOT NULL,
  last_seen_at     TIMESTAMP NOT NULL,
  PRIMARY KEY (source, source_player_id)
);

CREATE TABLE player_attributes (         -- per-source; sources disagree, resolve at read time
  player_uid VARCHAR, source VARCHAR, as_of TIMESTAMP,
  position VARCHAR, team_abbr VARCHAR, status VARCHAR, bye_week INTEGER,
  PRIMARY KEY (player_uid, source, as_of)
);

CREATE TABLE league_settings (key VARCHAR PRIMARY KEY, value VARCHAR, pulled_at TIMESTAMP);

CREATE TABLE scoring_rules (
  stat_id INTEGER PRIMARY KEY, canonical_stat VARCHAR, display_name VARCHAR,
  points_per_unit DOUBLE, applies_to VARCHAR, pulled_at TIMESTAMP
);

CREATE TABLE roster_slots (position VARCHAR PRIMARY KEY, count INTEGER);

CREATE TABLE snapshot_log (
  snapshot_id VARCHAR PRIMARY KEY, source VARCHAR, entity VARCHAR,
  pulled_at TIMESTAMP, row_count BIGINT, path VARCHAR, sha256 VARCHAR,
  retention_class VARCHAR, purge_after TIMESTAMP, status VARCHAR
);

CREATE TABLE resolution_log (             -- every decision, including rejections
  run_id VARCHAR, source VARCHAR, source_player_id VARCHAR, source_name VARCHAR,
  chosen_uid VARCHAR, method VARCHAR, confidence DOUBLE,
  runner_up_uid VARCHAR, runner_up_score DOUBLE, outcome VARCHAR, decided_at TIMESTAMP
);

CREATE TABLE api_call_log (               -- the empirical answer to the rate-limit question
  called_at TIMESTAMP, source VARCHAR, endpoint VARCHAR,
  status_code INTEGER, latency_ms INTEGER, error_kind VARCHAR, retry_count INTEGER
);
```

`snapshot_log`, `resolution_log`, and `api_call_log` are what make this debuggable at 11pm the
night before a draft. They are not optional instrumentation.

### 4.6 `ffdraft.data.ratelimit` — rate limiting in Phase 0

Rate limiting belongs here, not Phase 3, because the player-universe pull is roughly 100
sequential Yahoo requests at 25 records per page.

- **Token bucket:** 1 request / 1.5s sustained, burst 5, hard ceiling 600/hour — deliberately
  well under the ~1000/hr community figure, given that the real limit is undocumented and the
  ToS reserves it to Yahoo's "absolute and sole discretion" (§2.2 Finding C).
- **Connection reset is treated as throttling.** Research shows the observed symptom is
  `RemoteDisconnected`, not a clean 429. Most wrappers treat that as a transport error and
  retry immediately, which is exactly wrong. Backoff applies to `429`, `5xx`, **and**
  connection reset alike.
- **Backoff:** exponential with full jitter, capped, bounded retry count.
- **Instrumentation:** every call lands in `api_call_log`. That log is the deliverable that
  answers the parent spec's Phase 0 research item *"determine empirically what Yahoo's real
  rate limit is"* — measured over Phases 0–1 rather than guessed once.

### 4.7 `ffdraft.data.sources` — Phase 0 adapters (universe only)

Phase 0 pulls **player universes and identifiers only**. No projections, no stat lines.

| Adapter | Pulls | Auth |
|---|---|---|
| `yahoo` | league settings, stat categories, league player universe | OAuth2 |
| `nflverse` | `load_ff_playerids()`, `load_players()` | none |
| `ffb_ids` | `player_ids.csv` | none |
| `fantasypros` | `GET /nfl/players`, `GET /nfl/{season}/consensus-rankings` (ADP, to define draft-relevance) | `x-api-key` |
| `sleeper` | `GET /v1/players/nfl` | none |
| `espn` | player universe via `kona_player_info` | none |

Each adapter is isolated: a failing adapter degrades coverage and is reported, but never
breaks the pull. This is the same isolation principle the parent spec §5.1 applies to
projection adapters, established here first.

### 4.8 Data retention and terms compliance

Required by §2.2 Finding C. This section is a design constraint, not policy commentary.

**Retention classes.** Every snapshot carries a `retention_class` in `meta.json` and
`snapshot_log`:

| Class | Applies to | Retention |
|---|---|---|
| `yahoo_user` | User-identifying content only: raw Yahoo response bodies (which embed manager and team identifiers), rosters, and — from Phase 3 — draft results | **Purged 24 hours after pull** |
| `reference` | Player reference data: universes, ids, names, positions, teams, bye weeks — from any source including Yahoo. **Not user data; the clause does not reach it** | Retained |
| `derived` | Our own artifacts computed from a pull: `league.toml` scoring vector, `player_xref` rows, the registry | Retained |

**Rationale for the split.** The clause governs *Yahoo user data*, which is a narrower
category than "data obtained from Yahoo." A scoring vector describing how this league awards
points, and a mapping from a Yahoo player id to our own `player_uid`, are league configuration
and player reference data. Raw API response bodies are the one place manager names, team
names, and guids actually live, so those are purged in full. When a specific field's
classification is genuinely unclear, it is treated as `yahoo_user`.

**In Phase 0 this affects raw response bodies and nothing else.** Every table in §4.5 is
`reference` or `derived`. No Phase 0 exit criterion depends on retaining a `yahoo_user`
artifact.

**Mechanics.**

- `purge_after` is written at snapshot time; `ffdraft data purge` deletes expired snapshots
  and their raw bodies, logging what it removed.
- Purge runs automatically at the start of every `ffdraft` invocation, so the constraint holds
  without the user remembering it.
- Non-Yahoo sources are entirely unaffected — nflverse, Sleeper, ESPN, and FantasyPros
  snapshots retain indefinitely, and they are the backtest substrate Phase 2 actually needs.
- We store the minimum Yahoo user data required: `yahoo_guid` in the token bundle for auth,
  and nothing else. Manager names and emails are never persisted.

**This does not break offline mode.** Parent spec §6 requires that "a morning-of snapshot means
the full board runs offline from local Parquet." A 24-hour window comfortably covers a pull on
the morning of the draft through the end of the draft. The constraint and the requirement are
compatible without compromise.

**Attribution.** The YDN Attribution Policy applies when a surface exists to attribute on. The
dashboard carries Yahoo attribution when it lands in Phase 3; Phase 0 has no user-facing
surface. FFCalculator's requested attribution is handled the same way in Phase 1.

---

## 5. Module layout and CLI

```
ffdraft/
  config.py                 # paths, env, settings
  auth/
    yahoo_oauth.py          # oob flow, refresh, scope probe
    token_store.py          # keyring + cross-process filelock
  data/
    db.py                   # duckdb connection, idempotent DDL
    snapshot.py             # parquet + raw writer, snapshot_log, retention_class
    retention.py            # purge_after computation, purge runner
    ratelimit.py            # token bucket, backoff, api_call_log
    sources/
      yahoo.py  nflverse.py  ffb_ids.py  fantasypros.py  sleeper.py  espn.py
  identity/
    normalize.py            # names, aliases, teams, positions
    registry.py             # uid assignment, natural keys
    resolve.py              # tiered matching, margin test
    dst.py                  # 32-row team table
    review.py               # review list rendering
  league/
    settings.py             # yahoo settings -> league.toml, diff/accept
    stat_vocab.py           # canonical stat seed mapping
  cli.py                    # typer entry point

data/registry/{player_registry,manual_overrides,aliases,teams}.csv
data/snapshots/...
data/ffdraft.duckdb
league.toml
tests/
```

**CLI surface:**

| Command | Purpose |
|---|---|
| `ffdraft auth login` | `oob` flow; prompts for pasted code |
| `ffdraft auth status` | token validity, expiry, **granted scopes** (§4.1.4) |
| `ffdraft league pull` | settings + stat categories → `league.generated.toml`, diff vs `league.toml` |
| `ffdraft league show` | print this league's exact scoring rules in human-readable form |
| `ffdraft players pull [--source ...]` | player universes → snapshots → DuckDB |
| `ffdraft identity resolve` | build `player_xref`, write `resolution_log` |
| `ffdraft identity review` | the review list (§4.4.5) |
| `ffdraft data purge` | apply retention policy (§4.8); also runs automatically on every invocation |
| `ffdraft doctor` | end-to-end preflight |

**`ffdraft doctor` exists from day one.** It checks credentials present, token valid and
unexpired, granted scopes, DuckDB reachable, snapshot freshness per source, retention
compliance, resolution coverage against the exit criterion, and unresolved-blocker count. It
is the pre-draft preflight command, and building it now means it is battle-tested by the time
it matters rather than written the night before.

---

## 6. Failure modes

| Failure | Response |
|---|---|
| Yahoo app registration delayed by review (§2.2 Finding B) | All non-Yahoo workstreams proceed in parallel (§7). Identity resolution reaches ~80% coverage with zero Yahoo access |
| Yahoo denies `fspt-w` | Recorded as a finding against the Phase 6 premise. Phase 0 exit criteria are unaffected — nothing in Phases 0–5 needs write |
| `oob` rejected at runtime | Build the pre-registered loopback fallback (§4.1.3). Registration already permits it, so no Yahoo-side change is needed |
| Rate limited mid-pull | Backoff and resume. Snapshots are per-entity, so a partial pull is not lost work |
| A source universe adapter breaks | Coverage degrades, adapter reported as failed in `doctor`. Never silent |
| DynastyProcess table stale or unavailable | Three other seed tiers plus exact/fuzzy remain. This is why there are four seeds rather than one |
| Refresh token invalidated by a concurrent process | Prevented by the §4.2 lock. If it happens anyway, `invalid_grant` produces a clear re-auth instruction, not a retry loop |
| Corrupt DuckDB | Rebuild from Parquet snapshots. The DB holds no unique state |
| Retention purge removes data a later phase wanted | Only ever affects `yahoo_user` snapshots. Reference and derived data survive; re-pull is one command |
| Player unresolved | Review list, with a paste-ready override line. Never dropped |

---

## 7. Execution order

Yahoo registration has unbounded lead time (§2.2 Finding B), so the plan is explicitly
parallel rather than sequential.

**Track A — starts immediately, blocks on nothing:**

1. Project scaffold (uv, Python 3.12, DuckDB, Polars, typer, rapidfuzz, keyring, filelock)
2. Snapshot writer + retention classes + DuckDB DDL + `snapshot_log`
3. Normalization (names, aliases, teams, positions) + DST 32-row table
4. `nflverse`, `ffb_ids`, `sleeper`, `espn` adapters — all unauthenticated
5. Registry, tiered resolver, review list — reaches ~80% coverage with no Yahoo access at all

**Track B — starts at hour zero, gated on Yahoo:**

1. Submit registration; **capture the Access and Use Agreement text** (§4.1.1 step 4)
2. OAuth `oob` flow + token store + rate limiter
3. Scope probe (§4.1.4)
4. League settings → `league.toml`; Yahoo player universe
5. FantasyPros key purchase and `GET /nfl/players` + `consensus-rankings`

**Merge:** Yahoo and FantasyPros ids join the resolver as seed tiers 2 and 4; coverage is
measured against the exit criterion; the review list is worked to zero blockers.

---

## 8. Exit criteria

Restated from the parent spec, made measurable.

1. **Auth works.** `ffdraft auth login` completes; `ffdraft auth status` shows a valid token
   and reports the granted scope string.
2. **League rules are ours.** `ffdraft league show` prints this league's exact scoring rules
   and roster slots, generated from the live API, verified by hand against the Yahoo UI.
3. **Identity resolves.** **≥98% of draft-relevant players** resolve to a `player_uid` across
   all six configured sources, where *draft-relevant* = the top `num_teams × roster_size` of
   FantasyPros consensus ADP, **plus every K and every DST**.
   - This criterion is only computable because FantasyPros is in Phase 0 scope — it is the sole
     ADP source available this phase. Without it, "draft-relevant" cannot be defined until
     Phase 1.
   - DST resolution is 100% by construction (§4.4.3), not by measurement.
4. **The remainder is visible.** Every unresolved player appears in `ffdraft identity review`
   with candidate matches and a paste-ready override line. Zero silent drops.
5. **`ffdraft doctor` passes clean.**
6. **Reproducibility.** Running `identity resolve` twice produces a byte-identical
   `player_registry.csv`.
7. **Terms captured and enforced.** The Yahoo API Access and Use Agreement text is committed to
   `docs/reference/`, and `ffdraft data purge` demonstrably removes expired `yahoo_user`
   snapshots.

---

## 9. Explicitly deferred

Recorded so scope creep is visible when it happens.

| Deferred item | Phase | Note |
|---|---|---|
| All stat-line ingestion and projections | 1 | Phase 0 pulls identifiers and universes only |
| Full canonical stat vocabulary | 1 | Phase 0 seeds only the stats this league scores; Phase 1 extends, never redefines |
| Ensemble aggregation, dispersion, source weighting | 1 | — |
| Scoring **application** to stat lines | 1 | Phase 0 extracts and stores the scoring vector; it does not apply it |
| CSV cheat sheet export | 1 | — |
| Baselines, VOR, tiers, uncertainty | 2 | — |
| Backtest harness | 2 | Phase 0's immutable non-Yahoo snapshots are its substrate |
| ADP **survival curves** | 3 | Phase 0 consumes raw ADP solely to define draft-relevance |
| `draftresults` polling, pick diffing, board state | 3 | Draft results are `yahoo_user` class under §4.8 |
| Roster marginal value, VONA, recommendations | 3 | — |
| Dashboard (FastAPI + SSE), Yahoo attribution surface | 3 | — |
| Manual pick entry, offline mode | 3 | Compatible with the 24h window; see §4.8 |
| MCP server, Claude skills | 4 | — |
| Monte Carlo simulation | 5 | — |
| In-season lineup/waiver automation | 6 | **Premise now in doubt** — see §2.2 Finding A; Phase 0's scope probe informs it |
| Loopback HTTPS auth fallback | — | Specified §4.1.3, pre-registered, built only if `oob` fails |
| DPAPI-file token fallback | — | Specified §4.2, built only if the Credential Manager length limit is hit |
| Browser-side one-click pick submission | — | Parent spec §3.1 non-goal. Unchanged |
| Auction / keeper / dynasty valuation | — | Parent spec non-goal. Unchanged |

---

## 10. Testing

**No network in tests.** Every Yahoo, FantasyPros, Sleeper, and ESPN response is a recorded
fixture, captured once from a real pull and committed. Yahoo fixtures are scrubbed of manager
names and guids before commit, consistent with §4.8.

| Test | What it pins |
|---|---|
| Golden-file league settings | Recorded Yahoo settings JSON → expected `league.toml`. Pins the most correctness-critical parse in the phase |
| Resolver hard-case fixture (~40 players) | Suffixes (Jr/Sr/III), aliases (Hollywood/Marquise Brown), all 32 DSTs, rookies with no `gsis_id`, and the canonical position collision: **Josh Allen QB BUF vs Josh Allen LB JAX** |
| Margin-test unit tests | Near-ties escalate rather than resolve (§3.3) |
| Idempotence property | Resolving twice yields a byte-identical registry; no uid is ever reassigned |
| Uniqueness property | No `(source, source_player_id)` maps to two uids; no uid collides on natural key |
| Snapshot round-trip | write → read → identical; `sha256` in `meta.json` verifies |
| Retention | A `yahoo_user` snapshot aged past 24h is purged; `reference` and `derived` survive |
| Token store concurrency | Two processes racing a refresh; exactly one refresh occurs, both end with the same valid token |
| Rate limiter | Connection reset triggers backoff, not immediate retry |
| DDL idempotence | Schema applies twice cleanly |

---

## 11. Open questions carried forward

| # | Item | Type | Resolved by | Blocks |
|---|---|---|---|---|
| 1 | General YDN API Terms of Use | Research | **Resolved 2026-08-18** — retrieved and read (REV 3-2022). Drove §4.8 | Closed |
| 2 | Fantasy-specific ATOS — canonical URL 404s for agent **and** user | Research | Capture at registration (§4.1.1 step 4). Relevant chiefly for "storable indefinitely" carve-outs to §4.8 | Phase 0 step 1 |
| 3 | Actual Yahoo rate limit | Research | `api_call_log` measurement across Phases 0–1. ToS confirms no published number exists | Nothing; conservative default is safe |
| 4 | Yahoo registration path (self-serve vs reviewed) and turnaround | Risk | Attempt self-serve first; parallel plan absorbs delay (§7) | Critical path for Track B |
| 5 | Whether `fspt-w` is still granted | Research | Scope probe (§4.1.4) | Phase 6 premise, not Phase 0 |
| 6 | Whether the Credential Manager blob limit is hit | Risk | Phase 0 testing | §4.2 fallback |
| 7 | Parent spec §2.1's reverse-engineering claim is unverified | Correction | Not present in the general YDN terms; check the ATOS if it becomes available | Nothing |
| 8 | Draft date | Planning | User; not set as of 2026-08-18 | Phasing (parent spec open question #8) |
