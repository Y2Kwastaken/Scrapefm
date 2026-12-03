"""Stealth Chrome session built on undetected-chromedriver.

Usage::

    with StealthBrowser() as browser:
        html = browser.get_html("https://www.last.fm/user/Y2K_Ends")

The browser runs in Chrome's new headless mode. Last.fm's "Client Challenge"
interstitial is handled automatically by waiting for its JavaScript to finish
(while generating light, human-like input), reloading, and finally restarting
the browser before giving up.

Fingerprint strategy: instead of injecting JavaScript that spoofs or randomizes
values (which leaves its own traces: non-native functions, deleted properties,
values that differ inside Web Workers, a GPU that can't exist on the claimed OS),
headless Chrome is launched with flags that make it report what this machine's
headed Chrome reports: the real GPU through ANGLE, a real-sized screen, and a
User-Agent without "HeadlessChrome" (set at launch so workers see it too).

A CAPTCHA is a stop condition, never solved: the time is recorded and new
browsers refuse to start until ``captcha_cooldown`` has passed.
"""

from __future__ import annotations

import logging
import os
import platform as _platform
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
from dataclasses import dataclass
from types import TracebackType

import undetected_chromedriver as uc
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from lastfm_scraper import cooldown
from lastfm_scraper.browser import auth
from lastfm_scraper.browser.errors import (
    BlockedError,
    BrowserClosedError,
    BrowserError,
    CaptchaCooldownError,
    CaptchaRequiredError,
    ChallengeNotClearedError,
    RateLimitedError,
)
from lastfm_scraper.config import Settings, get_settings

log = logging.getLogger(__name__)

_BROWSER_CANDIDATES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")

# Markers of the interstitial challenge page and of a hard firewall block.
_CHALLENGE_TITLES = ("client challenge", "just a moment", "checking your browser")
_CHALLENGE_SOURCE_MARKERS = ("/_fs-ch-", "challenge-platform", "cf-chl-")
_BLOCK_MARKERS = ("your request was blocked", "request blocked")
_UNAVAILABLE_TITLES = ("temporarily unavailable",)
# Fastly escalates from the automatic JS check to an image/audio CAPTCHA meant for a human.
# This is a stop condition: the scraper does not attempt to solve CAPTCHAs.
_CAPTCHA_TEXT = "enter the characters seen in the image"
_CAPTCHA_SELECTORS = "#capInput, #captchaContainer, #audioContainer"
_SOFTWARE_GL = ("swiftshader", "llvmpipe", "softpipe")


@dataclass(frozen=True)
class PageState:
    url: str
    title: str
    challenged: bool
    blocked: bool
    captcha: bool = False
    unavailable: bool = False


def find_browser_binary(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    for name in _BROWSER_CANDIDATES:
        path = shutil.which(name)
        if path:
            return path
    raise BrowserError("No Chrome/Chromium binary found; set LASTFM_BROWSER_BINARY")


def detect_major_version(binary: str) -> int | None:
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"(\d+)\.\d+\.\d+", out)
    return int(match.group(1)) if match else None


def reduced_user_agent(major: int) -> str | None:
    """The User-Agent a headed desktop Chrome ``major`` sends on this OS (UA-reduction format)."""
    if sys.platform.startswith("linux"):
        os_token = f"X11; Linux {_platform.machine() or 'x86_64'}"
    elif sys.platform == "darwin":
        os_token = "Macintosh; Intel Mac OS X 10_15_7"
    elif sys.platform == "win32":
        os_token = "Windows NT 10.0; Win64; x64"
    else:
        return None
    return f"Mozilla/5.0 ({os_token}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"


class StealthBrowser:
    """A single long-lived Chrome session, safe to reuse for many page loads."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.binary = find_browser_binary(self.settings.browser_binary)
        self.version_main = self.settings.chrome_version_main or detect_major_version(self.binary)
        self._driver: uc.Chrome | None = None
        self._closed = False                    # quit() was called: never launch Chrome again
        self._lifecycle = threading.Lock()      # quit() may come from another thread (the app's force-quit)
        self._last_nav = 0.0
        self.logged_in = False
        self._logging_in = False

    # ------------------------------------------------------------------ lifecycle

    def __enter__(self) -> StealthBrowser:
        self.start()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: TracebackType | None) -> None:
        self.quit()

    @property
    def driver(self) -> uc.Chrome:
        if self._driver is None:
            self.start()
        assert self._driver is not None
        return self._driver

    def start(self) -> None:
        if self._driver is not None:
            return
        self._check_open()
        self.check_captcha_cooldown()
        log.info("Starting Chrome (%s, major=%s)", self.binary, self.version_main)
        self.settings.profile_dir.mkdir(parents=True, exist_ok=True)
        driver = uc.Chrome(
            options=self._build_options(),
            browser_executable_path=self.binary,
            driver_executable_path=self.settings.chromedriver_path,
            user_data_dir=str(self.settings.profile_dir),
            version_main=self.version_main,
            headless=True,
            use_subprocess=True,
        )
        with self._lifecycle:
            closed = self._closed
            if not closed:
                self._driver = driver
        if closed:                              # quit() landed while Chrome was starting: close it now
            _quit_quietly(driver)
            raise BrowserClosedError("the browser was closed while Chrome was starting")
        driver.set_page_load_timeout(self.settings.page_load_timeout)
        w, h = self.settings.screen_size
        if (w, h) != (1920, 1080):  # undetected-chromedriver forces 1920x1080
            driver.set_window_size(w, h)
        if "Headless" in driver.execute_script("return navigator.userAgent"):
            log.warning("User-Agent still says HeadlessChrome (Chrome version unknown?); "
                        "set LASTFM_CHROME_VERSION_MAIN")
        self._check_webgl(driver)
        if self.settings.auto_login and self.has_credentials:
            self.ensure_logged_in()

    def quit(self) -> None:
        """Close Chrome for good: afterwards ``start``, ``driver`` and ``restart`` raise
        BrowserClosedError, and a Chrome that is still starting is closed as soon as it is up."""
        with self._lifecycle:
            self._closed = True
        self._quit_driver()

    def restart(self) -> None:
        self._check_open()
        self._quit_driver()
        self.start()

    def _quit_driver(self) -> None:
        with self._lifecycle:
            driver, self._driver = self._driver, None
        if driver is not None:
            _quit_quietly(driver)

    def _check_open(self) -> None:
        if self._closed:
            raise BrowserClosedError("the browser was closed")

    # ------------------------------------------------------------------ captcha guard

    def check_captcha_cooldown(self) -> None:
        """Raise CaptchaCooldownError if a CAPTCHA was recorded less than ``captcha_cooldown`` ago."""
        state = cooldown.cooldown_state(self.settings)
        if state is not None:
            until = state["until"].astimezone().strftime("%Y-%m-%d %H:%M")
            raise CaptchaCooldownError(
                f"A CAPTCHA was served at {state['captcha_at'].astimezone():%H:%M} ({state['url']}); "
                f"not starting until {until}. Set LASTFM_CAPTCHA_COOLDOWN=0 to override."
            )

    def record_captcha(self, url: str) -> None:
        """Save a debug dump and the CAPTCHA time so later runs honour the cooldown."""
        self._dump(url, "captcha")
        cooldown.record_captcha(self.settings, url)

    # ------------------------------------------------------------------ session

    @property
    def has_credentials(self) -> bool:
        s = self.settings
        return bool(s.login_username and s.login_password and s.login_password.get_secret_value())

    def ensure_logged_in(self, force: bool = False) -> bool:
        """Make sure the profile holds a Last.fm session; log in with the configured account if not.

        Returns False when no credentials are configured. Raises CaptchaRequiredError / LoginError.
        """
        if not self.has_credentials:
            return False
        if not force and auth.has_session_cookie(self):
            # Unverified until a page renders logged-in; get_html() re-logs in if it doesn't.
            log.info("Found a saved session cookie; will verify on the first page load")
            self.logged_in = True
            return True
        self._logging_in = True
        try:
            assert self.settings.login_username and self.settings.login_password
            auth.login(self, self.settings.login_username, self.settings.login_password.get_secret_value())
        finally:
            self._logging_in = False
        self.logged_in = True
        return True

    # ------------------------------------------------------------------ setup

    def _build_options(self) -> uc.ChromeOptions:
        s = self.settings
        opts = uc.ChromeOptions()
        sw, sh = s.screen_size
        opts.add_argument(f"--window-size={sw},{sh}")
        opts.add_argument(f"--lang={s.languages[0]}")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        opts.add_argument("--password-store=basic")
        opts.add_argument("--disable-dev-shm-usage")
        # Headless defaults to an 800x600 screen behind a larger window: report a real one.
        opts.add_argument(f"--screen-info={{0,0 {sw}x{sh}}}")
        # Set the UA at launch (not via CDP) so Web Workers and every frame agree.
        # Client hints (navigator.userAgentData) stay intact with this flag.
        ua = reduced_user_agent(self.version_main) if self.version_main else None
        if ua:
            opts.add_argument(f"--user-agent={ua}")
        if s.gpu:
            # Render WebGL on the real GPU via ANGLE over surfaceless EGL. Headed Chrome on this
            # machine reports the identical renderer string, canvas and WebGL hashes.
            opts.add_argument("--enable-gpu")
            opts.add_argument("--ignore-gpu-blocklist")
            opts.add_argument("--use-gl=angle")
            opts.add_argument("--use-angle=gl-egl")
        else:
            # No usable GPU: without this, current Chrome disables WebGL entirely (a worse tell).
            opts.add_argument("--enable-unsafe-swiftshader")
        opts.add_experimental_option("prefs", {
            "intl.accept_languages": ",".join(s.languages),
            "credentials_enable_service": False,
            "profile.password_manager_enabled": False,
        })
        return opts

    def _check_webgl(self, driver: uc.Chrome) -> None:
        """Warn when WebGL is missing or software-rendered: both raise the CAPTCHA rate."""
        try:
            renderer = driver.execute_script("""
                const gl = document.createElement('canvas').getContext('webgl');
                const d = gl && gl.getExtension('WEBGL_debug_renderer_info');
                return d ? gl.getParameter(d.UNMASKED_RENDERER_WEBGL) : null;
            """)
        except WebDriverException:
            renderer = None
        if not renderer:
            log.warning("WebGL is unavailable in this browser (a strong bot signal)")
        elif any(sw in renderer.lower() for sw in _SOFTWARE_GL):
            log.warning("WebGL is software-rendered (%s); expect more challenges. "
                        "Is a GPU available? (LASTFM_GPU=true)", renderer)
        else:
            log.info("WebGL renderer: %s", renderer)

    # ------------------------------------------------------------------ navigation

    def get_html(self, url: str, wait_for: str | None = None, *, _relogin: bool = True) -> str:
        """Load ``url``, get past any bot challenge, and return the final page HTML.

        ``wait_for`` is an optional CSS selector that must be present on the real page.
        """
        attempts = self.settings.challenge_retries + 1
        for attempt in range(1, attempts + 1):
            self._pace()
            try:
                self.driver.get(url)
            except TimeoutException:
                log.warning("Page load timed out for %s (attempt %d)", url, attempt)
            except WebDriverException as exc:
                log.warning("WebDriver error for %s: %s; restarting browser", url, exc.msg)
                self.restart()
                continue

            state = self._settle_challenge()
            if state.captcha:
                self.record_captcha(url)
                raise CaptchaRequiredError(
                    f"Human CAPTCHA served for {url}; stopping. Wait before retrying (and slow the pacing)."
                )
            if state.blocked:
                self._dump(url, "blocked")
                raise BlockedError(f"Hard block page served for {url}")
            if state.unavailable:
                backoff = self.settings.unavailable_backoff * attempt
                log.warning("503 Temporarily Unavailable for %s; backing off %.0fs", url, backoff)
                time.sleep(backoff)
                if attempt == attempts:
                    raise RateLimitedError(f"Still 503 for {url} after {attempts} attempts")
                continue
            if not state.challenged:
                if wait_for:
                    self._wait_for(wait_for)
                html = self.driver.page_source
                to_login = not self._logging_in and _is_login_url(self.driver.current_url) and not _is_login_url(url)
                if to_login and not self.logged_in:
                    # Logged-out visitors are sent to /login for some pages (date-filtered libraries).
                    raise auth.LoginError(f"{url} needs a logged-in account (Last.fm redirected to /login). "
                                          "Set LASTFM_USERNAME/LASTFM_PASSWORD in .env or use the manual login.")
                if self.logged_in and not self._logging_in and (to_login or auth.page_shows_logged_out(html)):
                    if not _relogin:
                        raise auth.LoginError(f"Still logged out on {url} right after logging in")
                    # Saved cookie was stale or Last.fm dropped the session: log in again, refetch once.
                    log.warning("Session lost (page rendered logged-out); logging in again")
                    self.logged_in = False
                    self.ensure_logged_in(force=True)
                    return self.get_html(url, wait_for, _relogin=False)
                return html

            log.warning("Challenge not cleared for %s (attempt %d/%d)", url, attempt, attempts)
            if attempt == attempts - 1:
                # Last try: fresh browser process (keeps the persistent profile/cookies).
                self.restart()

        self._dump(url, "challenge")
        raise ChallengeNotClearedError(f"Could not get past bot challenge for {url}")

    def page_state(self) -> PageState:
        d = self.driver
        title = (d.title or "").strip()
        try:
            source = d.page_source.lower()
        except WebDriverException:
            source = ""
        low_title = title.lower()
        challenged = any(t in low_title for t in _CHALLENGE_TITLES) or any(m in source for m in _CHALLENGE_SOURCE_MARKERS)
        blocked = any(m in source[:5000] for m in _BLOCK_MARKERS) and not challenged
        captcha = challenged and self._captcha_visible()
        unavailable = any(t in low_title for t in _UNAVAILABLE_TITLES)
        return PageState(url=d.current_url, title=title, challenged=challenged, blocked=blocked,
                         captcha=captcha, unavailable=unavailable)

    def _captcha_visible(self) -> bool:
        try:
            return bool(self.driver.execute_script("""
                const el = document.querySelector(arguments[0]);
                if (el && el.getClientRects().length) return true;
                const text = document.body ? document.body.innerText : '';
                return text.toLowerCase().includes(arguments[1]);
            """, _CAPTCHA_SELECTORS, _CAPTCHA_TEXT))
        except WebDriverException:
            return False

    def settle(self) -> PageState:
        """Public alias: wait out an automatic challenge on the current page."""
        return self._settle_challenge()

    def dump(self, reason: str) -> None:
        """Save HTML + screenshot of the current page to debug_dump_dir."""
        if self._driver is not None:
            self._dump(self._driver.current_url, reason)

    def _settle_challenge(self) -> PageState:
        """Wait for a challenge page (if any) to resolve itself into the real page."""
        state = self.page_state()
        if not state.challenged or state.captcha:
            return state
        log.info("Client challenge detected at %s; waiting for it to clear", state.url)
        deadline = time.monotonic() + self.settings.challenge_timeout
        while time.monotonic() < deadline:
            self._humanize()
            time.sleep(random.uniform(0.6, 1.4))
            try:
                ready = self.driver.execute_script("return document.readyState") == "complete"
            except WebDriverException:
                ready = False
            state = self.page_state()
            if state.captcha:
                return state
            if ready and not state.challenged:
                log.info("Challenge cleared -> %s", state.title)
                return state
        return state

    def _humanize(self) -> None:
        """Small random mouse movements and scrolls; some challenges score input events."""
        d = self.driver
        try:
            body = d.find_element(By.TAG_NAME, "body")
            w, h = self.settings.screen_size
            actions = ActionChains(d, duration=random.randint(80, 250))
            actions.move_to_element_with_offset(body, 0, 0)
            for _ in range(random.randint(2, 5)):
                actions.move_by_offset(random.randint(-w // 6, w // 6), random.randint(-h // 6, h // 6))
                actions.pause(random.uniform(0.05, 0.25))
            actions.perform()
            d.execute_script("window.scrollBy(0, arguments[0])", random.randint(-120, 240))
        except WebDriverException:
            pass

    def _wait_for(self, selector: str) -> None:
        try:
            WebDriverWait(self.driver, self.settings.page_load_timeout).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, selector))
            )
        except TimeoutException:
            log.warning("Selector %r not found on %s", selector, self.driver.current_url)

    def _pace(self) -> None:
        if self._last_nav:
            gap = random.uniform(self.settings.min_delay, self.settings.max_delay)
            remaining = self._last_nav + gap - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        self._last_nav = time.monotonic()

    def _dump(self, url: str, reason: str) -> None:
        out = self.settings.debug_dump_dir
        if out is None or self._driver is None:
            return
        out.mkdir(parents=True, exist_ok=True)
        stem = out / f"{int(time.time())}-{reason}-{re.sub(r'[^A-Za-z0-9]+', '_', url)[-80:]}"
        try:
            stem.with_suffix(".html").write_text(self._driver.page_source, encoding="utf-8")
            self._driver.save_screenshot(str(stem.with_suffix(".png")))
            log.info("Saved debug dump to %s.{html,png}", stem)
        except Exception:  # noqa: BLE001
            log.debug("debug dump failed", exc_info=True)


def _is_login_url(url: str | None) -> bool:
    """True for Last.fm's login page (``/login``, any query, any language prefix like ``/de/login``)."""
    path = urlsplit(url or "").path.rstrip("/")
    return path == "/login" or bool(re.fullmatch(r"/[a-z]{2}(-[a-z]{2})?/login", path))


def _quit_quietly(driver: uc.Chrome) -> None:
    try:
        driver.quit()
    except Exception:  # noqa: BLE001 - best effort shutdown
        log.debug("driver.quit() failed", exc_info=True)
    _reap(getattr(driver, "browser_pid", None))


def _reap(pid: int | None, timeout: float = 5.0) -> None:
    """Wait for Chrome to exit after ``quit()`` and collect it. undetected-chromedriver starts Chrome as
    our child and only sends it SIGTERM, so without this it stays a zombie until this process exits
    (and the desktop app would count the scraper's profile as in use). SIGKILL after ``timeout``."""
    if not pid:
        return
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return
            time.sleep(0.05)
        log.warning("Chrome (PID %s) didn't exit %.0f s after quit; killing it", pid, timeout)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    except (ChildProcessError, ProcessLookupError):
        pass                        # not our child, or already collected
    except OSError:
        log.debug("reaping Chrome (PID %s) failed", pid, exc_info=True)
