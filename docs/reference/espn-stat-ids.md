# ESPN projection stat ids — verified mapping

**Captured live 2026-08-22 / re-verified 2026-08-23.** Season 2026, `statSourceId=1`
(projection), `statSplitTypeId=0` (season total), `seasonId=2026`.

This document is the source of truth for `ffdraft/projections/sources/espn_proj.py`. Every id
below was verified by arithmetic identity or by cross-source correlation, not by guessing.
**An id that could not be confidently identified is omitted from the adapter mapping rather
than guessed** — a wrong stat id silently produces a wrong projection, which is the exact
silent-failure class parent spec §6 forbids.

## Request shape

```
GET https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leaguedefaults/3
    ?view=kona_player_info
Header x-fantasy-filter: {"players":{"limit":N,"sortPercOwned":{"sortAsc":false,"sortPriority":1}}}
```

At `limit=250` this returns all six fantasy positions: QB 29, RB 62, WR 87, TE 29, K 20, DST 22.

### TRAP 1 — the wrong endpoint returns no stats at all

The flat `/seasons/2026/players?view=kona_player_info` endpoint returns 11,613 players and
39 MB with **no `stats` key whatsoever**. It is the player universe, not projections. Use the
`leaguedefaults/3` form above.

### TRAP 2 — a season-total projection row can carry a foreign `seasonId`

Each player carries ~57 stat entries. Selecting the first `(statSourceId==1,
statSplitTypeId==0)` match can silently yield **last season's projection**. The adapter must
require `seasonId == season` explicitly and return **no row** for a player lacking that exact
combination — never falling back to another season. This is why
`espn_proj.to_records(payload, season)` takes `season` as a required second argument.

## Offense

Verified by arithmetic identity: `id1 (completions) + id2 (incompletions) == id0 (attempts)`
holds exactly across all sampled QBs. Rushing/receiving ids confirmed against known 2026
projections (Gibbs, Chase, St. Brown).

| id | canonical | evidence |
|---|---|---|
| 0 | `pass_att` | `1 + 2 == 0` exactly, all QBs |
| 1 | `pass_cmp` | same identity |
| 3 | `pass_yds` | 3,850–4,096 across starting QBs |
| 4 | `pass_tds` | 22–27 across starting QBs |
| 20 | `pass_ints` | 9.7–11.6 across starting QBs |
| 23 | `rush_att` | Gibbs 283, Henry 317 |
| 24 | `rush_yds` | Gibbs 1372.6, Henry 1483.5 |
| 25 | `rush_tds` | Gibbs 14.45, Henry 13.14 |
| 42 | `rec_yds` | Chase 1508.8, St. Brown 1425.6 |
| 43 | `rec_tds` | Chase 10.80, St. Brown 10.39 |
| 53 | `rec` | Chase 119.7, St. Brown 118.1 |
| 58 | *(targets)* | not in vocabulary — dropped |

**Id 2 is incompletions**, not a canonical stat — dropped at the adapter boundary.

### Offensive stats ESPN does NOT clearly expose

`fumbles` / `fumbles_lost` could **not** be confidently identified. Candidate ids 68/72/73
carry plausible magnitudes (Gibbs 2.63 / 1.26 / 1.26) and 72 == 73 exactly on every sampled
player, but no independent source confirmed the semantics. **They are omitted from the
mapping** per the "omit, never guess" rule. Consequence: ESPN contributes no fumble
projection, so fumble penalties for this league come from FantasyPros (`fumbles`) and Sleeper
(`fum_lost`) only.

Return yards (`ret_yds`) and two-point conversions (`two_pt`) were likewise not identified and
are omitted.

## Kicking — ESPN DOES project distance tiers

**This resolves spec §7 Risk 2 for kickers.** ESPN emits three exact `(made, attempted, missed)`
triples that sum precisely to the FG totals:

```
74/75/76 + 77/78/79 + 80/81/82  ==  83/84/85   (verified to 4 decimal places)
```

Tier distances were identified by **make rate**, which is monotone in distance:

| ids (made/att/miss) | mean make rate | distance | canonical |
|---|---|---|---|
| 74 / 75 / 76 | 0.715 | **50+** | `fg_50p` |
| 77 / 78 / 79 | 0.826 | **40–49** | `fg_40_49` |
| 80 / 81 / 82 | 0.974 | **under 40** | *(see below)* |
| 83 / 84 / 85 | — | all FG | aggregate, dropped |
| 86 / 87 / 88 | — | XP made/att/miss | `xp_made`, `xp_miss` |

Real NFL rates are ~70% at 50+, ~85% at 40–49, ~97% inside 40 — an unambiguous match.
Confirmed independently by yardage: id 216 (total FG yards, = 214 made + 215 missed) implies
39.8 yds/attempt, consistent only with this labeling (predicted 1557 vs actual 1578 total
yards; the reversed labeling predicts 1787, a 210-yard error).

**Ids 198/199/200 duplicate 74/75/76 exactly** and are ignored.

### The under-40 bucket does not decompose

This league scores `fg_0_19`, `fg_20_29` and `fg_30_39` **separately** (3/3/3 — identical
make values, but the miss penalties differ: −3/−2/−1). ESPN's id 80 is one combined under-40
bucket. Splitting it across the three tiers would invent data, so:

- `fg_50p` ← 74, `fg_40_49` ← 77 are mapped.
- `fg_0_19` / `fg_20_29` / `fg_30_39` stay **null** from ESPN.
- Miss tiers `fg_miss_*` stay **null** from ESPN (id 82 is a combined under-40 miss count).

## Defense / special teams — ESPN DOES project yards allowed

**This resolves spec §7 Risk 2 for DST.** Verified by correlation against FantasyPros DST
projections across 30 name-matched teams:

| id | canonical | ESPN mean | FP mean | r |
|---|---|---|---|---|
| 99 | `def_sacks` | 40.58 | 43.63 (`def_sack`) | +0.535 |
| 95 | `def_int` | 11.89 | 12.39 (`def_int`) | +0.648 |
| 106 | `def_fr` | 11.52 | 9.23 (`def_fr`) | +0.542 |
| 105 | `def_td` | 2.21 | 2.19 (`def_td`) | +0.376 |
| 127 | *(total yards allowed, season)* | 5452.8 | — | — |
| 137 | `def_ya` | 320.75 | — | — |

**`def_ya` uses id 137**, the per-game yards-allowed average — confirmed because
`127 / 17 == 137` exactly (5452.773 / 17 = 320.7514). This league's `dst_yards_allowed` tiers
(0/100/200/300/400/500) are **per-game** bounds, so 137 is the correct input; feeding the
5,452 season total would score every defense in the bottom −3 tier.

Ids 129–136 form a per-game points-allowed tier ladder summing to exactly 17.0 (games). They
are a distribution over buckets, not a single points-allowed value, and are **not mapped** —
`def_pa` is left null from ESPN.

Ids 89–94, 96–98, 101–104, 109–126, 130–136 were not confidently identified and are omitted.
`def_safety`, `def_block`, `def_ret_td`, `def_4th_stop`, `def_xp_ret` are **not mapped** from
ESPN.

## Cross-source K/DST coverage summary

| stat group | FantasyPros | Sleeper | ESPN |
|---|---|---|---|
| FG distance tiers | ✗ aggregate `fg`/`fga` only | ✓ `fgm_40_49`, `fgm_50p`, `fgmiss_*` | ✓ 50+, 40–49 (under-40 combined) |
| XP | ✓ `xpt` | ✓ `xpm`, `xpmiss` | ✓ 86/88 |
| DST sacks/int/fr/td | ✓ | ✓ `sack`, `int`, `fum_rec` | ✓ 99/95/106/105 |
| DST points allowed | ✗ `def_pa_a..g` all literally **0** | partial `pts_allow_0` | ✗ (bucket ladder only) |
| DST yards allowed | ✗ | partial `yds_allow_0_100` | ✓ **id 137, per game** |

Two findings worth noting against the spec's expectations:

1. **Sleeper projects kicker distance tiers** (`fgm_40_49`, `fgm_50p`, `fgmiss_40_49`,
   `fgmiss_50p`), which spec §3 assumed no source would. K is therefore multi-source for the
   40–49 and 50+ tiers.
2. **FantasyPros' `def_pa_a` … `def_pa_g` fields exist but are all literally `0`** for every
   one of the 32 teams. They are structurally present and semantically empty — mapping them
   would write a fabricated zero into a scoring-relevant field. They are **dropped**, and
   `def_pa` has no reliable source in any of the three.
