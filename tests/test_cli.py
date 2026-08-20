import pytest
from typer.testing import CliRunner

from ffdraft.cli import app, coverage_report
from ffdraft.data import db

runner = CliRunner()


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
    # Satisfy every blocking condition: credentials, league.toml, and full
    # resolution coverage (Yahoo token is deliberately NOT required -- see report).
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


def test_players_pull_does_not_crash_without_credentials():
    result = runner.invoke(app, ["players", "pull"])
    assert result.exception is None


def test_identity_resolve_does_not_crash_without_credentials():
    result = runner.invoke(app, ["identity", "resolve"])
    assert result.exception is None


def test_identity_review_renders_without_yahoo_credential():
    result = runner.invoke(app, ["identity", "review"])
    assert result.exception is None
    assert result.exit_code == 0


def test_coverage_report_computes_percentage(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    con.executemany(
        "INSERT INTO resolution_log (run_id, source, source_player_id, source_name,"
        " chosen_uid, method, confidence, runner_up_uid, runner_up_score, outcome, decided_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, now())",
        [
            ["r1", "yahoo", "1", "A", "p00001", "exact", 0.9, None, None, "resolved"],
            ["r1", "yahoo", "2", "B", "p00002", "exact", 0.9, None, None, "resolved"],
            ["r1", "yahoo", "3", "C", None, "fuzzy", 0.0, None, None, "unresolved"],
        ],
    )
    rep = coverage_report(con)
    assert rep["total"] == 3
    assert rep["resolved"] == 2
    assert rep["pct"] == pytest.approx(66.67, abs=0.01)


def test_coverage_report_zero_players_no_division_error(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    rep = coverage_report(con)
    assert rep == {"total": 0, "resolved": 0, "pct": 0.0, "blocking": 0}


def test_no_command_prints_a_secret_value(cfg, monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", "super-secret-client-id-value")
    monkeypatch.setenv("YAHOO_CLIENT_SECRET", "super-secret-value")
    monkeypatch.setenv("FANTASYPROS_API_KEY", "super-secret-fp-key")
    for args in (["doctor"], ["auth", "status"], ["auth", "login"]):
        result = runner.invoke(app, args, input="\n")
        assert "super-secret-client-id-value" not in result.stdout
        assert "super-secret-value" not in result.stdout
        assert "super-secret-fp-key" not in result.stdout
