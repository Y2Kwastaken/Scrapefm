"""Browser exceptions. ``kind`` names an access challenge (the run pauses, nothing retries);
``None`` means a technical failure (crash, network), which the collector may retry."""

from __future__ import annotations


class BrowserError(RuntimeError):
    kind: str | None = None


class BrowserClosedError(BrowserError):
    """The browser was closed for good (the app is quitting); it won't launch Chrome again."""


class ChallengeNotClearedError(BrowserError):
    """The bot-detection challenge was still present after all retries."""

    kind = "challenge"


class BlockedError(BrowserError):
    """The site returned a hard block page."""

    kind = "blocked"


class CaptchaRequiredError(BlockedError):
    """The site asks for a human-solved CAPTCHA. Never solved: stop and back off."""

    kind = "captcha"


class CaptchaCooldownError(CaptchaRequiredError):
    """A CAPTCHA was served recently; no browser starts until the cooldown ends."""

    kind = "cooldown"


class RateLimitedError(BrowserError):
    """The site kept answering 503 "Temporarily Unavailable" after backing off."""

    kind = "rate_limited"


class LoginError(BrowserError):
    """Login failed for a reason other than a CAPTCHA (bad credentials, form changed, ...)."""

    kind = "login"
