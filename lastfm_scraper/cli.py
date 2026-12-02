"""Command-line entry point: ``lastfm-scrape <command>`` (see ``--help``)."""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from pathlib import Path

from lastfm_scraper.browser import BrowserError, StealthBrowser
from lastfm_scraper.browser.stealth import find_browser_binary
from lastfm_scraper.config import get_settings


def _fetch(args: argparse.Namespace) -> int:
    with StealthBrowser() as browser:
        try:
            html = browser.get_html(args.url)
        except BrowserError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.out:
        Path(args.out).write_text(html, encoding="utf-8")
        print(f"wrote {len(html)} chars to {args.out}")
    else:
        sys.stdout.write(html)
    return 0


def _db(migrate: bool = True):
    """Engine + session factory for the configured database, migrated to the latest schema."""
    from lastfm_scraper.db import make_engine, make_session_factory
    from lastfm_scraper.db.migrate import upgrade

    url = get_settings().database_url
    if url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(url)
    if migrate:
        upgrade(engine)
    return engine, make_session_factory(engine)


def _db_cmd(args: argparse.Namespace) -> int:
    from lastfm_scraper.db.migrate import alembic_config
    from alembic import command

    cfg = alembic_config(get_settings().database_url)
    if args.action == "upgrade":
        _db()
        print(f"database at head: {get_settings().database_url}")
    elif args.action == "downgrade":
        command.downgrade(cfg, args.revision or "-1")
    elif args.action == "current":
        command.current(cfg, verbose=True)
    elif args.action == "history":
        command.history(cfg)
    return 0


def _print_run(run: dict | None) -> None:
    if not run:
        print("no runs yet")
        return
    print(f"run {run['id']} [{run['status']}] {run['mode']} for {run['username']}: step={run['current_step']} "
          f"pages={run['pages_fetched']}")
    if run.get("pause_reason"):
        print(f"  paused/stopped because: {run['pause_reason']}")
    if run.get("error"):
        print(f"  error: {run['error']}")
    for step, st in (run.get("stats") or {}).items():
        print(f"  {step:10} {st}")


def _collect(args: argparse.Namespace) -> int:
    """Run a collection in the foreground. Ctrl-C stops it cleanly (resumable)."""
    from lastfm_scraper.collector import BrowserFetcher, CollectionBusyError, CollectionManager

    engine, factory = _db()
    settings = get_settings()
    if args.max_pages:
        settings = settings.model_copy(update={"max_pages_per_run": args.max_pages})
    manager = CollectionManager(factory, lambda: BrowserFetcher(settings), settings)
    steps = args.steps.split(",") if args.steps else None
    try:
        if args.resume:
            run_id = manager.resume(args.resume)
            print(f"resuming run {run_id}")
        else:
            run_id, resumed = manager.start(args.username, args.mode, steps, resume_unfinished=not args.fresh)
            print(f"{'resuming' if resumed else 'started'} run {run_id} ({args.mode}) for {args.username}")
    except CollectionBusyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        engine.dispose()
        return 1
    try:
        while not manager.wait(1.0):
            pass
    except KeyboardInterrupt:
        print("\nstopping after the current page...")
        manager.stop(wait=120)
    _print_run(manager.status()["run"])
    status = manager.status()["run"]["status"]
    engine.dispose()
    return 0 if status == "completed" else 2


def _status(args: argparse.Namespace) -> int:
    from sqlalchemy import select

    from lastfm_scraper.collector.manager import _run_summary
    from lastfm_scraper.db import CollectionEvent, CollectionRun

    engine, factory = _db()
    with factory() as s:
        runs = list(s.scalars(select(CollectionRun).order_by(CollectionRun.id.desc()).limit(args.limit)))
        for run in runs:
            _print_run(_run_summary(run))
        if runs and args.events:
            print(f"\nlast {args.events} events of run {runs[0].id}:")
            evs = s.scalars(select(CollectionEvent).where(CollectionEvent.run_id == runs[0].id)
                            .order_by(CollectionEvent.id.desc()).limit(args.events))
            for ev in reversed(list(evs)):
                print(f"  {ev.at.astimezone():%Y-%m-%d %H:%M:%S} {ev.level:7} {ev.kind:14} {ev.message}")
    engine.dispose()
    return 0


def _audit(args: argparse.Namespace) -> int:
    """Consistency checks over the stored data; exit 1 if any check finds errors."""
    from lastfm_scraper.db.audit import has_errors, run_audit

    engine, factory = _db()
    with factory() as s:
        findings = run_audit(engine, s)
    for f in findings:
        mark = {"ok": "ok  ", "warning": "WARN", "error": "FAIL"}[f.severity]
        line = f"[{mark}] {f.check:32}"
        if f.severity != "ok":
            line += f" {f.count:>6}  {f.detail}"
            if f.sample:
                line += f"\n{'':40}e.g. {f.sample[:3]}"
        print(line)
    engine.dispose()
    return 1 if has_errors(findings) else 0


def _import_html(args: argparse.Namespace) -> int:
    from lastfm_scraper.collector.offline import import_directory

    engine, factory = _db()
    for d in args.directories:
        print(f"{d}: {import_directory(factory, Path(d))}")
    engine.dispose()
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from lastfm_scraper.api.security import is_loopback

    settings = get_settings()
    if not is_loopback(args.host):
        if settings.api_token is None and not args.allow_unauthenticated:
            print(f"refusing to listen on {args.host} without LASTFM_API_TOKEN (data and collection control "
                  "would be reachable from the network). Set a token, or pass --allow-unauthenticated.",
                  file=sys.stderr)
            return 2
        if "*" not in settings.api_allowed_hosts and args.host not in settings.api_allowed_hosts:
            print(f"note: requests are only answered for Host headers in LASTFM_API_ALLOWED_HOSTS "
                  f"({settings.api_allowed_hosts}); add the name clients will use.", file=sys.stderr)

    uvicorn.run("lastfm_scraper.api.app:create_app", factory=True, host=args.host, port=args.port,
                reload=args.reload, log_level="info")
    return 0


def _manual_login(args: argparse.Namespace) -> int:
    """Open a normal Chromium window on the scraper's profile so a human can log in once.

    --password-store=basic is essential: it makes Chromium encrypt cookies the same way
    the scraper's Chrome does; otherwise the session cookie is unreadable to the scraper.
    """
    s = get_settings()
    s.profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [find_browser_binary(s.browser_binary), f"--user-data-dir={s.profile_dir}",
           "--password-store=basic", "--no-first-run", f"{s.base_url}/login"]
    print("Running:", " ".join(cmd))
    print("Log in, wait until your Last.fm page loads, then close the whole window.")
    return subprocess.call(cmd)


DESKTOP_INSTALL_HINT = "install with: uv pip install --python .venv/bin/python -e '.[desktop]'"


def _app(args: argparse.Namespace) -> int:
    """The desktop app; Qt is imported only here (the ``desktop`` extra). ``--install-desktop`` /
    ``--uninstall-desktop`` only write or remove the launcher entry and icon (no Qt needed)."""
    if args.install_desktop or args.uninstall_desktop:
        from lastfm_scraper.desktop import integration

        if args.install_desktop:
            for path in integration.install_desktop():
                print(f"wrote {path}")
        else:
            removed = integration.uninstall_desktop()
            for path in removed:
                print(f"removed {path}")
            if not removed:
                print(f"nothing to remove: {integration.desktop_file_path()} is not installed")
            if integration.autostart_enabled():
                print(f"note: Start at login is still on ({integration.autostart_path()}); "
                      "turn it off in the app's menu")
        return 0
    try:
        from lastfm_scraper.desktop.app import main as app_main
    except ImportError as exc:
        if (exc.name or "").split(".")[0] not in ("PySide6", "shiboken6"):
            raise
        print(f"error: the desktop app needs PySide6 ({exc})\n{DESKTOP_INSTALL_HINT}", file=sys.stderr)
        return 1
    return app_main(["--hidden"] if args.hidden else [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lastfm-scrape")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="Load a URL through the stealth browser and print/save its HTML")
    fetch.add_argument("url")
    fetch.add_argument("-o", "--out")
    fetch.set_defaults(func=_fetch)

    ml = sub.add_parser("manual-login", help="Open Chromium on the scraper profile to log in by hand once")
    ml.set_defaults(func=_manual_login)

    db = sub.add_parser("db", help="Database migrations (Alembic)")
    db.add_argument("action", choices=["upgrade", "downgrade", "current", "history"])
    db.add_argument("revision", nargs="?", help="downgrade target (default: -1)")
    db.set_defaults(func=_db_cmd)

    col = sub.add_parser("collect", help="Collect a user's data with the stealth browser (foreground)")
    col.add_argument("username", nargs="?", default="emc298")
    col.add_argument("--mode", choices=["full", "incremental"], default="incremental",
                     help="incremental falls back to full when nothing is stored yet")
    col.add_argument("--steps", help="comma-separated subset of: profile,scrobbles,loved,charts,reports,tags")
    col.add_argument("--resume", type=int, metavar="RUN_ID", help="resume a paused/stopped/failed run")
    col.add_argument("--fresh", action="store_true", help="start a new run even if an unfinished one exists")
    col.add_argument("--max-pages", type=int, help="pause (resumable) after this many page loads")
    col.set_defaults(func=_collect)

    st = sub.add_parser("status", help="Show recent collection runs")
    st.add_argument("--limit", type=int, default=5)
    st.add_argument("--events", type=int, default=15, help="show the latest run's last N events")
    st.set_defaults(func=_status)

    aud = sub.add_parser("audit", help="Check stored data for integrity problems (exit 1 on errors)")
    aud.set_defaults(func=_audit)

    imp = sub.add_parser("import-html", help="Ingest saved pages (dir with manifest.json) without network")
    imp.add_argument("directories", nargs="+")
    imp.set_defaults(func=_import_html)

    srv = sub.add_parser("serve", help="Run the REST API (docs at /docs)")
    srv.add_argument("--host", default="127.0.0.1")
    srv.add_argument("--port", type=int, default=8000)
    srv.add_argument("--reload", action="store_true")
    srv.add_argument("--allow-unauthenticated", action="store_true",
                     help="permit a non-loopback --host without LASTFM_API_TOKEN (not recommended)")
    srv.set_defaults(func=_serve)

    app = sub.add_parser("app", help="Open the desktop app (needs the 'desktop' extra)")
    app.add_argument("--hidden", action="store_true",
                     help="start in the tray with the window hidden (shown anyway without a tray)")
    integration = app.add_mutually_exclusive_group()
    integration.add_argument("--install-desktop", action="store_true",
                             help="add the app to the desktop's app list (launcher entry + icon), then exit")
    integration.add_argument("--uninstall-desktop", action="store_true",
                             help="remove that launcher entry and icon, then exit")
    app.set_defaults(func=_app)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
