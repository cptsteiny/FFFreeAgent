import json
import types
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import httpx
import polars as pl
import pytest
import respx
from typer.testing import CliRunner

from ffdraft import cli, pipeline
from ffdraft.cli import app
from ffdraft.data import db

runner = CliRunner()

FIXTURES_DIR = Path(__file__).parent / "fixtures"

#: cli.py:194 derives the espn/fantasypros season as
#: `datetime.now(timezone.utc).year` at call time -- every respx mock for
#: those two sources must key off this SAME expression, not a hardcoded
#: literal year. A literal only stays correct until the next calendar
#: rollover (see test_players_pull_summary_survives_a_year_boundary, which
#: pins this by advancing the clock past it).
_SEASON = datetime.now(timezone.utc).year

#: The repo's real league.toml. Absolute: the autouse `in_tmp_root`
#: fixture chdir's into an isolated temp root, so a relative path here would
#: resolve against that temp dir and not exist.
_REPO_LEAGUE_TOML = Path(__file__).resolve().parents[1] / "league.toml"


@pytest.fixture(autouse=True)
def in_tmp_root(cfg, monkeypatch):
    monkeypatch.chdir(cfg.root)
    return cfg


def test_help_lists_every_command_group():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for group in ("auth", "league", "players", "identity", "data", "doctor"):
        assert group in result.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["auth", "--help"],
        ["league", "--help"],
        ["players", "--help"],
        ["identity", "--help"],
        ["data", "--help"],
    ],
)
def test_help_works_for_every_subapp(args):
    result = runner.invoke(app, args)
    assert result.exit_code == 0


def test_doctor_runs_without_credentials_and_reports_problems():
    # Deviation from the brief's sample test: a missing Yahoo credential is a
    # known-and-accepted state (Tasks 12-15 are blocked on it, docs/DEFERRED.md
    # #1), not a doctor-reported failure -- see the exit-code policy in the
    # report. doctor must still run to completion, name the credential, and
    # exit 0 when nothing else is wrong.
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.stdout
    assert "YAHOO_CLIENT_ID" in result.stdout


def test_doctor_reports_yahoo_not_configured_rather_than_crashing():
    result = runner.invoke(app, ["doctor"])
    assert result.exception is None
    out = result.stdout.lower()
    assert "not configured" in out or "missing" in out


def test_doctor_exits_zero_when_clean(cfg):
    # Satisfy every blocking condition: credentials and league.toml (Yahoo
    # token is deliberately NOT required -- see report). No ADP snapshot is
    # written here, so coverage is NOT-MEASURABLE rather than measured-and-
    # passing -- that not-measurable branch does not fail the run either (see
    # doctor's exit-code policy), which is what actually lets this exit 0.
    # A resolution_log row is seeded anyway so this also proves doctor
    # tolerates non-empty history while still going through the not-measurable
    # path (no ADP snapshot means pipeline.coverage never reads it). Measured,
    # passing (>=98%) coverage is covered separately -- see the coverage-log
    # tests below that write a real ADP snapshot via _write_adp_snapshot_rows.
    import os

    os.environ["YAHOO_CLIENT_ID"] = "id"
    os.environ["YAHOO_CLIENT_SECRET"] = "secret"
    os.environ["YAHOO_LEAGUE_ID"] = "999"
    os.environ["FANTASYPROS_API_KEY"] = "key"
    try:
        cfg.league_toml.write_text("[league]\nname = 'test'\n", encoding="utf-8")

        con = db.connect(cfg)
        db.apply_schema(con)
        con.execute(
            "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
            " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome,"
            " decided_at) VALUES ('r1', 'yahoo', '1', 'A', 'p00001', 'exact', 0.9, NULL,"
            " NULL, 'resolved', now())"
        )
        con.close()

        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == 0, result.stdout
    finally:
        for key in (
            "YAHOO_CLIENT_ID",
            "YAHOO_CLIENT_SECRET",
            "YAHOO_LEAGUE_ID",
            "FANTASYPROS_API_KEY",
        ):
            os.environ.pop(key, None)


def _write_adp_snapshot_rows(cfg, con, rows: list[dict]) -> None:
    """Write a fantasypros 'adp' snapshot directly, bypassing a real pull --
    doctor's coverage wiring only needs a snapshot to exist on disk, not a
    real fetch (NO NETWORK IN ANY TEST)."""
    from datetime import datetime, timezone

    import polars as pl

    from ffdraft.data import snapshot
    from ffdraft.data.sources.fantasypros import ADP_COLUMNS

    schema = {c: (pl.Float64 if c in {"adp", "ecr", "tier"} else pl.Utf8) for c in ADP_COLUMNS}
    df = pl.DataFrame(rows, schema=schema).select(ADP_COLUMNS)
    snapshot.write_snapshot(
        cfg, con, "fantasypros", "adp", df, retention_class="reference",
        now=datetime(2026, 8, 20, 12, 0, tzinfo=timezone.utc),
    )


def _adp_row(fp_id: str, adp: float) -> dict:
    return {
        "fantasypros_id": fp_id, "display_name": f"Player {fp_id}",
        "merge_name": f"player{fp_id}", "position": "WR", "team_abbr": "BUF",
        "adp": adp, "ecr": adp, "tier": 1.0,
    }


def test_doctor_reports_not_measurable_when_no_adp_snapshot_exists(cfg):
    """No `players pull` has run yet -- doctor must say coverage is not
    measurable and must NOT fail the run for it (the user's only fix is
    `ffdraft players pull`, not something doctor itself can validate away)."""
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.stdout
    assert "not measurable" in result.stdout.lower()
    assert "players pull" in result.stdout.lower()


def _seed_two_of_four_resolved(cfg, con) -> None:
    """draft-relevant: fp ids 1 and 2 (1 resolved, 1 unresolved -- 50%
    draft-relevant coverage). Also seeds two IRRELEVANT resolution_log rows
    (both resolved, source='yahoo', outside the n=2 ADP set) that the OLD
    whole-resolution_log coverage_report() would count and the real
    draft-relevant computation must NOT: with the irrelevant rows folded in,
    the naive total is 4 resolved-or-not with 3 resolved = 75%, which is a
    different (and still-passing, still <98%, still non-zero-exit) number
    from the true 50% -- so a test asserting only "non-zero exit" or only
    "the word coverage appears" would pass under either implementation. The
    exact "50.00%" assertion is what actually distinguishes them."""
    _write_adp_snapshot_rows(cfg, con, [_adp_row("1", 1.0), _adp_row("2", 2.0)])
    con.execute(
        "INSERT INTO player_xref (player_uid, source, source_player_id, confidence,"
        " method, first_seen_at, last_seen_at) VALUES ('p00001', 'fantasypros', '1',"
        " 0.9, 'exact', now(), now())"
    )
    con.executemany(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome,"
        " decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())",
        [
            ["r1", "fantasypros", "1", "A", "p00001", "exact", 0.9, None, None, "resolved"],
            ["r1", "fantasypros", "2", "B", None, "fuzzy", 0.0, None, None, "unresolved"],
            # Irrelevant to the n=2 draft-relevant set -- must not affect the
            # reported percentage, unlike the old coverage_report().
            ["r1", "yahoo", "irrelevant-1", "Z", "p00099", "exact", 0.9, None, None, "resolved"],
            ["r1", "yahoo", "irrelevant-2", "Y", "p00098", "exact", 0.9, None, None, "resolved"],
        ],
    )
    con.close()


def test_doctor_exits_nonzero_when_coverage_is_below_98_percent(cfg):
    """Real, measurable coverage below the 98% threshold is a genuine failure
    and must exit non-zero -- this is the whole point of the exit criterion."""
    con = db.connect(cfg)
    db.apply_schema(con)
    _seed_two_of_four_resolved(cfg, con)

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1, result.stdout
    assert "coverage" in result.stdout.lower()
    # True draft-relevant coverage is 1/2 = 50.00% -- proof the number comes
    # from the draft-relevant set, not the whole resolution_log (which would
    # read 3/4 = 75.00% once the two irrelevant 'yahoo' rows are folded in).
    assert "50.00%" in result.stdout
    assert "75.00%" not in result.stdout


def test_doctor_prints_blocking_count_from_real_coverage(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    _seed_two_of_four_resolved(cfg, con)

    result = runner.invoke(app, ["doctor"])
    # The blocking count doctor reports must come from real draft-relevant
    # coverage (1 unresolved draft-relevant player here), not the old
    # full-resolution_log coverage_report() blocking count.
    assert "needing review         1" in result.stdout


def test_auth_status_without_token_is_clear():
    result = runner.invoke(app, ["auth", "status"])
    assert result.exit_code != 0
    assert not isinstance(result.exception, ImportError)
    assert "traceback" not in result.stdout.lower()
    assert "not" in result.stdout.lower() or "missing" in result.stdout.lower()


def test_auth_login_fails_clearly_not_import_error():
    result = runner.invoke(app, ["auth", "login"])
    assert result.exit_code != 0
    assert not isinstance(result.exception, ImportError)
    assert "traceback" not in result.stdout.lower()


def test_league_pull_fails_clearly_not_import_error():
    result = runner.invoke(app, ["league", "pull"])
    assert result.exit_code != 0
    assert not isinstance(result.exception, ImportError)
    assert "traceback" not in result.stdout.lower()


def test_league_show_fails_clearly_not_import_error():
    result = runner.invoke(app, ["league", "show"])
    assert result.exit_code != 0
    # league show fails because league.toml is absent (a real, distinct
    # message), not because Yahoo auth modules are missing -- this command has
    # no Yahoo import at all. Assert only that it fails cleanly.
    assert not isinstance(result.exception, ImportError)


def test_data_purge_reports_zero_when_nothing_expired():
    result = runner.invoke(app, ["data", "purge"])
    assert result.exit_code == 0
    assert "0" in result.stdout


@respx.mock
def test_players_pull_does_not_crash_without_credentials(monkeypatch):
    # Every source is made to fail cleanly (no live network allowed in tests,
    # no FANTASYPROS_API_KEY configured) and that must be reported as a
    # PullResult.error, not raised -- see
    # test_players_pull_reports_a_per_source_summary for the mocked,
    # fully-successful path. nflverse/ffb_ids have no HTTP call to intercept
    # (per the brief) so they're monkeypatched to raise instead.
    # FANTASYPROS_API_KEY must be explicitly unset: this test relies on
    # fantasypros failing for lack of a key (it is not mocked at all), and a
    # real .env or ambient shell value would make Config pick it up and send
    # a live request -- see finding 2 in the unit-1 review report.
    monkeypatch.delenv("FANTASYPROS_API_KEY", raising=False)

    def _boom():
        raise RuntimeError("no network in tests")

    monkeypatch.setattr("ffdraft.data.sources.nflverse.fetch_playerids", _boom)
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", _boom)
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(side_effect=httpx.ConnectError("no network"))
    respx.get(
        f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{_SEASON}"
    ).mock(side_effect=httpx.ConnectError("no network"))
    respx.get(
        f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{_SEASON}/players"
    ).mock(side_effect=httpx.ConnectError("no network"))

    result = runner.invoke(app, ["players", "pull"])
    # A clean `typer.Exit(1)` surfaces as SystemExit(1) through CliRunner --
    # that IS the non-crashing path (see doctor's and data purge's own tests,
    # which check exit_code rather than exception is None for their failure
    # branches). What must never happen is an unhandled exception escaping
    # pull_all's per-source try/except and reaching here as anything else.
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.exit_code != 0  # every source failed


def _mock_all_sources(monkeypatch):
    """Mock every one of the five sources' fetch calls against the committed
    fixtures. nflverse/ffb_ids are monkeypatched (no HTTP call to intercept,
    per the brief); sleeper/espn/fantasypros go through respx."""
    raw_nflverse = pl.read_parquet(FIXTURES_DIR / "ff_playerids.parquet")
    monkeypatch.setattr("ffdraft.data.sources.nflverse.fetch_playerids", lambda: raw_nflverse)

    raw_ffb = pl.read_csv(FIXTURES_DIR / "ffb_player_ids.csv", infer_schema_length=0)
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", lambda: raw_ffb)

    sleeper_payload = json.loads((FIXTURES_DIR / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=sleeper_payload)
    )

    from ffdraft.data.sources import espn

    espn_players = json.loads((FIXTURES_DIR / "espn_players.json").read_text())
    espn_teams = json.loads((FIXTURES_DIR / "espn_pro_teams.json").read_text())
    respx.get(
        f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{_SEASON}/players"
    ).mock(return_value=httpx.Response(200, json=espn_players))
    respx.get(espn.PRO_TEAMS_URL).mock(
        return_value=httpx.Response(200, json={"sports": [{"leagues": [{"teams": [
            {"team": {"id": k, "abbreviation": v}}
            for k, v in espn_teams.items() if k != "0"
        ]}]}]})
    )

    fp_players = json.loads((FIXTURES_DIR / "fp_players.json").read_text())
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/players").mock(
        return_value=httpx.Response(200, json=fp_players)
    )
    fp_rankings = json.loads((FIXTURES_DIR / "fp_consensus_rankings.json").read_text())
    respx.get(
        f"https://api.fantasypros.com/public/v2/json/nfl/{_SEASON}/consensus-rankings"
    ).mock(return_value=httpx.Response(200, json=fp_rankings))


@respx.mock
def test_players_pull_reports_a_per_source_summary(monkeypatch):
    """The end-to-end CLI command, driven against fixtures: every source pulls
    successfully and the summary names each one so tests (and a human) don't
    have to parse free-form stdout to know what happened."""
    _mock_all_sources(monkeypatch)
    monkeypatch.setenv("FANTASYPROS_API_KEY", "KEY")

    result = runner.invoke(app, ["players", "pull"])

    assert result.exit_code == 0, result.stdout
    for source in ("nflverse", "ffb_ids", "sleeper", "espn", "fantasypros"):
        assert source in result.stdout


def test_players_pull_summary_shows_both_null_and_duplicate_skips(monkeypatch):
    """A source carrying both a null-id skip and a duplicate-id skip must show
    both counts on its summary line, distinguishably worded -- not merged
    into one number and not silently dropping one of the two. No network
    needed: pipeline.pull_all is monkeypatched directly so this test exercises
    only the CLI's rendering of PullResult, the same thing
    test_players_pull_reports_a_per_source_summary exercises for the
    all-success path."""
    def _fake_pull_all(cfg, con, **kwargs):
        return [
            pipeline.PullResult(
                "ffb_ids", "playerids", 3295, "snap-1",
                skipped_null_id=1, skipped_duplicate_id=2,
            )
        ]

    monkeypatch.setattr(pipeline, "pull_all", _fake_pull_all)

    result = runner.invoke(app, ["players", "pull"])

    assert result.exit_code == 0, result.stdout
    assert "1 skipped: null source_player_id" in result.stdout
    assert "2 skipped" in result.stdout and "duplicate" in result.stdout.lower()


@respx.mock
def test_players_pull_missing_fantasypros_key_is_reported_not_crashed(monkeypatch):
    _mock_all_sources(monkeypatch)
    # FANTASYPROS_API_KEY deliberately left unset -- the other four sources
    # still succeed, so the run correctly still exits non-zero overall (one
    # of five sources failed); what matters here is that it is a clean,
    # readable report rather than a crash. Must be delenv'd explicitly: a real
    # .env or ambient shell value would make Config pick it up, and this test
    # would silently perform a real HTTP pull against the live FantasyPros API
    # instead of exercising the missing-key path -- see finding 2 in the
    # unit-1 review report.
    monkeypatch.delenv("FANTASYPROS_API_KEY", raising=False)
    result = runner.invoke(app, ["players", "pull"])

    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "fantasypros" in result.stdout.lower()
    assert "key" in result.stdout.lower()


@respx.mock
def test_players_pull_exits_nonzero_when_a_source_fails(monkeypatch):
    _mock_all_sources(monkeypatch)
    monkeypatch.setenv("FANTASYPROS_API_KEY", "KEY")
    # Override sleeper with a failure after the base mocks are installed.
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(return_value=httpx.Response(500))

    result = runner.invoke(app, ["players", "pull"])

    assert result.exit_code != 0


def test_identity_resolve_does_not_crash_without_credentials():
    result = runner.invoke(app, ["identity", "resolve"])
    assert result.exception is None


def test_identity_review_renders_without_yahoo_credential():
    result = runner.invoke(app, ["identity", "review"])
    assert result.exception is None
    assert result.exit_code == 0


def test_identity_review_surfaces_a_blocking_item_for_unresolved_draft_relevant_player(cfg):
    """`identity review` currently calls build_review(decisions) with no
    relevance set, so every unresolved player classifies informational and
    nothing is ever blocking (docs/DEFERRED.md #2.2). Wiring the real
    draft-relevant tuple set (from pipeline.coverage) must make a genuinely
    unresolved, draft-relevant fantasypros player surface as blocking, with
    a paste-ready manual_overrides.csv line -- exit criterion 4."""
    con = db.connect(cfg)
    db.apply_schema(con)
    _write_adp_snapshot_rows(cfg, con, [_adp_row("1", 1.0)])
    con.execute(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome,"
        " decided_at) VALUES ('r1', 'fantasypros', '1', 'Some Guy', NULL, 'fuzzy',"
        " 0.0, NULL, NULL, 'unresolved', now())"
    )
    con.close()

    result = runner.invoke(app, ["identity", "review"])

    assert result.exit_code == 0, result.stdout
    # The `=== blocking (n) ===` section header build_review emits -- NOT a
    # substring check against a player name, which is a trap this test
    # walked into once already (a fixture named "Blocking Guy" made a bare
    # `"blocking" in stdout` assertion pass vacuously even while the real
    # output read "=== informational (1) ==="). render_review lower-cases
    # nothing, so match the literal header text.
    assert "=== blocking (1) ===" in result.stdout
    assert "=== informational" not in result.stdout
    # A paste-ready manual_overrides.csv line: source,source_player_id,<player_uid>,name
    assert "fantasypros,1,<player_uid>,Some Guy" in result.stdout


def test_identity_review_does_not_double_count_after_a_second_resolve_run(cfg):
    """`resolution_log` accumulates one row set per historical run BY DESIGN
    (run_id + decided_at distinguish them) -- `identity resolve` is no longer
    a stub, so running it twice against the same snapshot genuinely appends a
    second full row set. `identity review`'s query selected ALL of
    resolution_log with no run_id filter, so every decision -- including the
    unresolved, draft-relevant one this test seeds -- was re-materialized once
    per historical run: two resolve runs meant the blocking count and every
    override line doubled, while `doctor` (which measures coverage via
    player_xref/draft_relevant_ids, not resolution_log) kept reporting the
    true, un-doubled count. That contradiction between `review` and `doctor`
    is the bug: review must scope to the newest run_id only.
    """
    con = db.connect(cfg)
    db.apply_schema(con)
    _write_adp_snapshot_rows(cfg, con, [_adp_row("1", 1.0)])

    # Run 1: one unresolved, draft-relevant decision, decided_at in the past.
    con.execute(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome,"
        " decided_at) VALUES ('run-1', 'fantasypros', '1', 'Some Guy', NULL, 'fuzzy',"
        " 0.0, NULL, NULL, 'unresolved', TIMESTAMP '2026-08-19 12:00:00')"
    )
    # Run 2: the SAME decision re-logged under a new run_id, decided_at later --
    # exactly what a second `identity resolve` against the same snapshot does.
    con.execute(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome,"
        " decided_at) VALUES ('run-2', 'fantasypros', '1', 'Some Guy', NULL, 'fuzzy',"
        " 0.0, NULL, NULL, 'unresolved', TIMESTAMP '2026-08-20 12:00:00')"
    )
    con.close()

    review_result = runner.invoke(app, ["identity", "review"])
    assert review_result.exit_code == 0, review_result.stdout

    # doctor's coverage.blocking is computed from player_xref/draft_relevant_ids,
    # never resolution_log -- it is the ground truth this test pins review against.
    con = db.connect(cfg)
    db.apply_schema(con)
    cov = pipeline.coverage(cfg, con)
    con.close()
    assert cov.blocking == 1

    assert "=== blocking (1) ===" in review_result.stdout
    # Exactly one override line for this player, not two.
    assert review_result.stdout.count("fantasypros,1,<player_uid>,Some Guy") == 1


def test_no_command_prints_a_secret_value(cfg, monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", "super-secret-client-id-value")
    monkeypatch.setenv("YAHOO_CLIENT_SECRET", "super-secret-value")
    monkeypatch.setenv("FANTASYPROS_API_KEY", "super-secret-fp-key")
    for args in (["doctor"], ["auth", "status"], ["auth", "login"]):
        result = runner.invoke(app, args, input="\n")
        assert "super-secret-client-id-value" not in result.stdout
        assert "super-secret-value" not in result.stdout
        assert "super-secret-fp-key" not in result.stdout


def test_lazy_import_does_not_swallow_a_real_bug(monkeypatch):
    """A bug INSIDE a Task 12/13 module must surface, not read as "not built".

    A bare `except ModuleNotFoundError` also catches a typo'd import or a missing
    dependency inside a real ffdraft.auth module once it exists, reporting it as
    "needs a Yahoo credential" and sending the reader after the wrong problem.
    """
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("ffdraft.auth"):
            raise ModuleNotFoundError(
                "No module named 'some_missing_dependency'",
                name="some_missing_dependency",
            )
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ModuleNotFoundError, match="some_missing_dependency"):
        cli._yahoo_auth_modules()


def test_lazy_import_reports_absence_as_not_built(monkeypatch):
    """The genuinely-absent case still returns None rather than raising."""
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("ffdraft.auth"):
            raise ModuleNotFoundError(
                "No module named 'ffdraft.auth'", name="ffdraft.auth"
            )
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert cli._yahoo_auth_modules() is None


def test_doctor_is_clean_when_credentials_are_staged_before_the_code_exists(monkeypatch):
    """Staging Yahoo credentials early must not make doctor permanently red.

    `league.toml` can only be created by `league pull`, which needs Tasks 12-15.
    Gating on it whenever credentials merely exist reported NOT READY for a
    condition the reader cannot fix today.
    """
    monkeypatch.setenv("YAHOO_CLIENT_ID", "staged-early")
    monkeypatch.setenv("YAHOO_CLIENT_SECRET", "staged-early")
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.stdout
    assert "league.toml" not in result.stdout
    assert "auth code is not built yet" in result.stdout


def test_a_corrupt_database_fails_readably(tmp_path, monkeypatch):
    """A corrupt cache file must not dump a raw traceback from every command."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "ffdraft.duckdb").write_text("not a duckdb file", encoding="utf-8")

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert "Cannot open the database" in result.stdout
    assert "rebuildable cache" in result.stdout


class _ExpiredBundle:
    granted_scope = "fspt-r"

    def is_expired(self):
        return True


class _FakeTokenStore:
    def __init__(self, cfg):
        pass

    def load(self):
        return _ExpiredBundle()


def test_doctor_treats_an_expired_token_as_blocking(monkeypatch, tmp_path):
    """expired=True followed by "All checks passed" is the preflight's worst lie.

    doctor printed the expiry as a status line and exited 0, so a draft-day run
    would report ready while the first live Yahoo call fails on the expired
    token -- exactly what exit criterion 5 exists to prevent.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("YAHOO_CLIENT_ID", "x")
    monkeypatch.setenv("YAHOO_CLIENT_SECRET", "y")
    (tmp_path / "league.toml").write_text("", encoding="utf-8")

    fake_oauth = types.SimpleNamespace(has_write_scope=lambda b: False)
    monkeypatch.setattr(cli, "_yahoo_auth_modules", lambda: (fake_oauth, _FakeTokenStore))

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1, result.stdout
    assert "expired=True" in result.stdout
    assert "All checks passed" not in result.stdout
    assert "token expired" in result.stdout


def test_an_unwritable_data_dir_fails_readably(monkeypatch, tmp_path):
    """load_config()'s data_dir.mkdir() runs before _ctx()'s try/except even
    starts, so a PermissionError there (unwritable parent directory, ACL
    deny-write) otherwise dumps a raw traceback from every command, doctor
    included -- unlike every other DB-open failure (corrupt file, directory
    in the file's place, file locked), which is already reported readably.
    """
    monkeypatch.chdir(tmp_path)

    real_mkdir = Path.mkdir

    def boom(self, *args, **kwargs):
        if self.name == "data":
            raise PermissionError(13, "Permission denied", str(self))
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", boom)

    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1
    assert not isinstance(result.exception, PermissionError)
    assert "Permission" in result.stdout or "permission" in result.stdout


def test_a_schema_bug_is_not_reported_as_a_corrupt_file(monkeypatch, tmp_path):
    """A bug in our own DDL must not tell the operator to delete a healthy DB.

    _ctx() briefly wrapped both connect() and apply_schema() in `except
    Exception`, so a ParserException from bad DDL printed the corrupt-file
    message and advised delete-and-rerun -- a loop that cannot fix a code bug.
    """
    monkeypatch.chdir(tmp_path)

    def boom(con):
        raise duckdb.ParserException("syntax error at or near 'NOT NUL'")

    monkeypatch.setattr(cli.db, "apply_schema", boom)

    result = runner.invoke(app, ["doctor"])
    assert "rebuildable cache" not in result.stdout
    assert isinstance(result.exception, duckdb.ParserException)


@respx.mock
def test_players_pull_summary_survives_a_year_boundary(monkeypatch):
    """cli.py derives `season = datetime.now(timezone.utc).year` at call time
    (cli.py:194). Originally, `_mock_all_sources`'s respx mocks hardcoded
    /seasons/2026/... literals instead of deriving the season the same way,
    so they only passed because it happened to currently be 2026 -- reproduced
    by freezing cli.py's clock one year ahead of the hardcoded literal and
    watching the espn/fantasypros mocks 404 (see the finding-3 report for that
    failing run). `_mock_all_sources` now derives its URLs from module-level
    `_SEASON` too, which by itself would just move the coincidence rather than
    fix it -- `_SEASON` is evaluated once at import time, same as the old
    literal. This test proves the REAL fix by freezing cli.py's clock to a
    year `_SEASON` was NOT computed from, and re-deriving the espn mocks here
    from that same frozen instant -- so the two are only exercised as equal
    when they are genuinely computed the same way, not merely both hardcoded
    to whatever year the test happened to be written in."""
    import datetime as datetime_module

    real_datetime = datetime_module.datetime
    frozen_year = _SEASON + 1

    class _FrozenLater(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(frozen_year, 1, 1, tzinfo=tz)

    monkeypatch.setattr(cli, "datetime", _FrozenLater)

    raw_nflverse = pl.read_parquet(FIXTURES_DIR / "ff_playerids.parquet")
    monkeypatch.setattr("ffdraft.data.sources.nflverse.fetch_playerids", lambda: raw_nflverse)
    raw_ffb = pl.read_csv(FIXTURES_DIR / "ffb_player_ids.csv", infer_schema_length=0)
    monkeypatch.setattr("ffdraft.data.sources.ffb_ids.fetch", lambda: raw_ffb)

    sleeper_payload = json.loads((FIXTURES_DIR / "sleeper_players.json").read_text())
    respx.get("https://api.sleeper.app/v1/players/nfl").mock(
        return_value=httpx.Response(200, json=sleeper_payload)
    )
    from ffdraft.data.sources import espn

    espn_players = json.loads((FIXTURES_DIR / "espn_players.json").read_text())
    espn_teams = json.loads((FIXTURES_DIR / "espn_pro_teams.json").read_text())
    respx.get(
        f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{frozen_year}/players"
    ).mock(return_value=httpx.Response(200, json=espn_players))
    respx.get(espn.PRO_TEAMS_URL).mock(
        return_value=httpx.Response(200, json={"sports": [{"leagues": [{"teams": [
            {"team": {"id": k, "abbreviation": v}}
            for k, v in espn_teams.items() if k != "0"
        ]}]}]})
    )
    fp_players = json.loads((FIXTURES_DIR / "fp_players.json").read_text())
    respx.get("https://api.fantasypros.com/public/v2/json/nfl/players").mock(
        return_value=httpx.Response(200, json=fp_players)
    )
    fp_rankings = json.loads((FIXTURES_DIR / "fp_consensus_rankings.json").read_text())
    respx.get(
        f"https://api.fantasypros.com/public/v2/json/nfl/{frozen_year}/consensus-rankings"
    ).mock(return_value=httpx.Response(200, json=fp_rankings))

    monkeypatch.setenv("FANTASYPROS_API_KEY", "KEY")

    result = runner.invoke(app, ["players", "pull"])

    assert result.exit_code == 0, result.stdout
    for source in ("nflverse", "ffb_ids", "sleeper", "espn", "fantasypros"):
        assert source in result.stdout


# --------------------------------------------------------------------------
# Phase 1 pipeline reachability: projections pull -> ensemble -> board export.
#
# These exist because every unit of that chain had passing tests while the
# chain itself could not be run: `ensemble.aggregate` was called from nothing
# but tests, no CLI command built the ensemble, and `board export` printed
# instructions naming a command that did not exist. 423 unit tests reported
# total health over a pipeline with a missing link. Unit coverage cannot catch
# that class of gap by construction -- only a test that drives the commands in
# sequence can.
# --------------------------------------------------------------------------


def _seed_projection_rows(cfg, rows):
    """Write player_projections rows directly, standing in for a network pull.

    The pull step itself is covered against fixtures elsewhere; what these
    tests pin is that the CLI can get from loaded projections to a written
    board using only documented commands.
    """
    con = db.connect(cfg)
    db.apply_schema(con)
    as_of = datetime(2026, 8, 23, 12, 0, 0)
    for player_uid, source, stat, value in rows:
        con.execute(
            "INSERT INTO player_projections (player_uid, source, season, as_of,"
            " stat, value) VALUES (?, ?, ?, ?, ?, ?)",
            [player_uid, source, 2026, as_of, stat, value],
        )
    con.close()
    return as_of


def test_projections_ensemble_command_exists_and_builds_the_ensemble(cfg):
    """The missing link: something in the CLI must actually call
    ensemble.aggregate, or the ensemble is never built and the Phase 1
    deliverable cannot be produced at all."""
    _seed_projection_rows(
        cfg,
        [
            ("p00001", "fantasypros", "rec", 100.0),
            ("p00001", "sleeper", "rec", 120.0),
            ("p00002", "espn", "rec", 40.0),
        ],
    )

    result = runner.invoke(app, ["projections", "ensemble"])

    assert result.exit_code == 0, result.stdout
    con = db.connect(cfg)
    rows = con.execute(
        "SELECT player_uid, mean, source_count FROM projection_ensemble"
        " ORDER BY player_uid"
    ).fetchall()
    con.close()
    assert rows == [("p00001", 110.0, 2), ("p00002", 40.0, 1)]


def test_projections_ensemble_fails_closed_when_there_is_nothing_to_aggregate(cfg):
    """An empty player_projections must be a named, non-zero failure -- not a
    silently written empty-but-valid-looking ensemble."""
    con = db.connect(cfg)
    db.apply_schema(con)
    con.close()

    result = runner.invoke(app, ["projections", "ensemble"])

    assert result.exit_code != 0
    assert "projections pull" in result.stdout


def test_projections_ensemble_can_be_re_run(cfg):
    """A retried run must be a clean replace, not an opaque DuckDB traceback
    (see ensemble.aggregate's delete-then-insert)."""
    _seed_projection_rows(cfg, [("p00001", "fantasypros", "rec", 100.0)])

    first = runner.invoke(app, ["projections", "ensemble"])
    second = runner.invoke(app, ["projections", "ensemble"])

    assert first.exit_code == 0, first.stdout
    assert second.exit_code == 0, second.stdout
    con = db.connect(cfg)
    total = con.execute("SELECT count(*) FROM projection_ensemble").fetchone()[0]
    con.close()
    assert total == 1


def _seed_projection_rows_for_season(cfg, rows, *, season, as_of):
    """_seed_projection_rows, but season/as_of explicit.

    The 2026-and-now-only helper above cannot express the shape this defect
    lives in: two seasons in one table where the HISTORICAL one is newer.
    """
    con = db.connect(cfg)
    db.apply_schema(con)
    for player_uid, source, stat, value in rows:
        con.execute(
            "INSERT INTO player_projections (player_uid, source, season, as_of,"
            " stat, value) VALUES (?, ?, ?, ?, ?, ?)",
            [player_uid, source, season, as_of, stat, value],
        )
    con.close()


def test_projections_ensemble_targets_the_live_season_not_a_newer_backtest_one(cfg):
    """FINDING 1. `projections ensemble` picked its target with a global
    `ORDER BY as_of DESC, season DESC LIMIT 1` over player_projections. A
    backtest pull writes HISTORICAL seasons with a NEWER as_of than the live
    board's, so that query selects e.g. 2025-from-FantasyPros-alone: the
    ensemble is rebuilt single-source with a NULL stddev for every player,
    `aggregate` still returns a non-zero row count, and the `if not written`
    fail-closed guard passes and reports success. Green, silent, and the
    exact single-source defect Phase 1 was fixed for.

    Seeded here as measured on the live DB: a 3-source 2026 snapshot, and a
    later-as_of single-source 2025 one.
    """
    _seed_projection_rows_for_season(
        cfg,
        [
            ("p00001", "fantasypros", "rec", 100.0),
            ("p00001", "sleeper", "rec", 120.0),
            ("p00001", "espn", "rec", 110.0),
        ],
        season=2026,
        as_of=datetime(2026, 8, 23, 8, 36, 12),
    )
    _seed_projection_rows_for_season(
        cfg,
        [("p00001", "fantasypros", "rec", 55.0)],
        season=2025,
        as_of=datetime(2026, 8, 25, 6, 57, 39),
    )

    result = runner.invoke(app, ["projections", "ensemble"])

    assert result.exit_code == 0, result.stdout
    con = db.connect(cfg)
    seasons = con.execute(
        "SELECT DISTINCT season FROM projection_ensemble"
    ).fetchall()
    counts = con.execute(
        "SELECT season, source_count FROM projection_ensemble"
    ).fetchall()
    con.close()
    assert seasons == [(2026,)], (
        "the ensemble was rebuilt for a historical backtest season"
    )
    assert counts == [(2026, 3)]


def test_board_export_is_reachable_after_the_ensemble_command(cfg, tmp_path):
    """THE end-to-end assertion: loaded projections -> `projections ensemble`
    -> `board export` produces a real, non-empty ranked CSV using only
    documented CLI commands."""
    from ffdraft.identity.registry import Registry, RegistryEntry

    _seed_projection_rows(
        cfg,
        [
            ("p00001", "fantasypros", "rec", 100.0),
            ("p00001", "sleeper", "rec", 120.0),
            ("p00002", "espn", "rec", 40.0),
        ],
    )
    Registry(
        [
            RegistryEntry("p00001", "PLAYER", "Best Player", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Other Player", position="WR", team_abbr="SF"),
        ]
    ).save(cfg)
    cfg.league_toml.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )

    ens = runner.invoke(app, ["projections", "ensemble"])
    assert ens.exit_code == 0, ens.stdout

    out = tmp_path / "board.csv"
    board = runner.invoke(
        app, ["board", "export", "--out", str(out), "--strategy", "adp_cutoff"]
    )

    assert board.exit_code == 0, board.stdout
    import csv as _csv

    with open(out, newline="", encoding="utf-8") as f:
        rows = list(_csv.reader(f))
    header, body = rows[0], rows[1:]
    assert len(body) == 2
    uid_i = header.index("player_uid")
    # Ranked: 110.0 mean receptions beats 40.0.
    assert [row[uid_i] for row in body] == ["p00001", "p00002"]


def test_board_export_empty_message_names_a_command_that_exists(cfg):
    """The failure message must name a REAL remedy. It previously told the
    user to 'build the ensemble first' with no command that could do so."""
    con = db.connect(cfg)
    db.apply_schema(con)
    con.close()
    cfg.league_toml.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )

    result = runner.invoke(app, ["board", "export", "--strategy", "adp_cutoff"])

    assert result.exit_code != 0
    assert "projections ensemble" in result.stdout

    # And that named command must genuinely be registered.
    assert runner.invoke(app, ["projections", "ensemble", "--help"]).exit_code == 0


def test_projections_pull_summary_reports_the_duplicate_id_skip(monkeypatch):
    """A repeated source_player_id is dropped first-wins by
    _load_projections; that loss must be visible in the summary a human reads,
    and worded distinguishably from the unresolved-id skip -- they have
    different remedies (docs/DEFERRED.md 6.10)."""
    def _fake_pull_projections(cfg, con, **kwargs):
        return [
            pipeline.ProjectionPullResult(
                "fantasypros", 300, "snap-1",
                skipped_unresolved=4, skipped_duplicate_id=2,
            )
        ]

    monkeypatch.setattr(pipeline, "pull_projections", _fake_pull_projections)

    result = runner.invoke(app, ["projections", "pull"])

    assert result.exit_code == 0, result.stdout
    assert "4 skipped: no player_xref entry" in result.stdout
    assert "2 skipped" in result.stdout and "duplicate" in result.stdout.lower()


# ---------------------------------------------------------------------------
# `ffdraft backtest run` -- Task 14's sweep. Thin caller (DEFERRED 3.1), so
# these tests pin the CLI's own contract: nothing is defaulted, the EARLY:LATE
# lambda token is parsed rather than invented, and the runner's fail-closed
# messages reach the operator instead of a traceback.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing, args",
    [
        ("--season", ["--strategy", "worst_starter", "--lambda", "0:0",
                      "--seed", "1"]),
        ("--strategy", ["--season", "2025", "--lambda", "0:0", "--seed", "1"]),
        ("--lambda", ["--season", "2025", "--strategy", "worst_starter",
                      "--seed", "1"]),
        ("--seed", ["--season", "2025", "--strategy", "worst_starter",
                    "--lambda", "0:0"]),
    ],
)
def test_backtest_run_requires_every_sweep_axis(missing, args):
    """NOTHING IS DEFAULTED (spec 6.1). This is the command that produces the
    report which earns the project its first default strategy and lambda, so
    supplying either silently here would be the unvalidated choice the rule
    exists to prevent -- inside the very run meant to validate it.

    `--season` is required for a separate reason: 2026 has no actuals, so a
    "newest season" default would sweep a season with nothing to score
    against and return zeros for every strategy alike.
    """
    result = runner.invoke(app, ["backtest", "run", *args])
    assert result.exit_code != 0
    assert missing in result.stdout or missing in str(result.output)


def test_backtest_run_rejects_a_malformed_lambda_token():
    """A lambda grid point is EARLY:LATE and both halves are required. Two
    parallel --lambda-early/--lambda-late lists could be given different
    lengths and the pairing would then be silently invented; one token
    cannot be half-specified. A token that does not parse must name the
    expected shape rather than raise."""
    _REPO_LEAGUE_TOML_COPY = Path("league.toml")
    _REPO_LEAGUE_TOML_COPY.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )

    result = runner.invoke(app, [
        "backtest", "run", "--season", "2025", "--strategy", "worst_starter",
        "--lambda", "not-a-pair", "--seed", "1",
    ])

    assert result.exit_code != 0
    assert "EARLY:LATE" in result.stdout


def test_backtest_run_reports_the_runners_fail_closed_message(monkeypatch):
    """The runner raises ValueError with a message naming its own remedy for
    every degraded input (no projections, no actuals, no ADP, an unknown
    strategy, a primary-key collision). The operator must see that message,
    not a traceback -- and the command must exit non-zero."""
    _REPO_LEAGUE_TOML_COPY = Path("league.toml")
    _REPO_LEAGUE_TOML_COPY.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )

    from ffdraft.backtest import runner as backtest_runner

    def _boom(*args, **kwargs):
        raise ValueError("no projection_ensemble rows for season 2025")

    monkeypatch.setattr(backtest_runner, "run", _boom)

    result = runner.invoke(app, [
        "backtest", "run", "--season", "2025", "--strategy", "worst_starter",
        "--lambda", "0:0", "--seed", "1",
    ])

    assert result.exit_code != 0
    assert "no projection_ensemble rows" in result.stdout
    assert "Traceback" not in result.stdout


def test_backtest_run_passes_the_parsed_lambda_grid_through(monkeypatch):
    """The EARLY:LATE tokens must arrive at the runner as real RiskProfiles,
    with `enabled` False ONLY at the exact zero point -- where apply_risk is
    algebraically the identity anyway. A non-zero posture arriving disabled
    would silently sweep lambda=0 under a label claiming otherwise, and every
    row of the grid would tie."""
    _REPO_LEAGUE_TOML_COPY = Path("league.toml")
    _REPO_LEAGUE_TOML_COPY.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )

    from ffdraft.backtest import runner as backtest_runner

    seen = {}

    def _capture(con, r, *, seasons, strategies, profiles, seeds, cfg=None):
        seen.update(seasons=seasons, strategies=strategies,
                    profiles=profiles, seeds=seeds)
        return "abc123"

    monkeypatch.setattr(backtest_runner, "run", _capture)

    result = runner.invoke(app, [
        "backtest", "run", "--season", "2024", "--season", "2025",
        "--strategy", "worst_starter", "--strategy", "man_games",
        "--lambda", "0:0", "--lambda", "-0.5:0.5",
        "--seed", "7", "--seed", "8",
    ])

    assert result.exit_code == 0, result.stdout
    assert seen["seasons"] == (2024, 2025)
    assert seen["strategies"] == ("worst_starter", "man_games")
    assert seen["seeds"] == (7, 8)

    flat, live = seen["profiles"]
    assert (flat.lambda_early, flat.lambda_late) == (0.0, 0.0)
    assert flat.enabled is False
    assert (live.lambda_early, live.lambda_late) == (-0.5, 0.5)
    assert live.enabled is True, (
        "a non-zero lambda posture arrived DISABLED -- the grid would sweep"
        " lambda=0 twice under two different labels"
    )

    # The base run_id is surfaced, and so is how to select the sweep with it.
    assert "abc123" in result.stdout
    assert "abc123%" in result.stdout


def test_backtest_report_shows_the_per_slot_breakdown(cfg, monkeypatch):
    """The per-slot argument must reach the OPERATOR, not just the API.

    The pooled margin that crowned the shipped default is 0.076x its own
    spread -- inside the noise -- so the pooled table alone does not justify
    the winner. What justifies it is that it won 11 of 12 draft slots, and
    you draft from one seat rather than from the average of twelve. A report
    that prints only the pooled means shows the WEAKER half of the evidence
    and hides the stronger, leaving the operator to take the default on faith.

    `baseline_per_slot` already computes this; this pins that `backtest
    report` actually surfaces it.
    """
    import shutil

    import polars as pl

    from ffdraft.backtest import analysis
    from ffdraft.engine import types as engine_types

    shutil.copy(_REPO_LEAGUE_TOML, cfg.league_toml)

    per_slot = pl.DataFrame(
        {
            "draft_slot": [1, 1, 2, 2],
            "strategy": ["man_games", "worst_starter"] * 2,
            "mean_roster_points": [110.0, 100.0, 90.0, 100.0],
            "sd_roster_points": [1.0, 1.0, 1.0, 1.0],
            "n": [4, 4, 4, 4],
            "is_slot_best": [True, False, False, True],
        }
    )
    monkeypatch.setattr(
        analysis, "baseline_per_slot", lambda con, run_id: per_slot
    )
    monkeypatch.setattr(
        analysis,
        "select_baseline",
        lambda con, run_id: (
            "man_games",
            pl.DataFrame(
                {
                    "strategy": ["man_games", "worst_starter"],
                    "mean_roster_points": [110.0, 100.0],
                    "sd_roster_points": [1.0, 1.0],
                    "min_roster_points": [90.0, 100.0],
                    "max_roster_points": [110.0, 100.0],
                    "n": [8, 8],
                }
            ),
        ),
    )
    monkeypatch.setattr(
        analysis,
        "evaluate_risk",
        lambda con, run_id, r=None: engine_types.RiskProfile(
            lambda_early=0.0, lambda_late=0.0, rounds=15, enabled=False
        ),
    )
    monkeypatch.setattr(
        analysis, "risk_verdict", lambda con, run_id, r=None: "inapplicable"
    )
    monkeypatch.setattr(
        analysis,
        "risk_detail",
        lambda con, run_id: pl.DataFrame(
            {
                "held_out_season": [2022],
                "fitted_lambda_early": [0.0],
                "fitted_lambda_late": [0.0],
                "train_mean": [100.0],
                "held_out_fitted": [100.0],
                "held_out_zero": [100.0],
                "margin": [0.0],
            }
        ),
    )
    monkeypatch.setattr(
        analysis,
        "ensemble_vs_single_source",
        lambda con, run_id: pl.DataFrame(
            {
                "season": [2022],
                "sources": [["fantasypros"]],
                "source_count": [1],
                "has_actuals": [True],
                "comparable": [False],
                "reason": ["single source"],
            }
        ),
    )

    result = runner.invoke(app, ["backtest", "report", "--run-id", "whatever"])

    assert result.exit_code == 0, result.stdout
    out = result.stdout

    # The COUNT is the claim: the winner took 1 of the 2 seats in this
    # fixture. A report that prints only pooled means cannot show this, and
    # asserting on the bare word "slot" would pass on the pooled section's
    # own prose -- so pin the tally and the losing seat explicitly.
    assert "1 of 2" in out
    # Slot 2 is won by worst_starter, so the breakdown must not read as a
    # clean sweep for the pooled winner.
    assert "worst_starter" in out
    lowered = out.lower()
    assert "per-slot" in lowered or "per slot" in lowered or "seat" in lowered


def test_board_export_targets_the_newest_SEASON_not_the_newest_as_of(cfg, tmp_path):
    """MEASURED LIVE, Task 16 Step 2. `ffdraft backtest pull` loads HISTORICAL
    seasons with a `pulled_at` NEWER than the live board's, so a global
    `ORDER BY as_of DESC` picks a backtest season. On the real DB this
    exported the 2025 backtest board as the 2026 draft board, and nothing on
    the artifact says so -- the names are real NFL players and the numbers are
    real projections, just for a season already played.

    `board value` already guards this ("SEASON FIRST, as_of SECOND"); export
    did not, because it was written before `backtest pull` existed.
    """
    from ffdraft.identity.registry import Registry, RegistryEntry

    con = db.connect(cfg)
    db.apply_schema(con)
    # The LIVE board: newest season, OLDER as_of.
    con.execute(
        "INSERT INTO projection_ensemble"
        " (player_uid, season, as_of, stat, mean, stddev, source_count)"
        " VALUES ('p00001', 2026, TIMESTAMP '2026-08-23 08:36:12', 'rec',"
        " 100.0, 5.0, 3)"
    )
    # A backtest season pulled LATER -- newer as_of, older season.
    con.execute(
        "INSERT INTO projection_ensemble"
        " (player_uid, season, as_of, stat, mean, stddev, source_count)"
        " VALUES ('p00002', 2025, TIMESTAMP '2026-08-25 06:57:39', 'rec',"
        " 200.0, 5.0, 3)"
    )
    con.close()

    Registry(
        [
            RegistryEntry("p00001", "PLAYER", "Live Player", position="WR", team_abbr="KC"),
            RegistryEntry("p00002", "PLAYER", "Backtest Player", position="WR", team_abbr="SF"),
        ]
    ).save(cfg)
    cfg.league_toml.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )

    out = tmp_path / "board.csv"
    result = runner.invoke(
        app, ["board", "export", "--out", str(out), "--strategy", "adp_cutoff"]
    )
    assert result.exit_code == 0, result.stdout

    import csv as _csv

    with open(out, newline="", encoding="utf-8") as f:
        rows = list(_csv.reader(f))
    header, body = rows[0], rows[1:]
    uids = [row[header.index("player_uid")] for row in body]
    assert uids == ["p00001"], (
        "export targeted the newest as_of rather than the newest SEASON -- it"
        f" wrote the backtest board ({uids}) as the live draft board"
    )
    assert "season=2026" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# Task 9: `ffdraft draft start` -- the interactive draft CLI.
# ---------------------------------------------------------------------------


def test_draft_start_requires_a_slot():
    """Your seat determines every survival calculation -- there is no
    defensible default, and a wrong one silently misprices the whole draft."""
    result = runner.invoke(app, ["draft", "start"])
    assert result.exit_code != 0
    assert "--slot" in result.stdout or "--slot" in str(result.output)


def test_draft_start_refuses_a_slot_outside_the_league(cfg, monkeypatch):
    """Seat 13 in a 12-team league is a typo, and it would produce a snake
    order that silently never matches a real pick."""
    import shutil
    shutil.copy(_REPO_LEAGUE_TOML, cfg.league_toml)
    result = runner.invoke(app, ["draft", "start", "--slot", "13"])
    assert result.exit_code != 0
    assert "13" in result.stdout


def _seed_draft_fixture(cfg, *, both_seasons: bool = True):
    """A minimal but COMPLETE draft board: player_value + registry + ADP.

    Two seasons on purpose when `both_seasons`, arranged exactly as the real
    database is arranged: the LIVE season (2026) carries the OLDER `as_of`,
    and the season-2025 BACKTEST rows carry a NEWER one. That inversion is the
    only thing that lets a season-ordering test detect the defect at all -- a
    fixture with one season, or with the newer season also carrying the newer
    timestamp, passes under BOTH orderings and pins nothing.

    The two seasons carry DISJOINT player sets with distinguishable names, so
    which season was loaded is readable straight off the recommendation list.
    """
    from datetime import datetime as _dt

    from ffdraft.data import snapshot as _snapshot
    from ffdraft.identity.registry import Registry, RegistryEntry

    live_as_of = _dt(2026, 8, 23, 8, 36, 12)
    backtest_as_of = _dt(2026, 8, 25, 6, 57, 39)  # NEWER as_of, OLDER season

    # Enough players that every starting slot can be filled and the QB-run
    # question is askable: 6 QB, 6 RB, 6 WR, 3 TE, 2 K, 2 DST.
    shape = [("QB", 6), ("RB", 6), ("WR", 6), ("TE", 3), ("K", 2), ("DST", 2)]

    live: list[tuple[str, str, str, float]] = []
    n = 0
    for pos, count in shape:
        for i in range(count):
            n += 1
            live.append((f"p{n:05d}", f"Live {pos}{i + 1}", pos, 200.0 - n * 3.0))

    backtest = [
        (f"b{i:05d}", f"Backtest Guy{i}", "WR", 500.0 - i) for i in range(1, 6)
    ]

    con = db.connect(cfg)
    db.apply_schema(con)
    for uid, _name, _pos, vor in live:
        con.execute(
            "INSERT INTO player_value (player_uid, season, as_of,"
            " baseline_strategy, points, vor, adjusted_vor, tier,"
            " source_count) VALUES (?, 2026, ?, 'adp_cutoff', ?, ?, ?, 1, 3)",
            [uid, live_as_of, vor + 50.0, vor, vor],
        )
    if both_seasons:
        for uid, _name, _pos, vor in backtest:
            # THE TRAP: an OLDER season with a NEWER as_of. A global
            # `ORDER BY as_of DESC` selects THESE rows.
            con.execute(
                "INSERT INTO player_value (player_uid, season, as_of,"
                " baseline_strategy, points, vor, adjusted_vor, tier,"
                " source_count) VALUES (?, 2025, ?, 'adp_cutoff', ?, ?, ?, 1,"
                " 3)",
                [uid, backtest_as_of, vor + 50.0, vor, vor],
            )

    entries = [
        RegistryEntry(
            uid, "DST" if pos == "DST" else "PLAYER", name,
            merge_name=name.lower().replace(" ", ""), position=pos,
            team_abbr="KC",
        )
        for uid, name, pos, _vor in live
    ]
    entries += [
        RegistryEntry(
            uid, "PLAYER", name, merge_name=name.lower().replace(" ", ""),
            position="WR", team_abbr="SF",
        )
        for uid, name, _pos, _vor in backtest
    ]
    Registry(entries).save(cfg)

    # The FFCalculator market, under its OWN entity. Both seasons' players are
    # priced, so a wrong-season board is NOT rejected for want of an ADP --
    # it would run happily and print the wrong names, which is the whole
    # point of the defect.
    adp_rows = [
        {
            "ffcalculator_id": uid,
            "display_name": name,
            "merge_name": name.lower().replace(" ", ""),
            "position": pos,
            "team_abbr": "KC",
            "adp": float(i + 1),
            "adp_stdev": 5.0,
            "adp_high": 1.0,
            "adp_low": 20.0,
            "times_drafted": 100,
        }
        for i, (uid, name, pos, _vor) in enumerate(live + [
            (u, nm, "WR", v) for u, nm, _p, v in backtest
        ])
    ]
    _snapshot.write_snapshot(
        cfg, con, "ffcalculator", pipeline.FFCALCULATOR_ADP_ENTITY,
        pl.DataFrame(adp_rows),
        retention_class="derived",
        now=datetime(2026, 8, 28, 14, 16, 37, tzinfo=timezone.utc),
    )
    con.close()

    cfg.league_toml.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )
    return live, backtest


def test_draft_start_targets_the_newest_SEASON_not_the_newest_as_of(cfg):
    """*** THE ORDERING TRAP, AND IT HAS ALREADY SHIPPED ONCE HERE. ***

    `ffdraft backtest pull` stamps HISTORICAL seasons with a pull timestamp
    NEWER than the live board's. On the real database season 2026 carries
    as_of 2026-08-23 08:36:12 while the season-2025 BACKTEST rows carry
    2026-08-25 06:57:39 -- two days newer. A global `ORDER BY as_of DESC`
    therefore serves the 2025 backtest board as the 2026 draft board: real
    players, real projections, wrong season, nothing on screen saying so.

    THE FIXTURE IS WHAT MAKES THIS TEST REAL. It seeds BOTH seasons with the
    inversion above and with DISJOINT player sets, so the two orderings
    produce visibly different output. Under the wrong ordering the board is
    the five 'Backtest Guy' rows and the header reads season=2025; a
    single-season fixture would pass either way and pin nothing.
    """
    _seed_draft_fixture(cfg)

    result = runner.invoke(app, ["draft", "start", "--slot", "3"], input="quit\n")
    assert result.exit_code == 0, result.stdout
    assert "season=2026" in result.stdout, (
        "the draft loaded the newest as_of rather than the newest SEASON --"
        f" it is drafting off the backtest board.\n{result.stdout}"
    )
    assert "Backtest Guy" not in result.stdout, (
        "a season-2025 backtest player was recommended as a 2026 draft"
        f" pick.\n{result.stdout}"
    )
    assert "Live QB1" in result.stdout or "Live RB1" in result.stdout, result.stdout


def test_draft_start_prints_the_pick_my_next_picks_and_recommendations(cfg):
    """Seat 3 of 12 picks 3, 22, 27, 46 -- the numbers survival is computed
    against. If they are not on screen, a wrong seat cannot be caught by eye."""
    _seed_draft_fixture(cfg)

    result = runner.invoke(app, ["draft", "start", "--slot", "3"], input="quit\n")
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "Overall pick 1" in out, out
    assert "my next picks: 3, 22" in out, out
    assert "my roster (0): (empty)" in out, out
    # Ten recommendations, each carrying its sentence (parent spec 3.3).
    assert "10." in out, out
    assert "chance he lasts to pick" in out or "likely still there" in out, out


def test_draft_start_marks_picks_and_tracks_my_own_roster(cfg):
    """Picks 1 and 2 belong to other seats; pick 3 is MINE. A pick that lands
    on my seat must join my roster, because roster need reprices everything
    after it."""
    _seed_draft_fixture(cfg)

    result = runner.invoke(
        app,
        ["draft", "start", "--slot", "3"],
        input="Live RB1\nLive RB2\nLive WR1\nquit\n",
    )
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "picked: Live RB1" in out, out
    assert "*** YOUR PICK ***" in out, out
    # After three picks, only the third (overall pick 3) is mine.
    assert "my roster (1): Live WR1 (WR)" in out, out


def test_draft_start_reprompts_on_an_ambiguous_name_without_marking_anyone(cfg):
    """'Live RB' matches six players. Guessing marks the WRONG player, and the
    mistake is invisible until several picks later -- so it must re-prompt
    with the candidates and leave the board untouched."""
    _seed_draft_fixture(cfg)

    result = runner.invoke(
        app,
        ["draft", "start", "--slot", "3"],
        input="Live RB\nLive RB1\nquit\n",
    )
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "matches 6 players" in out, out
    assert "Type more of the name" in out, out
    # The refused entry marked NOBODY: the very next turn is still pick 1.
    assert out.count("Overall pick 1") == 2, out
    assert "picked: Live RB1" in out, out


def test_draft_start_undo_untracks_a_pick_that_was_mine(cfg):
    """A mis-entry under a 60-second clock is a certainty. `undo` must remove
    the player from MY roster too, or a corrected mistake leaves a phantom
    player there for the rest of the draft."""
    _seed_draft_fixture(cfg)

    result = runner.invoke(
        app,
        ["draft", "start", "--slot", "3"],
        input="Live RB1\nLive RB2\nLive WR1\nundo\nroster\nquit\n",
    )
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "undid: Live WR1" in out, out
    assert "roster is empty" in out, out


def test_draft_start_stops_recommending_a_position_once_its_slots_are_full(cfg):
    """This league starts ONE QB. Once I hold one, a second QB is bench depth
    (0.25x) and must stop crowding out players who still fill a slot --
    otherwise the tool recommends a backup QB over a starting flex."""
    _seed_draft_fixture(cfg)

    # Seat 1 picks 1, 24, 25, 48. Taking a QB first means my SECOND turn is
    # scored with the QB slot already filled.
    before = runner.invoke(
        app, ["draft", "start", "--slot", "1"], input="quit\n"
    )
    assert before.exit_code == 0, before.stdout

    picks = ["Live QB1"] + [f"Live WR{i}" for i in (1, 2, 3)] + [
        f"Live RB{i}" for i in (1, 2, 3)
    ]
    after = runner.invoke(
        app,
        ["draft", "start", "--slot", "1"],
        input="\n".join(picks + ["quit", ""]),
    )
    assert after.exit_code == 0, after.stdout

    # The LAST recommendation block, after my QB slot is filled.
    last_block = after.stdout.rsplit("=" * 74, 1)[-1]
    assert "QBx1" not in last_block, (
        "the QB starting slot still reads open after a QB was drafted:"
        f"\n{last_block}"
    )
    for line in last_block.splitlines():
        if " QB   " in line and "fills a starting slot" in line:
            raise AssertionError(
                "a QB is still credited with filling a starting slot after the"
                f" only QB slot was filled:\n{line}"
            )


def test_draft_start_fails_closed_when_league_toml_has_no_baseline_strategy(cfg):
    """The [valuation] key is the ONLY sanctioned default (spec 6.1). With it
    absent there is nothing to fall back TO -- the three strategies price the
    board very differently, and inventing one here would be the unvalidated
    choice that rule exists to prevent, inside the command a human drafts
    from."""
    _seed_draft_fixture(cfg)
    stripped = _REPO_LEAGUE_TOML.read_text(encoding="utf-8").replace(
        'baseline_strategy = "adp_cutoff"', "# removed for this test"
    )
    assert "baseline_strategy" not in stripped
    cfg.league_toml.write_text(stripped, encoding="utf-8")

    result = runner.invoke(app, ["draft", "start", "--slot", "3"], input="quit\n")
    assert result.exit_code != 0, result.stdout
    assert "baseline_strategy" in result.stdout, result.stdout


def test_draft_start_fails_closed_with_no_valued_board(cfg):
    """An empty `player_value` must refuse, not present an empty board. A
    draft tool that shows nothing at pick 1 is discovered at the table."""
    cfg.league_toml.write_text(
        _REPO_LEAGUE_TOML.read_text(encoding="utf-8"), encoding="utf-8"
    )
    con = db.connect(cfg)
    db.apply_schema(con)
    con.close()

    result = runner.invoke(app, ["draft", "start", "--slot", "3"], input="quit\n")
    assert result.exit_code != 0, result.stdout
    assert "board value" in result.stdout, result.stdout


def test_draft_start_accepts_the_lowest_and_highest_legal_seat(cfg):
    """The range check must be inclusive at BOTH ends: an off-by-one that
    rejected seat 12 (or seat 1) would refuse a legitimate draft."""
    _seed_draft_fixture(cfg)
    for seat in (1, 12):
        result = runner.invoke(
            app, ["draft", "start", "--slot", str(seat)], input="quit\n"
        )
        assert result.exit_code == 0, (seat, result.stdout)
    for seat in ("0", "-1", "13"):
        result = runner.invoke(
            app, ["draft", "start", "--slot", seat], input="quit\n"
        )
        assert result.exit_code != 0, (seat, result.stdout)
        assert seat.lstrip("-") in result.stdout, (seat, result.stdout)


def test_draft_start_resolves_the_adp_snapshot_against_cfg_root_not_the_cwd(
    cfg, monkeypatch, tmp_path
):
    """`snapshot_log.path` is stored REPO-ROOT-RELATIVE, so reading it bare
    resolves against the process CWD. That works only while the CWD happens to
    be the repo root -- and it has already shipped as a defect in this project
    once. Running from elsewhere must still find the market."""
    _seed_draft_fixture(cfg)
    elsewhere = tmp_path / "somewhere-else"
    elsewhere.mkdir()
    # `load_config()` roots itself at the CWD, so a bare chdir would just build
    # a DIFFERENT (empty) Config and prove nothing. The production condition
    # being pinned is root != CWD: the Config stays rooted at the seeded
    # fixture while the process runs from somewhere else entirely. A bare
    # `pl.read_parquet(path)` resolves `snapshot_log.path` against `elsewhere`
    # and raises FileNotFoundError; `Path(cfg.root) / path` finds it.
    monkeypatch.setattr(cli, "load_config", lambda root=None: cfg)
    monkeypatch.chdir(elsewhere)

    result = runner.invoke(app, ["draft", "start", "--slot", "3"], input="quit\n")
    assert result.exit_code == 0, result.stdout
    assert "FFCalculator ADP" in result.stdout, result.stdout
