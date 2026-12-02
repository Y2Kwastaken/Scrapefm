"""Desktop model (Qt-free): snapshots per state, notifications per change, event polling."""

import ast
import os
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import select

import lastfm_scraper.desktop
from lastfm_scraper import cli
from lastfm_scraper.collector import CallableFetcher, CollectionManager, Collector
from lastfm_scraper.collector.lock import CollectorLock
from lastfm_scraper.config import is_valid_username
from lastfm_scraper.cooldown import cooldown_state, record_captcha
from lastfm_scraper.db import CollectionEvent, CollectionRun
from lastfm_scraper.desktop.model import (
    Notification,
    events_since,
    recent_runs,
    snapshot,
    transitions,
    users,
)
from tests.fake_site import FakeSite, make_user


@pytest.fixture
def site():
    user = make_user("alice", n_plays=23)
    user.loved = [(p.artist, p.track, p.at + timedelta(minutes=1)) for p in user.plays[:7]]
    user.tags = [("indie", 4)]
    return FakeSite(user, page_size=5)


def run_collector(session_factory, site, settings, mode="full"):
    """A run as another process would do it: no manager of ours involved."""
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    run_id = c.create_run("alice", mode)
    return run_id, c.run(run_id)


def manager(session_factory, fetch, settings):
    return CollectionManager(session_factory, lambda: CallableFetcher(fetch), settings)


# --------------------------------------------------------------------------- snapshot states

def test_idle_snapshot(session_factory, settings, site):
    snap = snapshot(session_factory, settings)
    assert (snap.owner, snap.state, snap.run, snap.other_pid) == ("none", "idle", None, None)
    assert snap.can_start and not snap.can_resume and not snap.can_stop
    assert snap.stored_scrobbles is None and snap.resumable_run_id is None
    assert not snap.account_configured and not snap.needs_recovery
    run_id, _ = run_collector(session_factory, site, settings)
    snap = snapshot(session_factory, settings, manager(session_factory, site.fetch, settings))
    assert snap.state == "idle" and snap.run["id"] == run_id and snap.run["status"] == "completed"
    assert snap.stored_scrobbles == 23 and snap.can_start and not snap.can_resume


def test_account_configured_never_exposes_the_name(session_factory, settings):
    cfg = settings.model_copy(update={"login_username": "scraper-acct-x", "login_password": SecretStr("pw")})
    snap = snapshot(session_factory, cfg)
    assert snap.account_configured
    assert "scraper-acct-x" not in repr(snap)
    empty = settings.model_copy(update={"login_username": "scraper-acct-x", "login_password": SecretStr("")})
    assert not snapshot(session_factory, empty).account_configured


def test_collecting_in_app_then_stopping(session_factory, settings, site):
    gate, fetching = threading.Event(), threading.Event()

    def slow_fetch(url):
        fetching.set()
        gate.wait(5)
        return site.fetch(url)

    m = manager(session_factory, slow_fetch, settings)
    try:
        run_id, _ = m.start("alice", "full")
        assert fetching.wait(5)                                          # the run is live, mid-page
        snap = snapshot(session_factory, settings, m)
        assert (snap.owner, snap.state, snap.other_pid) == ("app", "collecting", None)
        assert snap.run["id"] == run_id
        assert snap.can_stop and not snap.can_start and not snap.can_resume
        m.stop()
        snap = snapshot(session_factory, settings, m)
        assert snap.state == "stopping" and not snap.can_stop and not snap.can_start
    finally:
        gate.set()
        assert m.wait(10)
    snap = snapshot(session_factory, settings, m)
    assert (snap.owner, snap.state) == ("none", "paused") and snap.run["status"] == "stopped"
    assert snap.can_resume and snap.resumable_run_id == run_id


def test_other_process_collecting_disables_every_control(session_factory, settings, site):
    run_id, _ = run_collector(session_factory, site, settings.model_copy(update={"max_pages_per_run": 1}))
    other = CollectorLock(settings.collector_lock_file)
    assert other.acquire()
    try:
        for m in (None, manager(session_factory, site.fetch, settings)):
            snap = snapshot(session_factory, settings, m)
            assert (snap.owner, snap.other_pid, snap.state) == ("other", os.getpid(), "collecting")
            assert not (snap.can_start or snap.can_resume or snap.can_stop)
            assert snap.resumable_run_id == run_id                   # shown, but not actionable
        assert other.held                                            # the snapshot didn't take the lock
    finally:
        other.release()


def test_cooldown_disables_start_and_resume(session_factory, settings, site):
    run_collector(session_factory, site, settings.model_copy(update={"max_pages_per_run": 1}))
    record_captcha(settings, "https://www.last.fm/user/alice")
    snap = snapshot(session_factory, settings)
    assert snap.state == "cooldown" and snap.cooldown["remaining_s"] > 0
    assert not snap.can_start and not snap.can_resume and snap.resumable_run_id is not None


def test_budget_pause_is_paused_state(session_factory, settings, site):
    run_id, status = run_collector(session_factory, site, settings.model_copy(update={"max_pages_per_run": 2}))
    assert status == "paused"
    snap = snapshot(session_factory, settings)
    assert (snap.state, snap.pause_kind) == ("paused", "budget")
    assert snap.can_resume and snap.resumable_run_id == run_id


def test_failed_run_is_error_state_and_wins_over_cooldown(session_factory, settings, site):
    site.broken_at.update({1, 2})
    run_id, status = run_collector(session_factory, site, settings)
    assert status == "failed"
    snap = snapshot(session_factory, settings)
    assert snap.state == "error" and snap.can_resume and snap.resumable_run_id == run_id
    record_captcha(settings, "https://www.last.fm/user/alice")
    assert snapshot(session_factory, settings).state == "error"


def test_run_left_running_by_a_dead_process_needs_recovery(session_factory, settings, site):
    run_id = Collector(session_factory, None, settings).create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "running"
        s.commit()
    snap = snapshot(session_factory, settings)
    assert snap.needs_recovery and snap.state == "paused" and not snap.can_resume
    m = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings, recover=False)
    assert m.recover() == 1
    snap = snapshot(session_factory, settings, m)
    assert not snap.needs_recovery and snap.can_resume and snap.resumable_run_id == run_id


# --------------------------------------------------------------------------- notifications

def test_first_snapshot_and_repeats_notify_nothing(session_factory, settings, site):
    run_collector(session_factory, site, settings.model_copy(update={"max_pages_per_run": 2}))
    a = snapshot(session_factory, settings)
    assert transitions(None, a) == []
    assert transitions(a, a) == []
    assert transitions(a, snapshot(session_factory, settings)) == []


def test_completed_notification(session_factory, settings, site):
    before = snapshot(session_factory, settings)
    run_id, _ = run_collector(session_factory, site, settings)
    cur = snapshot(session_factory, settings)
    pages = cur.run["pages_fetched"]
    assert transitions(before, cur) == [
        Notification("completed", f"Run #{run_id} finished", f"Run #{run_id} finished: {pages} pages, +23 scrobbles.")]
    assert transitions(cur, snapshot(session_factory, settings)) == []


def test_completed_without_scrobble_counts_says_less(session_factory, settings, site):
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    before = snapshot(session_factory, settings)
    run_id = c.create_run("alice", "full", ["tags"])
    c.run(run_id)
    [note] = transitions(before, snapshot(session_factory, settings))
    assert note.body == f"Run #{run_id} finished: 1 page."
    before = snapshot(session_factory, settings)
    run_id = c.create_run("alice", "full", ["profile"])                 # recent plays on the profile count
    c.run(run_id)
    [note] = transitions(before, snapshot(session_factory, settings))
    assert note.body == f"Run #{run_id} finished: 1 page, +10 scrobbles."


def test_captcha_pause_and_cooldown_over_notify_once(session_factory, settings, site):
    site.challenge_at[3] = "captcha"
    record_captcha(settings, "https://www.last.fm/user/alice/library")   # what the browser does on a CAPTCHA
    before = snapshot(session_factory, settings)
    run_id, status = run_collector(session_factory, site, settings)
    assert status == "paused"
    cur = snapshot(session_factory, settings)
    assert cur.pause_kind == "captcha" and cur.state == "cooldown"
    until = cooldown_state(settings)["until"].astimezone().strftime("%H:%M")
    assert transitions(before, cur) == [
        Notification("captcha", "CAPTCHA", f"CAPTCHA: run #{run_id} paused. Cooldown until {until}.")]
    assert transitions(cur, snapshot(session_factory, settings)) == []
    settings.captcha_state_file.unlink()                                 # the test's own temp file
    over = snapshot(session_factory, settings)
    assert over.state == "paused"
    assert transitions(cur, over) == [
        Notification("cooldown_over", "Cooldown over", f"Cooldown over: you can resume run #{run_id}.")]
    assert transitions(over, snapshot(session_factory, settings)) == []


def test_login_pause_notification(session_factory, settings, site):
    site.challenge_at[2] = "login"
    before = snapshot(session_factory, settings)
    run_id, _ = run_collector(session_factory, site, settings)
    cur = snapshot(session_factory, settings)
    assert cur.pause_kind == "login"
    assert transitions(before, cur) == [
        Notification("login", "Login needed", f"Login needed: run #{run_id} paused. Use Manual login.")]


@pytest.mark.parametrize("kind", ["blocked", "challenge", "rate_limited", "cooldown"])
def test_other_access_challenge_pauses_notify_generically(session_factory, settings, site, kind):
    site.challenge_at[2] = kind
    before = snapshot(session_factory, settings)
    run_id, status = run_collector(session_factory, site, settings)
    assert status == "paused"
    cur = snapshot(session_factory, settings)
    assert cur.pause_kind == kind
    reason = cur.run["pause_reason"]
    assert reason.startswith(f"{kind}: ")
    message = reason.removeprefix(f"{kind}: ").rstrip(".")
    assert message and not message.startswith(f"{kind}:")
    assert transitions(before, cur) == [
        Notification("blocked", f"Run #{run_id} paused", f"Run #{run_id} paused: {message}. Resume later.")]
    assert transitions(cur, snapshot(session_factory, settings)) == []


def test_failed_notification_uses_the_first_line(session_factory, settings, site):
    site.broken_at.update({1, 2})
    before = snapshot(session_factory, settings)
    run_id, _ = run_collector(session_factory, site, settings)
    [note] = transitions(before, snapshot(session_factory, settings))
    assert (note.kind, note.title) == ("failed", f"Run #{run_id} failed")
    assert note.body.startswith("ParseError: ") and note.body.endswith(" Resumable.") and "\n" not in note.body


def test_budget_notification_also_when_the_same_run_pauses_again(session_factory, settings, site):
    m = manager(session_factory, site.fetch, settings)
    before = snapshot(session_factory, settings, m)
    run_id, _ = m.start("alice", "full", max_pages=2)
    assert m.wait(10)
    cur = snapshot(session_factory, settings, m)
    expected = [Notification("budget", f"Run #{run_id} paused", f"Run #{run_id} paused after 2 pages (budget).")]
    assert transitions(before, cur) == expected
    assert transitions(cur, snapshot(session_factory, settings, m)) == []
    m.resume(run_id, max_pages=2)                                         # budget already used: pauses at once
    assert m.wait(10)
    again = snapshot(session_factory, settings, m)
    assert again.run["status"] == "paused" and again.run["updated_at"] != cur.run["updated_at"]
    assert transitions(cur, again) == expected
    assert transitions(again, snapshot(session_factory, settings, m)) == []


def test_runs_of_another_process_notify_while_it_runs(session_factory, settings, site):
    """Polling during a run (owner "other") and after it: one notification when it ends."""
    other = CollectorLock(settings.collector_lock_file)
    assert other.acquire()
    notes, prev = [], snapshot(session_factory, settings)
    original = site.fetch

    def fetch_and_poll(url):
        nonlocal prev
        cur = snapshot(session_factory, settings)
        assert cur.owner == "other"
        notes.extend(transitions(prev, cur))
        prev = cur
        return original(url)

    try:
        c = Collector(session_factory, CallableFetcher(fetch_and_poll), settings)
        run_id = c.create_run("alice", "full")
        assert c.run(run_id) == "completed"
    finally:
        other.release()
    for _ in range(3):
        cur = snapshot(session_factory, settings)
        notes.extend(transitions(prev, cur))
        prev = cur
    assert [n.kind for n in notes] == ["completed"]


# --------------------------------------------------------------------------- lists

def test_events_since_filters_and_orders(session_factory, settings, site):
    site.challenge_at[3] = "captcha"
    first, _ = run_collector(session_factory, site, settings)
    second, _ = run_collector(session_factory, site, settings, mode="incremental")
    with session_factory() as s:
        everything = events_since(s, 0, limit=10_000)
        assert len(everything) == len(list(s.scalars(select(CollectionEvent))))
        ids = [e["id"] for e in everything]
        assert ids == sorted(ids)
        assert events_since(s, ids[2], limit=10_000) == everything[3:]
        assert events_since(s, 0, limit=2) == everything[:2]
        assert events_since(s, ids[-1]) == []
        assert events_since(s, None, limit=3) == everything[-3:]
        mine = events_since(s, 0, run_id=second, limit=10_000)
        assert mine and {e["run_id"] for e in mine} == {second}
        warnings = events_since(s, 0, min_level="warning", limit=10_000)
        assert warnings and {e["level"] for e in warnings} <= {"warning", "error"}
        assert any(e["kind"] == "captcha" and e["run_id"] == first for e in warnings)
        assert events_since(s, 0, min_level="debug", limit=10_000) == everything
        with pytest.raises(ValueError):
            events_since(s, 0, min_level="loud")


def test_recent_runs_and_users(session_factory, settings, site):
    first, _ = run_collector(session_factory, site, settings.model_copy(update={"max_pages_per_run": 2}))
    second, _ = run_collector(session_factory, site, settings, mode="incremental")
    with session_factory() as s:
        runs = recent_runs(s)
        assert [r["id"] for r in runs] == [second, first]
        assert runs[0]["username"] == "alice" and runs[1]["status"] == "paused"
        assert [r["id"] for r in recent_runs(s, limit=1)] == [second]
        [alice] = users(s)
        assert alice["username"] == "alice" and alice["stored_scrobbles"] == 23


# --------------------------------------------------------------------------- package rules

def test_desktop_model_does_not_import_qt():
    """The model, the desktop integration, the Overview queries and the image cache (and the package
    itself) stay Qt-free; only app/worker/bridge/tray import PySide6."""
    pkg = Path(lastfm_scraper.desktop.__file__).parent
    for path in (pkg / "__init__.py", pkg / "model.py", pkg / "integration.py", pkg / "overview.py",
                 pkg / "images.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        assert not [m for m in names if m.split(".")[0] in ("PySide6", "PyQt5", "PyQt6")], path


@pytest.mark.parametrize("name, ok", [
    ("emc298", True), ("Y2K_Ends", True), ("a-b_C9", True), ("x" * 64, True),
    ("", False), ("x" * 65, False), ("bad name", False), ("ümlaut", False), ("emc298\n", False),
    ("../etc", False), (None, False), (298, False),
])
def test_is_valid_username(name, ok):
    assert is_valid_username(name) is ok


def test_cli_does_not_import_qt():
    code = "import sys, lastfm_scraper.cli; sys.exit(any(m.split('.')[0] == 'PySide6' for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


def test_app_without_pyside6_prints_the_install_hint(monkeypatch, capsys):
    for name in [m for m in sys.modules if m.split(".")[0] in ("PySide6", "shiboken6")]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "PySide6", None)               # importing it now fails, as if missing
    monkeypatch.delitem(sys.modules, "lastfm_scraper.desktop.app", raising=False)
    assert cli.main(["app"]) == 1
    err = capsys.readouterr().err
    assert "install with: uv pip install --python .venv/bin/python -e '.[desktop]'" in err
