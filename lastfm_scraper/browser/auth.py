"""Last.fm login for :class:`~lastfm_scraper.browser.stealth.StealthBrowser`.

The session cookie (``sessionid``) is stored in the persistent Chrome profile, so a
login normally happens once and is reused by later runs until Last.fm expires it.
Note that Last.fm also gives *guests* a ``sessionid`` cookie, so the cookie only means
"maybe logged in"; the rendered masthead is the source of truth.
Login stops with :class:`CaptchaRequiredError` if a CAPTCHA appears; nothing here
tries to solve one.
"""

from __future__ import annotations

import logging
import random
import time
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup
from selenium.common.exceptions import NoSuchElementException, TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait

from lastfm_scraper.browser.errors import CaptchaRequiredError, LoginError

if TYPE_CHECKING:
    from lastfm_scraper.browser.stealth import StealthBrowser

log = logging.getLogger(__name__)

SESSION_COOKIE = "sessionid"
_USERNAME_SELECTORS = ('input[name="username_or_email"]', "input#id_username_or_email", 'input[name="username"]')
_PASSWORD_SELECTORS = ('input[name="password"]', "input#id_password", 'input[type="password"]')
_SUBMIT_SELECTORS = ('button[name="submit"]', 'form[action*="login"] button[type="submit"]',
                     'form[action*="login"] input[type="submit"]')
_CONSENT_SELECTORS = ("#onetrust-accept-btn-handler", "button#onetrust-reject-all-handler")
_ERROR_SELECTORS = (".alert-danger", ".form-group--error .help-block", ".errorlist", ".alert--error")


def page_shows_logged_out(html: str) -> bool:
    """True when the masthead offers a "Log In" link, i.e. the page was rendered for a guest."""
    soup = BeautifulSoup(html, "lxml")
    return soup.select_one('a.site-auth-control[href^="/login"], a.auth-login-cta[href^="/login"]') is not None


def page_shows_logged_in_as(html: str, username: str) -> bool:
    if page_shows_logged_out(html):
        return False
    soup = BeautifulSoup(html, "lxml")
    target = f"/user/{username}".lower()
    # The masthead user menu links to the signed-in user's profile.
    for a in soup.select(".masthead a[href], header a[href], .auth-dropdown-menu a[href], nav a[href]"):
        if a["href"].lower().rstrip("/") == target:
            return True
    return False


def has_session_cookie(browser: StealthBrowser) -> bool:
    """Cheap pre-check via CDP (no navigation). Guests have this cookie too: verify with the page."""
    try:
        cookies = browser.driver.execute_cdp_cmd("Network.getCookies", {"urls": [browser.settings.base_url]})
    except WebDriverException:
        return False
    now = time.time()
    for c in cookies.get("cookies", []):
        if c.get("name") == SESSION_COOKIE and c.get("value"):
            expires = c.get("expires", -1)
            if expires in (-1, 0) or expires > now:
                return True
    return False


def _first(driver, selectors: tuple[str, ...]) -> WebElement | None:
    for sel in selectors:
        try:
            el = driver.find_element(By.CSS_SELECTOR, sel)
        except NoSuchElementException:
            continue
        if el.is_displayed():
            return el
    return None


def _type_like_human(el: WebElement, text: str) -> None:
    el.click()
    el.clear()
    for ch in text:
        el.send_keys(ch)
        time.sleep(random.uniform(0.04, 0.16))


def _dismiss_consent(driver) -> None:
    btn = _first(driver, _CONSENT_SELECTORS)
    if btn is not None:
        try:
            btn.click()
            time.sleep(random.uniform(0.5, 1.2))
        except WebDriverException:
            pass


def login(browser: StealthBrowser, username: str, password: str) -> None:
    """Log in through the /login form. Raises CaptchaRequiredError or LoginError on failure."""
    driver = browser.driver
    html = browser.get_html(f"{browser.settings.base_url}/login")  # paced; raises on CAPTCHA/block
    if page_shows_logged_in_as(html, username):
        log.info("Already logged in as %s", username)
        return

    _dismiss_consent(driver)
    user_el = _first(driver, _USERNAME_SELECTORS)
    pass_el = _first(driver, _PASSWORD_SELECTORS)
    if user_el is None or pass_el is None:
        browser.dump("login-form-missing")
        raise LoginError("Login form not found on /login (page layout may have changed)")

    log.info("Logging in as %s", username)
    _type_like_human(user_el, username)
    time.sleep(random.uniform(0.3, 0.9))
    _type_like_human(pass_el, password)
    time.sleep(random.uniform(0.4, 1.2))

    submit = _first(driver, _SUBMIT_SELECTORS)
    login_url = driver.current_url
    if submit is not None:
        submit.click()
    else:
        pass_el.submit()

    try:
        WebDriverWait(driver, browser.settings.page_load_timeout).until(
            lambda d: d.current_url != login_url or _first(d, _ERROR_SELECTORS) is not None
            or browser.page_state().challenged
        )
    except TimeoutException:
        pass

    state = browser.settle()
    if state.captcha:
        browser.record_captcha(driver.current_url)
        raise CaptchaRequiredError("CAPTCHA shown during login; stopping (not solving it).")

    err = _first(driver, _ERROR_SELECTORS)
    if err is not None:
        msg = err.text.strip()[:200]
        browser.dump("login-error")
        raise LoginError(f"Last.fm rejected the login: {msg or 'unknown error'}")

    try:
        WebDriverWait(driver, 15).until(lambda d: page_shows_logged_in_as(d.page_source, username))
    except TimeoutException:
        browser.dump("login-unverified")
        raise LoginError("Login submitted but the page still isn't rendered for "
                         f"{username} (now at {driver.current_url})") from None
    log.info("Logged in as %s (now at %s)", username, driver.current_url)
