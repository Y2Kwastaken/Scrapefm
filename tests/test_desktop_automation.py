"""Desktop automation (Qt-free parts + the worker's decisions): pace and time left, the session
summary, auto-resume after a CAPTCHA cooldown, and the scheduled sync."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from lastfm_scraper.desktop import automation, model
from lastfm_scraper.desktop.automation import Prefs, RunMeter

COOL = {"until": datetime(2026, 12, 3, 12, tzinfo=UTC)}


def run(id=1, status="running", pages=0, reason=None, username="alice"):
    return {"id": id, "status": status, "pages_fetched": pages, "pause_reason": reason, "username": username,
            "updated_at": datetime(2026, 12, 3, tzinfo=UTC), "stats": {}, "error": None}


def snap(r=None, owner="none", stored=0, cooldown=None, **kw):
    idle = owner == "none" and cooldown is None
    base = model.Snapshot(owner=owner, other_pid=None, run=r, pause_kind=model.pause_kind(r), state="idle",
                          cooldown=cooldown, can_start=idle, can_resume=idle and r is not None
                          and r["status"] in ("paused", "stopped", "failed"),
                          can_stop=owner == "app", resumable_run_id=r["id"] if r and r["status"] != "running" else None,
                          stored_scrobbles=stored, account_configured=True, needs_recovery=False,
                          profile_in_use=False)
    return replace(base, **kw)


CAPTCHA = "captcha: Human CAPTCHA served; stopping."


# --------------------------------------------------------------------------- prefs

def test_prefs_parse_and_validate():
    assert automation.parse_prefs(None) == Prefs()
    assert automation.parse_prefs({"auto_resume": "true", "sync_hours": "12"}) == Prefs(True, 12)
    assert automation.parse_prefs({"auto_resume": "false", "sync_hours": "x"}) == Prefs(False, 0)
    assert automation.check_sync_hours("") == (0, None)
    assert automation.check_sync_hours("24") == (24, None)
    assert automation.check_sync_hours("1.5")[1] == "Sync interval: enter a whole number of hours"
    assert automation.check_sync_hours("200")[1] == "Sync interval: 0–168 h"


# --------------------------------------------------------------------------- pace and summary

def test_pace_needs_a_minute_then_estimates_time_left():
    m = RunMeter()
    pace, summary = m.update(snap(run(pages=10), owner="app", stored=500), 0.0, total=10_500)
    assert pace == automation.Pace(None, None) and summary is None
    pace, _ = m.update(snap(run(pages=12), owner="app", stored=600), 30.0, total=10_500)
    assert pace.pages_per_min is None                           # under 45 s measured
    pace, _ = m.update(snap(run(pages=30), owner="app", stored=1500), 60.0, total=10_500)
    assert pace.pages_per_min == pytest.approx(20.0)            # 20 pages in 60 s
    assert pace.eta_s == pytest.approx(9000 / (1000 / 60))      # 9,000 left at 1,000 per minute
    pace, _ = m.update(snap(run(pages=30), owner="app", stored=1500), 90.0, total=None)
    assert pace.eta_s is None and pace.pages_per_min == pytest.approx(40.0 / 3)


def test_session_summary_when_the_run_halts():
    m = RunMeter()
    m.update(snap(run(pages=40), owner="app", stored=2000), 100.0)
    m.update(snap(run(pages=60), owner="app", stored=3000), 400.0)
    pace, summary = m.update(snap(run(pages=61, status="stopped"), stored=3050), 2900.0)
    assert pace.pages_per_min is None
    assert (summary.run_id, summary.status, summary.pages, summary.scrobbles) == (1, "stopped", 21, 1050)
    assert summary.text(2) == "This session: 21 pages, +1,050 scrobbles, 2 retries, 47 min."
    assert m.update(snap(run(pages=61, status="stopped")), 3000.0)[1] is None        # once


def test_with_summary_appends_or_adds_a_stop_note():
    s = automation.SessionSummary(4, "paused", 1, 50, 3725, datetime.now(UTC))
    note = model.Notification("captcha", "CAPTCHA", "CAPTCHA: run #4 paused.")
    other = model.Notification("cooldown_over", "Cooldown over", "Cooldown over.")
    out = automation.with_summary([other, note], s)
    assert out[1].body == "CAPTCHA: run #4 paused. This session: 1 page, +50 scrobbles, 1 h 02 min."
    assert out[0] == other
    stopped = replace(s, status="stopped")
    assert automation.with_summary([], stopped, 1) == [model.Notification(
        "stopped", "Run #4 stopped", "Run #4 stopped. This session: 1 page, +50 scrobbles, 1 retry, 1 h 02 min.")]
    assert automation.with_summary([note], None) == [note]


# --------------------------------------------------------------------------- decisions

def test_auto_resume_only_after_a_captcha_cooldown_ends():
    on = Prefs(auto_resume=True)
    paused = run(status="paused", reason=CAPTCHA)
    before, after = snap(paused, cooldown=COOL), snap(paused)
    assert automation.auto_resume_run(before, after, on) == 1
    assert automation.auto_resume_run(before, after, Prefs()) is None                     # off
    assert automation.auto_resume_run(None, after, on) is None                            # app just started
    assert automation.auto_resume_run(after, after, on) is None                           # no cooldown ended
    assert automation.auto_resume_run(before, snap(paused, cooldown=COOL), on) is None    # still cooling down
    for reason in ("blocked: hard block", "login: needs a logged-in account", "page budget of 40 reached"):
        r = run(status="paused", reason=reason)
        assert automation.auto_resume_run(snap(r, cooldown=COOL), snap(r), on) is None
    for status in ("stopped", "failed"):
        r = run(status=status)
        assert automation.auto_resume_run(snap(r, cooldown=COOL), snap(r), on) is None
    busy = snap(paused, owner="other", can_resume=False)
    assert automation.auto_resume_run(before, busy, on) is None


def test_sync_due_picks_the_profile_collected_longest_ago():
    now = datetime(2026, 12, 3, 12, tzinfo=UTC)
    profiles = [{"username": "alice", "last_collected_at": (now - timedelta(hours=30)).replace(tzinfo=None)},
                {"username": "bob", "last_collected_at": now - timedelta(hours=50)},
                {"username": "carol", "last_collected_at": None}]
    idle = snap(run(status="completed"))
    assert automation.sync_due(idle, Prefs(sync_hours=24), profiles, now, {}) == "bob"
    assert automation.sync_due(idle, Prefs(sync_hours=24), profiles, now, {"bob": now - timedelta(hours=1)}) == "alice"
    assert automation.sync_due(idle, Prefs(sync_hours=48), profiles, now, {"bob": now}) is None
    assert automation.sync_due(idle, Prefs(), profiles, now, {}) is None                  # off
    assert automation.sync_due(idle, Prefs(sync_hours=72), profiles, now, {}) is None     # nobody due
    for busy in (snap(run(), owner="app"), snap(run(status="completed"), cooldown=COOL),
                 snap(run(status="paused", reason="login: x")), snap(run(status="completed"), profile_in_use=True,
                                                                    can_start=False)):
        assert automation.sync_due(busy, Prefs(sync_hours=24), profiles, now, {}) is None
    budget = snap(run(status="paused", reason="page budget of 40 reached"))
    assert automation.sync_due(budget, Prefs(sync_hours=24), profiles, now, {}) == "bob"


# --------------------------------------------------------------------------- the worker acting on them

class FakeManager:
    def __init__(self):
        self.calls = []

    def resume(self, run_id, max_pages=None, overrides=None):
        self.calls.append(("resume", run_id))
        return run_id

    def start(self, username, mode, steps, resume_unfinished=True, max_pages=None, overrides=None):
        self.calls.append(("start", username, mode, resume_unfinished))
        return 9, False


@pytest.fixture
def worker(settings, session_factory):
    pytest.importorskip("PySide6")
    from lastfm_scraper.desktop.worker import BackendWorker

    w = BackendWorker(settings, session_factory, automation_prefs={"auto_resume": True, "sync_hours": 24})
    w.manager = FakeManager()
    return w


def test_worker_auto_resumes_at_most_three_times_until_the_user_resumes(worker):
    paused = run(status="paused", reason=CAPTCHA)
    before, after = snap(paused, cooldown=COOL), snap(paused)
    over = [model.Notification("cooldown_over", "Cooldown over", "Cooldown over: you can resume run #1.")]
    for n in (1, 2, 3):
        notes = worker._automate(before, after, list(over))
        assert [x.kind for x in notes] == ["auto_resumed"] and f"({n} of 3)" in notes[0].body
    notes = worker._automate(before, after, list(over))
    assert [x.kind for x in notes] == ["cooldown_over", "auto_resume_limit"]
    assert worker.manager.calls == [("resume", 1)] * 3
    worker._auto_resumes.clear()                    # what a manual start or resume does
    assert [x.kind for x in worker._automate(before, after, [])] == ["auto_resumed"]


def test_worker_never_auto_resumes_after_end_cooldown_now(worker, monkeypatch):
    from lastfm_scraper.desktop import worker as worker_module

    monkeypatch.setattr(worker_module.cooldown, "clear_cooldown", lambda settings: None)
    worker.manager.calls.clear()
    paused = run(status="paused", reason=CAPTCHA)
    worker.manager.is_running = False
    monkeypatch.setattr(worker, "poll", lambda: None)
    worker.endCooldown()
    assert worker._automate(snap(paused, cooldown=COOL), snap(paused), []) == []
    assert worker.manager.calls == []
    # Only that one ending is skipped: the next cooldown that runs out resumes again.
    assert [x.kind for x in worker._automate(snap(paused, cooldown=COOL), snap(paused), [])] == ["auto_resumed"]


def test_worker_syncs_after_its_grace_period_once_per_interval(worker):
    now = datetime.now(UTC)
    worker._user_rows = [{"username": "alice", "last_collected_at": now - timedelta(days=2)}]
    idle = snap(run(status="completed"))
    assert worker._automate(idle, idle, []) == [] and worker.manager.calls == []           # just started
    worker._born -= automation.SYNC_GRACE_S
    worker._automate(idle, idle, [])
    worker._automate(idle, idle, [])
    assert worker.manager.calls == [("start", "alice", "incremental", True)]
    worker.setAutomation({"auto_resume": False, "sync_hours": 0})
    worker._sync_attempts.clear()
    worker._automate(idle, idle, [])
    assert len(worker.manager.calls) == 1                                                  # turned off
