"""Recovery from browser crashes, access challenges, database errors and dead threads."""

import threading

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from lastfm_scraper.collector import CallableFetcher, CollectionManager, Collector, FetchError
from lastfm_scraper.collector.fetcher import BrowserFetcher
from lastfm_scraper.db import CollectionEvent, CollectionRun, Scrobble
from lastfm_scraper.ingest import Ingestor
from tests.fake_site import FakeSite, make_user


@pytest.fixture
def site():
    return FakeSite(make_user("alice", n_plays=23), page_size=5)


def scrobbles(session_factory):
    with session_factory() as s:
        return s.scalar(select(func.count(Scrobble.id)))


def flaky(site, fail_requests: set[int], exc=FetchError("chrome crashed")):
    calls = {"n": 0}

    def fetch(url):
        calls["n"] += 1
        if calls["n"] in fail_requests:
            raise exc
        return site.fetch(url)
    return fetch


def test_browser_crash_is_retried_and_run_completes(session_factory, site, settings):
    c = Collector(session_factory, CallableFetcher(flaky(site, {3})), settings)
    run_id = c.create_run("alice", "full", ["profile", "scrobbles"])
    assert c.run(run_id) == "completed"
    assert scrobbles(session_factory) == 23
    with session_factory() as s:
        retries = s.scalars(select(CollectionEvent).where(CollectionEvent.kind == "fetch_retry")).all()
        assert len(retries) == 1 and retries[0].level == "warning"


def test_persistent_crash_fails_run_after_limited_retries(session_factory, site, settings):
    c = Collector(session_factory, CallableFetcher(flaky(site, {2, 3, 4, 5})), settings)
    run_id = c.create_run("alice", "full", ["profile", "scrobbles"])
    assert c.run(run_id) == "failed"
    with session_factory() as s:
        run = s.get(CollectionRun, run_id)
        assert "chrome crashed" in run.error and run.checkpoint["step_index"] == 1   # profile step kept
    assert Collector(session_factory, CallableFetcher(site.fetch), settings).run(run_id) == "completed"
    assert scrobbles(session_factory) == 23


def test_access_challenges_are_never_retried(session_factory, site, settings):
    site.challenge_at[2] = "blocked"
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    run_id = c.create_run("alice", "full", ["profile", "scrobbles"])
    assert c.run(run_id) == "paused"
    assert len(site.requests) == 2


def test_stop_during_retry_backoff(session_factory, site, settings):
    slow = settings.model_copy(update={"fetch_retry_backoff": 30})
    stop = threading.Event()

    def crash(url):
        threading.Timer(0.1, stop.set).start()
        raise FetchError("crash")

    c = Collector(session_factory, CallableFetcher(crash), slow, stop)
    run_id = c.create_run("alice", "full", ["profile"])
    assert c.run(run_id) == "stopped"          # returned promptly, not after 30 s


def test_database_error_mid_page_rolls_back_and_resumes(session_factory, site, settings, monkeypatch):
    original = Ingestor.ingest_scrobbles
    calls = {"n": 0}

    def failing(self, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 4:
            raise OperationalError("INSERT ...", {}, Exception("database is locked"))
        return original(self, *a, **kw)

    monkeypatch.setattr(Ingestor, "ingest_scrobbles", failing)
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    run_id = c.create_run("alice", "full", ["profile", "scrobbles"])
    assert c.run(run_id) == "failed"
    with session_factory() as s:
        run = s.get(CollectionRun, run_id)
        assert "database is locked" in run.error
        page_before_failure = run.checkpoint["state"]["page"]
    stored = scrobbles(session_factory)
    monkeypatch.setattr(Ingestor, "ingest_scrobbles", original)
    assert Collector(session_factory, CallableFetcher(site.fetch), settings).run(run_id) == "completed"
    assert scrobbles(session_factory) == 23 and stored < 23 and page_before_failure >= 1


def test_halt_falls_back_to_a_fresh_session(session_factory, site, settings, monkeypatch):
    from sqlalchemy.orm import Session

    def broken(url):
        raise RuntimeError("boom")

    c = Collector(session_factory, CallableFetcher(broken), settings)
    run_id = c.create_run("alice", "full", ["profile"])
    real_rollback = Session.rollback
    state = {"broken": True}

    def rollback(self):
        if state["broken"]:
            state["broken"] = False       # the run's own session is unusable once
            raise OperationalError("ROLLBACK", {}, Exception("disk I/O error"))
        return real_rollback(self)

    monkeypatch.setattr(Session, "rollback", rollback)
    assert c.run(run_id) == "failed"
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "failed"


def test_manager_never_leaves_runs_running(session_factory, settings):
    def factory():
        raise RuntimeError("could not start chromedriver")

    m = CollectionManager(session_factory, factory, settings)
    run_id, _ = m.start("alice", "full")
    assert m.wait(5)
    with session_factory() as s:
        run = s.get(CollectionRun, run_id)
        assert run.status == "failed" and "chromedriver" in run.error     # resumable, not stuck


class _CrashingBrowser:
    def __init__(self):
        self.quit_calls = 0

    def get_html(self, url):
        from selenium.common.exceptions import WebDriverException

        raise WebDriverException("chrome not reachable")

    def quit(self):
        self.quit_calls += 1
        raise OSError("already dead")      # a crashed browser may not even quit cleanly


def test_browser_fetcher_discards_crashed_browser():
    f = BrowserFetcher()
    dead = _CrashingBrowser()
    f._browser = dead
    with pytest.raises(FetchError, match="chrome not reachable"):
        f.fetch("https://www.last.fm/user/x")
    assert dead.quit_calls == 1 and f._browser is None     # next fetch starts a new browser


def test_interrupted_run_resumes_from_checkpoint(session_factory, site, settings):
    """Simulates a killed process: the run row says 'running' with a mid-step checkpoint."""
    c = Collector(session_factory, CallableFetcher(site.fetch), settings)
    run_id = c.create_run("alice", "full", ["profile", "scrobbles"])
    site.challenge_at[4] = "captcha"
    c.run(run_id)
    with session_factory() as s:
        s.get(CollectionRun, run_id).status = "running"       # as if the process died
        s.commit()
    m = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings)   # startup recovery
    with session_factory() as s:
        assert s.get(CollectionRun, run_id).status == "stopped"
    m.resume(run_id)
    assert m.wait(10)
    assert scrobbles(session_factory) == 23
