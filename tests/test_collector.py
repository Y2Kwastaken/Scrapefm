"""Collection runs against the fake site: full, incremental, pause on CAPTCHA, stop, resume."""

import fcntl
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from lastfm_scraper.collector import (
    AccessChallengeError,
    CallableFetcher,
    CollectionBusyError,
    CollectionManager,
    Collector,
)
from lastfm_scraper.collector.collector import recover_interrupted
from lastfm_scraper.collector.fetcher import BrowserFetcher
from lastfm_scraper.collector.lock import CollectorLock
from lastfm_scraper.collector.offline import classify, import_directory
from lastfm_scraper.db import (
    ChartSnapshot,
    CollectionEvent,
    CollectionRun,
    ListeningReport,
    LovedTrack,
    Scrobble,
    User,
    UserTag,
)
from tests.conftest import FIXTURES
from tests.fake_site import FakeSite, Play, make_user


def n(s, model, *where):
    return s.scalar(select(func.count()).select_from(model).where(*where))


@pytest.fixture
def site():
    user = make_user("alice", n_plays=23)
    user.loved = [(p.artist, p.track, p.at + timedelta(minutes=1)) for p in user.plays[:7]]
    user.tags = [("indie", 4), ("post-punk", 2)]
    return FakeSite(user, page_size=5)


def collector(session_factory, site, settings, stop=None):
    return Collector(session_factory, CallableFetcher(site.fetch), settings, stop)


def run_to_end(session_factory, site, settings, username="alice", mode="full", **kw):
    c = collector(session_factory, site, settings)
    run_id = c.create_run(username, mode, **kw)
    return run_id, c.run(run_id)


def test_full_run_collects_everything(session_factory, site, settings):
    run_id, status = run_to_end(session_factory, site, settings)
    assert status == "completed"
    with session_factory() as s:
        user = s.scalar(select(User))
        assert user.total_scrobbles == 23 and user.timezone == "America/Chicago"
        assert n(s, Scrobble) == 23
        assert n(s, LovedTrack, LovedTrack.removed_at.is_(None)) == 7
        assert n(s, UserTag) == 2
        assert n(s, ListeningReport) == 2
        snaps = s.scalars(select(ChartSnapshot)).all()
        assert {x.kind for x in snaps} == {"artists", "albums", "tracks"}
        # chart_max_pages=2 with 5 rows/page: the tracks chart (7 distinct songs x artists) is truncated
        assert all(x.pages_collected <= 2 for x in snaps)
        run = s.get(CollectionRun, run_id)
        assert run.stats["scrobbles"]["inserted"] == 23 - 10   # the profile already stored the 10 newest
        assert run.user.last_collected_at is not None
        # the event log records progress per window/step, not every page fetched
        kinds = [k for (k,) in s.execute(select(CollectionEvent.kind).where(CollectionEvent.run_id == run_id))]
        assert "page" not in kinds
        assert {"run_created", "run_started", "step_started", "step_completed", "run_completed"} <= set(kinds)
        windows = s.scalars(select(CollectionEvent).where(CollectionEvent.kind == "window_completed")).all()
        assert len(windows) == len([u for u in site.requests if "/library?" in u and "page=" not in u])
        assert sum(e.data["seen"] for e in windows) == 23
    # full history walked in calendar-year windows, newest first, from "scrobbling since",
    # then one catch-all window for plays dated before the account existed
    lib = [u for u in site.requests if "/library?" in u and "from=" in u]
    this_year = datetime.now(timezone.utc).year
    assert f"from={this_year}-01-01&to={this_year}-12-31" in lib[0]
    assert "from=2016-01-01&to=2016-12-31" in lib[-2] and "from=2002-01-01&to=2015-12-31" in lib[-1]


def test_locked_reports_are_skipped_not_fatal(session_factory, site, settings):
    site.users["alice"].locked_reports = {"year"}   # test settings: week + year
    run_id, status = run_to_end(session_factory, site, settings, steps=["reports", "tags"])
    assert status == "completed"
    with session_factory() as s:
        assert n(s, ListeningReport) == 1
        assert s.get(CollectionRun, run_id).stats["reports"] == {"pages": 2, "stored": 1, "unavailable": 1}
        ev = s.scalars(select(CollectionEvent).where(CollectionEvent.kind == "report_unavailable")).all()
        assert [e.data["period"] for e in ev] == ["year"]
        assert all(e.data["reason"] == "locked" and e.level == "info" for e in ev)
        assert n(s, UserTag) == 2        # the run carried on to the next step


def test_rerun_is_idempotent(session_factory, site, settings):
    run_to_end(session_factory, site, settings)
    run_to_end(session_factory, site, settings)
    with session_factory() as s:
        assert n(s, Scrobble) == 23
        assert n(s, LovedTrack) == 7


def test_incremental_fetches_only_new_pages(session_factory, site, settings):
    run_to_end(session_factory, site, settings, steps=["profile", "scrobbles"])
    user = site.users["alice"]
    newest = max(p.at for p in user.plays)
    user.plays += [Play("New Artist", f"New {i}", newest + timedelta(hours=i + 1)) for i in range(6)]
    site.requests.clear()
    _, status = run_to_end(session_factory, site, settings, mode="incremental", steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert n(s, Scrobble) == 29
    # 6 new plays at 5/page: pages 1-2 hold them, page 2 already reaches stored plays -> stop.
    assert [u.rsplit("/", 1)[-1] for u in site.requests] == ["library", "library?page=2"]


def test_incremental_without_data_falls_back_to_full(session_factory, site, settings):
    _, status = run_to_end(session_factory, site, settings, mode="incremental", steps=["scrobbles"])
    assert status == "completed"
    with session_factory() as s:
        assert n(s, Scrobble) == 23
        assert n(s, CollectionEvent, CollectionEvent.message.like("%full history%")) == 1


def test_captcha_pauses_without_retrying_and_resume_completes(session_factory, site, settings):
    site.challenge_at[4] = "captcha"
    c = collector(session_factory, site, settings)
    run_id = c.create_run("alice", "full")
    assert c.run(run_id) == "paused"
    assert len(site.requests) == 4                       # stopped right there: no retries
    with session_factory() as s:
        run = s.get(CollectionRun, run_id)
        assert run.pause_reason.startswith("captcha")
        assert run.current_step == "scrobbles"
        assert run.checkpoint["state"]["page"] >= 1      # where to pick up
        stored = n(s, Scrobble)
        ev = s.scalar(select(CollectionEvent).where(CollectionEvent.kind == "captcha"))
        assert ev.level == "warning" and ev.url == site.requests[3]
    assert stored > 0
    # Resume: continues from the failed page, finishes, no duplicates.
    assert collector(session_factory, site, settings).run(run_id) == "completed"
    assert site.requests[4] == site.requests[3]           # the CAPTCHA'd page is fetched again first
    with session_factory() as s:
        assert n(s, Scrobble) == 23
        assert s.get(CollectionRun, run_id).status == "completed"
        kinds = [e.kind for e in s.scalars(select(CollectionEvent).where(CollectionEvent.run_id == run_id))]
        assert "run_resumed" in kinds and kinds[-1] == "run_completed"


def test_stop_request_keeps_state(session_factory, site, settings):
    stop = threading.Event()
    original = site.fetch

    def fetch_then_stop(url):
        html = original(url)
        if len(site.requests) == 3:
            stop.set()
        return html

    c = Collector(session_factory, CallableFetcher(fetch_then_stop), settings, stop)
    run_id = c.create_run("alice", "full")
    assert c.run(run_id) == "stopped"
    assert len(site.requests) == 3
    assert collector(session_factory, site, settings).run(run_id) == "completed"
    with session_factory() as s:
        assert n(s, Scrobble) == 23


def test_page_budget_pauses_run(session_factory, site, settings):
    budget = settings.model_copy(update={"max_pages_per_run": 2})
    c = Collector(session_factory, CallableFetcher(site.fetch), budget)
    run_id = c.create_run("alice", "full")
    assert c.run(run_id) == "paused"
    with session_factory() as s:
        assert "budget" in s.get(CollectionRun, run_id).pause_reason
    assert len(site.requests) == 2


def test_one_off_unparseable_page_is_loaded_again_and_saved(session_factory, site, settings, tmp_path):
    site.broken_at.add(2)     # a single bad load, as seen once on a live Y2K_Ends run
    cfg = settings.model_copy(update={"debug_dump_dir": tmp_path / "debug"})
    run_id, status = run_to_end(session_factory, site, cfg)
    assert status == "completed"
    assert site.requests[1] == site.requests[2]          # same URL, loaded once more
    with session_factory() as s:
        assert n(s, Scrobble) == 23
        ev = s.scalar(select(CollectionEvent).where(CollectionEvent.kind == "parse_retry"))
        assert ev.level == "warning" and ev.url == site.requests[1]
    dumps = list((tmp_path / "debug").glob("*-unparsed-*.html"))
    assert len(dumps) == 1 and "Something unexpected" in dumps[0].read_text()


def test_unparseable_page_fails_run_but_it_can_resume(session_factory, site, settings):
    site.broken_at.update({1, 2})   # still broken when loaded again
    c = collector(session_factory, site, settings)
    run_id = c.create_run("alice", "full")
    assert c.run(run_id) == "failed"
    with session_factory() as s:
        run = s.get(CollectionRun, run_id)
        assert "ParseError" in run.error
        assert s.scalar(select(CollectionEvent).where(CollectionEvent.kind == "error")).data["traceback"]
    assert collector(session_factory, site, settings).run(run_id) == "completed"


def test_completed_runs_cannot_be_rerun(session_factory, site, settings):
    run_id, _ = run_to_end(session_factory, site, settings, steps=["profile"])
    with pytest.raises(ValueError):
        collector(session_factory, site, settings).run(run_id)


def test_unknown_steps_are_rejected(session_factory, site, settings):
    with pytest.raises(ValueError):
        collector(session_factory, site, settings).create_run("alice", "full", ["scrobbles", "playlists"])


def test_unloved_tracks_are_marked_removed_on_next_run(session_factory, site, settings):
    run_to_end(session_factory, site, settings, steps=["loved"])
    site.users["alice"].loved.pop(0)
    run_to_end(session_factory, site, settings, steps=["loved"])
    with session_factory() as s:
        assert n(s, LovedTrack) == 7
        assert n(s, LovedTrack, LovedTrack.removed_at.isnot(None)) == 1


def test_interrupted_runs_are_recovered_as_stopped(session_factory, site, settings):
    c = collector(session_factory, site, settings)
    run_id = c.create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "running"
        s.commit()
    assert recover_interrupted(session_factory) == 1
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "stopped"


@pytest.fixture
def lock_held_elsewhere(settings):
    """Another process collecting: a separate open of the lock file, flocked (conflicts even in-process)."""
    settings.collector_lock_file.parent.mkdir(parents=True, exist_ok=True)
    with open(settings.collector_lock_file, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
        fcntl.flock(f, fcntl.LOCK_UN)


def test_live_run_in_another_process_is_not_recovered(session_factory, site, settings, lock_held_elsewhere):
    run_id = collector(session_factory, site, settings).create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "running"
        s.commit()
    CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings)
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "running"
        assert n(s, CollectionEvent, CollectionEvent.kind == "run_interrupted") == 0
    assert CollectorLock(settings.collector_lock_file).held_elsewhere()      # recovery didn't keep it


def test_start_and_resume_refuse_while_another_process_collects(session_factory, site, settings,
                                                                lock_held_elsewhere):
    m = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings)
    with pytest.raises(CollectionBusyError, match="another process is collecting"):
        m.start("alice", "full")
    assert not m.is_running
    with session_factory() as s:
        assert n(s, CollectionRun) == 0                                  # no run created for nothing
    run_id = collector(session_factory, site, settings).create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "stopped"
        s.commit()
    with pytest.raises(CollectionBusyError, match="another process is collecting"):
        m.resume(run_id)
    assert not m.is_running


def test_collector_lock_is_held_during_a_run_and_released_after(session_factory, site, settings):
    gate = threading.Event()

    def slow_fetch(url):
        gate.wait(5)
        return site.fetch(url)

    m = CollectionManager(session_factory, lambda: CallableFetcher(slow_fetch), settings)
    m.start("alice", "full")
    other = CollectorLock(settings.collector_lock_file)
    assert not other.acquire()                                           # a second process would be refused
    gate.set()
    assert m.wait(10)
    assert m.status()["run"]["status"] == "completed"
    assert other.acquire()
    other.release()


def test_collector_lock_is_released_when_the_launch_fails(session_factory, site, settings):
    def broken_factory():
        raise RuntimeError("could not start chromedriver")

    m = CollectionManager(session_factory, broken_factory, settings)
    m.start("alice", "full")
    assert m.wait(5)
    assert not CollectorLock(settings.collector_lock_file).held_elsewhere()
    with pytest.raises(LookupError):
        m.resume(999)                                                    # fails after taking the lock
    assert not CollectorLock(settings.collector_lock_file).held_elsewhere()


def test_holder_pid_names_the_holder_without_taking_the_lock(settings):
    holder = CollectorLock(settings.collector_lock_file)
    probe = CollectorLock(settings.collector_lock_file)
    assert probe.holder_pid() is None                                    # no file yet
    assert holder.acquire()
    try:
        assert probe.holder_pid() == os.getpid()
        assert probe.holder_pid() == os.getpid()                         # asking twice changes nothing
        assert holder.held and not probe.held
        assert not CollectorLock(settings.collector_lock_file).acquire()  # still exclusively held
    finally:
        holder.release()
    assert settings.collector_lock_file.exists()
    assert probe.holder_pid() is None                                    # free again
    assert holder.acquire()
    holder.release()


def test_holder_pid_sees_a_plain_flock_and_survives_unreadable_proc_locks(settings, lock_held_elsewhere,
                                                                          monkeypatch):
    lock = CollectorLock(settings.collector_lock_file)
    assert lock.holder_pid() == os.getpid()
    real_open = open

    def no_proc_locks(path, *a, **kw):
        if str(path) == "/proc/locks":
            raise PermissionError(path)
        return real_open(path, *a, **kw)

    monkeypatch.setattr("builtins.open", no_proc_locks)
    assert lock.holder_pid() is None


def test_recover_returns_how_many_runs_it_stopped(session_factory, site, settings):
    run_id = collector(session_factory, site, settings).create_run("alice", "full")
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "running"
        s.commit()
    m = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings, recover=False)
    other = CollectorLock(settings.collector_lock_file)
    assert other.acquire()
    try:
        assert m.recover() == 0                                          # another process is live
    finally:
        other.release()
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "running"
    assert m.recover() == 1
    assert m.recover() == 0
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "stopped"


def test_max_pages_caps_only_that_run(session_factory, site, settings):
    m = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings)
    with pytest.raises(ValueError):
        m.start("alice", "full", max_pages=0)
    run_id, _ = m.start("alice", "full", max_pages=2)
    assert m.wait(10)
    with session_factory() as s:
        run = s.get(CollectionRun, run_id)
        assert run.status == "paused" and run.pause_reason == "page budget of 2 reached"
        assert run.pages_fetched == 2
    assert len(site.requests) == 2
    assert m.settings is settings and settings.max_pages_per_run is None
    # The budget counts the run's pages across resumes: one more page, then it pauses again.
    m.resume(run_id, max_pages=3)
    assert m.wait(10)
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "paused"
    assert len(site.requests) == 3
    # Without max_pages nothing is capped any more.
    m.resume(run_id)
    assert m.wait(10)
    assert m.status()["run"]["status"] == "completed"
    again, resumed = m.start("alice", "full", resume_unfinished=False)
    assert not resumed
    assert m.wait(10)
    with session_factory() as s:
        assert s.get(CollectionRun, again).status == "completed"
        assert s.get(CollectionRun, again).pages_fetched > 3


# --------------------------------------------------------------------------- manager (background thread)

def test_manager_start_status_and_resume_unfinished(session_factory, site, settings):
    site.challenge_at[2] = "captcha"
    m = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings)
    run_id, resumed = m.start("alice", "full")
    assert not resumed
    assert m.wait(10)
    st = m.status()
    assert not st["running"] and st["run"]["status"] == "paused" and st["last_event"]["kind"] == "captcha"
    # Starting again resumes the paused run instead of starting over.
    again, resumed = m.start("alice", "full")
    assert (again, resumed) == (run_id, True)
    assert m.wait(10)
    assert m.status()["run"]["status"] == "completed"


def test_manager_stop(session_factory, site, settings):
    gate = threading.Event()

    def slow_fetch(url):
        gate.wait(5)
        return site.fetch(url)

    m = CollectionManager(session_factory, lambda: CallableFetcher(slow_fetch), settings)
    run_id, _ = m.start("alice", "full")
    assert m.is_running
    with pytest.raises(Exception, match="already active"):
        m.start("alice", "full")
    m.stop()
    gate.set()
    assert m.wait(10)
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "stopped"
    m.resume(run_id)
    assert m.wait(10)
    assert m.status()["run"]["status"] == "completed"


# --------------------------------------------------------------------------- browser fetcher mapping

class _FakeBrowser:
    def __init__(self, exc):
        self.exc = exc
        self.quit_called = False

    def get_html(self, url):
        raise self.exc

    def quit(self):
        self.quit_called = True


@pytest.mark.parametrize("exc_name, kind", [
    ("CaptchaRequiredError", "captcha"), ("CaptchaCooldownError", "cooldown"), ("BlockedError", "blocked"),
    ("ChallengeNotClearedError", "challenge"), ("RateLimitedError", "rate_limited"), ("LoginError", "login"),
])
def test_browser_errors_become_access_challenges(exc_name, kind):
    import lastfm_scraper.browser as b

    fake = _FakeBrowser(getattr(b, exc_name)("nope"))
    f = BrowserFetcher()
    f._browser = fake
    with pytest.raises(AccessChallengeError) as info:
        f.fetch("https://www.last.fm/user/x")
    assert info.value.kind == kind
    assert fake.quit_called and f._browser is None     # the browser is closed, not hammered


# --------------------------------------------------------------------------- offline import

def test_classify_urls():
    assert classify("https://www.last.fm/user/emc298").kind == "profile"
    assert classify("https://www.last.fm/user/emc298/library?page=2").kind == "library"
    c = classify("https://www.last.fm/user/emc298/library/albums?date_preset=ALL")
    assert (c.kind, c.chart_kind, c.period) == ("chart", "albums", "ALL")
    assert classify("https://www.last.fm/user/emc298/listening-report/year").period == "year"
    assert classify("https://www.last.fm/music/Radiohead") is None


def test_import_saved_fixtures(session_factory):
    stats = import_directory(session_factory, FIXTURES / "emc298")
    assert stats["profile"] == 1 and stats["chart"] == 6 and stats["report"] == 2
    import_directory(session_factory, FIXTURES / "emc298")   # idempotent for scrobbles
    with session_factory() as s:
        assert n(s, Scrobble) == 200        # pages 1, 2, 200 and 477 (the 2018 window repeats page 1)
        assert n(s, ListeningReport) == 2
