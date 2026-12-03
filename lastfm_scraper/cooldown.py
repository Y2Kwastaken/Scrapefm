"""CAPTCHA cooldown: after a CAPTCHA no browser starts until ``captcha_cooldown`` has passed.

Shared by the browser (refuses to start) and the API (reports it); no Selenium import here.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone

from lastfm_scraper.config import Settings

log = logging.getLogger(__name__)


def cooldown_state(settings: Settings) -> dict | None:
    """The cooldown in effect, or None."""
    path = settings.captcha_state_file
    if settings.captcha_cooldown <= 0 or not path.exists():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        at = float(state["at"])
    except (OSError, ValueError, KeyError, TypeError):
        log.warning("Ignoring unreadable CAPTCHA state file %s", path)
        return None
    until, now = at + settings.captcha_cooldown, time.time()
    if until <= now:
        return None
    return {"captcha_at": datetime.fromtimestamp(at, timezone.utc), "url": state.get("url"),
            "until": datetime.fromtimestamp(until, timezone.utc), "remaining_s": round(until - now)}


def record_captcha(settings: Settings, url: str) -> None:
    path = settings.captcha_state_file
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": time.time(), "url": url}), encoding="utf-8")
    except OSError:
        log.warning("Could not write CAPTCHA state to %s", path, exc_info=True)


def clear_cooldown(settings: Settings) -> bool:
    """Forget the recorded CAPTCHA, which ends its cooldown at once (the desktop app's "End cooldown
    now", only after the user confirmed). Nothing starts or resumes. True if a record was removed;
    other OS errors propagate."""
    try:
        settings.captcha_state_file.unlink()
    except FileNotFoundError:
        return False
    log.warning("CAPTCHA cooldown ended by hand (%s removed)", settings.captcha_state_file)
    return True
