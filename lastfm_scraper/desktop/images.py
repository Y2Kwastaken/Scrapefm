"""Qt-free image cache for the desktop app: artist photos and album covers from stored URLs.

Only the URLs already in the database (``artists.image_url``, ``albums.image_url``) are used; no
page is scraped for images. A URL is fetched only if it is https on one of Last.fm's image CDN
hosts (:data:`HOSTS`) with the CDN's ``/i/u/<size>/<hash>`` layout, and not Last.fm's blank
placeholder. The size segment is rewritten to :data:`SIZE` (one file serves every place), with
the stored size as the next candidate (:func:`variants`).

* :class:`ImageCache`: files ``<sha1 of the URL><ext>`` in ``Settings.image_cache_dir``, written
  atomically; failures are remembered in ``failures.json`` (24 h; 15 min for network trouble; 90
  days for an image the CDN doesn't have, so the screens go straight to the next candidate).
* :class:`ImageDownloader`: a few background threads (:data:`WORKERS`), download starts at least
  ``spacing`` seconds apart, duplicate requests ignored while queued or in flight; a background
  queue (:meth:`ImageDownloader.prefetch`) fills the cache while the screens wait for nothing. ``urllib`` with a plain
  User-Agent, no cookies, no browser; redirects only to allowed URLs.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from lastfm_scraper import __version__

log = logging.getLogger(__name__)

# Last.fm's image CDN: the host in every stored URL, and the name Last.fm also serves images from.
HOSTS = frozenset({"lastfm-img.freetls.fastly.net", "lastfm.freetls.fastly.net"})
# Last.fm's blank placeholders: the grey star (artists) and the grey record (albums; 11 stored albums use it).
BLANK_HASHES = frozenset({"2a96cbd8b46e442fc41c2b86b821562f", "c6f59c1e5e7240a4c0d427abd71f3dbb"})
SIZE = "300x300"            # stored URLs are 64s / avatar70s; the hero shows 122 px (244 px on HiDPI)
EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
CONTENT_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")
_PATH = re.compile(r"^/i/u/(?P<size>[A-Za-z0-9]+)/(?P<hash>[0-9a-f]{32})(?P<ext>\.[A-Za-z]{3,4})?$")

USER_AGENT = f"lastfm-scrape/{__version__}"
TIMEOUT_S = 10.0
MAX_BYTES = 2 * 1024 * 1024
FAILURE_TTL_S = 24 * 3600   # a URL that failed (HTTP error, not an image, too big) isn't tried again for a day
MISSING_TTL_S = 90 * 24 * 3600  # ... except one the CDN doesn't have (404/410): a dead end for 90 days
TRANSIENT_TTL_S = 15 * 60   # network trouble (timeout, no connection, 5xx): retried sooner
SPACING_S = 0.2           # between download starts
WORKERS = 4               # downloads at a time
FAILURES_FILE = "failures.json"


class ImageError(Exception):
    """A download failed; ``transient``: worth retrying sooner (network, server error); ``missing``:
    the CDN doesn't have it (404/410), not worth retrying for a long time."""

    def __init__(self, message: str, transient: bool = False, missing: bool = False) -> None:
        super().__init__(message)
        self.transient = transient
        self.missing = missing


def allowed(url: str | None) -> bool:
    """https, a Last.fm CDN host, no credentials or port, the CDN's ``/i/u/<size>/<hash>`` path."""
    if not url:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.hostname in HOSTS and port is None and not parts.username
            and not parts.query and not parts.fragment and _PATH.match(parts.path) is not None)


def normalize(url: str | None, size: str = SIZE) -> str | None:
    """The URL to fetch for a stored image URL (size segment set to ``size``), or None when it isn't
    an allowed CDN URL or is Last.fm's blank placeholder."""
    if not allowed(url):
        return None
    parts = urlsplit(url)
    m = _PATH.match(parts.path)
    if m["hash"] in BLANK_HASHES:
        return None
    path = f"/i/u/{size}/{m['hash']}{m['ext'] or ''}"
    return urlunsplit(("https", parts.hostname, path, "", ""))


def variants(url: str | None) -> list[str]:
    """What to try for a stored image URL, in order: :data:`SIZE`, then the stored size (the CDN
    doesn't have every image at every size: some 300x300 covers are 404 while 64s exists)."""
    if normalize(url) is None:
        return []
    stored = normalize(url, _PATH.match(urlsplit(url).path)["size"])
    return list(dict.fromkeys([normalize(url), stored]))


class _AllowedRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another allowed URL (never off the CDN, never to http)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl):
            raise urllib.error.HTTPError(newurl, code, f"redirect to a URL that isn't allowed: {newurl}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_opener() -> urllib.request.OpenerDirector:
    """No cookie handler (urllib has none unless added); redirects checked against :func:`allowed`."""
    return urllib.request.build_opener(_AllowedRedirects())


class ImageCache:
    """Image files and the failure memory in ``root``. Thread-safe."""

    def __init__(self, root: Path, *, opener: urllib.request.OpenerDirector | None = None,
                 is_image: Callable[[bytes], bool] | None = None, clock: Callable[[], float] = time.time,
                 timeout: float = TIMEOUT_S, max_bytes: int = MAX_BYTES) -> None:
        self.root = Path(root)
        self.opener = opener or default_opener()
        self.is_image = is_image or (lambda data: True)
        self.clock = clock
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._failures: dict[str, list] | None = None     # url -> [failed at, ttl, why], loaded lazily

    # ------------------------------------------------------------------ files

    def path_for(self, url: str) -> Path:
        ext = os.path.splitext(urlsplit(url).path)[1].lower()
        return self.root / (hashlib.sha1(url.encode()).hexdigest() + (ext if ext in EXTENSIONS else ""))

    def lookup(self, url: str) -> Path | None:
        """The cached file for ``url``, if it was downloaded."""
        path = self.path_for(url)
        return path if path.is_file() else None

    def clean_partial(self) -> None:
        """Remove temp files left by a download that was cut short (the app quit mid-write)."""
        for part in self.root.glob("*.part"):
            part.unlink(missing_ok=True)

    # ------------------------------------------------------------------ failures

    def failed(self, url: str) -> bool:
        """True while a failure of ``url`` is remembered."""
        with self._lock:
            entry = self._load().get(url)
            return entry is not None and self.clock() < entry[0] + entry[1]

    def record_failure(self, url: str, transient: bool = False, reason: str = "", missing: bool = False) -> None:
        with self._lock:
            failures = self._load()
            now = self.clock()
            for key in [k for k, (at, ttl, *_) in failures.items() if now >= at + ttl]:
                del failures[key]
            ttl = TRANSIENT_TTL_S if transient else MISSING_TTL_S if missing else FAILURE_TTL_S
            failures[url] = [now, ttl, reason]
            self._write(self.root / FAILURES_FILE, json.dumps(failures, indent=0, sort_keys=True).encode())

    def _load(self) -> dict[str, list]:
        if self._failures is None:
            try:
                data = json.loads((self.root / FAILURES_FILE).read_text(encoding="utf-8"))
                self._failures = {k: [float(v[0]), float(v[1]), str(v[2]) if len(v) > 2 else ""]
                                  for k, v in data.items() if isinstance(v, list) and len(v) in (2, 3)}
            except (OSError, ValueError, TypeError, AttributeError):
                self._failures = {}
        return self._failures

    # ------------------------------------------------------------------ download

    def fetch(self, url: str) -> Path:
        """The cached file for ``url``, downloading it if needed. Raises :class:`ImageError` (and
        remembers the failure) when the URL isn't allowed, the download fails or isn't an image."""
        if not allowed(url):
            raise ImageError(f"not an allowed image URL: {url}")
        if (path := self.lookup(url)) is not None:
            return path
        try:
            data = self._download(url)
            if not self.is_image(data):
                raise ImageError("not a readable image")
            path = self.path_for(url)
            self._write(path, data)
        except ImageError as exc:
            self.record_failure(url, exc.transient, str(exc), exc.missing)
            raise
        return path

    def _download(self, url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
        try:
            with self.opener.open(request, timeout=self.timeout) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise ImageError(f"HTTP {status}", transient=status >= 500)
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype not in CONTENT_TYPES:
                    raise ImageError(f"not an image: Content-Type {ctype or 'missing'}")
                length = resp.headers.get("Content-Length")
                if length is not None and length.isdigit() and int(length) > self.max_bytes:
                    raise ImageError(f"too big: {length} bytes")
                data = resp.read(self.max_bytes + 1)
        except urllib.error.HTTPError as exc:
            raise ImageError(f"HTTP {exc.code}", transient=exc.code >= 500 or exc.code == 429,
                             missing=exc.code in (404, 410)) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ImageError(f"download failed: {exc}", transient=True) from None
        if len(data) > self.max_bytes:
            raise ImageError(f"too big: over {self.max_bytes} bytes")
        return data

    def _write(self, path: Path, data: bytes) -> None:
        """Atomically: a temp file in the same directory, then a rename."""
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class ImageDownloader:
    """Downloads on ``workers`` background threads, in request order, each download starting at least
    ``spacing`` seconds after the previous one started (cache hits and remembered failures answer at
    once, without waiting). Last.fm's image CDN serves every visitor's pages, so a few at a time is
    what a browser does there; it is not the site the collector paces itself for.

    ``on_result(url, path or None)`` is called on a worker thread for every request taken from the
    queue, and for every download :meth:`prefetch` makes. A URL that is queued or in flight is not
    queued again. :meth:`prefetch` fills the cache in the background: only while nothing is waiting
    for the screen."""

    def __init__(self, cache: ImageCache, on_result: Callable[[str, Path | None], None], *,
                 spacing: float = SPACING_S, workers: int = WORKERS) -> None:
        self.cache = cache
        self.on_result = on_result
        self.spacing = spacing
        self._queue: deque[str] = deque()
        self._background: deque[tuple[str, ...]] = deque()     # candidate lists: the first that works
        self._prefetched: set[tuple[str, ...]] = set()
        self._busy: set[str] = set()        # queued or in flight
        self._cond = threading.Condition()
        self._closed = False
        self._next_start: float | None = None
        self._threads = [threading.Thread(target=self._run, name=f"image-downloader-{i}", daemon=True)
                         for i in range(max(1, workers))]
        try:
            self.cache.clean_partial()
        except OSError:
            pass
        for t in self._threads:
            t.start()

    def request(self, url: str) -> None:
        with self._cond:
            if self._closed or url in self._busy:
                return
            self._busy.add(url)
            self._queue.append(url)
            self._cond.notify()

    def prefetch(self, candidates: list[str]) -> None:
        """Cache the first of ``candidates`` that downloads (the screens' fallback order), when idle."""
        key = tuple(candidates)
        with self._cond:
            if self._closed or not key or key in self._prefetched:
                return
            self._prefetched.add(key)
            self._background.append(key)
            self._cond.notify()

    @property
    def pending(self) -> int:
        """Screen requests and background lists not taken yet."""
        with self._cond:
            return len(self._queue) + len(self._background)

    def close(self, timeout: float = 0.0) -> None:
        """Stop after the current downloads (not waited for unless ``timeout``): the threads are
        daemons, so quitting never waits for the network; a half-written temp file is cleaned up next
        time."""
        with self._cond:
            self._closed = True
            self._queue.clear()
            self._background.clear()
            self._cond.notify_all()
        if timeout:
            for t in self._threads:
                t.join(timeout)

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._background and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                if self._queue:
                    url, group = self._queue.popleft(), None
                else:
                    url, group = None, self._background.popleft()
            if group is not None:
                if self._prefetch_one(group) is False:
                    return
                continue
            path = self._answer_now(url)
            if path is False:
                path = self._fetch(url)
                if path is False:           # closed while waiting for its turn
                    return
            with self._cond:
                self._busy.discard(url)
                if self._closed:            # the receiver may be gone
                    return
            self._deliver(url, path)

    def _prefetch_one(self, group: tuple[str, ...]) -> bool | None:
        """Walk ``group`` until one URL is cached; False if closed meanwhile."""
        for url in group:
            with self._cond:
                if self._closed:
                    return False
                if url in self._busy:       # the screen asked for it: that request answers
                    return None
            path = self._answer_now(url)
            if path is None:
                continue                    # refused or failed before: the next candidate
            if path is not False:
                return None                 # cached already
            path = self._fetch(url)
            if path is False:
                return False
            with self._cond:
                if self._closed:
                    return False
            self._deliver(url, path)
            if path is not None:
                return None
        return None

    def _deliver(self, url: str, path: Path | None) -> None:
        try:
            self.on_result(url, path)
        except Exception:  # noqa: BLE001 - a receiver's error must not end the thread
            log.exception("image result handler failed")

    def _answer_now(self, url: str) -> Path | None | bool:
        """A cached file, None for a refused or remembered-failed URL, False: needs a download."""
        if not allowed(url) or self.cache.failed(url):
            return None
        return self.cache.lookup(url) or False

    def _fetch(self, url: str) -> Path | None | bool:
        with self._cond:                    # take the next start slot, then wait for it
            now = time.monotonic()
            start = now if self._next_start is None else max(now, self._next_start)
            self._next_start = start + self.spacing
            while not self._closed and (wait := start - time.monotonic()) > 0:
                self._cond.wait(wait)
            if self._closed:
                return False
        try:
            return self.cache.fetch(url)
        except ImageError as exc:
            log.info("image %s: %s", url, exc)
            return None
        except Exception:  # noqa: BLE001 - e.g. the cache dir can't be written
            log.exception("image %s failed", url)
            return None
