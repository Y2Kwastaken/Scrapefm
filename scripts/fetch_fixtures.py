"""Fetch real Last.fm pages through the stealth browser and save them as parser test fixtures.

    python scripts/fetch_fixtures.py [username] [name=/path ...] [--force]

Without name=/path arguments the default PAGES set is fetched; e.g.
``tags=/tags top_artists_p2="/library/artists?date_preset=ALL&page=2"`` fetches just those.
Resumable: pages that already have a fixture are skipped unless --force is given.
Stops the whole run if Last.fm serves a human CAPTCHA. Saved pages are sanitized
(scripts/sanitize_fixtures.py) so the scraper account never ends up in the repository.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from lastfm_scraper.browser import BrowserError, CaptchaRequiredError, LoginError, StealthBrowser
from lastfm_scraper.browser.auth import page_shows_logged_out

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sanitize_fixtures import sanitize  # noqa: E402

FIXTURE_ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "html"

# name -> path relative to /user/<username>
PAGES: dict[str, str] = {
    "profile": "",
    "listening_report_week": "/listening-report/week",
    "listening_report_year": "/listening-report/year",
    "library": "/library",
    "library_page2": "/library?page=2",
    "library_date_range": "/library?from=2024-01-01&to=2024-12-31",
    "library_preset_last30": "/library?date_preset=LAST_30_DAYS",
    "loved": "/loved",
    "top_artists": "/library/artists?date_preset=ALL",
    "top_artists_last7": "/library/artists?date_preset=LAST_7_DAYS",
    "top_albums": "/library/albums?date_preset=ALL",
    "top_tracks": "/library/tracks?date_preset=ALL",
    "recent_tracks": "/library?page=1",
    "tags": "/tags",
}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--") and "=" not in a]
    custom = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a and not a.startswith("--"))
    force = "--force" in sys.argv
    username = args[0] if args else "emc298"
    FIXTURE_DIR = FIXTURE_ROOT / username
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = FIXTURE_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    manifest["username"] = username
    pages: dict[str, dict] = manifest.setdefault("pages", {})

    todo = {n: s for n, s in (custom or PAGES).items() if force or n not in pages or not (FIXTURE_DIR / f"{n}.html").exists()}
    logging.info("%d/%d pages to fetch: %s", len(todo), len(custom or PAGES), ", ".join(todo) or "-")
    if not todo:
        return 0

    failed: list[str] = []
    try:
        browser = StealthBrowser()
        browser.start()  # logs in (or reuses the saved session) when credentials are configured
    except (CaptchaRequiredError, LoginError) as exc:
        logging.error("login failed: %s", exc)
        browser.quit()
        return 2
    logging.info("logged in: %s", browser.logged_in)
    with browser:
        for name, suffix in todo.items():
            url = f"{browser.settings.base_url}/user/{username}{suffix}"
            try:
                html = browser.get_html(url)
            except CaptchaRequiredError as exc:
                logging.error("%s: %s", name, exc)
                failed.extend(n for n in todo if n not in pages)
                break
            except BrowserError as exc:
                logging.error("%s: %s", name, exc)
                failed.append(name)
                continue
            (FIXTURE_DIR / f"{name}.html").write_text(sanitize(html, browser.settings.login_username),
                                                      encoding="utf-8")
            pages[name] = {
                "url": url,
                "final_url": browser.driver.current_url,
                "title": browser.driver.title,
                "bytes": len(html.encode()),
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "logged_in": not page_shows_logged_out(html),
            }
            manifest_path.write_text(json.dumps(manifest, indent=2))
            logging.info("saved %-24s %7d bytes  %s", name, len(html), browser.driver.title)
    if failed:
        logging.warning("not fetched: %s", ", ".join(sorted(set(failed))))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
