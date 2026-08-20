import types
import duckdb
import pytest
from typer.testing import CliRunner

from ffdraft import cli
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
