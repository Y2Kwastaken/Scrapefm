"""Remove the scraper account's identity from saved HTML fixtures before they're committed.

    python scripts/sanitize_fixtures.py [fixture_dir ...]     (default: tests/fixtures/html/*)

Pages fetched while logged in contain the account's username (love/unlove buttons, menus),
its avatar, and per-session CSRF tokens. This rewrites them to fixed placeholders:

* the login username from settings (LASTFM_LOGIN_USERNAME) -> ``fixture-viewer``
* ``csrfmiddlewaretoken`` / ``csrf_token`` values             -> ``FIXTURE_CSRF``
* the viewer's avatar (``alt="Your avatar"``)                  -> a placeholder URL
* Last.fm's Google Maps API key (``data-google-maps-api-key``) -> ``FIXTURE_MAPS_KEY`` (a public browser
  key, but secret scanners flag it as a leaked credential)

Idempotent; files are only rewritten when something changed.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_USER = "fixture-viewer"

_CSRF = [
    re.compile(r'(name="csrfmiddlewaretoken"\s+value=")[^"]*(")'),
    re.compile(r'(value=")[^"]*("\s+name="csrfmiddlewaretoken")'),
    re.compile(r'(csrf_?token["\']?\s*[:=]\s*["\'])[^"\']*(["\'])', re.I),
]
_MAPS_KEY = re.compile(r'(data-google-maps-api-key=")[^"]*(")')
_VIEWER_AVATAR = re.compile(r'(<img\s+alt="Your avatar"[^>]*?src=")[^"]*(")')


def sanitize(html: str, username: str | None) -> str:
    for rx in _CSRF:
        html = rx.sub(r"\1FIXTURE_CSRF\2", html)
    html = _MAPS_KEY.sub(r"\1FIXTURE_MAPS_KEY\2", html)
    html = _VIEWER_AVATAR.sub(r"\1https://lastfm.freetls.fastly.net/i/u/avatar42s/placeholder.png\2", html)
    if username:
        # Whole-token matches only: never rewrite inside longer names.
        html = re.sub(rf"(?<![\w-]){re.escape(username)}(?![\w-])", PLACEHOLDER_USER, html, flags=re.I)
    return html


def login_username() -> str | None:
    sys.path.insert(0, str(ROOT))
    from lastfm_scraper.config import get_settings

    return get_settings().login_username


def sanitize_dir(directory: Path, username: str | None) -> int:
    changed = 0
    for f in sorted(directory.glob("*.html")):
        text = f.read_text(encoding="utf-8")
        clean = sanitize(text, username)
        if clean != text:
            f.write_text(clean, encoding="utf-8")
            changed += 1
    return changed


def main() -> int:
    username = login_username()
    if not username:
        print("warning: LASTFM_LOGIN_USERNAME is not set; only CSRF tokens/avatars are scrubbed", file=sys.stderr)
    dirs = [Path(a) for a in sys.argv[1:]] or sorted(p for p in (ROOT / "tests/fixtures/html").iterdir() if p.is_dir())
    for d in dirs:
        print(f"{d}: {sanitize_dir(d, username)} file(s) sanitized")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
