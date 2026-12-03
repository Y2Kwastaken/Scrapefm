"""Browser-layer logic that runs without launching Chrome."""

import json
import threading
import time

import pytest

from lastfm_scraper.browser import CaptchaCooldownError, CaptchaRequiredError
from lastfm_scraper.browser.stealth import StealthBrowser, reduced_user_agent
from lastfm_scraper.config import Settings


def test_reduced_user_agent_format():
    ua = reduced_user_agent(158)
    assert ua is not None and "Chrome/158.0.0.0 " in ua and "Headless" not in ua


def _browser(tmp_path, cooldown):
    s = Settings(captcha_cooldown=cooldown, captcha_state_file=tmp_path / "captcha.json",
                 debug_dump_dir=None, browser_binary="/bin/true", chrome_version_main=158)
    return StealthBrowser(s)


def test_captcha_cooldown_blocks_start(tmp_path):
    b = _browser(tmp_path, cooldown=3600)
    b.record_captcha("https://www.last.fm/user/x")
    with pytest.raises(CaptchaCooldownError) as exc:
        b.start()  # must refuse before launching anything
    assert isinstance(exc.value, CaptchaRequiredError)


def test_captcha_cooldown_expires(tmp_path):
    b = _browser(tmp_path, cooldown=60)
    (tmp_path / "captcha.json").write_text(json.dumps({"at": time.time() - 61, "url": "u"}))
    b.check_captcha_cooldown()  # no raise


def test_captcha_cooldown_disabled(tmp_path):
    b = _browser(tmp_path, cooldown=0)
    b.record_captcha("u")
    b.check_captcha_cooldown()


def test_cooldown_state_is_reported_without_a_browser(tmp_path):
    from lastfm_scraper.cooldown import cooldown_state, record_captcha

    s = Settings(captcha_cooldown=3600, captcha_state_file=tmp_path / "captcha.json")
    assert cooldown_state(s) is None
    record_captcha(s, "https://www.last.fm/user/x")
    state = cooldown_state(s)
    assert state["url"] == "https://www.last.fm/user/x" and 3590 < state["remaining_s"] <= 3600


# --------------------------------------------------------------------------- closed for good (no Chrome launched)

class FakeChrome:
    """Stands in for ``uc.Chrome``: records launches and quits; can hold the launch at ``gate``."""

    launched: list["FakeChrome"] = []
    gate: "threading.Event | None" = None
    starting = None

    def __init__(self, **kwargs):
        if FakeChrome.starting is not None:
            FakeChrome.starting.set()
        if FakeChrome.gate is not None:
            assert FakeChrome.gate.wait(5)
        self.quits = 0
        FakeChrome.launched.append(self)

    def set_page_load_timeout(self, seconds):
        pass

    def execute_script(self, script):
        return "Mozilla/5.0 Chrome/158.0.0.0" if "userAgent" in script else "ANGLE (NVIDIA)"

    def quit(self):
        self.quits += 1


@pytest.fixture
def fake_chrome(monkeypatch, tmp_path):
    """Settings whose browsers launch FakeChrome; returns the settings."""
    import lastfm_scraper.browser.stealth as stealth

    FakeChrome.launched, FakeChrome.gate, FakeChrome.starting = [], None, None
    monkeypatch.setattr(stealth.uc, "Chrome", FakeChrome)
    return Settings(_env_file=None, captcha_cooldown=0, captcha_state_file=tmp_path / "captcha.json",
                    profile_dir=tmp_path / "profile", debug_dump_dir=None, browser_binary="/bin/true",
                    chrome_version_main=158, auto_login=False)


def test_restart_relaunches_while_open(fake_chrome):
    b = StealthBrowser(fake_chrome)
    b.start()
    b.restart()                                         # normal use: a fresh Chrome
    first, second = FakeChrome.launched
    assert first.quits == 1 and b.driver is second and second.quits == 0


def test_quit_closes_the_browser_for_good(fake_chrome):
    from lastfm_scraper.browser import BrowserClosedError

    b = StealthBrowser(fake_chrome)
    assert b.driver is FakeChrome.launched[0]          # the lazy property launches once
    b.quit()
    assert FakeChrome.launched[0].quits == 1
    for relaunch in (lambda: b.driver, b.restart, b.start):
        with pytest.raises(BrowserClosedError):
            relaunch()
    assert len(FakeChrome.launched) == 1                # never launched again


def test_quit_while_chrome_is_starting_closes_it_once_up(fake_chrome):
    from lastfm_scraper.browser import BrowserClosedError

    FakeChrome.gate, FakeChrome.starting = threading.Event(), threading.Event()
    b = StealthBrowser(fake_chrome)
    errors = []
    starter = threading.Thread(target=lambda: _capture(b.start, errors))
    starter.start()
    assert FakeChrome.starting.wait(5)                  # uc.Chrome() is running
    b.quit()                                            # lands mid-launch: nothing to quit yet
    FakeChrome.gate.set()
    starter.join(5)
    [chrome] = FakeChrome.launched
    assert chrome.quits == 1 and b._driver is None
    assert len(errors) == 1 and isinstance(errors[0], BrowserClosedError)


def test_fetcher_close_is_final_but_failures_are_not(fake_chrome, monkeypatch):
    from selenium.common.exceptions import WebDriverException

    from lastfm_scraper.collector import BrowserFetcher, FetchError

    pages = iter([WebDriverException("chrome not reachable"), "<html>ok</html>"])

    def get_html(self, url):
        page = next(pages)
        if isinstance(page, Exception):
            raise page
        return page

    monkeypatch.setattr(StealthBrowser, "get_html", get_html)
    f = BrowserFetcher(fake_chrome)
    with pytest.raises(FetchError):
        f.fetch("https://www.last.fm/user/x")           # a crash discards the browser ...
    assert f.fetch("https://www.last.fm/user/x") == "<html>ok</html>"    # ... and the next fetch relaunches
    assert [c.quits for c in FakeChrome.launched] == [1, 0]
    f.close()
    assert FakeChrome.launched[1].quits == 1
    with pytest.raises(FetchError, match="closed"):
        f.fetch("https://www.last.fm/user/x")
    assert len(FakeChrome.launched) == 2


def test_fetcher_close_during_chrome_start(fake_chrome):
    """The app's force-quit closes the fetcher while the collector thread is launching Chrome."""
    from lastfm_scraper.collector import BrowserFetcher, FetchError

    FakeChrome.gate, FakeChrome.starting = threading.Event(), threading.Event()
    f = BrowserFetcher(fake_chrome)
    errors = []
    fetching = threading.Thread(target=lambda: _capture(lambda: f.fetch("https://www.last.fm/user/x"), errors))
    fetching.start()
    assert FakeChrome.starting.wait(5)
    f.close()
    FakeChrome.gate.set()
    fetching.join(5)
    [chrome] = FakeChrome.launched
    assert chrome.quits == 1                            # Chrome did not outlive the close
    assert len(errors) == 1 and isinstance(errors[0], FetchError)
    with pytest.raises(FetchError):
        f.fetch("https://www.last.fm/user/x")
    assert len(FakeChrome.launched) == 1


def _capture(func, errors):
    try:
        func()
    except Exception as exc:  # noqa: BLE001 - the test inspects it
        errors.append(exc)


def test_quit_reaps_chrome_so_it_is_not_left_a_zombie():
    """undetected-chromedriver's quit() only sends SIGTERM to Chrome (our child); _quit_quietly must
    also collect it, or a stopped run leaves a zombie that keeps the profile "in use"."""
    import os
    import subprocess

    from lastfm_scraper.browser import stealth

    chrome = subprocess.Popen(["sleep", "60"])

    class FakeDriver:
        browser_pid = chrome.pid

        def quit(self):
            os.kill(chrome.pid, 15)         # what uc's quit() does: SIGTERM, no wait

    stealth._quit_quietly(FakeDriver())
    assert not os.path.exists(f"/proc/{chrome.pid}")            # exited and reaped
    chrome.returncode = -15                                     # reaped outside Popen; keep it quiet


def test_reap_kills_a_chrome_that_ignores_sigterm():
    import os
    import subprocess

    from lastfm_scraper.browser import stealth

    import sys

    stubborn = subprocess.Popen([sys.executable, "-c", "import signal, time; "
                                 "signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); "
                                 "time.sleep(60)"], stdout=subprocess.PIPE, text=True)
    assert stubborn.stdout.readline().strip() == "ready"       # SIGTERM is ignored from here on
    os.kill(stubborn.pid, 15)
    stealth._reap(stubborn.pid, timeout=0.3)
    assert not os.path.exists(f"/proc/{stubborn.pid}")
    stubborn.returncode = -9
    stubborn.stdout.close()
    stealth._reap(None)                                         # no PID: nothing to do
    stealth._reap(os.getpid() + 10_000_000, timeout=0.1)        # not our child: ignored


class _PageDriver:
    """A driver that "loads" a URL by landing on ``landing(url)`` with ``html``."""

    def __init__(self, landing, html="<html><body>library</body></html>"):
        self.landing, self.html, self.current_url, self.loads = landing, html, "", []

    def get(self, url):
        self.loads.append(url)
        self.current_url = self.landing(url)

    @property
    def page_source(self):
        return self.html


def _loaded(tmp_path, monkeypatch, driver, logged_in):
    from lastfm_scraper.browser import stealth

    b = _browser(tmp_path, cooldown=0)
    b._driver, b.logged_in = driver, logged_in
    monkeypatch.setattr(b, "_pace", lambda: None)
    monkeypatch.setattr(b, "_settle_challenge",
                        lambda: stealth.PageState(url=driver.current_url, title="", challenged=False, blocked=False))
    return b


def test_redirect_to_login_while_logged_out_is_a_login_pause(tmp_path, monkeypatch):
    from lastfm_scraper.browser import LoginError
    from lastfm_scraper.collector.fetcher import AccessChallengeError, BrowserFetcher

    url = "https://www.last.fm/user/x/library?from=2026-01-01&to=2026-12-31"
    driver = _PageDriver(lambda u: "https://www.last.fm/login?next=/user/x/library")
    b = _loaded(tmp_path, monkeypatch, driver, logged_in=False)
    with pytest.raises(LoginError, match="needs a logged-in account"):
        b.get_html(url)
    assert driver.loads == [url]                    # no reload loop

    fetcher = BrowserFetcher(b.settings)           # the collector sees a "login" pause, not a parse failure
    fetcher._browser = b
    monkeypatch.setattr(b, "quit", lambda: None)
    with pytest.raises(AccessChallengeError) as exc:
        fetcher.fetch(url)
    assert exc.value.kind == "login"


def test_redirect_to_login_while_logged_in_logs_in_again(tmp_path, monkeypatch):
    calls = []
    driver = _PageDriver(lambda u: "https://www.last.fm/login" if not calls else u)
    b = _loaded(tmp_path, monkeypatch, driver, logged_in=True)
    monkeypatch.setattr(b, "ensure_logged_in", lambda force=False: calls.append(force) or setattr(b, "logged_in", True))
    url = "https://www.last.fm/user/x/library?page=2"
    assert b.get_html(url) == driver.html
    assert calls == [True] and driver.loads == [url, url]


def test_unredirected_pages_and_the_login_page_itself_pass(tmp_path, monkeypatch):
    from lastfm_scraper.browser.stealth import _is_login_url

    driver = _PageDriver(lambda u: u)
    b = _loaded(tmp_path, monkeypatch, driver, logged_in=False)
    assert b.get_html("https://www.last.fm/user/x/library") == driver.html
    assert b.get_html("https://www.last.fm/login") == driver.html
    assert _is_login_url("https://www.last.fm/de/login?next=/x") and _is_login_url("https://www.last.fm/login/")
    assert not _is_login_url("https://www.last.fm/user/login") and not _is_login_url(None)
