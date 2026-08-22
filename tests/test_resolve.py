import json
from datetime import date

import polars as pl
import pytest
from rapidfuzz import fuzz

from ffdraft.data.sources import espn as espn_source
from ffdraft.data.sources import sleeper as sleeper_source
from ffdraft.identity import resolve
from ffdraft.identity.normalize import load_aliases
from ffdraft.identity.registry import Registry, seed_dst_entries

COLS = ["source_player_id", "display_name", "merge_name", "position", "team_abbr", "birthdate"]


def _records(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema={c: pl.Utf8 for c in COLS})


@pytest.fixture
def reg(cfg):
    r = Registry.load(cfg)
    r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", gsis_id="00-0034857",
    )
    r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="LB", team_abbr="JAX", gsis_id="00-0035707",
    )
    r.get_or_assign(
        kind="PLAYER", display_name="Marquise Brown", merge_name="marquisebrown",
        position="WR", team_abbr="KC",
    )
    seed_dst_entries(r)
    return r


def test_exact_match_resolves(reg, cfg):
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    d = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "exact"
    assert reg.by_uid[d.chosen_uid].position == "QB"


def test_position_collision_does_not_cross_resolve(reg, cfg):
    """Josh Allen QB BUF must never resolve to Josh Allen LB JAX."""
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "LB", "team_abbr": "JAX",
    }])
    d = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})[0]
    assert reg.by_uid[d.chosen_uid].position == "LB"


def test_alias_resolves_hollywood_brown(reg, cfg):
    aliases = load_aliases(cfg)
    recs = _records([{
        "source_player_id": "9", "display_name": "Hollywood Brown",
        "merge_name": "hollywoodbrown", "position": "WR", "team_abbr": "KC",
    }])
    d = resolve.resolve_source(reg, recs, source="espn", overrides={}, aliases=aliases)[0]
    assert d.outcome == "resolved"
    assert reg.by_uid[d.chosen_uid].display_name == "Marquise Brown"


def test_dst_resolves_without_fuzzy(reg, cfg):
    recs = _records([{
        "source_player_id": "NYG", "display_name": "New York Giants D/ST",
        "merge_name": "newyorkgiantsdst", "position": "DST", "team_abbr": "NYG",
    }])
    d = resolve.resolve_source(reg, recs, source="sleeper", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "dst"
    assert reg.by_uid[d.chosen_uid].team_abbr == "NYG"


def test_near_tie_escalates_as_ambiguous(cfg):
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Mike Williams", merge_name="mikewilliams",
                    position="WR", team_abbr="NYJ")
    r.get_or_assign(kind="PLAYER", display_name="Mike Willians", merge_name="mikewillians",
                    position="WR", team_abbr="LAC")
    recs = _records([{
        "source_player_id": "5", "display_name": "Mike Willianms",
        "merge_name": "mikewillianms", "position": "WR", "team_abbr": "",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_low_score_is_unresolved(reg, cfg):
    recs = _records([{
        "source_player_id": "7", "display_name": "Completely Different Person",
        "merge_name": "completelydifferentperson", "position": "WR", "team_abbr": "SEA",
    }])
    d = resolve.resolve_source(reg, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "unresolved"
    assert d.chosen_uid is None


def test_manual_override_beats_everything(reg, cfg):
    target = reg.get_or_assign(kind="PLAYER", display_name="Someone Else",
                               merge_name="someoneelse", position="WR", team_abbr="SEA")
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    overrides = {("yahoo", "1"): target}
    d = resolve.resolve_source(reg, recs, source="yahoo", overrides=overrides, aliases={})[0]
    assert d.method == "manual"
    assert d.chosen_uid == target
    assert d.confidence == 1.0


def test_resolution_is_deterministic(reg, cfg):
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    a = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    b = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    assert a == b


def test_build_seed_index_maps_native_ids_to_uids(cfg):
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", mfl_id="13593",
    )
    seeds = pl.DataFrame(
        {"mfl_id": ["13593"], "yahoo_id": ["30977"], "sleeper_id": ["4984"],
         "espn_id": ["3918298"], "fantasypros_id": ["17298"]}
    )
    index = resolve.build_seed_index(r, {"seed_dynastyprocess": seeds})
    assert index[("yahoo", "30977")].chosen_uid == uid
    assert index[("sleeper", "4984")].chosen_uid == uid
    assert index[("espn", "3918298")].chosen_uid == uid
    assert index[("yahoo", "30977")].method == "seed_dynastyprocess"
    assert index[("yahoo", "30977")].confidence == 0.99


def test_seed_index_beats_fuzzy_and_wins_on_a_misspelled_name(cfg):
    """A native id hit must resolve even when the source spells the name wrong."""
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", mfl_id="13593",
    )
    seeds = pl.DataFrame({"mfl_id": ["13593"], "yahoo_id": ["30977"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    index = resolve.build_seed_index(r, {"seed_dynastyprocess": seeds})

    recs = _records([{
        "source_player_id": "30977", "display_name": "Joshua Allenn",
        "merge_name": "joshuaallenn", "position": "QB", "team_abbr": "BUF",
    }])
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides={}, aliases={}, seed_index=index
    )[0]
    assert d.method == "seed_dynastyprocess"
    assert d.confidence == 0.99
    assert d.chosen_uid == uid


def test_seed_index_ignores_unknown_mfl_ids(cfg):
    r = Registry.load(cfg)
    seeds = pl.DataFrame({"mfl_id": ["99999"], "yahoo_id": ["1"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    assert resolve.build_seed_index(r, {"seed_dynastyprocess": seeds}) == {}


def test_higher_tier_seed_wins_regardless_of_argument_order(cfg):
    """DynastyProcess (0.99) must beat ffb_ids (0.95) no matter which order the
    seed frames are supplied in -- tier rank decides, not call order."""
    r = Registry.load(cfg)
    dp_uid = r.get_or_assign(
        kind="PLAYER", display_name="Player DP", merge_name="playerdp",
        position="QB", team_abbr="BUF", mfl_id="10001",
    )
    ffb_uid = r.get_or_assign(
        kind="PLAYER", display_name="Player FFB", merge_name="playerffb",
        position="QB", team_abbr="SEA", mfl_id="10002",
    )
    assert dp_uid != ffb_uid

    dp_seed = pl.DataFrame({"mfl_id": ["10001"], "yahoo_id": ["777"], "sleeper_id": [None],
                            "espn_id": [None], "fantasypros_id": [None]})
    ffb_seed = pl.DataFrame({"mfl_id": ["10002"], "yahoo_id": ["777"], "sleeper_id": [None],
                             "espn_id": [None], "fantasypros_id": [None]})

    index_a = resolve.build_seed_index(
        r, {"seed_dynastyprocess": dp_seed, "seed_ffb_ids": ffb_seed}
    )
    index_b = resolve.build_seed_index(
        r, {"seed_ffb_ids": ffb_seed, "seed_dynastyprocess": dp_seed}
    )

    assert index_a[("yahoo", "777")].chosen_uid == dp_uid
    assert index_b[("yahoo", "777")].chosen_uid == dp_uid
    assert index_a[("yahoo", "777")].method == "seed_dynastyprocess"
    assert index_a[("yahoo", "777")].confidence == 0.99


def test_equal_tier_seed_conflict_escalates_to_ambiguous(cfg):
    """ffb_ids and fantasypros are both 0.95 -- a genuine disagreement between them
    cannot be rank-broken, so it must fail closed to ambiguous."""
    r = Registry.load(cfg)
    ffb_uid = r.get_or_assign(
        kind="PLAYER", display_name="Player A", merge_name="playera",
        position="QB", team_abbr="BUF", mfl_id="20001",
    )
    fp_uid = r.get_or_assign(
        kind="PLAYER", display_name="Player B", merge_name="playerb",
        position="QB", team_abbr="SEA", mfl_id="20002",
    )
    assert ffb_uid != fp_uid

    ffb_seed = pl.DataFrame({"mfl_id": ["20001"], "yahoo_id": ["888"], "sleeper_id": [None],
                             "espn_id": [None], "fantasypros_id": [None]})
    fp_seed = pl.DataFrame({"mfl_id": ["20002"], "yahoo_id": ["888"], "sleeper_id": [None],
                            "espn_id": [None], "fantasypros_id": [None]})

    index = resolve.build_seed_index(
        r, {"seed_ffb_ids": ffb_seed, "seed_fantasypros": fp_seed}
    )
    entry = index[("yahoo", "888")]
    assert entry.chosen_uid is None
    assert entry.conflict is True

    recs = _records([{
        "source_player_id": "888", "display_name": "Ambiguous Guy",
        "merge_name": "ambiguousguy", "position": "QB", "team_abbr": "",
    }])
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides={}, aliases={}, seed_index=index
    )[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_seed_agreement_reports_highest_tier_method_no_escalation(cfg):
    """When seeds agree on the uid, no escalation -- the highest-tier method is reported."""
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Agree Guy", merge_name="agreeguy",
        position="QB", team_abbr="BUF", mfl_id="30001",
    )
    dp_seed = pl.DataFrame({"mfl_id": ["30001"], "yahoo_id": ["999"], "sleeper_id": [None],
                            "espn_id": [None], "fantasypros_id": [None]})
    ffb_seed = pl.DataFrame({"mfl_id": ["30001"], "yahoo_id": ["999"], "sleeper_id": [None],
                             "espn_id": [None], "fantasypros_id": [None]})

    index = resolve.build_seed_index(
        r, {"seed_ffb_ids": ffb_seed, "seed_dynastyprocess": dp_seed}
    )
    entry = index[("yahoo", "999")]
    assert entry.chosen_uid == uid
    assert entry.conflict is False
    assert entry.method == "seed_dynastyprocess"
    assert entry.confidence == 0.99

    recs = _records([{
        "source_player_id": "999", "display_name": "Agree Guy",
        "merge_name": "agreeguy", "position": "QB", "team_abbr": "BUF",
    }])
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides={}, aliases={}, seed_index=index
    )[0]
    assert d.outcome == "resolved"
    assert d.method == "seed_dynastyprocess"
    assert d.confidence == 0.99


# ---------------------------------------------------------------------------
# Task 9 -- seed-index integrity guard: one seed source claiming one native id
# for two players (the live 2026-08-21 defect: nflverse mapped sleeper_id=2295
# to both mfl 12459 'Fred Williams' and mfl 12571 'Kevin Smith'; only Fred
# Williams was registered, so the OLD by_mfl-filtered loop never saw a second
# candidate and silently mapped Kevin Smith's sleeper id to Fred Williams' uid).
# ---------------------------------------------------------------------------


def test_seed_source_internal_id_collision_fails_closed_even_when_one_row_is_unregistered(cfg):
    """The exact live defect: one seed source, two DIFFERENT mfl_ids sharing one
    sleeper_id, and only ONE of the two mfl_ids is in the registry. This is what
    made the bug invisible to the old by_mfl-filtered loop -- the unregistered
    row (Kevin Smith, mfl 12571) would silently drop out before ever becoming a
    candidate, leaving only Fred Williams' row, which looks like agreement.
    The collision is a property of the seed frame itself and must be caught
    before by_mfl filtering discards the unregistered row.
    """
    r = Registry.load(cfg)
    fred_uid = r.get_or_assign(
        kind="PLAYER", display_name="Fred Williams", merge_name="fredwilliams",
        position="WR", team_abbr="DAL", mfl_id="12459",
    )
    # Kevin Smith (mfl 12571) is deliberately NOT registered -- that's the point.

    seed = pl.DataFrame({
        "mfl_id": ["12459", "12571"],
        "yahoo_id": [None, None],
        "sleeper_id": ["2295", "2295"],
        "espn_id": [None, None],
        "fantasypros_id": [None, None],
    })
    index = resolve.build_seed_index(r, {"seed_dynastyprocess": seed})

    entry = index[("sleeper", "2295")]
    # Must fail closed, not silently return Fred Williams' uid.
    assert entry.chosen_uid is None
    assert entry.conflict is True
    assert entry.chosen_uid != fred_uid


def test_seed_source_internal_id_collision_escalates_end_to_end_to_ambiguous(cfg):
    """Driving resolve_source with a record carrying the colliding native id must
    escalate to ambiguous, not silently resolve to the surviving row's uid."""
    r = Registry.load(cfg)
    r.get_or_assign(
        kind="PLAYER", display_name="Fred Williams", merge_name="fredwilliams",
        position="WR", team_abbr="DAL", mfl_id="12459",
    )
    seed = pl.DataFrame({
        "mfl_id": ["12459", "12571"],
        "yahoo_id": [None, None],
        "sleeper_id": ["2295", "2295"],
        "espn_id": [None, None],
        "fantasypros_id": [None, None],
    })
    index = resolve.build_seed_index(r, {"seed_dynastyprocess": seed})

    recs = _records([{
        "source_player_id": "2295", "display_name": "Kevin Smith",
        "merge_name": "kevinsmith", "position": "WR", "team_abbr": "",
    }])
    d = resolve.resolve_source(
        r, recs, source="sleeper", overrides={}, aliases={}, seed_index=index
    )[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None
    # The CAUSE must survive into the decision, not be flattened to "seed_conflict".
    # The review list shows `method` to whoever is deciding what to do, and the two
    # conflict causes need different responses: "seed_conflict" means two seeds
    # disagreed (pick the right one), while "seed_id_collision" means one seed's own
    # crosswalk is wrong (no choice between candidates is safe).
    assert d.method == "seed_id_collision"


def test_seed_source_same_player_two_rows_same_native_id_is_not_a_collision(cfg):
    """Two seed rows sharing BOTH mfl_id and native id are the same player
    (e.g. a duplicate row upstream), not a collision. Must still resolve
    normally -- guards against over-escalation."""
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Dup Player", merge_name="dupplayer",
        position="WR", team_abbr="DAL", mfl_id="40001",
    )
    seed = pl.DataFrame({
        "mfl_id": ["40001", "40001"],
        "yahoo_id": [None, None],
        "sleeper_id": ["5001", "5001"],
        "espn_id": [None, None],
        "fantasypros_id": [None, None],
    })
    index = resolve.build_seed_index(r, {"seed_dynastyprocess": seed})
    entry = index[("sleeper", "5001")]
    assert entry.chosen_uid == uid
    assert entry.conflict is False


def test_seed_source_internal_collision_is_surgical_not_blanket(cfg):
    """An unrelated, clean native id in the SAME seed frame as a colliding one
    must still resolve normally -- the guard must be surgical."""
    r = Registry.load(cfg)
    fred_uid = r.get_or_assign(
        kind="PLAYER", display_name="Fred Williams", merge_name="fredwilliams",
        position="WR", team_abbr="DAL", mfl_id="12459",
    )
    clean_uid = r.get_or_assign(
        kind="PLAYER", display_name="Clean Guy", merge_name="cleanguy",
        position="RB", team_abbr="SEA", mfl_id="50001",
    )
    seed = pl.DataFrame({
        "mfl_id": ["12459", "12571", "50001"],
        "yahoo_id": [None, None, None],
        "sleeper_id": ["2295", "2295", "6001"],
        "espn_id": [None, None, None],
        "fantasypros_id": [None, None, None],
    })
    index = resolve.build_seed_index(r, {"seed_dynastyprocess": seed})

    colliding = index[("sleeper", "2295")]
    assert colliding.chosen_uid is None
    assert colliding.conflict is True

    clean = index[("sleeper", "6001")]
    assert clean.chosen_uid == clean_uid
    assert clean.conflict is False
    assert clean.chosen_uid != fred_uid


# Test 5 from the brief (cross-seed disagreement is unchanged) is already covered
# by test_equal_tier_seed_conflict_escalates_to_ambiguous above -- that code path
# (equal-confidence seeds disagreeing) is untouched by this fix.


# ---------------------------------------------------------------------------
# Additional fail-closed proof tests beyond the brief's required 11.
# ---------------------------------------------------------------------------


def test_position_gate_blocks_identical_name_cross_position(cfg):
    """A QB must never fuzzy-match an RB even when the merge_name is identical."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Sam Runner", merge_name="samrunner",
                     position="RB", team_abbr="DAL")
    recs = _records([{
        "source_player_id": "1", "display_name": "Sam Runner", "merge_name": "samrunner",
        "position": "QB", "team_abbr": "DAL",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    # Same merge_name would be an exact hit at QB if position weren't gated correctly;
    # since no QB entry named "samrunner" exists, this must NOT resolve to the RB.
    assert d.outcome == "unresolved"
    assert d.chosen_uid is None


def test_tier_precedence_manual_beats_seed_beats_exact_beats_fuzzy(cfg):
    """Construct a record where a lower tier would independently match,
    and confirm the manual override wins."""
    r = Registry.load(cfg)
    real_uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", mfl_id="13593",
    )
    decoy_uid = r.get_or_assign(
        kind="PLAYER", display_name="Decoy Player", merge_name="decoyplayer",
        position="QB", team_abbr="SEA",
    )
    seeds = pl.DataFrame({"mfl_id": ["13593"], "yahoo_id": ["30977"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    seed_index = resolve.build_seed_index(r, {"seed_dynastyprocess": seeds})

    recs = _records([{
        "source_player_id": "30977", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    overrides = {("yahoo", "30977"): decoy_uid}
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides=overrides, aliases={}, seed_index=seed_index
    )[0]
    assert d.method == "manual"
    assert d.chosen_uid == decoy_uid
    assert d.chosen_uid != real_uid


def test_tier_precedence_seed_beats_exact(cfg):
    """A seed-id hit must win even when the incoming record's own name/position
    would also produce an exact match against a *different* registry entry
    (e.g. a same-named player at a different birthdate/id who was assigned first)."""
    r = Registry.load(cfg)
    # An unrelated entry that exact-matching on (merge_name, position) alone would hit.
    decoy_uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", birthdate=None, team_abbr="LAC",
    )
    real_uid = r.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF", mfl_id="13593",
        birthdate=date(1996, 5, 21),
    )
    assert decoy_uid != real_uid

    seeds = pl.DataFrame({"mfl_id": ["13593"], "yahoo_id": ["30977"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    seed_index = resolve.build_seed_index(r, {"seed_dynastyprocess": seeds})

    recs = _records([{
        "source_player_id": "30977", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides={}, aliases={}, seed_index=seed_index
    )[0]
    assert d.method == "seed_dynastyprocess"
    assert d.chosen_uid == real_uid


def reg_entry_team(r: Registry, uid: str | None) -> str | None:
    return r.by_uid[uid].team_abbr if uid else None


def test_all_32_dsts_resolve_from_sleeper_fixture(fixtures_dir, cfg):
    r = Registry.load(cfg)
    seed_dst_entries(r)
    payload = json.loads((fixtures_dir / "sleeper_players.json").read_text(encoding="utf-8"))
    records = sleeper_source.to_records(payload)
    dst_records = records.filter(pl.col("position") == "DST")
    assert dst_records.height == 32

    decisions = resolve.resolve_source(r, dst_records, source="sleeper", overrides={}, aliases={})
    assert len(decisions) == 32
    assert all(d.outcome == "resolved" for d in decisions)
    assert all(d.method == "dst" for d in decisions)
    resolved_teams = {reg_entry_team(r, d.chosen_uid) for d in decisions}
    assert len(resolved_teams) == 32  # every DST maps to a distinct team


def test_all_32_dsts_resolve_from_espn_fixture(fixtures_dir, cfg):
    r = Registry.load(cfg)
    seed_dst_entries(r)
    payload = json.loads((fixtures_dir / "espn_players.json").read_text(encoding="utf-8"))
    pro_teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text(encoding="utf-8"))
    records = espn_source.to_records(payload, pro_teams)
    dst_records = records.filter(pl.col("position") == "DST")
    assert dst_records.height == 32

    decisions = resolve.resolve_source(r, dst_records, source="espn", overrides={}, aliases={})
    assert len(decisions) == 32
    assert all(d.outcome == "resolved" for d in decisions)
    assert all(d.method == "dst" for d in decisions)
    resolved_teams = {reg_entry_team(r, d.chosen_uid) for d in decisions}
    assert len(resolved_teams) == 32


def test_fuzzy_acceptance_records_runner_up_for_audit(cfg):
    """Every automatic fuzzy acceptance must carry its runner-up score so it's auditable."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "fuzzy"
    assert d.runner_up_score is not None


# ---------------------------------------------------------------------------
# Evidence-gated fuzzy merging (2026-08-21 design spec). A fuzzy candidate
# that clears FUZZY_MIN_SCORE and FUZZY_MIN_MARGIN may resolve only if the
# source birthdate and the registry entry's birthdate are both present and
# equal. Anything else -- conflict, or a birthdate missing on either side --
# escalates to "ambiguous". See docs/superpowers/specs/2026-08-21-evidence-
# gated-fuzzy-design.md sections 2 and 5.
# ---------------------------------------------------------------------------


def test_fuzzy_birthdates_agree_resolves(cfg):
    """Case 1: source and registry birthdates present and equal -> resolved."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "fuzzy"
    assert d.chosen_uid is not None


def test_fuzzy_birthdates_conflict_escalates_to_ambiguous(cfg):
    """Case 2: source and registry birthdates present but differ -> ambiguous, not resolved."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1985-01-01",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_fuzzy_source_birthdate_absent_escalates_to_ambiguous(cfg):
    """Case 3: registry has a birthdate but the source row's is absent -> ambiguous."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": None,
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_fuzzy_registry_birthdate_absent_escalates_to_ambiguous(cfg):
    """Case 4: source row has a birthdate but the registry entry's is absent -> ambiguous."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN")
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_fuzzy_jordan_faison_jordan_addison_regression(cfg):
    """Case 5 (regression, named for the real merge that motivated this design):
    high name similarity, registry entry HAS a birthdate, source row does NOT.
    Must escalate to ambiguous rather than merging two different real people.
    """
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Jordan Addison",
                     merge_name="jordanaddison", position="WR", team_abbr="MIN",
                     birthdate=date(2001, 12, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="WR", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Jordan Faison",
        "merge_name": "jordanfaison", "position": "WR", "team_abbr": "MIN",
        "birthdate": None,
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_fuzzy_below_min_score_stays_unresolved_not_ambiguous(cfg):
    """Case 6: the evidence gate runs strictly after the existing threshold checks.
    A candidate that never clears FUZZY_MIN_SCORE must still report 'unresolved',
    even with matching birthdates available -- the new rule must not swallow the
    existing unresolved/ambiguous distinction.
    """
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    recs = _records([{
        "source_player_id": "1", "display_name": "Completely Different Person",
        "merge_name": "completelydifferentperson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "unresolved"
    assert d.chosen_uid is None


# ---------------------------------------------------------------------------
# Task 8: resolution_log.confidence must be comparable across outcomes. The
# resolved branch used to cap its logged confidence at 0.85 while ambiguous
# and unresolved logged the raw score, so a well-above-threshold accepted
# match could read as lower-scoring than a rejected one. Confidence must
# always reflect the real (uncapped) fuzzy score.
# ---------------------------------------------------------------------------


def test_resolved_fuzzy_logs_its_true_score_not_the_old_cap(cfg):
    """A fuzzy acceptance scoring well above 88 must log its real score, not 0.85."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")
    recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "fuzzy"
    true_score = fuzz.token_sort_ratio("alexandermatisson", "alexandermattison") / 100.0
    assert d.confidence == pytest.approx(true_score)
    assert d.confidence != 0.85


def test_resolved_fuzzy_confidence_is_not_lower_than_an_escalated_one(cfg):
    """The accepted/rejected inversion this task fixes: an accepted fuzzy match's
    confidence must never read lower than an escalated fuzzy match's confidence."""
    r = Registry.load(cfg)
    r.get_or_assign(kind="PLAYER", display_name="Alexander Mattison",
                     merge_name="alexandermattison", position="RB", team_abbr="MIN",
                     birthdate=date(1997, 6, 30))
    r.get_or_assign(kind="PLAYER", display_name="Zebulon Farthington",
                     merge_name="zebulonfarthington", position="RB", team_abbr="ARI")

    accepted_recs = _records([{
        "source_player_id": "1", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1997-06-30",
    }])
    accepted = resolve.resolve_source(
        r, accepted_recs, source="espn", overrides={}, aliases={}
    )[0]
    assert accepted.outcome == "resolved"

    # Same name pair, but a birthdate conflict escalates it to ambiguous instead --
    # same underlying fuzzy score, opposite outcome.
    escalated_recs = _records([{
        "source_player_id": "2", "display_name": "Alexander Matisson",
        "merge_name": "alexandermatisson", "position": "RB", "team_abbr": "MIN",
        "birthdate": "1985-01-01",
    }])
    escalated = resolve.resolve_source(
        r, escalated_recs, source="espn", overrides={}, aliases={}
    )[0]
    assert escalated.outcome == "ambiguous"

    assert accepted.confidence >= escalated.confidence


def test_every_input_record_produces_exactly_one_decision(reg, cfg):
    """Nothing is silently dropped -- 1:1 input:output regardless of outcome."""
    recs = _records([
        {"source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
         "position": "QB", "team_abbr": "BUF"},
        {"source_player_id": "2", "display_name": "Totally Unknown Guy",
         "merge_name": "totallyunknownguy", "position": "WR", "team_abbr": "SEA"},
        {"source_player_id": "3", "display_name": "", "merge_name": "",
         "position": "", "team_abbr": ""},
        {"source_player_id": "NYG", "display_name": "New York Giants D/ST",
         "merge_name": "newyorkgiantsdst", "position": "DST", "team_abbr": "NYG"},
    ])
    decisions = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    assert len(decisions) == recs.height == 4
    spids = {d.source_player_id for d in decisions}
    assert spids == {"1", "2", "3", "NYG"}


def test_rerun_is_idempotent_no_new_registry_assignments(reg, cfg):
    """Re-running resolution must not create new uids or change chosen_uid -- it is
    read-only against the registry."""
    recs = _records([{
        "source_player_id": "1", "display_name": "Josh Allen", "merge_name": "joshallen",
        "position": "QB", "team_abbr": "BUF",
    }])
    before_count = len(reg.entries)
    first = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    mid_count = len(reg.entries)
    second = resolve.resolve_source(reg, recs, source="yahoo", overrides={}, aliases={})
    after_count = len(reg.entries)

    assert before_count == mid_count == after_count
    assert first == second
    assert first[0].chosen_uid == second[0].chosen_uid


# ---------------------------------------------------------------------------
# Task 9 defect fix: exact tier must honor team, per spec Tier 5
# (normalized name + position + team). Two same-name, same-position players
# on different teams must never silently merge into whichever was registered
# first -- team must disambiguate them, and when it can't, the outcome must
# fail closed to "ambiguous", never a guess.
# ---------------------------------------------------------------------------


@pytest.fixture
def mike_williams_reg(cfg):
    """Two real, distinct 'Mike Williams' WRs on different teams -- the
    reproducer from the design spec's Tier 5 defect report."""
    r = Registry.load(cfg)
    lac_uid = r.get_or_assign(
        kind="PLAYER", display_name="Mike Williams", merge_name="mikewilliams",
        position="WR", team_abbr="LAC", birthdate=date(1994, 10, 4),
    )
    nyj_uid = r.get_or_assign(
        kind="PLAYER", display_name="Mike Williams", merge_name="mikewilliams",
        position="WR", team_abbr="NYJ", birthdate=date(1984, 8, 10),
    )
    return r, lac_uid, nyj_uid


def test_exact_match_with_team_resolves_to_correct_player_not_first_registered(mike_williams_reg):
    """The reproducer: a record carrying the disambiguating team must resolve
    to THAT player, never to whichever registry entry happened to be first."""
    r, lac_uid, nyj_uid = mike_williams_reg
    recs = _records([{
        "source_player_id": "1", "display_name": "Mike Williams",
        "merge_name": "mikewilliams", "position": "WR", "team_abbr": "NYJ",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "exact"
    assert d.chosen_uid == nyj_uid
    assert d.chosen_uid != lac_uid


def test_exact_match_no_team_with_two_candidates_is_ambiguous(mike_williams_reg):
    """Team cannot disambiguate when the source record carries no team at all
    and multiple registry entries share (merge_name, position)."""
    r, lac_uid, nyj_uid = mike_williams_reg
    recs = _records([{
        "source_player_id": "1", "display_name": "Mike Williams",
        "merge_name": "mikewilliams", "position": "WR", "team_abbr": "",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_exact_match_team_matches_neither_candidate_is_ambiguous(mike_williams_reg):
    """The source team disagrees with every candidate's team -- still fails
    closed rather than silently picking one."""
    r, lac_uid, nyj_uid = mike_williams_reg
    recs = _records([{
        "source_player_id": "1", "display_name": "Mike Williams",
        "merge_name": "mikewilliams", "position": "WR", "team_abbr": "SEA",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None


def test_exact_match_single_candidate_no_team_still_resolves(cfg):
    """Regression guard against over-escalation: when exactly one registry
    entry exists for (merge_name, position), a record with NO team must
    still resolve via exact -- most sources/most weeks carry a team, but
    this must not become a hard requirement for the common single-candidate
    case."""
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Marquise Brown", merge_name="marquisebrown",
        position="WR", team_abbr="KC",
    )
    recs = _records([{
        "source_player_id": "1", "display_name": "Marquise Brown",
        "merge_name": "marquisebrown", "position": "WR", "team_abbr": "",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "exact"
    assert d.chosen_uid == uid


def test_exact_match_single_candidate_stale_team_still_resolves(cfg):
    """Regression guard: a stale/different team on the source record must not
    block an otherwise unambiguous single-candidate match -- teams legitimately
    change mid-season (e.g. a trade) and the registry's team_abbr is not
    re-verified here."""
    r = Registry.load(cfg)
    uid = r.get_or_assign(
        kind="PLAYER", display_name="Marquise Brown", merge_name="marquisebrown",
        position="WR", team_abbr="KC",
    )
    recs = _records([{
        "source_player_id": "1", "display_name": "Marquise Brown",
        "merge_name": "marquisebrown", "position": "WR", "team_abbr": "ARI",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "resolved"
    assert d.method == "exact"
    assert d.chosen_uid == uid


def test_manual_override_beats_ambiguous_team_case(mike_williams_reg):
    """Tier precedence: a manual override must still win even when the
    underlying record would otherwise escalate to ambiguous at the exact tier."""
    r, lac_uid, nyj_uid = mike_williams_reg
    recs = _records([{
        "source_player_id": "1", "display_name": "Mike Williams",
        "merge_name": "mikewilliams", "position": "WR", "team_abbr": "",
    }])
    overrides = {("espn", "1"): lac_uid}
    d = resolve.resolve_source(r, recs, source="espn", overrides=overrides, aliases={})[0]
    assert d.method == "manual"
    assert d.chosen_uid == lac_uid


def test_seed_match_beats_ambiguous_team_case(mike_williams_reg):
    """Tier precedence: a seed crosswalk hit must still win even when the
    underlying record would otherwise escalate to ambiguous at the exact tier."""
    r, lac_uid, nyj_uid = mike_williams_reg
    r.by_uid[nyj_uid].mfl_id = "50001"
    seeds = pl.DataFrame({"mfl_id": ["50001"], "yahoo_id": ["123456"], "sleeper_id": [None],
                          "espn_id": [None], "fantasypros_id": [None]})
    seed_index = resolve.build_seed_index(r, {"seed_dynastyprocess": seeds})

    recs = _records([{
        "source_player_id": "123456", "display_name": "Mike Williams",
        "merge_name": "mikewilliams", "position": "WR", "team_abbr": "",
    }])
    d = resolve.resolve_source(
        r, recs, source="yahoo", overrides={}, aliases={}, seed_index=seed_index
    )[0]
    assert d.method == "seed_dynastyprocess"
    assert d.chosen_uid == nyj_uid


def test_all_32_dsts_still_resolve_via_dst_after_exact_tier_fix(fixtures_dir, cfg):
    """Guards the DST tier (position == 'DST' bypasses matching entirely)
    against any regression from the exact-tier team-keying change, for both
    Sleeper and ESPN fixtures."""
    r = Registry.load(cfg)
    seed_dst_entries(r)

    sleeper_payload = json.loads(
        (fixtures_dir / "sleeper_players.json").read_text(encoding="utf-8")
    )
    sleeper_records = sleeper_source.to_records(sleeper_payload)
    sleeper_dst = sleeper_records.filter(pl.col("position") == "DST")
    sleeper_decisions = resolve.resolve_source(
        r, sleeper_dst, source="sleeper", overrides={}, aliases={}
    )
    assert len(sleeper_decisions) == 32
    assert all(d.method == "dst" and d.outcome == "resolved" for d in sleeper_decisions)

    espn_payload = json.loads((fixtures_dir / "espn_players.json").read_text(encoding="utf-8"))
    pro_teams = json.loads((fixtures_dir / "espn_pro_teams.json").read_text(encoding="utf-8"))
    espn_records = espn_source.to_records(espn_payload, pro_teams)
    espn_dst = espn_records.filter(pl.col("position") == "DST")
    espn_decisions = resolve.resolve_source(r, espn_dst, source="espn", overrides={}, aliases={})
    assert len(espn_decisions) == 32
    assert all(d.method == "dst" and d.outcome == "resolved" for d in espn_decisions)


def test_write_resolution_log_persists_decisions(cfg):
    from ffdraft.data.db import apply_schema, connect

    con = connect(cfg)
    apply_schema(con)
    decisions = [
        resolve.Decision(
            source="yahoo", source_player_id="1", source_name="Josh Allen",
            chosen_uid="p00001", method="exact", confidence=0.90,
            runner_up_uid=None, runner_up_score=None, outcome="resolved",
        ),
        resolve.Decision(
            source="espn", source_player_id="9", source_name="Mystery Person",
            chosen_uid=None, method="fuzzy", confidence=0.5,
            runner_up_uid="p00002", runner_up_score=91.0, outcome="ambiguous",
        ),
    ]
    resolve.write_resolution_log(con, "run-1", decisions)
    rows = con.execute(
        "SELECT source, source_player_id, chosen_uid, method, outcome, "
        "runner_up_uid, runner_up_score FROM resolution_log ORDER BY source_player_id"
    ).fetchall()
    con.close()
    assert len(rows) == 2
    assert rows[0] == ("yahoo", "1", "p00001", "exact", "resolved", None, None)
    assert rows[1] == ("espn", "9", None, "fuzzy", "ambiguous", "p00002", 91.0)


def test_exact_match_team_matching_multiple_candidates_is_ambiguous(cfg):
    """Team can match more than one candidate, and that must still fail closed.

    Registry identity keys a PLAYER on (merge_name, position, birthdate) -- team is
    deliberately NOT part of it, since players change teams. So two distinct players
    can legitimately share merge_name + position + team_abbr while differing on
    birthdate, leaving team unable to discriminate. Nothing covered this case.
    """
    r = Registry.load(cfg)
    first = r.get_or_assign(
        kind="PLAYER", display_name="Mike Williams", position="WR",
        team_abbr="NYJ", birthdate=date(1994, 10, 4),
    )
    second = r.get_or_assign(
        kind="PLAYER", display_name="Mike Williams", position="WR",
        team_abbr="NYJ", birthdate=date(1984, 8, 10),
    )
    assert first != second

    recs = _records([{
        "source_player_id": "1", "display_name": "Mike Williams",
        "merge_name": "mikewilliams", "position": "WR", "team_abbr": "NYJ",
    }])
    d = resolve.resolve_source(r, recs, source="espn", overrides={}, aliases={})[0]
    assert d.outcome == "ambiguous"
    assert d.chosen_uid is None
    assert d.runner_up_uid in {first, second}
