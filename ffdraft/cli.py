"""ffdraft CLI. `doctor` is the pre-draft preflight and exists from day one.

Tasks 12-15 (ffdraft.auth.*, the Yahoo OAuth adapter, and the league pull/show
wiring that depends on it) are not implemented yet -- they are blocked on a
Yahoo developer credential. Every command that needs them imports them lazily,
inside the command function, guarded by _require_yahoo_auth()/_require_league().
That keeps a missing `ffdraft/auth/` package from taking down commands that do
not need it (doctor, identity resolve/review, players pull, data purge all work
today). Once Tasks 12-15 land, the lazy imports simply start succeeding and no
CLI code needs to change -- see the report for details.
"""
from __future__ import annotations

import pathlib
from datetime import datetime, timezone

import duckdb
import httpx
import polars as pl
import typer

from ffdraft import pipeline
from ffdraft.config import load_config
from ffdraft.data import db, retention
from ffdraft.data.ratelimit import RateLimiter
from ffdraft.identity import resolve as rz
from ffdraft.identity.review import build_review, render_review
from ffdraft.engine import board as board_engine
from ffdraft.engine import recommend
from ffdraft.engine import roster as roster_mod
from ffdraft.engine import types as engine_types
from ffdraft.projections import ensemble
from ffdraft.scoring import export, rules

app = typer.Typer(help="Fantasy football draft agent -- Phase 0 foundations.")
auth_app = typer.Typer(help="Yahoo authentication.")
league_app = typer.Typer(help="League settings and scoring.")
players_app = typer.Typer(help="Player universe pulls.")
projections_app = typer.Typer(help="Player projection pulls.")
identity_app = typer.Typer(help="Player identity resolution.")
board_app = typer.Typer(help="The draft board / cheat sheet.")
data_app = typer.Typer(help="Snapshot and retention management.")
history_app = typer.Typer(help="Historical actuals pulls.")
backtest_app = typer.Typer(help="Historical projection + ADP pulls for the backtest.")
adp_app = typer.Typer(help="ADP pulls (FantasyFootballCalculator).")
draft_app = typer.Typer(help="Live draft.")

app.add_typer(auth_app, name="auth")
app.add_typer(league_app, name="league")
app.add_typer(players_app, name="players")
app.add_typer(projections_app, name="projections")
app.add_typer(identity_app, name="identity")
app.add_typer(board_app, name="board")
app.add_typer(data_app, name="data")
app.add_typer(history_app, name="history")
app.add_typer(backtest_app, name="backtest")
app.add_typer(adp_app, name="adp")
app.add_typer(draft_app, name="draft")

#: Message shown for any command that needs Tasks 12-15 (Yahoo auth / league pull),
#: which are not implemented yet -- blocked on a Yahoo developer credential.
_NOT_BUILT_MSG = (
    "'{command}' needs Yahoo integration that is not built yet (Tasks 12-15 are"
    " blocked on a Yahoo developer credential -- see docs/DEFERRED.md #1). Nothing"
    " to run here."
)


def _ctx():
    try:
        cfg = load_config()
    except PermissionError as exc:
        # load_config() calls data_dir.mkdir() before this function's own
        # try/except starts, so an unwritable parent directory (ACL deny-write,
        # read-only filesystem) otherwise dumps a raw traceback from every
        # command, doctor included -- the opposite of a preflight. Every other
        # DB-open failure below is already reported readably; match that shape.
        typer.echo(f"Cannot create the data directory ({exc.filename or 'data/'}):")
        typer.echo(f"  {type(exc).__name__}: {exc}")
        typer.echo(
            "Check that the parent directory is writable, then re-run."
        )
        raise typer.Exit(1) from exc
    try:
        con = db.connect(cfg)
    except duckdb.IOException as exc:
        # A corrupt or unreadable cache file otherwise dumps a raw traceback from
        # every command, doctor included -- the opposite of a preflight. The DB is
        # only a cache (Parquet snapshots are truth), so say so and name the file.
        #
        # Scoped to connect() and to IOException on purpose: a ParserException out
        # of apply_schema() is a bug in our own DDL, not a damaged file, and
        # telling someone to delete a healthy database to fix a code bug sends
        # them round a loop that cannot work.
        typer.echo(f"Cannot open the database at {cfg.db_path}:")
        typer.echo(f"  {type(exc).__name__}: {exc}")
        typer.echo(
            "The DuckDB file is a rebuildable cache -- delete it and re-run to"
            " recreate it from the Parquet snapshots."
        )
        raise typer.Exit(1) from exc
    db.apply_schema(con)
    # Retention runs on every invocation so the 24h rule holds without anyone remembering it.
    retention.purge_expired(cfg, con)
    return cfg, con


#: The modules Tasks 12/13 will provide. Absence of exactly these means
#: "not built yet"; any other missing module is a real bug.
_YAHOO_MODULE_NAMES = frozenset(
    {"ffdraft.auth", "ffdraft.auth.yahoo_oauth", "ffdraft.auth.token_store"}
)


def _yahoo_auth_modules():
    """Lazily import the Task 12/13 modules. Returns None if they don't exist yet.

    Imported inside the function (not at module scope) so that a missing
    ffdraft/auth/ package cannot break commands that never touch Yahoo, such as
    `doctor` or `identity review`. Once Tasks 12-15 land, this import starts
    succeeding automatically -- no caller needs to change.
    """
    try:
        from ffdraft.auth import yahoo_oauth as yo
        from ffdraft.auth.token_store import TokenStore
    except ModuleNotFoundError as exc:
        # Only "the Task 12/13 modules are absent" means not-built-yet. A bare
        # `except ModuleNotFoundError` also swallows a genuine bug INSIDE those
        # modules once they exist -- a typo'd import or a missing dependency
        # would be reported as "needs a Yahoo credential", sending the reader
        # after the wrong problem. Anything else re-raises.
        if exc.name not in _YAHOO_MODULE_NAMES:
            raise
        return None
    return yo, TokenStore


def _fail_not_built(command: str) -> None:
    typer.echo(_NOT_BUILT_MSG.format(command=command))
    raise typer.Exit(1)


@auth_app.command("login")
def auth_login() -> None:
    """Run the oob flow: open the consent page, then paste the code back."""
    modules = _yahoo_auth_modules()
    if modules is None:
        _fail_not_built("auth login")
    yo, TokenStore = modules

    import secrets
    import webbrowser

    import httpx

    cfg, _ = _ctx()
    if not cfg.yahoo_client_id or not cfg.yahoo_client_secret:
        typer.echo("YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET missing from .env")
        raise typer.Exit(1)

    state = secrets.token_urlsafe(16)
    url = yo.build_authorize_url(cfg.yahoo_client_id, state)
    typer.echo(f"Opening:\n  {url}\n")
    webbrowser.open(url)
    code = typer.prompt("Paste the authorization code Yahoo displayed").strip()

    with httpx.Client() as client:
        bundle = yo.exchange_code(cfg.yahoo_client_id, cfg.yahoo_client_secret, code, client=client)
    TokenStore(cfg).save(bundle)

    typer.echo(f"Saved. Granted scope: {bundle.granted_scope or '(none reported)'}")
    typer.echo(f"Write scope granted: {yo.has_write_scope(bundle)}")


@auth_app.command("status")
def auth_status() -> None:
    """Token validity, expiry, and the granted scope (the Phase 6 scope probe)."""
    modules = _yahoo_auth_modules()
    if modules is None:
        _fail_not_built("auth status")
    yo, TokenStore = modules

    cfg, _ = _ctx()
    bundle = TokenStore(cfg).load()
    if bundle is None:
        typer.echo("no stored token -- run `ffdraft auth login`")
        raise typer.Exit(1)
    typer.echo(f"expired:      {bundle.is_expired()}")
    typer.echo(f"granted_scope: {bundle.granted_scope or '(none reported)'}")
    typer.echo(f"write_scope:   {yo.has_write_scope(bundle)}")


@league_app.command("pull")
def league_pull() -> None:
    """Pull league settings and scoring rules from Yahoo into league.toml."""
    modules = _yahoo_auth_modules()
    if modules is None:
        _fail_not_built("league pull")
    # No further implementation exists yet -- Task 14/15 build the Yahoo league
    # adapter and league.toml writer. This is reached only once those modules
    # are importable, at which point this shell needs real wiring.
    _fail_not_built("league pull")


@league_app.command("show")
def league_show() -> None:
    """Print this league's exact scoring rules (exit criterion 2)."""
    cfg, _ = _ctx()
    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- run `ffdraft league pull` first")
        raise typer.Exit(1)
    typer.echo(cfg.league_toml.read_text(encoding="utf-8"))


@players_app.command("pull")
def players_pull() -> None:
    """Pull every configured player-universe source into a snapshot.

    Thin caller: all the real work (fetch/to_records per adapter, writing
    snapshots, loading player_attributes, per-source failure isolation) lives
    in ffdraft.pipeline.pull_all so it is reachable by tests without going
    through CliRunner (docs/DEFERRED.md #3.1).
    """
    cfg, con = _ctx()
    # No season config knob exists yet (nothing else in Config needs one) --
    # the current calendar year is the only defensible default for "this
    # draft's season" until a real one is introduced.
    season = datetime.now(timezone.utc).year

    with httpx.Client() as client:
        results = pipeline.pull_all(
            cfg, con, client=client, season=season, limiter=RateLimiter(),
            api_key=cfg.fantasypros_api_key,
        )

    failed = [r for r in results if r.error is not None]
    for r in results:
        if r.error is not None:
            typer.echo(f"  {r.source:<12} FAILED: {r.error}")
        else:
            line = f"  {r.source:<12} {r.row_count} rows -> snapshot {r.snapshot_id}"
            if r.skipped_null_id:
                # Fail-closed rows (null source_player_id), not a crash -- see
                # pipeline._load_player_attributes. Surfaced here so a source
                # quietly dropping rows shows up in the summary a human reads,
                # not just in a return value nobody looks at.
                line += f" ({r.skipped_null_id} skipped: null source_player_id)"
            if r.skipped_duplicate_id:
                # Same fail-closed policy, different upstream cause -- see
                # PullResult.skipped_duplicate_id. Worded distinctly from the
                # null-id case above (and appended as its own parenthetical,
                # not merged into it) so the two are never conflated when
                # both are non-zero on the same line.
                line += f" ({r.skipped_duplicate_id} skipped: duplicate source_player_id)"
            typer.echo(line)
            if r.adp_error:
                # FantasyPros only: the players snapshot above succeeded, but
                # the ADP/consensus-rankings half of the pull did not -- see
                # PullResult.adp_error's docstring for why this is reported
                # rather than folded into a source failure. Surfaced the same
                # way skipped_null_id is: in the human-read summary, not just
                # a field nobody looks at.
                typer.echo(f"    ADP snapshot FAILED: {r.adp_error}")

    if failed:
        typer.echo(f"\n{len(failed)} of {len(results)} source(s) failed.")
        raise typer.Exit(1)
    typer.echo(f"\nAll {len(results)} source(s) pulled successfully.")


@adp_app.command("pull")
def adp_pull(
    teams: int = typer.Option(
        12, "--teams", help="League size. A 10-team ADP is a different population from a 12-team one."
    ),
    year: int = typer.Option(
        None, "--year", help="Draft season. Defaults to the current calendar year."
    ),
) -> None:
    """Pull FantasyFootballCalculator's ADP -- the only source with a stddev.

    Thin caller: the fetch, parse and snapshot live in
    pipeline.pull_ffcalculator_adp so they are reachable by tests without
    going through CliRunner (docs/DEFERRED.md #3.1).

    Writes under the entity `adp_ffcalculator`, NOT the shared `adp` -- see
    pipeline.FFCALCULATOR_ADP_ENTITY.

    ADP data courtesy of Fantasy Football Calculator
    (https://fantasyfootballcalculator.com).
    """
    cfg, con = _ctx()
    season = year if year is not None else datetime.now(timezone.utc).year

    with httpx.Client() as client:
        meta = pipeline.pull_ffcalculator_adp(
            cfg, con, client=client, teams=teams, year=season,
            limiter=RateLimiter(),
        )

    frame = pl.read_parquet(pathlib.Path(cfg.root) / meta.path / "data.parquet")
    with_stdev = int(frame["adp_stdev"].is_not_null().sum())
    median_drafts = frame["times_drafted"].median()

    typer.echo(
        f"  ffcalculator  {meta.row_count} rows -> snapshot {meta.snapshot_id}"
    )
    typer.echo(f"    teams={teams} year={season} entity={meta.entity}")
    # The stddev count is the headline number, not a detail: this source is
    # ingested for its dispersion alone, so a frame that arrived without one
    # has failed at the only job it has, however many rows it carries.
    typer.echo(f"    adp_stdev present on {with_stdev} of {meta.row_count} rows")
    if with_stdev < meta.row_count:
        typer.echo(
            f"    WARNING: {meta.row_count - with_stdev} row(s) have NO dispersion."
            " `survival` cannot fit a curve for those players from this source."
        )
    typer.echo(f"    median times_drafted: {median_drafts}")


@projections_app.command("pull")
def projections_pull() -> None:
    """Pull season projections from every source into a snapshot + player_projections.

    Thin caller: all the real work (per-position fetches, to_records, writing
    snapshots, the read-only identity join, per-source failure isolation) lives
    in ffdraft.pipeline.pull_projections so it is reachable by tests without
    going through CliRunner (docs/DEFERRED.md #3.1).

    This command READS player_xref -- it never assigns a player_uid. Run
    `ffdraft players pull` and `ffdraft identity resolve` first, or every
    projection row will land in the skipped-unresolved count with nothing
    loaded.
    """
    cfg, con = _ctx()
    # Same defensible default as players_pull: no season config knob exists,
    # so the current calendar year is "this draft's season".
    season = datetime.now(timezone.utc).year

    with httpx.Client() as client:
        results = pipeline.pull_projections(
            cfg, con, client=client, season=season, limiter=RateLimiter(),
            api_key=cfg.fantasypros_api_key,
        )

    failed = [r for r in results if r.error is not None]
    for r in results:
        if r.error is not None:
            typer.echo(f"  {r.source:<12} FAILED: {r.error}")
        else:
            line = f"  {r.source:<12} {r.row_count} players -> snapshot {r.snapshot_id}"
            if r.skipped_unresolved:
                # Fail-closed rows: a source id with no player_xref entry is
                # skipped rather than loaded under an invented uid (see
                # pipeline._load_projections). Surfaced here so a source
                # quietly loading nothing shows up in the summary a human
                # reads, with the actual remedy named -- the overwhelmingly
                # common cause is that identity resolve has not been run.
                line += (
                    f" ({r.skipped_unresolved} skipped: no player_xref entry"
                    " -- run `ffdraft identity resolve`)"
                )
            if r.skipped_duplicate_id:
                # A DIFFERENT loss with a DIFFERENT cause, so it gets its own
                # phrase rather than being folded into the count above:
                # FantasyPros and Sleeper are pulled per position and the
                # frames concatenated, so one player appearing under two
                # positions repeats an id. First occurrence wins (see
                # pipeline._load_projections); the drop is reported rather
                # than silent, because the alternative -- a primary-key
                # collision mid-executemany -- used to abort the whole source
                # and leave a partial board behind.
                line += (
                    f" ({r.skipped_duplicate_id} skipped: duplicate"
                    " source_player_id -- first occurrence kept)"
                )
            typer.echo(line)

    if failed:
        typer.echo(f"\n{len(failed)} of {len(results)} source(s) failed.")
        raise typer.Exit(1)
    typer.echo(f"\nAll {len(results)} source(s) pulled successfully.")
    # Name the next step explicitly: the ensemble is a separate command (see
    # projections_ensemble for why it is not folded in here), and a user who
    # stops at a successful pull has an empty projection_ensemble and no board.
    typer.echo("  Next: `ffdraft projections ensemble` to build the ensemble.")


@projections_app.command("ensemble")
def projections_ensemble(
    season: int = typer.Option(
        None, "--season",
        help="Season to aggregate. Defaults to the NEWEST season present,"
             " never merely the newest as_of.",
    ),
) -> None:
    """Aggregate the newest `projections pull` into projection_ensemble.

    THE MISSING LINK between `projections pull` and `board export`.
    `ensemble.aggregate` previously had no caller outside the test suite, so a
    user who ran the documented flow got a fully loaded `player_projections`,
    an empty `projection_ensemble`, and a `board export` that failed while
    telling them to "build the ensemble first" -- something the CLI offered no
    way to do. Every unit was correct and the deliverable was unreachable.

    A SEPARATE command rather than an automatic tail on `projections pull`,
    deliberately. `pull` isolates per-source failures and exits non-zero when
    any source fails, but the surviving sources rows are still loaded --
    aggregating automatically there would silently build a consensus board out
    of a partial pull, and the resulting `source_count` would understate
    thinness on exactly the players whose missing source is the reason to
    distrust them. Keeping it separate means the operator sees the pull
    summary, decides whether a partial pull is acceptable, and then builds. It
    is also what makes the step re-runnable on its own after a fixed
    `identity resolve`, without re-pulling the network.

    The snapshot aggregated is the newest `as_of` WITHIN THE NEWEST SEASON --
    "what we know right now about the season we are drafting", matching
    `board export`'s own newest-snapshot rule. Season travels with that row
    rather than being re-derived from the calendar, so the ensemble is always
    built over the pull it names.

    SEASON FIRST, as_of SECOND -- deliberately, and NOT the other way round.
    This previously selected with a global `ORDER BY as_of DESC, season DESC`,
    which is only equivalent while player_projections holds the live board
    alone. `ffdraft backtest pull` loads HISTORICAL seasons with a pull
    timestamp NEWER than the live board's, so that ordering silently retargeted
    the whole command at a backtest season -- measured on the real DB, it would
    have rebuilt the ensemble for 2025 from FantasyPros alone (source_count 1,
    NULL stddev for every player), and because `aggregate` returns a non-zero
    row count the `if not written` guard below passes and the CLI reports
    success. That is the Phase 1 single-source defect reached by a route no
    unit test could see. Ordering by season first makes a historical season
    unreachable by default; `--season` makes reaching one deliberate and
    explicit, so a caller can never aggregate a backtest season while
    believing they aggregated the live board.

    Thin caller: the aggregation itself lives in
    ffdraft.projections.ensemble.aggregate so it stays reachable by tests
    without going through CliRunner (docs/DEFERRED.md #3.1).
    """
    _cfg, con = _ctx()

    if season is None:
        newest = con.execute(
            "SELECT season, as_of FROM player_projections"
            " ORDER BY season DESC, as_of DESC LIMIT 1"
        ).fetchone()
        if newest is None:
            # Fail closed, and name the real remedy. Writing an empty-but-valid
            # ensemble here would be discovered at the draft table.
            typer.echo(
                "player_projections is empty -- nothing to aggregate. Run"
                " `ffdraft projections pull` first."
            )
            raise typer.Exit(1)
        season, as_of = newest
    else:
        # An explicitly named season still gets its newest as_of, but a season
        # with no rows is a NAMED failure rather than a silent fall-back to
        # some other season -- the fall-back is the whole defect this option
        # exists to close.
        row = con.execute(
            "SELECT as_of FROM player_projections WHERE season = ?"
            " ORDER BY as_of DESC LIMIT 1",
            [season],
        ).fetchone()
        if row is None:
            typer.echo(
                f"no player_projections rows for season={season} -- nothing to"
                " aggregate. Run `ffdraft projections pull` first."
            )
            raise typer.Exit(1)
        (as_of,) = row

    written = ensemble.aggregate(con, season=season, as_of=as_of)
    if not written:
        # aggregate() found the snapshot but produced no rows. Fail closed
        # rather than reporting a cheerful "wrote 0 rows" that board export
        # would then trip over with a different message.
        typer.echo(
            f"aggregated 0 rows for season={season} as_of={as_of.isoformat()}"
            " -- nothing to score. Check `ffdraft projections pull` output."
        )
        raise typer.Exit(1)

    sources = con.execute(
        "SELECT count(DISTINCT source) FROM player_projections"
        " WHERE season = ? AND as_of = ?",
        [season, as_of],
    ).fetchone()[0]
    players = con.execute(
        "SELECT count(DISTINCT player_uid) FROM projection_ensemble"
        " WHERE season = ? AND as_of = ?",
        [season, as_of],
    ).fetchone()[0]

    typer.echo(
        f"wrote {written} ensemble row(s) for {players} player(s)"
        f" over {sources} source(s)"
        f" (season={season} as_of={as_of.isoformat()})"
    )
    typer.echo("  Next: `ffdraft board export` to write the cheat sheet.")


@history_app.command("pull")
def history_pull(
    season: list[int] = typer.Option(
        None, "--season",
        help="Season(s) to pull. Repeatable. Defaults to 2022-2025.",
    ),
) -> None:
    """Pull nflverse weekly actuals into a snapshot + historical_stats.

    Thin caller: all the real work (fetch/validate/to_records per season,
    writing snapshots, the read-only identity join, per-season failure
    isolation) lives in ffdraft.pipeline.pull_historical so it is reachable by
    tests without going through CliRunner (docs/DEFERRED.md #3.1).

    This command READS the registry CSV (via Registry.load), resolving each
    row's nflverse id against RegistryEntry.gsis_id -- it never assigns a
    player_uid. Run `ffdraft players pull` and `ffdraft identity resolve`
    first, or every historical row will land in the skipped-unresolved count
    with nothing loaded.
    """
    cfg, con = _ctx()
    seasons = season if season else None

    # follow_redirects=True: nflverse's release assets 302 from
    # github.com/.../releases/download/... to a signed
    # release-assets.githubusercontent.com URL. httpx defaults to NOT
    # following redirects, which otherwise surfaces as a bare
    # "302 Found" HTTPStatusError with no data pulled at all.
    with httpx.Client(follow_redirects=True) as client:
        results = pipeline.pull_historical(cfg, con, client=client, seasons=seasons)

    failed = [r for r in results if r.error is not None]
    for r in results:
        if r.error is not None:
            typer.echo(f"  {r.season} FAILED: {r.error}")
        else:
            line = f"  {r.season} {r.row_count} rows -> snapshot {r.snapshot_id}"
            if r.skipped_unresolved:
                # Fail-closed rows: a source id with no player_xref entry is
                # skipped rather than loaded under an invented uid (see
                # pipeline._load_historical). Surfaced here so a season
                # quietly losing rows shows up in the summary a human reads,
                # with the actual remedy named.
                line += (
                    f" ({r.skipped_unresolved} skipped: no player_xref entry"
                    " -- run `ffdraft identity resolve`)"
                )
            typer.echo(line)

    if failed:
        typer.echo(f"\n{len(failed)} of {len(results)} season(s) failed.")
        raise typer.Exit(1)
    typer.echo(f"\nAll {len(results)} season(s) pulled successfully.")
    typer.echo("  Next: `ffdraft board value` to compute positional value.")


@backtest_app.command("pull")
def backtest_pull(
    season: list[int] = typer.Option(
        None, "--season",
        help="Season(s) to pull. Repeatable. Defaults to 2022-2025.",
    ),
) -> None:
    """Pull historical FantasyPros projections + ADP for the backtest.

    Thin caller: all the real work (per-position fetches, concatenation,
    snapshots, the read-only identity join, the one-as_of-per-season rule, and
    per-season failure isolation) lives in ffdraft.pipeline.pull_backtest_data
    so it is reachable by tests without going through CliRunner
    (docs/DEFERRED.md #3.1).

    This command READS player_xref -- it never assigns a player_uid. Run
    `ffdraft players pull` and `ffdraft identity resolve` first, or every row
    lands in the skipped-unresolved count with nothing loaded.

    Run it ONCE, with no other ffdraft process alive: _load_projections is
    delete-then-insert scoped to (source, season, as_of), so concurrent runs
    can interleave a delete against the other's insert and leave a season
    truncated but plausible-looking (docs/DEFERRED.md 8.1).
    """
    cfg, con = _ctx()
    seasons = season if season else None

    with httpx.Client() as client:
        results = pipeline.pull_backtest_data(
            cfg, con, client=client, seasons=seasons,
            api_key=cfg.fantasypros_api_key, limiter=RateLimiter(),
        )

    failed = [r for r in results if r.error is not None]
    for r in results:
        if r.error is not None:
            typer.echo(f"  {r.source:<6} FAILED: {r.error}")
            continue
        line = f"  {r.source:<6} {r.row_count} rows -> snapshot {r.snapshot_id}"
        if r.skipped_unresolved:
            line += (
                f" ({r.skipped_unresolved} skipped: no player_xref entry"
                " -- run `ffdraft identity resolve`)"
            )
        if r.skipped_duplicate_id:
            line += (
                f" ({r.skipped_duplicate_id} skipped: duplicate"
                " source_player_id -- first occurrence kept)"
            )
        if r.adp_error is not None:
            # Reported, never silent, but NOT counted as a season failure:
            # the projections snapshot above is durable and the rows are
            # loaded. See ProjectionPullResult.adp_error.
            line += f"\n         ADP FAILED: {r.adp_error}"
        typer.echo(line)

    if failed:
        typer.echo(f"\n{len(failed)} of {len(results)} season(s) failed.")
        raise typer.Exit(1)
    typer.echo(f"\nAll {len(results)} season(s) pulled successfully.")
    typer.echo("  Next: `ffdraft board value` to compute positional value.")


@backtest_app.command("run")
def backtest_run(
    season: list[int] = typer.Option(
        ...,
        "--season",
        help=(
            "Backtest season(s) to sweep. Repeatable. REQUIRED -- 2026 has no"
            " actuals and is not a backtest season, so there is no safe"
            " default to fall back on."
        ),
    ),
    strategy: list[str] = typer.Option(
        ...,
        "--strategy",
        help=(
            "Replacement-level strategy to compare. Repeatable:"
            " worst_starter, man_games, adp_cutoff. REQUIRED -- comparing"
            " them is the point of the sweep."
        ),
    ),
    lambda_pair: list[str] = typer.Option(
        ...,
        "--lambda",
        help=(
            "A lambda grid point as EARLY:LATE, e.g. '0:0' for the"
            " ship-lambda=0 posture or '-0.5:0.5' for a live one. Repeatable."
            " REQUIRED -- no lambda is defaulted anywhere in this project."
        ),
    ),
    seed: list[int] = typer.Option(
        ...,
        "--seed",
        help=(
            "Draft seed(s). Repeatable. REQUIRED -- a backtest that cannot"
            " name its seed cannot be replayed."
        ),
    ),
) -> None:
    """Sweep seasons x 12 draft slots x strategies x lambda grid x seeds.

    Writes `backtest_results` and prints the base `run_id`. This is the table
    Task 15 reads to decide which baseline strategy ships and whether the
    lambda risk posture ships at all.

    EVERY AXIS IS REQUIRED AND NOTHING IS DEFAULTED. Spec 6.1 forbids a
    default strategy and a default lambda before the backtest reports, and
    this is the command that produces that report -- so silently supplying
    either here would be the unvalidated choice the rule exists to prevent,
    arriving inside the very run meant to validate it. `--season` is required
    for a different reason: 2026 has no actuals, so a "newest season" default
    would sweep a season with nothing to score against and return zeros for
    every strategy alike.

    THE RETURNED run_id IS A PREFIX, NOT THE ROW KEY. `backtest_results`'
    primary key excludes `seed`, so each seed's rows are written under
    `{run_id}-s{seed}`; the `seed` column still carries the real seed. Select
    a whole sweep with `run_id LIKE '<run_id>%'`. See the runner's module
    docstring for the DDL constraint behind this.

    Thin caller: all the real work lives in ffdraft.backtest.runner.run so it
    stays reachable by tests without going through CliRunner (DEFERRED 3.1).
    """
    from ffdraft.backtest import runner as backtest_runner

    cfg, con = _ctx()

    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- cannot backtest without scoring rules.")
        raise typer.Exit(1)
    r = rules.load_rules(cfg.league_toml)

    # Parsed here rather than accepting two parallel --lambda-early/--lambda-late
    # lists: those could be given different lengths, and the pairing would then
    # be silently invented. A single EARLY:LATE token cannot be half-specified.
    profiles: list[engine_types.RiskProfile] = []
    rounds = r.draft_pool_size() // r.teams
    for token in lambda_pair:
        try:
            early_s, late_s = token.split(":")
            early, late = float(early_s), float(late_s)
        except ValueError as exc:
            typer.echo(
                f"cannot parse --lambda {token!r}: expected EARLY:LATE, e.g."
                " '-0.5:0.5' or '0:0'"
            )
            raise typer.Exit(1) from exc
        # `enabled=False` ONLY for the exact zero point, where it is
        # algebraically the identity anyway. Any non-zero pair is a real
        # posture under test and must actually be applied.
        profiles.append(
            engine_types.RiskProfile(
                early, late, rounds, enabled=not (early == 0.0 and late == 0.0)
            )
        )

    try:
        run_id = backtest_runner.run(
            con, r, seasons=tuple(season), strategies=tuple(strategy),
            profiles=tuple(profiles), seeds=tuple(seed), cfg=cfg,
        )
    except ValueError as exc:
        # Every fail-closed condition the runner raises: an unknown strategy,
        # an empty axis, a season with no projections / no actuals / no ADP,
        # and the two primary-key collisions. Each message names its own
        # remedy, so it is reported readably rather than as a raw traceback.
        typer.echo("Cannot run the backtest:")
        typer.echo(f"  {exc}")
        raise typer.Exit(1) from exc

    written = con.execute(
        "SELECT count(*) FROM backtest_results WHERE run_id LIKE ?",
        [f"{run_id}%"],
    ).fetchone()[0]

    typer.echo(f"run_id {run_id}")
    typer.echo(
        f"  {written} row(s): {len(season)} season(s) x {r.teams} draft slots"
        f" x {len(strategy)} strategy(ies) x {len(profiles)} lambda point(s)"
        f" x {len(seed)} seed(s)"
    )
    typer.echo(
        f"  rows are keyed '{run_id}-s<seed>' -- select the whole sweep with"
        f" run_id LIKE '{run_id}%'"
    )
    typer.echo("  Next: Task 15 reads backtest_results to choose the default.")


@backtest_app.command("report")
def backtest_report(
    run_id: str = typer.Option(
        ...,
        "--run-id",
        help=(
            "The base run_id `ffdraft backtest run` printed. It is a PREFIX:"
            " rows are keyed '<run_id>-s<seed>'. REQUIRED -- there is no"
            " 'latest run' default, because a decision this project records"
            " into league.toml must name the run it came from."
        ),
    ),
) -> None:
    """Report the three decisions Phase 2 exists to answer.

    Which replacement-level baseline ships, whether the lambda risk posture
    survives its out-of-sample guard, and what the multi-source ensemble
    question can honestly be answered with. Reads `backtest_results` only --
    it recomputes nothing and pulls nothing.

    THIS COMMAND DECIDES NOTHING ON ITS OWN. It prints what
    `ffdraft.backtest.analysis` computed; the operator transcribes the result
    into league.toml's `[valuation]` section with the run_id that produced it.
    That transcription is the first point at which a default legitimately
    exists in this project (spec 6.1).

    Thin caller: all the real work lives in ffdraft.backtest.analysis so it
    stays reachable by tests without going through CliRunner (DEFERRED 3.1).
    """
    from ffdraft.backtest import analysis

    cfg, con = _ctx()

    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- cannot report without scoring rules.")
        raise typer.Exit(1)
    r = rules.load_rules(cfg.league_toml)

    try:
        winner, frame = analysis.select_baseline(con, run_id)
        profile = analysis.evaluate_risk(con, run_id, r=r)
        verdict = analysis.risk_verdict(con, run_id, r=r)
        folds = analysis.risk_detail(con, run_id)
        sources = analysis.ensemble_vs_single_source(con, run_id)
        per_slot = analysis.baseline_per_slot(con, run_id)
    except ValueError as exc:
        # Every fail-closed condition analysis raises: an unknown run_id, a
        # sweep with no lambda=0 baseline, fewer than two seasons, a season
        # missing grid points, an empty player_projections. Each names its own
        # remedy, so it is reported readably rather than as a raw traceback.
        typer.echo("Cannot report on this backtest run:")
        typer.echo(f"  {exc}")
        raise typer.Exit(1) from exc

    typer.echo(f"run_id prefix {run_id}")

    typer.echo("\n1. BASELINE STRATEGY -- mean roster points, pooled over every")
    typer.echo("   season, draft slot, seed and lambda point.")
    for row in frame.iter_rows(named=True):
        sd = row["sd_roster_points"]
        # Null is not zero: a single observation has NO spread, and printing
        # 0.00 would read as "perfectly consistent".
        sd_s = "n/a" if sd is None else f"{sd:.2f}"
        typer.echo(
            f"   {row['strategy']:<14} mean {row['mean_roster_points']:9.2f}"
            f"  sd {sd_s:>8}  min {row['min_roster_points']:8.2f}"
            f"  max {row['max_roster_points']:8.2f}  n {row['n']}"
        )
    typer.echo(f"   -> winner: {winner}")

    # THE MARGIN AGAINST THE SPREAD, not the margin alone. A winner whose lead
    # is a fraction of its own dispersion has not been shown to be better --
    # and `runner.ADP_NOISE_SD` is an unfit placeholder, so a narrow margin
    # here is doubly not a result. Task 16 needs this stated, not implied.
    ranked = frame.sort("mean_roster_points", descending=True).to_dicts()
    if len(ranked) > 1:
        margin = ranked[0]["mean_roster_points"] - ranked[1]["mean_roster_points"]
        sd = ranked[0]["sd_roster_points"]
        typer.echo(
            f"   -> margin over {ranked[1]['strategy']}: {margin:.2f} points"
        )
        if sd:
            typer.echo(
                f"      that is {margin / sd:.3f} x the winner's own spread"
                f" ({sd:.2f})"
            )
            if margin < sd:
                typer.echo(
                    "      NOTE: the margin is INSIDE the spread -- these"
                    " strategies are not separated by this backtest."
                )

    # THE PER-SLOT PICTURE, and why it is printed right here. When the pooled
    # margin lands inside the spread (as it does on the shipped run), the
    # pooled table alone does not justify the winner -- so the seat-by-seat
    # record is the stronger half of the evidence and must be shown next to
    # the weaker half, not left for a reader to recompute. You draft from ONE
    # seat, not from the average of twelve.
    slots_won: dict[str, int] = {}
    for row in per_slot.filter(pl.col("is_slot_best")).iter_rows(named=True):
        slots_won[row["strategy"]] = slots_won.get(row["strategy"], 0) + 1
    total_slots = per_slot["draft_slot"].n_unique()

    typer.echo(
        "\n   PER-SLOT (each draft seat scored separately; you draft from one"
        " seat, not the average):"
    )
    for strategy, won in sorted(
        slots_won.items(), key=lambda kv: (-kv[1], kv[0])
    ):
        typer.echo(f"      {strategy:<14} best in {won} of {total_slots} slots")
    for strategy in frame["strategy"].to_list():
        if strategy not in slots_won:
            typer.echo(
                f"      {strategy:<14} best in 0 of {total_slots} slots"
            )

    typer.echo("\n2. RISK POSTURE (lambda) -- fit on n-1 seasons, scored on the")
    typer.echo("   held-out season, rotated. Spec 5.6's guard.")
    for row in folds.iter_rows(named=True):
        typer.echo(
            f"   holdout {row['held_out_season']}: fitted"
            f" {row['fitted_lambda_early']:g}:{row['fitted_lambda_late']:g}"
            f"  train {row['train_mean']:.2f}"
            f"  oos {row['held_out_fitted']:.2f} vs zero"
            f" {row['held_out_zero']:.2f}  margin {row['margin']:+.2f}"
        )
    # THREE OUTCOMES, NOT TWO. `enabled=False` conflates "we measured lambda
    # and it lost" with "lambda was never applied at all", and those are
    # different findings with different next steps -- see analysis.risk_verdict.
    if verdict == "accepted":
        typer.echo(
            f"   -> SHIPS: lambda {profile.lambda_early:g}:{profile.lambda_late:g}"
            f" over {profile.rounds} rounds"
        )
    elif verdict == "rejected":
        typer.echo(
            "   -> DISABLED: the fitted lambda was applied and did not beat"
            " lambda=0 out of sample."
        )
        typer.echo(
            "      The board ships unadjusted. A tuning parameter that cannot"
            " demonstrate value is a liability, not a feature."
        )
    else:
        typer.echo(
            "   -> DISABLED (INAPPLICABLE): every lambda grid point scored"
            " IDENTICALLY, so lambda was never actually applied."
        )
        typer.echo(
            "      This is NOT evidence that risk posture does not help -- it"
            " is no evidence either way."
        )
        typer.echo(
            "      Cause: adjusted_vor = vor + lambda(round) * dispersion, and"
            " `dispersion` is the CROSS-SOURCE spread, which is NULL on every"
        )
        typer.echo(
            "      2022-2025 row because those seasons have a single source"
            " (one source cannot disagree with itself). Same root cause as"
        )
        typer.echo(
            "      decision 3 below. Lambda cannot be validated until a"
            " backtest season has multiple sources."
        )

    typer.echo("\n3. ENSEMBLE vs SINGLE SOURCE -- parent spec open question 3.")
    for row in sources.iter_rows(named=True):
        typer.echo(
            f"   {row['season']}  sources {row['source_count']}"
            f" ({row['sources']})  actuals"
            f" {'yes' if row['has_actuals'] else 'no ':<3}"
            f"  comparable {'YES' if row['comparable'] else 'no'}"
        )
        typer.echo(f"        {row['reason']}")
    backtestable = sources.filter(
        pl.col("comparable") & pl.col("has_actuals")
    ).height
    if not backtestable:
        typer.echo(
            "   -> NOT ANSWERABLE on this data. No season has both multiple"
            " sources and actuals to score them against, so the 'ensemble' on"
            " every backtestable season IS its single source. This is a"
            " finding about the data, not a computation that failed."
        )
    else:
        typer.echo(f"   -> {backtestable} season(s) can support the comparison.")

    typer.echo(
        "\n  Next: record the winning strategy and the RiskProfile in"
        " league.toml's [valuation] section, with this run_id and today's"
        " date. See spec 6.1."
    )


@identity_app.command("resolve")
def identity_resolve() -> None:
    """Build player_xref from every configured source and log every decision.

    Thin caller: all the real work (newest-snapshot selection, registry
    seeding, per-source resolution, resolution_log/player_xref/player_attributes
    writes) lives in ffdraft.pipeline.resolve_all so it is reachable by tests
    without going through CliRunner (docs/DEFERRED.md #3.1/#3.2).
    """
    cfg, con = _ctx()
    summary = pipeline.resolve_all(cfg, con)

    if not summary.ran:
        typer.echo(
            f"run_id={summary.run_id} registry={summary.registry_size}"
            " -- no snapshots found. Run `ffdraft players pull` first."
        )
        return

    for source, counts in summary.by_source.items():
        parts = " ".join(f"{outcome}={n}" for outcome, n in sorted(counts.items()))
        typer.echo(f"  {source:<12} {parts}")

    typer.echo(
        f"\nrun_id={summary.run_id} registry={summary.registry_size}"
        f" resolved={summary.total_resolved} escalated={summary.total_escalated}"
    )
    if summary.attribute_update_collisions:
        typer.echo(
            f"  {summary.attribute_update_collisions} player_attributes row(s) could not be"
            " updated to their resolved uid (primary-key collision) -- see report"
        )


@identity_app.command("review")
def identity_review() -> None:
    """The review list: blocking, ambiguous, low-confidence, informational."""
    cfg, con = _ctx()
    # resolution_log accumulates one full row set per historical `identity
    # resolve` run BY DESIGN (run_id + decided_at distinguish them) -- it is
    # an audit trail, not a current-state table. Selecting the whole table
    # with no run_id filter re-materializes every decision once per run ever
    # logged: after a second resolve, every override line doubled and the
    # blocking count silently diverged from `doctor`'s (which measures
    # coverage from player_xref/draft_relevant_ids, never resolution_log, so
    # it never had this bug). The newest run_id BY decided_at is the only
    # sensible "current" answer -- older runs are history, not the live
    # picture review exists to hand a human right now.
    newest_run_id = con.execute(
        "SELECT run_id FROM resolution_log ORDER BY decided_at DESC LIMIT 1"
    ).fetchone()
    rows = (
        con.execute(
            "SELECT source, source_player_id, source_name, chosen_uid, method, confidence,"
            " runner_up_uid, runner_up_score, outcome FROM resolution_log WHERE run_id = ?",
            [newest_run_id[0]],
        ).fetchall()
        if newest_run_id is not None
        else []
    )
    decisions = [
        rz.Decision(source=r[0], source_player_id=r[1], source_name=r[2], chosen_uid=r[3],
                    method=r[4], confidence=r[5], runner_up_uid=r[6], runner_up_score=r[7],
                    outcome=r[8])
        for r in rows
    ]
    # Real draft-relevance, not the previous `build_review(decisions)` call
    # with no relevance set at all -- which made EVERY unresolved player
    # classify informational and left `blocking` permanently empty
    # (docs/DEFERRED.md #2.2). cov.relevant_tuples is None-safe here: when
    # coverage is not measurable (no ADP snapshot yet), pipeline.coverage
    # returns an empty relevant_tuples, and build_review already treats an
    # empty/None relevance set identically -- everything falls to
    # informational rather than blocking, which is correct: with no ADP data
    # there is no basis to call anything draft-relevant yet.
    cov = pipeline.coverage(cfg, con)
    typer.echo(render_review(build_review(decisions, cov.relevant_tuples)))


@board_app.command("value")
def board_value(
    strategy: str = typer.Option(
        ...,
        "--strategy",
        help=(
            "Replacement-level strategy: worst_starter, man_games, or"
            " adp_cutoff. REQUIRED -- there is no default until the Task 15"
            " backtest reports which one wins, so that an unvalidated choice"
            " cannot silently become the shipped board."
        ),
    ),
    season: int = typer.Option(
        None,
        "--season",
        help=(
            "Season to value. Defaults to the NEWEST season in"
            " projection_ensemble, never merely the newest as_of."
        ),
    ),
) -> None:
    """Build the valued draft board (VOR, tiers, uncertainty) into player_value.

    `--strategy` is REQUIRED and has no default, deliberately (spec 6.1). The
    three replacement-level strategies price the board differently and none of
    them has been validated yet; Task 15's backtest reports which one wins and
    writes the first legitimate default, with the run_id that produced it.
    Until then a caller must choose explicitly, so an unvalidated strategy
    cannot silently become the board a human drafts from.

    RISK IS OFF HERE, and that is also spec 6.1 rather than an oversight.
    `lambda_early` / `lambda_late` are fit by the backtest and never asserted,
    so this command passes `RiskProfile(0.0, 0.0, ..., enabled=False)` -- the
    ship-lambda=0 path (spec 5.6), under which `adjusted_vor` comes out
    algebraically equal to `vor`. Inventing a lambda here would bake an
    unvalidated risk posture into every row and prejudge the exact question
    the backtest exists to answer.

    SEASON FIRST, as_of SECOND -- the same ordering rule, and for the same
    measured reason, as `projections ensemble`: `ffdraft backtest pull` loads
    HISTORICAL seasons with a pull timestamp NEWER than the live board's, so a
    global `ORDER BY as_of DESC` silently retargets the command at a backtest
    season while the operator believes they valued the live board.

    Thin caller: all the real work lives in ffdraft.engine.board.build so it
    stays reachable by tests without going through CliRunner (DEFERRED 3.1).
    """
    cfg, con = _ctx()

    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- cannot value without scoring rules.")
        raise typer.Exit(1)
    r = rules.load_rules(cfg.league_toml)

    try:
        engine_types.validate_strategy(strategy)
    except ValueError as exc:
        typer.echo(f"{exc}")
        raise typer.Exit(1) from exc

    if season is None:
        newest = con.execute(
            "SELECT season, as_of FROM projection_ensemble"
            " ORDER BY season DESC, as_of DESC LIMIT 1"
        ).fetchone()
        if newest is None:
            typer.echo(
                "projection_ensemble is empty -- nothing to value. Run"
                " `ffdraft projections pull` then `ffdraft projections"
                " ensemble` first."
            )
            raise typer.Exit(1)
        season, as_of = newest
    else:
        row = con.execute(
            "SELECT as_of FROM projection_ensemble WHERE season = ?"
            " ORDER BY as_of DESC LIMIT 1",
            [season],
        ).fetchone()
        if row is None:
            typer.echo(
                f"no projection_ensemble rows for season={season} -- nothing"
                " to value. Run `ffdraft projections ensemble --season"
                f" {season}` first."
            )
            raise typer.Exit(1)
        (as_of,) = row

    # NO SILENT LAMBDA. See the docstring: this is the explicit ship-lambda=0
    # profile, not a default risk posture, and it is constructed here at the
    # call site so it is visible rather than hidden behind a module constant
    # that a later reader could mistake for a fitted value.
    profile = engine_types.RiskProfile(0.0, 0.0, r.draft_pool_size() // r.teams,
                                       enabled=False)

    try:
        frame = board_engine.build(
            con, r, season=season, as_of=as_of, strategy=strategy,
            profile=profile, cfg=cfg,
        )
    except ValueError as exc:
        # Fail-closed conditions from build (empty snapshot, a uid with no
        # registry position, a missing ADP snapshot for adp_cutoff). Reported
        # readably rather than as a raw traceback; each message names its own
        # remedy.
        typer.echo("Cannot value the board:")
        typer.echo(f"  {exc}")
        raise typer.Exit(1) from exc

    rated = frame.filter(frame["vor"].is_not_null()).height
    unadjusted = int(frame["risk_unadjusted"].sum())

    typer.echo(
        f"valued {frame.height} player(s) for season={season}"
        f" as_of={as_of.isoformat()} strategy={strategy}"
    )
    typer.echo(f"  {rated} with a replacement level (non-null vor)")
    typer.echo(
        f"  {unadjusted} row(s) carry risk_unadjusted=true (no cross-source"
        " dispersion was measurable, so no risk adjustment was applied;"
        " they never outrank an equally valued measured player)"
    )
    typer.echo(
        "  NOTE: return-yardage points are MODELED (a naive prior-season"
        " projection), not projected by any source -- see spec 5.3."
    )
    typer.echo("  Next: `ffdraft board export` to write the cheat sheet.")


@board_app.command("export")
def board_export(
    out: str = typer.Option(
        "board.csv", "--out", help="Path to write the cheat-sheet CSV."
    ),
    strategy: str = typer.Option(
        ...,
        "--strategy",
        help=(
            "Replacement-level strategy whose valuation columns to export:"
            " worst_starter, man_games, or adp_cutoff. REQUIRED, and must be"
            " one `ffdraft board value` has already run -- the CSV names it"
            " on every row."
        ),
    ),
) -> None:
    """Write the ranked CSV cheat sheet -- the Phase 1 deliverable.

    Scores the newest `projection_ensemble` snapshot under this league's real
    rules and writes a board carrying Phase 2's valuation columns (vor,
    adjusted_vor, tier, uncertainty), a dispersion measure, an honest source
    count, and four per-row declarations. See ffdraft/scoring/export.py for
    exactly what each column means.

    THE `rank` COLUMN IS STILL PROJECTED POINTS, NOT VOR, and that is an open
    question rather than a settled choice -- see docs/DEFERRED.md 9.7. The
    valuation ships as adjacent columns; a drafter who reads `rank` top-down
    gets the Phase 1 ordering, which puts 10 QBs in the top 20.

    `--strategy` is REQUIRED, for the same reason `board value`'s is (spec
    6.1). `player_value` holds all three replacement-level strategies for the
    same snapshot at once, and they price the board very differently, so
    there is no defensible default that could not silently become the numbers
    a human drafts from. Every exported row NAMES the strategy its valuation
    came from.

    Thin caller: all the real work lives in ffdraft.scoring.export so it is
    reachable by tests without going through CliRunner (docs/DEFERRED.md #3.1).

    The snapshot is chosen as the newest `as_of` WITHIN the newest SEASON,
    rather than taking a flag: mixing `as_of` values would double-count a
    player across pulls, and the board is always "what we know right now".

    SEASON FIRST, as_of SECOND is load-bearing, not cosmetic. `ffdraft
    backtest pull` writes historical seasons with a pull timestamp NEWER than
    the live board's, so a global `ORDER BY as_of DESC` picks a backtest
    season. Measured on the real DB in Task 16: it exported the 2025 backtest
    board as the 2026 draft board.
    """
    cfg, con = _ctx()

    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- cannot score without scoring rules.")
        raise typer.Exit(1)
    r = rules.load_rules(cfg.league_toml)

    try:
        engine_types.validate_strategy(strategy)
    except ValueError as exc:
        typer.echo(f"{exc}")
        raise typer.Exit(1) from exc

    # SEASON FIRST, as_of SECOND -- the same rule, and the same measured
    # reason, as `board value` and `projections ensemble`. `ffdraft backtest
    # pull` loads HISTORICAL seasons with a pull timestamp NEWER than the live
    # board's, so a global `ORDER BY as_of DESC` silently retargets this
    # command at a backtest season. MEASURED on the real DB in Task 16 Step 2:
    # it exported the 2025 backtest board as the 2026 draft board, and nothing
    # on the artifact says so -- the names are real NFL players and the numbers
    # are real projections, just for a season already played.
    newest = con.execute(
        "SELECT season, as_of FROM projection_ensemble"
        " ORDER BY season DESC, as_of DESC LIMIT 1"
    ).fetchone()
    if newest is None:
        # Fail closed, and name the actual remedy. An empty board written as a
        # valid-looking header-only CSV is the failure mode this guard exists
        # to prevent -- it would be discovered at the draft.
        typer.echo(
            "projection_ensemble is empty -- nothing to score. Run"
            " `ffdraft projections pull` then `ffdraft projections ensemble`"
            " first."
        )
        raise typer.Exit(1)
    season, as_of = newest

    try:
        written = export.write_cheat_sheet(
            con, r, out, season=season, as_of=as_of, cfg=cfg,
            strategy=strategy, limit=r.draft_pool_size(),
        )
    except ValueError as exc:
        # Fail-closed conditions from write_cheat_sheet (empty snapshot, or a
        # uid absent from the registry). Reported readably rather than as a
        # raw traceback; each message already names its own remedy.
        typer.echo("Cannot write the cheat sheet:")
        typer.echo(f"  {exc}")
        raise typer.Exit(1) from exc

    typer.echo(
        f"wrote {written} row(s) to {out}"
        f" (season={season} as_of={as_of.isoformat()},"
        f" strategy={strategy}, pool={r.draft_pool_size()})"
    )
    typer.echo(
        "  NOTE: milestone bonuses are NOT modeled (underrates high-volume"
        " RB/WR); DST points-allowed is unprojected (underrates DSTs);"
        " under-40 FG makes are unprojected (underrates kickers, who may be"
        " absent from the board entirely); and return-yardage points are"
        " MODELED, not projected by any source. All four are declared on"
        " every row."
    )


@data_app.command("purge")
def data_purge() -> None:
    """Apply the retention policy (design 4.8). Also runs on every invocation."""
    cfg, con = _ctx()
    purged = retention.purge_expired(cfg, con)
    typer.echo(f"purged {len(purged)} expired snapshot(s)")


# ---------------------------------------------------------------------------
# `ffdraft draft` -- the live draft loop (Task 9).
# ---------------------------------------------------------------------------

#: How many recommendations the loop prints each turn.
_RECOMMEND_COUNT = 10

#: Commands the loop understands that are NOT a player name.
_QUIT_WORDS = frozenset({"quit", "q", "exit"})


def _validated_baseline_strategy(league_toml: pathlib.Path) -> str:
    """`[valuation] baseline_strategy` from league.toml. Fails closed.

    THIS IS THE ONLY SANCTIONED DEFAULT (spec 6.1). `player_value` holds all
    three replacement-level strategies for the same snapshot at once and they
    price the board very differently, so a hardcoded fallback here would be
    exactly the unvalidated choice that rule exists to prevent -- arriving in
    the one command a human actually drafts from. The key was written by
    `backtest report` with the run_id that produced it; if it is absent the
    backtest has not reported, and there is nothing to fall back TO.
    """
    import tomllib

    with open(league_toml, "rb") as fh:
        data = tomllib.load(fh)
    strategy = data.get("valuation", {}).get("baseline_strategy")
    if not strategy:
        raise ValueError(
            "league.toml has no [valuation] baseline_strategy -- refusing to"
            " invent one. The three replacement-level strategies price the"
            " board very differently and none is defensible unmeasured; run"
            " `ffdraft backtest run` then `ffdraft backtest report` and record"
            " the winner (spec 6.1)."
        )
    return engine_types.validate_strategy(str(strategy))


def _newest_value_season(
    con: duckdb.DuckDBPyConnection, strategy: str
) -> tuple[int, datetime]:
    """The (season, as_of) of the LIVE board for `strategy`.

    *** SEASON FIRST, as_of SECOND. *** The same rule, and the same measured
    reason, as `projections ensemble`, `board value` and `board export`:
    `ffdraft backtest pull` stamps HISTORICAL seasons with a pull timestamp
    NEWER than the live board's, so a global `ORDER BY as_of DESC` selects a
    backtest season. On the real database right now, season 2026 carries
    as_of 2026-08-23 08:36:12 while the season-2025 BACKTEST rows carry
    2026-08-25 06:57:39 -- two days newer. Ordering by as_of alone would serve
    the 2025 backtest board as the 2026 draft board: real players, real
    projections, wrong season, and nothing on screen saying so. This exact
    defect has already shipped once in this project.
    """
    row = con.execute(
        "SELECT season, as_of FROM player_value WHERE baseline_strategy = ?"
        " ORDER BY season DESC, as_of DESC LIMIT 1",
        [strategy],
    ).fetchone()
    if row is None:
        raise ValueError(
            f"player_value has no rows for baseline_strategy={strategy!r} --"
            f" nothing to draft from. Run `ffdraft board value --strategy"
            f" {strategy}` first."
        )
    return int(row[0]), row[1]


def _ffcalculator_adp(
    cfg, con: duckdb.DuckDBPyConnection, registry, board_uids: set[str]
) -> tuple[dict[str, float], dict[str, float]]:
    """{uid: adp} and {uid: adp_stdev} from the newest FFCalculator snapshot.

    FFCalculator is the ONLY source carrying a dispersion, which is the entire
    input `survival` fits its curve from -- so it is read from its OWN entity,
    `adp_ffcalculator`, never the shared `adp` entity FantasyPros writes.

    *** THE PATH IS RESOLVED AGAINST `cfg.root`, NOT THE PROCESS CWD. ***
    `snapshot_log.path` is stored repo-root-relative (`write_snapshot` logs
    `rel.as_posix()`), so reading it bare works only while the CWD happens to
    be the repo root -- which has already shipped as a defect in this project
    (see `backtest.runner.adp_for_season`). Under any relocated Config, every
    isolated test Config included, the bare path raises FileNotFoundError.

    FFCalculator has NO `player_xref` rows (it is not an identity source, and
    the real DB carries xref for sleeper/fantasypros/espn only), so the join
    is on the registry's own `(merge_name, position)` key. MEASURED on the
    real board: 262 of 265 ADP rows match. The three that do not (Kenny
    Gainwell, Chig Okonkwo, Andy Borregales) simply leave those board players
    with a NULL adp, which is correct and handled downstream.
    """
    from ffdraft.identity.normalize import normalize_position

    path = pipeline.newest_snapshot_path(
        con, "ffcalculator", pipeline.FFCALCULATOR_ADP_ENTITY
    )
    if path is None:
        raise ValueError(
            "no FantasyFootballCalculator ADP snapshot -- refusing to draft"
            " without a market to price survival against. It is the only"
            " source carrying adp_stdev. Run `ffdraft adp pull`."
        )
    adp = pl.read_parquet(pathlib.Path(cfg.root) / path / "data.parquet")

    by_key: dict[tuple[str, str], str] = {}
    for uid in board_uids:
        entry = registry.by_uid.get(uid)
        if entry is None or not entry.merge_name or not entry.position:
            continue
        by_key[(entry.merge_name, normalize_position(entry.position))] = uid

    adps: dict[str, float] = {}
    stdevs: dict[str, float] = {}
    for row in adp.iter_rows(named=True):
        uid = by_key.get(
            (row["merge_name"], normalize_position(row["position"] or ""))
        )
        if uid is None:
            continue
        # NULL IS NOT ZERO, on either column. A missing adp means the market
        # never ranked him; a missing stdev means the dispersion was never
        # measured, and `survival.attach` substitutes the POSITION median and
        # flags the row rather than taking a fabricated 0.0.
        if row["adp"] is not None:
            adps[uid] = float(row["adp"])
        if row["adp_stdev"] is not None:
            stdevs[uid] = float(row["adp_stdev"])

    if not adps:
        raise ValueError(
            "the FFCalculator ADP snapshot matched no board player at all --"
            " refusing to draft against an empty market. Re-run `ffdraft"
            " identity resolve` and `ffdraft adp pull`."
        )
    return adps, stdevs


def _load_draft_board(
    cfg, con: duckdb.DuckDBPyConnection, *, strategy: str
) -> tuple[pl.DataFrame, int, datetime, int]:
    """The board `recommend.rank` consumes, plus the season/as_of it came from.

    Returns (frame, season, as_of, adp_matched). The frame carries exactly
    `player_uid, display_name, position, vor, tier, adp, adp_stdev`.

    `.pl()` is NOT used on the duckdb result: this environment has no pyarrow,
    so the frame is built from `fetchall()` by hand.

    A board row with no ADP row keeps a NULL `adp` -- never 0.0. An undrafted
    player is not "the first overall pick", and `survival.attach` handles a
    null adp explicitly (survival 0.0, flagged estimated). Filling a zero
    would make every unmatched player look like the most certainly-gone name
    on the board.
    """
    from ffdraft.identity.normalize import normalize_position
    from ffdraft.identity.registry import Registry

    season, as_of = _newest_value_season(con, strategy)

    rows = con.execute(
        "SELECT player_uid, vor, tier FROM player_value"
        " WHERE season = ? AND as_of = ? AND baseline_strategy = ?"
        " AND vor IS NOT NULL",
        [season, as_of, strategy],
    ).fetchall()
    if not rows:
        raise ValueError(
            f"no player_value rows with a non-null vor for season={season}"
            f" as_of={as_of} strategy={strategy!r} -- refusing to draft from a"
            f" board with no valuation. Run `ffdraft board value --strategy"
            f" {strategy}`."
        )

    # READ-ONLY. The registry is append-only and this command never assigns a
    # uid; `get_or_assign` is not called anywhere on this path.
    registry = Registry.load(cfg)

    uids: list[str] = []
    names: list[str] = []
    poss: list[str] = []
    vors: list[float] = []
    tiers: list[int | None] = []
    for uid, vor, tier in rows:
        entry = registry.by_uid.get(uid)
        if entry is None or not entry.position:
            # Fail closed. `roster.open_slots` RAISES on a uid it cannot
            # position, so a board carrying a positionless player would blow
            # up mid-draft the moment he is taken -- refuse now, at startup,
            # where there is still time to fix it.
            raise ValueError(
                f"board player {uid!r} has no registry position -- refusing to"
                " build a board that cannot be scored against roster need."
                " Re-run `ffdraft identity resolve`."
            )
        uids.append(uid)
        names.append(entry.display_name)
        poss.append(normalize_position(entry.position))
        vors.append(float(vor))
        tiers.append(None if tier is None else int(tier))

    adp_by_uid, stdev_by_uid = _ffcalculator_adp(cfg, con, registry, set(uids))

    frame = pl.DataFrame(
        {
            "player_uid": uids,
            "display_name": names,
            "position": poss,
            "vor": vors,
            "tier": tiers,
            "adp": [adp_by_uid.get(u) for u in uids],
            "adp_stdev": [stdev_by_uid.get(u) for u in uids],
        },
        schema={
            "player_uid": pl.Utf8,
            "display_name": pl.Utf8,
            "position": pl.Utf8,
            "vor": pl.Float64,
            "tier": pl.Int64,
            "adp": pl.Float64,
            "adp_stdev": pl.Float64,
        },
    )
    return frame, season, as_of, len(adp_by_uid)


def _render_turn(session, board: pl.DataFrame, r, positions: dict[str, str]) -> None:
    """One turn's whole screen: where we are, my roster, and what to take."""
    state = session.state()
    overall = state.overall_pick
    rnd = (overall - 1) // state.teams + 1
    mine = session._is_my_pick(overall)

    typer.echo("")
    typer.echo("=" * 74)
    marker = "   *** YOUR PICK ***" if mine else ""
    typer.echo(f"Overall pick {overall}  (round {rnd}){marker}")

    upcoming = state.my_next_picks(count=2)
    if upcoming:
        typer.echo(f"  my next picks: {', '.join(str(p) for p in upcoming)}")
    else:
        typer.echo("  my next picks: none left")

    if state.my_uids:
        held = ", ".join(
            f"{session.players[u][0]} ({session.players[u][1]})"
            for u in state.my_uids
        )
    else:
        held = "(empty)"
    typer.echo(f"  my roster ({len(state.my_uids)}): {held}")

    open_now = roster_mod.open_slots(state, r, positions=positions)
    unfilled = ", ".join(
        f"{pos}x{n}" for pos, n in sorted(open_now.items()) if n > 0
    )
    typer.echo(f"  open starting slots: {unfilled or '(all starters filled)'}")

    try:
        recs = recommend.rank(
            board, state, r, positions=positions, count=_RECOMMEND_COUNT
        )
    except ValueError as exc:
        # The board is empty (every player drafted). Say so rather than
        # printing an empty list that reads as "nobody is worth taking".
        typer.echo(f"  no recommendations: {exc}")
        return

    typer.echo("")
    typer.echo(
        f"  {'#':>2}  {'PLAYER':<24} {'POS':<4} {'VOR':>7} {'VONA':>7}"
        f" {'SURV':>5}  REASON"
    )
    for i, rec in enumerate(recs, start=1):
        typer.echo(
            f"  {i:>2}. {rec.display_name[:24]:<24} {rec.position:<4}"
            f" {rec.vor:>7.1f} {rec.vona:>7.1f} {rec.survival_next:>5.0%}"
            f"  {rec.reason}"
        )


@draft_app.command("start")
def draft_start(
    slot: int = typer.Option(
        ...,
        "--slot",
        help=(
            "YOUR draft seat, 1..teams. REQUIRED -- your seat determines every"
            " survival calculation, and a wrong one silently misprices the"
            " entire draft rather than failing."
        ),
    ),
) -> None:
    """The live draft loop: type each pick, get ranked advice after every one.

    THE ONE COMMAND THIS PROJECT EXISTS FOR. It wires the valued board
    (`player_value`), the FFCalculator market (`adp_ffcalculator`), the snake
    order (`engine.types.DraftState`), roster need (`engine.roster`), survival
    (`engine.survival`) and VONA (`engine.recommend`) into a single screen a
    human can read under a 60-second clock.

    `--slot` IS REQUIRED AND HAS NO DEFAULT, deliberately. Seat 3 in a 12-team
    league picks 3, 22, 27, 46; seat 4 picks 4, 21, 28, 45. Survival is
    computed against those numbers, so a wrong seat does not fail loudly -- it
    prices every single recommendation against a pick that will never happen,
    for the whole draft. It is also RANGE-CHECKED against this league's team
    count: seat 13 in a 12-team league is a typo whose snake order never
    matches a real pick.

    THE BOARD IS SELECTED SEASON-FIRST, as_of SECOND. See
    `_newest_value_season` -- ordering by as_of alone serves the backtest
    board as the draft board, and that has already shipped once here.

    LOOP COMMANDS: a player name (any unambiguous substring), `undo`,
    `roster`, `quit`. An ambiguous name RE-PROMPTS with the candidates listed
    rather than guessing: marking the wrong player corrupts survival, roster
    need and VONA for every subsequent pick, and the mistake is invisible
    until several picks later.
    """
    from ffdraft.live import state as live_state

    cfg, con = _ctx()

    if not cfg.league_toml.exists():
        typer.echo("league.toml not found -- cannot draft without league settings.")
        raise typer.Exit(1)
    r = rules.load_rules(cfg.league_toml)

    # RANGE-CHECKED BEFORE ANYTHING ELSE, and the offending seat is PRINTED:
    # the whole point is that the operator sees the number they typed.
    if slot < 1 or slot > r.teams:
        typer.echo(
            f"--slot {slot} is not a seat in this {r.teams}-team league"
            f" (valid seats are 1..{r.teams}). Refusing to draft: a seat"
            " outside the league produces a snake order that never matches a"
            " real pick, and every survival number would be computed against"
            " it."
        )
        raise typer.Exit(1)

    try:
        strategy = _validated_baseline_strategy(cfg.league_toml)
        board, season, as_of, adp_matched = _load_draft_board(
            cfg, con, strategy=strategy
        )
    except ValueError as exc:
        # Every fail-closed condition above: no validated strategy, an unknown
        # one, no valued board, a positionless board player, a missing or
        # unmatched ADP snapshot. Reported readably rather than as a raw
        # traceback; each message already names its own remedy.
        typer.echo("Cannot start the draft:")
        typer.echo(f"  {exc}")
        raise typer.Exit(1) from exc

    rounds = r.draft_pool_size() // r.teams
    players = {
        row["player_uid"]: (row["display_name"], row["position"])
        for row in board.iter_rows(named=True)
    }
    # ONE complete mapping, built once and passed to every call.
    # `roster.open_slots` / `marginal_multiplier` RAISE on a uid in
    # `state.my_uids` they cannot position, so a partial mapping would fail
    # the moment I drafted the player it was missing.
    positions = {uid: pos for uid, (_, pos) in players.items()}

    session = live_state.DraftSession(
        teams=r.teams, rounds=rounds, draft_slot=slot, players=players
    )

    typer.echo(
        f"Drafting from seat {slot} of {r.teams}, {rounds} rounds"
        f" ({r.draft_pool_size()} picks)."
    )
    typer.echo(
        f"  board: {board.height} player(s), season={season}"
        f" as_of={as_of.isoformat()} strategy={strategy}"
    )
    typer.echo(
        f"  market: {adp_matched} of {board.height} board player(s) have an"
        " FFCalculator ADP (the rest keep a NULL adp, never 0.0)"
    )
    typer.echo("  commands: <player name> | undo | roster | quit")

    while True:
        _render_turn(session, board, r, positions)

        try:
            line = input("\npick> ").strip()
        except EOFError:
            # stdin closed -- the CliRunner case, and a piped run. Stop
            # cleanly rather than spinning on an endless empty read.
            typer.echo("\n(end of input)")
            break

        if not line:
            continue
        low = line.lower()

        if low in _QUIT_WORDS:
            typer.echo("Done.")
            break

        if low == "roster":
            st = session.state()
            if not st.my_uids:
                typer.echo("  roster is empty")
            for uid in st.my_uids:
                name, pos = session.players[uid]
                typer.echo(f"  {pos:<4} {name}")
            continue

        if low == "undo":
            try:
                uid = session.undo()
            except ValueError as exc:
                typer.echo(f"  {exc}")
                continue
            typer.echo(f"  undid: {session.players[uid][0]}")
            continue

        try:
            uid = session.mark_pick(line)
        except live_state.AmbiguousPlayer as exc:
            # RE-PROMPT, never guess. The candidates are printed so the
            # operator can type more of the name -- three seconds against a
            # corrupted board.
            typer.echo(f"  {exc}")
            continue
        except (live_state.UnknownPlayer, live_state.AlreadyDrafted) as exc:
            typer.echo(f"  {exc}")
            continue

        name, pos = session.players[uid]
        typer.echo(f"  picked: {name} ({pos})")

        if len(session.state().picked) >= r.draft_pool_size():
            typer.echo("\nDraft complete.")
            break


@app.command("doctor")
def doctor() -> None:
    """Pre-draft preflight: credentials, token, DB, retention, resolution coverage.

    Exit-code policy (see report for full justification): a missing Yahoo
    credential or token is reported but does NOT by itself fail the run, because
    Tasks 12-15 are known-and-accepted incomplete work, not a defect discovered
    at preflight time. Genuinely blocking conditions -- a missing league.toml
    once Yahoo IS configured, or resolution coverage below the exit-criterion
    threshold on a non-empty registry -- still exit non-zero.
    """
    cfg, con = _ctx()
    problems: list[str] = []
    yahoo_configured = bool(cfg.yahoo_client_id and cfg.yahoo_client_secret)

    for name, value in [
        ("YAHOO_CLIENT_ID", cfg.yahoo_client_id),
        ("YAHOO_CLIENT_SECRET", cfg.yahoo_client_secret),
        ("YAHOO_LEAGUE_ID", cfg.yahoo_league_id),
        ("FANTASYPROS_API_KEY", cfg.fantasypros_api_key),
    ]:
        status = "ok" if value else "not configured"
        typer.echo(f"  {name:<22} {status}")

    if not yahoo_configured:
        typer.echo(
            "  yahoo integration      not configured (Tasks 12-15 not built yet -- "
            "docs/DEFERRED.md #1); this is expected until a Yahoo dev credential exists"
        )
    else:
        modules = _yahoo_auth_modules()
        if modules is None:
            typer.echo(
                "  yahoo integration      credentials present but auth code is not"
                " built yet (docs/DEFERRED.md #1)"
            )
        else:
            _, TokenStore = modules
            bundle = TokenStore(cfg).load()
            if bundle is None:
                typer.echo("  token                  MISSING (run `ffdraft auth login`)")
                problems.append("token")
            else:
                expired = bundle.is_expired()
                typer.echo(f"  token                  expired={expired} "
                           f"scope={bundle.granted_scope or '(none)'}")
                if expired:
                    # An expired token is a blocking problem, not a status line.
                    # Printing expired=True and then "All checks passed" is the
                    # exact false-positive a preflight exists to prevent: the
                    # first live Yahoo call would fail minutes into the draft.
                    problems.append("token expired (run `ffdraft auth login`)")

            # Only gate on league.toml once the Yahoo modules actually exist.
            # `league pull` is the only way to create it, so flagging it while
            # Tasks 12-15 are unbuilt reports NOT READY for something the reader
            # cannot fix today -- staging credentials early would turn doctor
            # permanently red.
            typer.echo(
                f"  league.toml            {'ok' if cfg.league_toml.exists() else 'MISSING'}"
            )
            if not cfg.league_toml.exists():
                problems.append("league.toml")

    snaps = con.execute("SELECT count(*) FROM snapshot_log WHERE status = 'ok'").fetchone()[0]
    typer.echo(f"  live snapshots         {snaps}")

    # Real coverage against the project's headline exit criterion (>=98%
    # identity resolution of the DRAFT-RELEVANT set) -- see pipeline.coverage
    # for the full bridge between fantasypros_id space and player_uid space.
    # An earlier version of this measured every row in resolution_log
    # instead, which includes the full source universes (thousands of
    # practice-squad players a draft board never touches) -- exactly the
    # wrong denominator the brief calls out. That helper (coverage_report)
    # had no remaining callers once doctor stopped using it, so it was
    # removed rather than left as a misleading trap for a future caller.
    cov = pipeline.coverage(cfg, con)
    if not cov.measurable:
        # No ADP snapshot on disk yet -- report so, and do NOT fail the run.
        # Reporting 0% here would read as "resolution is failing" when the
        # real state is "nothing pulled yet"; the fix is `players pull`, not
        # anything doctor itself can validate away (same spirit as the
        # existing Yahoo-credential guard above: don't go red for a state
        # the user cannot fix right now).
        typer.echo(
            "  resolution coverage    not measurable -- run `ffdraft players"
            " pull` then `ffdraft identity resolve` first"
        )
    else:
        typer.echo(
            f"  resolution coverage    {cov.pct:.2f}% ({cov.resolved}/{cov.total})"
        )
        typer.echo(f"  needing review         {cov.blocking}")
        if cov.pct < 98.0:
            # Coverage IS measurable and genuinely below the exit-criterion
            # threshold -- this is a real failure, not a "nothing to check
            # yet" state, so it exits non-zero.
            problems.append("coverage<98%")

    if problems:
        typer.echo(f"\nNOT READY: {', '.join(problems)}")
        raise typer.Exit(1)
    typer.echo("\nAll checks passed.")


if __name__ == "__main__":
    app()
