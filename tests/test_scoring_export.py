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


def test_cheat_sheet_is_ranked_by_points_descending(cfg, con, r, tmp_path):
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
    written = export.write_cheat_sheet(con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg)

    assert written == 3
    rows = _read(out)
    header = rows[0]
    body = rows[1:]

    assert header[0] == "rank"
    uid_i = header.index("player_uid")
    points_i = header.index("points")

    assert [row[uid_i] for row in body] == ["p00001", "p00002", "p00003"]
    assert [row[0] for row in body] == ["1", "2", "3"]

    points = [float(row[points_i]) for row in body]
    assert points == sorted(points, reverse=True)
    assert points[0] == pytest.approx(100.0)


def test_every_row_declares_that_milestone_bonuses_are_excluded(cfg, con, r, tmp_path):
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
    export.write_cheat_sheet(con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg)

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert "milestone_bonuses_excluded" in header
    decl_i = header.index("milestone_bonuses_excluded")

    assert body, "no rows written -- the declaration cannot be checked"
    for row in body:
        # Not merely present: it must affirmatively declare the exclusion on
        # every row. A blank here would read as "bonuses ARE modeled". The
        # value is self-describing text rather than a bare "TRUE" because a
        # bare boolean under this header is genuinely ambiguous to someone
        # scanning a spreadsheet -- true that they are excluded, or true that
        # they are included?
        value = row[decl_i].strip()
        assert value.lower().startswith("true"), row
        assert "not modeled" in value.lower(), row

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
    export.write_cheat_sheet(con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg)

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
    export.write_cheat_sheet(con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg)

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
    export.write_cheat_sheet(con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg)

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
    export.write_cheat_sheet(con, r, out, season=SEASON, as_of=AS_OF, cfg=cfg)

    rows = _read(out)
    header, body = rows[0], rows[1:]
    assert len(body) == 1

    # Parsed with csv.reader, NOT by splitting on commas -- that is the whole
    # point. A manual ",".join() implementation yields one extra field here.
    row = body[0]
    assert len(row) == len(header)
    assert row[header.index("display_name")] == "Smith, Jr."
