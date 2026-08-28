"""CSV cheat-sheet export -- the Phase 1 deliverable a human actually drafts from.

Every assertion here defends a property that, if broken, produces a file that
still LOOKS right. A cheat sheet is read under time pressure at a draft table;
a mis-ordered board, a silently dropped declaration, or a name split across two
columns is not caught by the reader, it is acted on.

Four properties are pinned:

1. Ranked by points descending -- rank 1 is the best player, not an arbitrary
   dict-iteration order.
2. EVERY row declares that milestone bonuses are unmodeled (spec section 1) and
   that DST points-allowed is unprojected. A per-file header comment would be
   lost the moment the CSV is opened in a spreadsheet and sorted; a per-row
   column cannot be.
3. `source_count` is exported so a one-source player is visibly thinner than a
   three-source consensus (spec section 4).
4. Names containing commas ("Smith, Jr.") survive the round trip. This is
   asserted with `csv.reader`, never by splitting on commas -- a manual
   `",".join(...)` implementation passes a split-based test and corrupts the
   real file, which is the entire trap this test exists to catch.

NO NETWORK. Rules come from the repo's `league.toml`; `projection_ensemble`
rows are inserted directly into an isolated DuckDB, and display names come
from a registry written into the isolated Config's registry dir.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone

import pytest

from ffdraft.data import db
from ffdraft.identity.registry import Registry, RegistryEntry
from ffdraft.scoring import export, rules


@pytest.fixture
def r():
    return rules.load_rules("league.toml")


@pytest.fixture
def con(cfg):
    """A schema-applied connection to the isolated Config's DB.

    Module-local rather than shared: tests/conftest.py has no `con` fixture,
    and test_ensemble.py / test_scoring_engine.py each do exactly this. This
    file must not invent a shared one.
    """
    c = db.connect(cfg)
    db.apply_schema(c)
    return c


SEASON = 2026
AS_OF = datetime(2026, 8, 23, tzinfo=timezone.utc)


def _insert(
    con,
    player_uid: str,
    stat: str,
    mean: float,
    stddev: float | None,
    source_count: int,
) -> None:
    """Insert one ensembled stat row. Explicit per test -- no shared seeding
    helper that would hide which rows an assertion actually depends on."""
    con.execute(
        "INSERT INTO projection_ensemble"
        " (player_uid, season, as_of, stat, mean, stddev, source_count)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [player_uid, SEASON, AS_OF, stat, mean, stddev, source_count],
    )


def _seed_registry(cfg, entries: list[RegistryEntry]) -> None:
    """Write a registry the export can read display names from.

    Uses the public save/load surface only. The registry is append-only and
    read-only to the export path -- nothing here calls get_or_assign.
    """
    Registry(entries).save(cfg)


def _read(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def test_unpriced_players_fall_back_to_a_deterministic_order(cfg, con, r, tmp_path):
    """`rank` is VOR order, but VOR can be absent for EVERY player.

    None of these three has a `player_value` row, so every `_vor` is null and
    the sort falls through to `player_uid` -- which exists precisely so the
    order stays TOTAL and a re-export is byte-identical rather than depending
    on frame order. Renamed from `..._is_ranked_by_points_descending`: after
    the 2026-08-27 ruling that name asserted the opposite of the shipped
    behaviour, and the test only passed because a fixture with no priced rows
    cannot tell the two orderings apart. The VOR ordering itself is pinned by
    `test_the_rank_column_orders_by_vor_not_points`, whose fixture makes
    points and VOR disagree.
    """
    # rec = 1.0 in this league, so receptions alone order these three.
    _insert(con, "p00002", "rec", 50.0, 5.0, 3)
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00003", "rec", 10.0, 5.0, 3)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Best Player", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Middle Player", position="WR", team_abbr="SF"),
            RegistryEntry("p00003", "PLAYER", "Worst Player", position="WR", team_abbr="NYJ"),
        ],
    )

    out = tmp_path / "board.csv"
    written = export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg, strategy="adp_cutoff"
    )

    assert written == 3
    rows = _read(out)
    header = rows[0]
    body = rows[1:]

    assert header[0] == "rank"
    uid_i = header.index("player_uid")
    points_i = header.index("points")

    # Every _vor is null, so the order is the player_uid tiebreak -- which
    # here coincides with points order, since the fixture numbers the uids in
    # descending-points order.
    assert [row[uid_i] for row in body] == ["p00001", "p00002", "p00003"]
    assert [row[0] for row in body] == ["1", "2", "3"]

    # The valuation columns are blank for all three: absent, not 0.0.
    vor_i = header.index("vor")
    assert [row[vor_i] for row in body] == ["", "", ""]

    # `points` is still exported and still correct, it just is not the sort key.
    points = [float(row[points_i]) for row in body]
    assert points[0] == pytest.approx(100.0)


def test_every_row_declares_the_milestone_bonus_provenance(cfg, con, r, tmp_path):
    """Spec section 1: the omission must be visible on the artifact a human
    drafts from, not only in documentation."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "rush_yds", 900.0, 40.0, 2)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "A Receiver", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "A Runner", position="RB", team_abbr="SF"),
        ],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert "milestone_bonuses_excluded" in header
    decl_i = header.index("milestone_bonuses_excluded")

    assert body, "no rows written -- the declaration cannot be checked"
    for row in body:
        # Not merely present: it must affirmatively declare the PROVENANCE on
        # every row. A blank here would read as "bonuses are excluded". The
        # value is self-describing text rather than a bare boolean because a
        # bare TRUE/FALSE under a header named `..._excluded` is genuinely
        # ambiguous to someone scanning a spreadsheet -- true that they are
        # excluded, or true that they are included?
        #
        # Phase 2 MODELS these bonuses (board.build folds milestone_points into
        # points), so the declaration now says FALSE-they-are-included, or n/a
        # for a player carrying no priced row. It must never read "not
        # modeled": that is Phase 1's claim, and acting on it double-counts.
        value = row[decl_i].strip()
        assert "not modeled" not in value.lower(), row
        assert value.lower().startswith(("false", "n/a")), row

    # The DST points-allowed omission must be declared too: no source projects
    # def_pa, and this league scores that tier 10/7/3/1/0/-1/-3, so every DST
    # on this board is systematically underrated.
    assert "dst_points_allowed_unprojected" in header
    dst_i = header.index("dst_points_allowed_unprojected")
    for row in body:
        assert row[dst_i].strip() != ""


def test_every_kicker_row_declares_the_under_40_fg_gap(cfg, con, r, tmp_path):
    """No source splits FG makes under 40 yards into fg_0_19/20_29/30_39, so
    those tiers are left null rather than invented -- and under-40 makes are
    a kicker's most common scoring play in this league. A human must be able
    to learn, from the CSV alone, why a kicker looks weak or is missing
    entirely from the board."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "fgm_40_49", 10.0, 1.0, 2)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "A Receiver", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "A Kicker", position="K", team_abbr="SF"),
        ],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert "fg_under_40_unprojected" in header
    fg_i = header.index("fg_under_40_unprojected")
    uid_i = header.index("player_uid")

    by_uid = {row[uid_i]: row for row in body}
    k_value = by_uid["p00002"][fg_i].strip()
    assert k_value.lower().startswith("true"), k_value
    assert "under-40" in k_value.lower() or "under 40" in k_value.lower(), k_value
    assert "underrated" in k_value.lower(), k_value
    assert "absent" in k_value.lower() or "missing" in k_value.lower(), k_value


def test_non_kicker_rows_declare_fg_gap_not_applicable(cfg, con, r, tmp_path):
    """Mirrors the DST convention: a column that only applies to one position
    must say so on rows it does not apply to, not just leave them blank."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "A Receiver", position="WR", team_abbr="KC"),
        ],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    fg_i = header.index("fg_under_40_unprojected")
    assert body[0][fg_i].strip() == "n/a (not a K)"


def test_source_count_is_exported_so_thin_projections_are_visible(cfg, con, r, tmp_path):
    """A one-source player must not look identical to a three-source consensus."""
    # Same points for both, so ONLY source_count distinguishes them.
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "rec", 100.0, None, 1)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Consensus Guy", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Lone Source Guy", position="WR", team_abbr="SF"),
        ],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    uid_i = header.index("player_uid")
    sc_i = header.index("source_count")
    sd_i = header.index("stddev_points")

    by_uid = {row[uid_i]: row for row in body}
    assert by_uid["p00001"][sc_i] == "3"
    assert by_uid["p00002"][sc_i] == "1"

    # And the one-source player carries NO dispersion. Null is not zero: a
    # single observation has no sample stddev, and writing 0.0 would falsely
    # claim perfect certainty about the thinnest projection on the board.
    assert by_uid["p00002"][sd_i] == ""
    assert by_uid["p00001"][sd_i] != ""


def test_names_with_commas_survive_the_csv_round_trip(cfg, con, r, tmp_path):
    """Suffix-comma names ("Smith, Jr.") split a naive row into extra fields --
    the same trap identity/review.py's override lines already guard against."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _seed_registry(
        cfg,
        [
            RegistryEntry(
                "p00001", "PLAYER", "Smith, Jr.", position="WR", team_abbr="KC"
            ),
        ],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert len(body) == 1

    # Parsed with csv.reader, NOT by splitting on commas -- that is the whole
    # point. A manual ",".join() implementation yields one extra field here.
    row = body[0]
    assert len(row) == len(header)
    assert row[header.index("display_name")] == "Smith, Jr."


# ---------------------------------------------------------------------------
# Task 16: the valuation columns.
#
# Phase 2 produced VOR, tiers, uncertainty and a risk-adjusted value, and the
# cheat sheet is where a human meets them. Two things must be true on the
# artifact and cannot be checked anywhere else:
#
#   - the valuation number a row shows is the one `player_value` holds for the
#     strategy the row NAMES. A board that silently mixes strategies, or
#     labels an `adp_cutoff` VOR as `worst_starter`, looks entirely correct.
#   - return-yardage points are MODELED, never projected (spec 5.3). A drafter
#     who reads them as projected believes a source stands behind a number no
#     source ever emitted.
# ---------------------------------------------------------------------------


def _insert_value(
    con,
    player_uid: str,
    *,
    strategy: str,
    vor: float | None,
    tier: int | None,
    uncertainty: float | None,
    adjusted_vor: float | None,
    points: float = 0.0,
    dispersion: float | None = None,
    milestone_points: float = 0.0,
    ret_yds_points: float = 0.0,
) -> None:
    """Insert one `player_value` row for the export to read back.

    Written explicitly per test rather than through a shared seeder so each
    assertion's dependencies are visible in the test that makes it.
    """
    con.execute(
        "INSERT INTO player_value (player_uid, season, as_of, baseline_strategy,"
        " points, milestone_points, ret_yds_points, vor, dispersion,"
        " adjusted_vor, tier, uncertainty, source_count)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 3)",
        [
            player_uid, SEASON, AS_OF, strategy, points, milestone_points,
            ret_yds_points, vor, dispersion, adjusted_vor, tier, uncertainty,
        ],
    )


def test_cheat_sheet_carries_the_valuation_columns(cfg, con, r, tmp_path):
    """VOR, tier, uncertainty, adjusted_vor and the strategy that produced
    them are on the artifact, joined per-player from `player_value`."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "rec", 50.0, 5.0, 3)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Best Player", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Next Player", position="WR", team_abbr="SF"),
        ],
    )
    _insert_value(
        con, "p00001", strategy="adp_cutoff", vor=42.5, tier=1,
        uncertainty=0.25, adjusted_vor=42.5,
    )
    _insert_value(
        con, "p00002", strategy="adp_cutoff", vor=-7.25, tier=3,
        uncertainty=0.75, adjusted_vor=-7.25,
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    for column in ("vor", "tier", "uncertainty", "adjusted_vor", "baseline_strategy"):
        assert column in header, f"{column} missing from {header}"

    uid_i = header.index("player_uid")
    by_uid = {row[uid_i]: row for row in body}

    best = by_uid["p00001"]
    assert float(best[header.index("vor")]) == pytest.approx(42.5)
    assert best[header.index("tier")] == "1"
    assert float(best[header.index("uncertainty")]) == pytest.approx(0.25)
    assert float(best[header.index("adjusted_vor")]) == pytest.approx(42.5)
    assert best[header.index("baseline_strategy")] == "adp_cutoff"

    # A NEGATIVE vor must survive as a negative number, not be clipped to 0 or
    # blanked. Below replacement level is the single most actionable fact on a
    # cheat sheet -- it means "do not draft this player for this slot".
    nxt = by_uid["p00002"]
    assert float(nxt[header.index("vor")]) == pytest.approx(-7.25)
    assert nxt[header.index("tier")] == "3"


def test_valuation_columns_come_from_the_named_strategy_only(cfg, con, r, tmp_path):
    """`player_value` is keyed by strategy and holds all three at once. The
    export must read the one it was asked for -- a board showing man_games
    numbers under an adp_cutoff label is indistinguishable from a correct one."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _seed_registry(
        cfg,
        [RegistryEntry("p00001", "PLAYER", "Only Player", position="WR", team_abbr="KC")],
    )
    _insert_value(
        con, "p00001", strategy="adp_cutoff", vor=42.5, tier=1,
        uncertainty=0.25, adjusted_vor=42.5,
    )
    _insert_value(
        con, "p00001", strategy="man_games", vor=999.0, tier=8,
        uncertainty=0.99, adjusted_vor=999.0,
    )
    _insert_value(
        con, "p00001", strategy="worst_starter", vor=-999.0, tier=7,
        uncertainty=0.01, adjusted_vor=-999.0,
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="man_games",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert len(body) == 1
    row = body[0]
    assert float(row[header.index("vor")]) == pytest.approx(999.0)
    assert row[header.index("tier")] == "8"
    assert row[header.index("baseline_strategy")] == "man_games"


def test_unvalued_player_carries_blank_valuation_not_zero(cfg, con, r, tmp_path):
    """Null is not zero. A player with no `player_value` row -- or a row whose
    vor could not be computed -- must show BLANK, never 0.0. A 0.0 VOR reads
    as "exactly replacement level", a real and quite different claim from
    "we could not price this player at all"."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "rec", 50.0, 5.0, 3)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Priced", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Unpriced", position="WR", team_abbr="SF"),
        ],
    )
    _insert_value(
        con, "p00001", strategy="adp_cutoff", vor=10.0, tier=1,
        uncertainty=0.5, adjusted_vor=10.0,
    )
    # p00002 deliberately has NO player_value row at all.

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    uid_i = header.index("player_uid")
    by_uid = {row[uid_i]: row for row in body}

    unpriced = by_uid["p00002"]
    assert unpriced[header.index("vor")] == ""
    assert unpriced[header.index("tier")] == ""
    assert unpriced[header.index("uncertainty")] == ""
    assert unpriced[header.index("adjusted_vor")] == ""
    # The strategy label is still named: the row was BUILT under that
    # strategy and simply could not be priced by it. Blanking the label too
    # would lose which strategy failed to price the player.
    assert unpriced[header.index("baseline_strategy")] == "adp_cutoff"


def test_every_row_declares_return_yards_are_modeled_not_projected(cfg, con, r, tmp_path):
    """Spec 5.3 / exit criterion 6. `ret_yds` points come from `returns`' own
    naive prior-season model, not from any projection source. The declaration
    reuses `board.RET_YDS_MODELED` rather than a second spelling of the same
    fact, so the artifact and the board frame cannot disagree."""
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "ret_yds", 400.0, 20.0, 2)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "A Receiver", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "A Returner", position="WR", team_abbr="SF"),
        ],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert "ret_yds_modeled" in header
    decl_i = header.index("ret_yds_modeled")

    assert body, "no rows written -- the declaration cannot be checked"
    for row in body:
        value = row[decl_i].strip()
        # Affirmative on EVERY row, like the other three declarations: the
        # board's ret_yds points are modeled for everyone, including players
        # whose modeled contribution happens to be zero.
        assert value.lower().startswith("true"), row
        assert "modeled" in value.lower(), row
        assert "not projected" in value.lower(), row


def test_ret_yds_declaration_reuses_the_board_engines_constant(cfg, con, r, tmp_path):
    """The label must BE `board.RET_YDS_MODELED`, not a lookalike string. Two
    independent spellings of "modeled" drift the moment one is edited, and the
    drift is invisible on the artifact."""
    from ffdraft.engine import board as board_engine

    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _seed_registry(
        cfg,
        [RegistryEntry("p00001", "PLAYER", "A Receiver", position="WR", team_abbr="KC")],
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    value = body[0][header.index("ret_yds_modeled")]
    assert board_engine.RET_YDS_MODELED in value, (
        f"declaration {value!r} does not carry"
        f" board.RET_YDS_MODELED ({board_engine.RET_YDS_MODELED!r})"
    )


# --- Two extra discriminating tests ----------------------------------------
# Neither restates an assertion above. The first pins the SHAPE of the file
# against a class of bug the value join newly makes possible; the second pins
# the CLI's refusal to invent a strategy, which is where an unvalidated
# choice would actually enter the artifact in practice.


def test_every_row_has_exactly_as_many_fields_as_the_header(cfg, con, r, tmp_path):
    """The value join reads a 4-tuple per player and unpacks it inline. A
    join that returned a different arity -- or a `.get` default of the wrong
    length -- writes rows of the wrong WIDTH, which silently shifts every
    column after `points` by one. The CSV still parses, still sorts, and
    every declaration still reads as valid text; only the numbers are now
    under the wrong headers.

    Deliberately mixes a priced player, an unpriced player, a DST and a K, so
    every conditional branch that writes a cell is exercised in one file.
    """
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "rec", 60.0, None, 1)
    _insert(con, "p00003", "fgm_40_49", 10.0, 1.0, 2)
    _insert(con, "p00004", "def_sacks", 40.0, 3.0, 2)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Priced WR", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Unpriced WR", position="WR", team_abbr="SF"),
            RegistryEntry("p00003", "PLAYER", "A Kicker", position="K", team_abbr="NYJ"),
            RegistryEntry("p00004", "DST", "A Defense", position="DST", team_abbr="BAL"),
        ],
    )
    _insert_value(
        con, "p00001", strategy="adp_cutoff", vor=10.0, tier=1,
        uncertainty=0.5, adjusted_vor=10.0,
    )
    _insert_value(
        con, "p00004", strategy="adp_cutoff", vor=3.0, tier=2,
        uncertainty=None, adjusted_vor=3.0,
    )

    out = tmp_path / "board.csv"
    written = export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg,
        strategy="adp_cutoff",
    )
    assert written == 4

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert header == list(export.COLUMNS), (
        "the written header drifted from the declared COLUMNS tuple"
    )
    assert len(body) == 4
    for row in body:
        assert len(row) == len(header), (
            f"row has {len(row)} fields against a {len(header)}-field header:"
            f" every column after the shift is now mislabelled -- {row}"
        )


def test_board_export_refuses_to_invent_a_strategy(cfg, tmp_path):
    """Spec 6.1 at the surface a human actually uses. `player_value` holds
    three strategies at once for the same snapshot; if the CLI picked one
    itself, an unvalidated replacement level would become the numbers on the
    artifact with nothing in the invocation recording the choice."""
    from typer.testing import CliRunner

    from ffdraft.cli import app

    result = CliRunner().invoke(app, ["board", "export", "--out", str(tmp_path / "b.csv")])

    assert result.exit_code != 0, (
        "board export accepted a missing --strategy and chose one itself"
    )
    assert not (tmp_path / "b.csv").exists(), (
        "a CSV was written despite no strategy having been chosen"
    )


def test_the_rank_column_orders_by_vor_not_points(cfg, con, r, tmp_path):
    """EXIT CRITERION 5 LIVES OR DIES ON THIS ORDERING (DEFERRED 9.7).

    Ranking by points is the Phase 1 board. Measured on the real 2026 board it
    puts 10 QBs in the top 20 and 19 DSTs in the top 180, and the
    expert-consensus correlation does not improve at all -- because that
    ordering IS Phase 1's. Ranked by VOR the same board holds 0 QBs in the top
    20 and correlates better overall. Carrying `vor` as a column while ranking
    on `points` ships the corrected board only to a drafter who thinks to
    re-sort it themselves.

    The fixture is the real distortion in miniature: a QB who outscores every
    RB on raw points while being worth far less above replacement, because one
    QB slot makes elite QBs abundant. Points order would put him first; VOR
    order puts him last. A test whose fixture agreed on both orderings could
    not tell the two apart.
    """
    _insert(con, "p00001", "pass_yds", 5000.0, 100.0, 3)   # QB, most points
    _insert(con, "p00002", "rush_yds", 1500.0, 100.0, 3)   # RB
    _insert(con, "p00003", "rush_yds", 1400.0, 100.0, 3)   # RB
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Elite QB", position="QB", team_abbr="BUF"),
            RegistryEntry("p00002", "PLAYER", "Good RB", position="RB", team_abbr="DET"),
            RegistryEntry("p00003", "PLAYER", "Next RB", position="RB", team_abbr="ATL"),
        ],
    )
    # VOR ordering is the REVERSE of the points ordering.
    # `points` must be set on the priced row: the export reports the
    # VALUATION's points, so a fixture leaving it at 0.0 would print 0.00 for
    # everyone and the discriminating check below could not fire.
    _insert_value(con, "p00001", strategy="adp_cutoff", vor=10.0, tier=3,
                  uncertainty=0.5, adjusted_vor=10.0, points=400.0)
    _insert_value(con, "p00002", strategy="adp_cutoff", vor=300.0, tier=1,
                  uncertainty=0.5, adjusted_vor=300.0, points=350.0)
    _insert_value(con, "p00003", strategy="adp_cutoff", vor=250.0, tier=1,
                  uncertainty=0.5, adjusted_vor=250.0, points=340.0)

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg, strategy="adp_cutoff"
    )

    rows = _read(out)
    header, body = rows[0], rows[1:]
    uid_i = header.index("player_uid")
    vor_i = header.index("vor")
    points_i = header.index("points")

    # Ranked by VOR descending, so the QB is LAST despite leading on points.
    assert [row[uid_i] for row in body] == ["p00002", "p00003", "p00001"]
    assert [row[0] for row in body] == ["1", "2", "3"]

    vors = [float(row[vor_i]) for row in body]
    assert vors == sorted(vors, reverse=True), "rank must be VOR order"

    # And the fixture genuinely discriminates: points are NOT descending.
    pts = [float(row[points_i]) for row in body]
    assert pts != sorted(pts, reverse=True), (
        "fixture is vacuous -- points and VOR agree, so this test could not"
        " tell the two orderings apart"
    )


def test_points_column_reconciles_with_the_vor_beside_it(cfg, con, r, tmp_path):
    """THE ARTIFACT MUST NOT REFUTE ITSELF.

    `board.build` computes points = base + milestone_points + ret_yds_points
    and derives `vor`, `tier` and the RANKING from that total. The export used
    to re-read `points` from `engine.score_board` -- the BASE-ONLY figure --
    while reading `vor` from `player_value`, so the two columns on one row came
    from different quantities. Measured on the shipped board.csv: 174 of 180
    rows disagreed, worst by 100.16 points, and the WR "implied baseline"
    (points - vor, which must be ONE constant per position) took 72 distinct
    values.

    That is worse than a wrong rank. A drafter who sanity-checks "why is a
    73-point WR ranked above players with 150?" concludes the ranking is broken
    when it is the printed `points` that is wrong -- and the players affected
    are exactly the return specialists, whose entire case for being drafted is
    the contribution that went missing.

    The invariant is checkable on the artifact itself: within a position,
    points - vor is the replacement level and must not vary.
    """
    _insert(con, "p00001", "rec", 100.0, 5.0, 3)
    _insert(con, "p00002", "rec", 40.0, 5.0, 3)
    _seed_registry(
        cfg,
        [
            RegistryEntry("p00001", "PLAYER", "Star WR", position="WR", team_abbr="LAR"),
            RegistryEntry("p00002", "PLAYER", "Return WR", position="WR", team_abbr="DAL"),
        ],
    )
    # Both sit on a WR replacement level of 30.0. The second player's value is
    # almost entirely return yardage -- base 40.0, total 140.0 -- which is the
    # real shape of the bug.
    _insert_value(
        con, "p00001", strategy="adp_cutoff", vor=70.0, tier=1,
        uncertainty=0.2, adjusted_vor=70.0, points=100.0,
    )
    _insert_value(
        con, "p00002", strategy="adp_cutoff", vor=110.0, tier=1,
        uncertainty=0.2, adjusted_vor=110.0, points=140.0,
        ret_yds_points=100.0,
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg, strategy="adp_cutoff"
    )
    rows = _read(out)
    header, body = rows[0], rows[1:]
    uid_i, pts_i, vor_i = (
        header.index("player_uid"), header.index("points"), header.index("vor")
    )
    by_uid = {row[uid_i]: row for row in body}

    # The exported points must be the TOTAL the valuation used, not the base.
    assert float(by_uid["p00002"][pts_i]) == pytest.approx(140.0)
    assert float(by_uid["p00001"][pts_i]) == pytest.approx(100.0)

    # And the artifact reconciles: one implied baseline for the position.
    implied = {
        uid: float(row[pts_i]) - float(row[vor_i]) for uid, row in by_uid.items()
    }
    assert implied["p00001"] == pytest.approx(implied["p00002"]), (
        f"points - vor must be one constant per position, got {implied}"
    )


def test_milestone_declaration_tells_the_truth_now_that_they_are_modeled(
    cfg, con, r, tmp_path
):
    """Phase 2 BUILT the milestone model; the declaration still said it had not.

    `board.build` calls `milestone.apply` and folds the result into `points`
    -- measured, 268 of 703 players on the live board carry a non-zero
    `milestone_points`, up to 24.05. The export nonetheless emitted
    "TRUE: per-game yardage milestone bonuses not modeled" on every row, which
    is Phase 1's declaration left behind.

    A drafter reading it hand-adjusts RB/WR upward for bonuses ALREADY in the
    number, double-counting exactly the players the declaration names. A false
    declaration is worse than none: it is acted upon.
    """
    _insert(con, "p00001", "rush_yds", 1200.0, 50.0, 3)
    _seed_registry(
        cfg,
        [RegistryEntry("p00001", "PLAYER", "Volume RB", position="RB", team_abbr="DET")],
    )
    _insert_value(
        con, "p00001", strategy="adp_cutoff", vor=90.0, tier=1,
        uncertainty=0.2, adjusted_vor=90.0, points=140.0,
        milestone_points=20.0,
    )

    out = tmp_path / "board.csv"
    export.write_cheat_sheet(
        con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg, strategy="adp_cutoff"
    )
    rows = _read(out)
    header, body = rows[0], rows[1:]
    decl = body[0][header.index("milestone_bonuses_excluded")]

    assert "not modeled" not in decl.lower(), (
        f"milestone bonuses ARE modeled in Phase 2; declaration still reads {decl!r}"
    )
    # It must say they are INCLUDED, and name the amount on this row.
    assert "20.00" in decl, f"declaration should carry the row's bonus, got {decl!r}"
