from datetime import date, datetime, timezone

import pytest

from ffdraft.identity.registry import Registry, seed_dst_entries


def test_first_uid_is_p00001(cfg):
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    assert uid == "p00001"


def test_uids_increment(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    b = reg.get_or_assign(kind="PLAYER", display_name="Ja'Marr Chase", gsis_id="00-0036900")
    assert (a, b) == ("p00001", "p00002")


def test_same_gsis_id_returns_same_uid(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    b = reg.get_or_assign(kind="PLAYER", display_name="Joshua Allen", gsis_id="00-0034857")
    assert a == b
    assert len(reg.entries) == 1


def test_falls_back_to_name_position_birthdate(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(
        kind="PLAYER", display_name="Rookie Guy", merge_name="rookieguy",
        position="WR", birthdate=date(2004, 1, 1),
    )
    b = reg.get_or_assign(
        kind="PLAYER", display_name="Rookie Guy", merge_name="rookieguy",
        position="WR", birthdate=date(2004, 1, 1),
    )
    assert a == b


def test_same_name_different_position_gets_different_uid(cfg):
    """Josh Allen QB BUF and Josh Allen LB JAX are different people."""
    reg = Registry.load(cfg)
    qb = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="QB", team_abbr="BUF",
    )
    lb = reg.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", merge_name="joshallen",
        position="LB", team_abbr="JAX",
    )
    assert qb != lb


def test_dst_natural_key_is_team_abbr(cfg):
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="DST", display_name="New York Giants", team_abbr="NYG")
    b = reg.get_or_assign(kind="DST", display_name="NY Giants", team_abbr="NYG")
    assert a == b


def test_round_trip_through_csv(cfg):
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    reg.save(cfg)

    reloaded = Registry.load(cfg)
    assert reloaded.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857"
    ) == uid
    assert len(reloaded.entries) == 1


def test_assignment_is_idempotent_across_runs(cfg):
    """Resolving twice must produce a byte-identical registry (exit criterion 6)."""
    names = [("Josh Allen", "00-0034857"), ("Ja'Marr Chase", "00-0036900")]

    reg = Registry.load(cfg)
    for name, gsis in names:
        reg.get_or_assign(kind="PLAYER", display_name=name, gsis_id=gsis)
    reg.save(cfg)
    first = (cfg.registry_dir / "player_registry.csv").read_bytes()

    reg2 = Registry.load(cfg)
    for name, gsis in names:
        reg2.get_or_assign(kind="PLAYER", display_name=name, gsis_id=gsis)
    reg2.save(cfg)
    second = (cfg.registry_dir / "player_registry.csv").read_bytes()

    assert first == second


def test_seed_dst_entries_creates_all_32(cfg):
    reg = Registry.load(cfg)
    seed_dst_entries(reg, now=datetime(2026, 8, 18, tzinfo=timezone.utc))
    assert sum(1 for e in reg.entries if e.kind == "DST") == 32


def test_seed_dst_entries_is_idempotent(cfg):
    reg = Registry.load(cfg)
    seed_dst_entries(reg)
    seed_dst_entries(reg)
    assert sum(1 for e in reg.entries if e.kind == "DST") == 32


def test_uid_never_reused_after_row_removed_from_persisted_csv(cfg):
    """A retired/removed row must not free up its uid for reuse.

    Registry.load(cfg)/save(cfg) are the only supported entry points, so this
    exercises the invariant the way a real run would hit it: assign three
    uids, persist, then simulate an out-of-band edit that drops a row from
    the CSV (e.g. manual cleanup) before the next load. The next assignment
    must still come after the highest uid ever handed out, not fill the gap.
    """
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="PLAYER", display_name="A", gsis_id="1")
    b = reg.get_or_assign(kind="PLAYER", display_name="B", gsis_id="2")
    c = reg.get_or_assign(kind="PLAYER", display_name="C", gsis_id="3")
    assert (a, b, c) == ("p00001", "p00002", "p00003")
    reg.save(cfg)

    path = cfg.registry_dir / "player_registry.csv"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    lines = [line for line in lines if not line.startswith("p00003,")]
    path.write_text("".join(lines), encoding="utf-8")

    reg2 = Registry.load(cfg)
    assert [e.player_uid for e in reg2.entries] == ["p00001", "p00002"]
    d = reg2.get_or_assign(kind="PLAYER", display_name="D", gsis_id="4")
    assert d == "p00004"


def test_dst_without_team_abbr_raises(cfg):
    """A DST with no usable team_abbr must never be allowed to form the
    degenerate ('dst', '') key -- that's how two different teams' defenses
    silently merge into one identity."""
    reg = Registry.load(cfg)
    with pytest.raises(ValueError):
        reg.get_or_assign(kind="DST", display_name="Chicago Bears")


def test_dst_without_team_abbr_never_merges_across_calls(cfg):
    reg = Registry.load(cfg)
    with pytest.raises(ValueError):
        reg.get_or_assign(kind="DST", display_name="Chicago Bears")
    with pytest.raises(ValueError):
        reg.get_or_assign(kind="DST", display_name="Green Bay Packers")
    assert len(reg.entries) == 0


@pytest.mark.parametrize("bad_team_abbr", ["", "   "])
def test_dst_with_blank_team_abbr_raises(cfg, bad_team_abbr):
    reg = Registry.load(cfg)
    with pytest.raises(ValueError):
        reg.get_or_assign(kind="DST", display_name="Chicago Bears", team_abbr=bad_team_abbr)


@pytest.mark.parametrize("bad_kind", ["player", "Player", "dst", "COACH"])
def test_invalid_kind_raises(cfg, bad_kind):
    reg = Registry.load(cfg)
    with pytest.raises(ValueError):
        reg.get_or_assign(kind=bad_kind, display_name="Someone", team_abbr="CHI")


def test_corrupt_sidecar_falls_back_to_csv_max_and_warns(cfg):
    hwm_path = cfg.registry_dir / ".player_registry_next_uid"
    hwm_path.write_text("garbage", encoding="utf-8")

    with pytest.warns(UserWarning):
        reg = Registry.load(cfg)

    uid = reg.get_or_assign(kind="PLAYER", display_name="New Guy", gsis_id="99")
    # Must still never reuse a uid already present in the seeded CSV fixture.
    existing_uids = {e.player_uid for e in reg.entries if e.player_uid != uid}
    assert uid not in existing_uids


def test_empty_sidecar_still_loads_correctly(cfg):
    hwm_path = cfg.registry_dir / ".player_registry_next_uid"
    hwm_path.write_text("", encoding="utf-8")

    reg = Registry.load(cfg)
    uid = reg.get_or_assign(kind="PLAYER", display_name="Someone New", gsis_id="12345")
    assert uid.startswith("p")


def test_valid_player_and_dst_still_idempotent(cfg):
    """Proof the new validation doesn't break the happy path."""
    reg = Registry.load(cfg)
    a1 = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    a2 = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    assert a1 == a2

    b1 = reg.get_or_assign(kind="DST", display_name="Chicago Bears", team_abbr="CHI")
    b2 = reg.get_or_assign(kind="DST", display_name="Chicago Bears", team_abbr="CHI")
    assert b1 == b2


# --- Sentinel-row high-water mark (replaces the hidden sidecar file) ---


def test_sentinel_round_trip_not_exposed_as_entry(cfg):
    reg = Registry.load(cfg)
    uid = reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    reg.save(cfg)

    reloaded = Registry.load(cfg)
    assert reloaded.get_or_assign(
        kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857"
    ) == uid
    assert "p00000" not in reloaded.by_uid
    assert "p00000" not in [e.player_uid for e in reloaded.entries]
    assert len(reloaded.entries) == 1


def test_uid_never_reused_after_row_removed_with_sentinel_present(cfg):
    """Same invariant as the sidecar-era test, but the high-water mark now
    lives in the sentinel row rather than a separate dotfile."""
    reg = Registry.load(cfg)
    a = reg.get_or_assign(kind="PLAYER", display_name="A", gsis_id="1")
    b = reg.get_or_assign(kind="PLAYER", display_name="B", gsis_id="2")
    c = reg.get_or_assign(kind="PLAYER", display_name="C", gsis_id="3")
    assert (a, b, c) == ("p00001", "p00002", "p00003")
    reg.save(cfg)

    path = cfg.registry_dir / "player_registry.csv"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    lines = [line for line in lines if not line.startswith("p00003,")]
    path.write_text("".join(lines), encoding="utf-8")

    reg2 = Registry.load(cfg)
    assert [e.player_uid for e in reg2.entries] == ["p00001", "p00002"]
    d = reg2.get_or_assign(kind="PLAYER", display_name="D", gsis_id="4")
    assert d == "p00004"


def test_old_sidecar_migrates_into_sentinel_and_is_deleted(cfg):
    """An old sidecar with a value higher than the CSV max must be honored
    once, then save() must stop writing it and remove it from disk."""
    reg = Registry.load(cfg)
    reg.get_or_assign(kind="PLAYER", display_name="A", gsis_id="1")
    reg.save(cfg)

    hwm_path = cfg.registry_dir / ".player_registry_next_uid"
    hwm_path.write_text("50\n", encoding="utf-8")

    reg2 = Registry.load(cfg)
    assert hwm_path.exists()  # still present pre-save (migration read only)
    next_uid = reg2.get_or_assign(kind="PLAYER", display_name="B", gsis_id="2")
    assert next_uid == "p00051"

    reg2.save(cfg)
    assert not hwm_path.exists(), "save() must delete the legacy sidecar"

    reg3 = Registry.load(cfg)
    next_uid2 = reg3.get_or_assign(kind="PLAYER", display_name="C", gsis_id="3")
    assert next_uid2 == "p00052"


def test_corrupt_sentinel_falls_back_to_csv_max_and_warns(cfg):
    reg = Registry.load(cfg)
    reg.get_or_assign(kind="PLAYER", display_name="A", gsis_id="1")
    reg.save(cfg)

    path = cfg.registry_dir / "player_registry.csv"
    text = path.read_text(encoding="utf-8")
    # Corrupt the sentinel's high-water-mark column directly on disk.
    lines = text.splitlines(keepends=True)
    header = lines[0]
    cols = header.strip().split(",")
    hwm_col = cols.index("display_name")
    corrupted = []
    for line in lines:
        if line.startswith("p00000,"):
            fields_ = line.rstrip("\n").split(",")
            fields_[hwm_col] = "not-a-number"
            corrupted.append(",".join(fields_) + "\n")
        else:
            corrupted.append(line)
    path.write_text("".join(corrupted), encoding="utf-8")

    with pytest.warns(UserWarning):
        reg2 = Registry.load(cfg)

    uid = reg2.get_or_assign(kind="PLAYER", display_name="New Guy", gsis_id="99")
    existing_uids = {e.player_uid for e in reg2.entries if e.player_uid != uid}
    assert uid not in existing_uids
    assert uid == "p00002"


def test_missing_sentinel_hand_written_csv_loads_fine(cfg):
    path = cfg.registry_dir / "player_registry.csv"
    cols = [
        "player_uid", "kind", "display_name", "merge_name", "position",
        "birthdate", "gsis_id", "mfl_id", "team_abbr", "first_seen_at",
    ]
    rows = [
        ["p00001", "PLAYER", "Josh Allen", "joshallen", "QB", "", "00-0034857", "", "", ""],
        ["p00002", "PLAYER", "Ja'Marr Chase", "jamarrchase", "WR", "", "00-0036900", "", "", ""],
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        fh.write(",".join(cols) + "\n")
        for row in rows:
            fh.write(",".join(row) + "\n")

    reg = Registry.load(cfg)
    assert "p00000" not in reg.by_uid
    assert len(reg.entries) == 2
    uid = reg.get_or_assign(kind="PLAYER", display_name="New Guy", gsis_id="99")
    assert uid == "p00003"


def test_sentinel_never_matched_by_natural_key_lookup(cfg):
    reg = Registry.load(cfg)
    reg.get_or_assign(kind="PLAYER", display_name="Josh Allen", gsis_id="00-0034857")
    reg.save(cfg)

    reloaded = Registry.load(cfg)
    # A brand-new player with no overlapping natural key must not resolve
    # to the sentinel row (which would happen if it leaked into the index).
    uid = reloaded.get_or_assign(
        kind="PLAYER", display_name="Someone Else", gsis_id="00-9999999"
    )
    assert uid != "p00000"
    assert uid == "p00002"


def test_seed_dst_entries_still_32_after_save_load_cycle(cfg):
    reg = Registry.load(cfg)
    seed_dst_entries(reg, now=datetime(2026, 8, 18, tzinfo=timezone.utc))
    reg.save(cfg)

    reloaded = Registry.load(cfg)
    assert sum(1 for e in reloaded.entries if e.kind == "DST") == 32
    assert "p00000" not in reloaded.by_uid


def test_cfg_fixture_does_not_inherit_the_repo_player_registry(cfg):
    """A real registry in the working tree must not leak into tests.

    The cfg fixture copies the repo's hand-maintained lookup tables so team and
    alias normalization work under test. It must NOT copy player_registry.csv,
    which is generated state: one `ffdraft identity resolve` run seeded 32 DSTs
    into the working tree and broke 10 unrelated tests, because every test
    inherited those rows. Test isolation cannot depend on the data directory
    being pristine.
    """
    assert not (cfg.registry_dir / "player_registry.csv").exists()
    assert Registry.load(cfg).entries == []


def test_blank_sidecar_warns_same_as_corrupt(cfg):
    """A blank/missing high-water mark must degrade OBSERVABLY, the same way
    a non-numeric one does -- not silently reset to 0. The backstop
    (max(hwm, _max_entry_seq())) already makes both cases safe; this is
    about an operator being able to SEE that the sidecar was empty rather
    than the load silently proceeding as if nothing was ever there.
    """
    hwm_path = cfg.registry_dir / ".player_registry_next_uid"
    hwm_path.write_text("", encoding="utf-8")

    with pytest.warns(UserWarning):
        reg = Registry.load(cfg)

    uid = reg.get_or_assign(kind="PLAYER", display_name="Someone New", gsis_id="12345")
    assert uid.startswith("p")


def test_blank_sentinel_value_warns_same_as_corrupt(cfg):
    """Same consistency requirement as test_blank_sidecar_warns_same_as_corrupt,
    but for the sentinel row's own high-water-mark column (display_name) being
    blank rather than missing/non-numeric."""
    reg = Registry.load(cfg)
    reg.get_or_assign(kind="PLAYER", display_name="A", gsis_id="1")
    reg.save(cfg)

    path = cfg.registry_dir / "player_registry.csv"
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    header = lines[0]
    cols = header.strip().split(",")
    hwm_col = cols.index("display_name")
    blanked = []
    for line in lines:
        if line.startswith("p00000,"):
            fields_ = line.rstrip("\n").split(",")
            fields_[hwm_col] = ""
            blanked.append(",".join(fields_) + "\n")
        else:
            blanked.append(line)
    path.write_text("".join(blanked), encoding="utf-8")

    with pytest.warns(UserWarning):
        reg2 = Registry.load(cfg)

    uid = reg2.get_or_assign(kind="PLAYER", display_name="New Guy", gsis_id="99")
    existing_uids = {e.player_uid for e in reg2.entries if e.player_uid != uid}
    assert uid not in existing_uids
    assert uid == "p00002"
