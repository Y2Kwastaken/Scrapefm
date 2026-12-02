"""Browser-layer logic that runs without launching Chrome."""

import json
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
