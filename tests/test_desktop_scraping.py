"""Desktop app phase 7, Qt-free: the scraping settings' validation, effective values, per-run
overrides in the collection manager, and ending a cooldown by hand."""

import json
import time

import pytest

from lastfm_scraper.collector import CallableFetcher, CollectionManager
from lastfm_scraper.config import Settings
from lastfm_scraper.cooldown import clear_cooldown, cooldown_state, record_captcha
from lastfm_scraper.desktop import scraping
from tests.fake_site import FakeSite, make_user

DEFAULTS = {"min_delay": "15", "max_delay": "30", "captcha_cooldown": "6", "fetch_retries": "2",
            "fetch_retry_backoff": "30", "unavailable_backoff": "60", "challenge_timeout": "45",
            "challenge_retries": "2"}


def shown(**over):
    return {**DEFAULTS, **{k: str(v) for k, v in over.items()}}


# --------------------------------------------------------------------------- validation

def test_the_built_in_defaults_are_unchanged():
    s = Settings(_env_file=None)
    assert (s.min_delay, s.max_delay, s.captcha_cooldown) == (15.0, 30.0, 6 * 3600)
    assert (s.fetch_retries, s.fetch_retry_backoff, s.unavailable_backoff) == (2, 30.0, 60.0)
    assert (s.challenge_timeout, s.challenge_retries) == (45.0, 2)
    assert scraping.shown_values(s) == DEFAULTS
    v = scraping.validate(DEFAULTS)
    assert v.valid and not v.warning
    assert v.values == {"min_delay": 15.0, "max_delay": 30.0, "captcha_cooldown": 21600.0, "fetch_retries": 2,
                        "fetch_retry_backoff": 30.0, "unavailable_backoff": 60.0, "challenge_timeout": 45.0,
                        "challenge_retries": 2}


@pytest.mark.parametrize("key, ok, bad", [
    ("min_delay", ["1", "300", "2.5"], ["0.9", "301", "-1"]),
    ("max_delay", ["15", "300"], ["301"]),
    ("captcha_cooldown", ["0", "24", "0.5"], ["-0.1", "24.5"]),
    ("fetch_retries", ["0", "10"], ["11", "-1", "1.5"]),
    ("fetch_retry_backoff", ["0", "600"], ["601", "-1"]),
    ("unavailable_backoff", ["0", "600"], ["600.5"]),
    ("challenge_timeout", ["5", "300"], ["4.9", "301"]),
    ("challenge_retries", ["0", "10"], ["11", "2.5"]),
])
def test_bounds(key, ok, bad):
    other = {"max_delay": "300"} if key == "min_delay" else {}      # min may go up to 300 when max does
    for value in ok:
        assert scraping.validate(shown(**other, **{key: value})).valid, (key, value)
    for value in bad:
        v = scraping.validate(shown(**other, **{key: value}))
        assert list(v.errors) == [key] and key not in v.values, (key, value)


def test_error_messages():
    v = scraping.validate(shown(min_delay="", max_delay="abc", captcha_cooldown="25", fetch_retries="1.5",
                                challenge_timeout="nan"))
    assert list(v.errors.values()) == ["Delay between pages: min: required", "Delay between pages: max: enter a number",
                                       "CAPTCHA cooldown: 0–24 h", "Retries after a page error: enter a whole number",
                                       "Challenge timeout: enter a number"]
    assert scraping.validate(shown(fetch_retry_backoff="700")).errors == {
        "fetch_retry_backoff": "Retry backoff: 0–600 s"}


def test_max_below_min_is_invalid():
    v = scraping.validate(shown(min_delay=40, max_delay=30))
    assert v.errors == {"max_delay": "Delay between pages: max must be at least the min"}
    assert scraping.validate(shown(min_delay=40, max_delay=40)).valid
    assert scraping.validate({k: v for k, v in DEFAULTS.items() if k != "challenge_retries"}).errors == {
        "challenge_retries": "Challenge retries: required"}
    assert scraping.validate(shown(min_delay="20,5", max_delay=" 30 ")).values["min_delay"] == 20.5   # decimal comma


@pytest.mark.parametrize("over, warning", [
    ({}, False),
    ({"min_delay": 14.5}, True),
    ({"max_delay": 29}, True),
    ({"min_delay": 20, "max_delay": 40}, False),            # slower: fine
    ({"captcha_cooldown": 5.5}, True),
    ({"captcha_cooldown": 0}, True),
    ({"captcha_cooldown": 12}, False),
    ({"fetch_retries": 10, "fetch_retry_backoff": 0, "unavailable_backoff": 0, "challenge_retries": 0}, False),
    ({"min_delay": 5, "max_delay": 4}, True),                # still warns while invalid
])
def test_warning_when_faster_than_the_default(over, warning):
    assert scraping.validate(shown(**over)).warning is warning


def test_hours_are_stored_as_seconds():
    v = scraping.validate(shown(captcha_cooldown="1.1"))
    assert v.values["captcha_cooldown"] == 3960.0
    s = Settings(_env_file=None, captcha_cooldown=v.values["captcha_cooldown"])
    assert scraping.shown_values(s)["captcha_cooldown"] == "1.1"


# --------------------------------------------------------------------------- effective values

@pytest.fixture
def env_settings(tmp_path, monkeypatch):
    """Settings read from a .env that sets a min delay and a cooldown."""
    for key in ("LASTFM_MIN_DELAY", "LASTFM_MAX_DELAY", "LASTFM_CAPTCHA_COOLDOWN"):
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text("LASTFM_MIN_DELAY=20\nLASTFM_CAPTCHA_COOLDOWN=7200\n", encoding="utf-8")
    return Settings(_env_file=env)


def test_effective_is_the_override_else_the_env_value(env_settings):
    base = env_settings
    eff = scraping.effective(base, {"max_delay": 45.0, "fetch_retries": 4})
    assert (eff.min_delay, eff.max_delay, eff.captcha_cooldown, eff.fetch_retries) == (20.0, 45.0, 7200.0, 4)
    assert (eff.fetch_retry_backoff, eff.challenge_timeout) == (30.0, 45.0)       # built-in defaults
    assert (base.max_delay, base.fetch_retries) == (30.0, 2)                       # the base is untouched
    assert scraping.effective(base, {}) is base
    assert scraping.effective(base, {"captcha_cooldown": 1800.0}).captcha_cooldown == 1800.0


def test_only_values_that_differ_from_env_are_stored(env_settings):
    v = scraping.validate(shown(min_delay=20, captcha_cooldown=2, fetch_retries=3))
    assert scraping.overrides_for(v.values, env_settings) == {"fetch_retries": 3}
    v = scraping.validate(shown(min_delay=20, captcha_cooldown=6))
    assert scraping.overrides_for(v.values, env_settings) == {"captcha_cooldown": 21600.0}


def test_hints_show_the_default_and_the_env_value(env_settings):
    plain = scraping.describe(Settings(_env_file=None))
    assert plain["min_delay"]["hint"] == "default 15–30 s. Each page waits a random time between min and max."
    assert plain["captcha_cooldown"]["hint"] == ("default 6 h. No browser starts this long after a CAPTCHA. "
                                                 "0 = no cooldown.")
    assert plain["fetch_retry_backoff"]["hint"] == "default 30 s. Wait before each retry."
    assert plain["challenge_retries"]["advanced"] and not plain["fetch_retries"]["advanced"]
    env = scraping.describe(env_settings)
    assert env["max_delay"]["hint"].startswith("default 15–30 s (.env: 20–30 s). ")
    assert env["captcha_cooldown"]["hint"].startswith("default 6 h (.env: 2 h). ")


def test_stored_values_are_sanitized():
    base = Settings(_env_file=None)
    raw = {"min_delay": "20", "max_delay": "40.5", "fetch_retries": "3", "captcha_cooldown": "90000",
           "challenge_retries": "1.5", "unavailable_backoff": "lots", "database_url": "sqlite:///x", "bogus": "1"}
    assert scraping.sanitize(raw, base) == {"min_delay": 20.0, "max_delay": 40.5, "fetch_retries": 3}
    assert scraping.sanitize({"min_delay": "40"}, base) == {}                  # above the .env max: both dropped
    assert scraping.sanitize({"min_delay": "40", "max_delay": "50"}, base) == {"min_delay": 40.0, "max_delay": 50.0}
    assert scraping.sanitize({"captcha_cooldown": None}, base) == {}


# --------------------------------------------------------------------------- the manager's per-run overrides

def test_manager_runs_with_per_run_overrides(session_factory, settings):
    site = FakeSite(make_user("alice", n_plays=8), page_size=5)
    manager = CollectionManager(session_factory, lambda: CallableFetcher(site.fetch), settings)
    assert manager.run_settings is settings
    run_id, _ = manager.start("alice", "full", max_pages=50, overrides={"min_delay": 40.0, "max_delay": 50.0})
    assert manager.wait(10)
    run = manager.run_settings
    assert (run.min_delay, run.max_delay, run.max_pages_per_run) == (40.0, 50.0, 50)
    assert manager.settings is settings and settings.min_delay == 15.0      # the manager's own stay
    manager.start("alice", "full", resume_unfinished=False)
    assert manager.wait(10)
    assert manager.run_settings is settings                                  # no overrides, no budget: no copy
    with pytest.raises(ValueError):
        manager.start("alice", "full", max_pages=0, overrides={"min_delay": 40.0})


# --------------------------------------------------------------------------- ending a cooldown

def test_clear_cooldown(settings):
    assert clear_cooldown(settings) is False                    # nothing recorded
    record_captcha(settings, "https://www.last.fm/user/alice")
    assert cooldown_state(settings) is not None
    assert clear_cooldown(settings) is True
    assert not settings.captcha_state_file.exists() and cooldown_state(settings) is None


def test_the_cooldown_length_is_read_live(settings):
    settings.captcha_state_file.write_text(json.dumps({"at": time.time() - 2 * 3600, "url": "u"}), encoding="utf-8")
    assert cooldown_state(settings)["remaining_s"] == pytest.approx(4 * 3600, abs=5)
    assert cooldown_state(scraping.effective(settings, {"captcha_cooldown": 3600.0})) is None
    assert cooldown_state(scraping.effective(settings, {"captcha_cooldown": 3 * 3600.0}))["remaining_s"] == \
        pytest.approx(3600, abs=5)
    assert settings.captcha_state_file.exists()                 # only "End cooldown now" removes it
