"""Page fetchers: the only part of collection that touches the network.

The collector depends on the small :class:`Fetcher` protocol, so the browser can be
swapped for saved HTML (offline import), a fake site (tests), or another backend.
Every access problem is normalized to :class:`AccessChallengeError`, which the
collector treats as "pause and keep state", never "retry".
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from lastfm_scraper.config import Settings

log = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """The page could not be fetched for a non-access reason (network, browser crash...)."""


class AccessChallengeError(RuntimeError):
    """The site is limiting access. ``kind``: captcha | cooldown | blocked | challenge | rate_limited | login."""

    def __init__(self, kind: str, message: str, url: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.url = url


@runtime_checkable
class Fetcher(Protocol):
    def fetch(self, url: str) -> str: ...

    def close(self) -> None: ...


class CallableFetcher:
    """Adapts ``func(url) -> html`` (tests, saved-HTML imports)."""

    def __init__(self, func: Callable[[str], str]) -> None:
        self._func = func

    def fetch(self, url: str) -> str:
        return self._func(url)

    def close(self) -> None:
        pass


class BrowserFetcher:
    """Fetches through :class:`~lastfm_scraper.browser.StealthBrowser` (started lazily).

    Pacing between requests, challenge waiting and the CAPTCHA cooldown live in the browser.
    After a failure the browser is discarded and the next fetch starts a fresh one; after
    :meth:`close` no browser starts again (it may be called from another thread).
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self._browser = None
        self._closed = False
        self._lock = threading.Lock()

    def _ensure(self):
        browser = self._browser
        if browser is None:
            from lastfm_scraper.browser import BrowserClosedError, StealthBrowser

            if self._closed:
                raise BrowserClosedError("the fetcher was closed")
            browser = StealthBrowser(self.settings)
            with self._lock:
                if self._closed:
                    raise BrowserClosedError("the fetcher was closed")
                self._browser = browser
            browser.start()         # a close() from here on quits this browser (see StealthBrowser.quit)
        return browser

    def fetch(self, url: str) -> str:
        from lastfm_scraper.browser import BrowserError

        try:
            return self._ensure().get_html(url)
        except BrowserError as exc:
            self._discard()
            if exc.kind:      # CAPTCHA, cooldown, block, challenge, rate limit, login
                raise AccessChallengeError(exc.kind, str(exc), url) from exc
            raise FetchError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - WebDriverException, driver/Chrome crash, OSError, ...
            # The browser is in an unknown state: discard it; the next fetch starts a fresh one.
            log.warning("browser failure on %s: %s: %s", url, type(exc).__name__, exc)
            self._discard()
            raise FetchError(f"{type(exc).__name__}: {exc}") from exc

    def close(self) -> None:
        """Close the browser for good: later fetches fail instead of launching Chrome again."""
        with self._lock:
            self._closed = True
        self._discard()

    def _discard(self) -> None:
        with self._lock:
            browser, self._browser = self._browser, None
        if browser is not None:
            try:
                browser.quit()
            except Exception:  # noqa: BLE001 - a crashed browser may fail to quit; drop it anyway
                log.debug("browser.quit() failed", exc_info=True)
