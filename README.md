# Last.fm profile scraper

## Why

LastFM discontinued their free API via API-keys rather than institute a sensible rate limit and punishing abusing keys. 
Was very curious how possible a proof of concept scraper is. The answer is very very possible and pretty damn effective.

## Description

Collects a Last.fm user's listening data from the website with a stealth Chrome
(undetected-chromedriver), stores it in SQLite via SQLAlchemy/Alembic, and serves it
through a FastAPI REST API. The official Last.fm API is not used.

```
browser/      StealthBrowser (fingerprint-consistent headless Chrome), login, CAPTCHA cooldown
scraper/      HTML parsers: profile, library/scrobbles, loved, top charts, listening reports, tags
ingest/       normalization (artist/album/track catalog) + idempotent, history-preserving writes
collector/    resumable runs (full / incremental), fetchers, background manager, offline import
db/           models, UTC datetime type, migrations helper   (alembic/ holds the migrations)
api/          FastAPI app, routes, query helpers, streaming exports
desktop/      lastfm-scrape app: PySide6 + Qt Quick window, tray icon, desktop integration
```

## Installation

Requirements: Python ≥ 3.11 with the `sqlite3` module, Chromium or Google Chrome
(for collection only), and [uv](https://docs.astral.sh/uv/) or pip.

```bash
git clone <this repo> lastfm-scrape && cd lastfm-scrape
uv venv .venv                                   # or: python3 -m venv .venv
uv pip install --python .venv/bin/python -e '.[dev]'    # or: .venv/bin/pip install -e '.[dev]'
cp .env.example .env                            # optional: Last.fm login, API token, overrides
.venv/bin/lastfm-scrape db upgrade              # creates data/lastfm.db at the latest schema
.venv/bin/pytest -q                             # offline: no browser or network needed
```

Install editable (`-e`): the app runs from its checkout, which holds `alembic/` (migrations),
`data/` and `.env`; a plain non-editable install can't find its migrations.

`data/` (database, browser profile with session cookies, debug dumps) and `.env` are
gitignored. All settings live in `lastfm_scraper/config.py` and can be overridden with
`LASTFM_*` environment variables or `.env`.

Optional checks: `lastfm-scrape audit` (data consistency), `lastfm-scrape db current`.

Login: with `LASTFM_LOGIN_USERNAME`/`LASTFM_LOGIN_PASSWORD` in `.env` the browser logs in once
and keeps the session in `data/chrome-profile`. If the automated login meets a CAPTCHA, run
`lastfm-scrape manual-login` and log in by hand in the window it opens.

## Collecting

```bash
lastfm-scrape collect emc298 --mode full          # whole history (≈ 1 page / 15–30 s; resumable)
lastfm-scrape collect emc298                      # incremental: only new plays (+ loved, charts, reports, tags)
lastfm-scrape collect emc298 --steps profile,scrobbles --max-pages 50
lastfm-scrape collect --resume 3                  # continue run 3 from its checkpoint
lastfm-scrape status --events 20                  # recent runs + their event log
lastfm-scrape import-html tests/fixtures/html/emc298   # ingest saved pages, no network
lastfm-scrape audit                               # data consistency checks
```

* Every page is committed with a checkpoint. Ctrl-C, a crash, a CAPTCHA or the page budget
  leaves the run `stopped`/`paused`/`failed`; `collect` resumes the latest unfinished run of
  the same mode automatically (use `--fresh` to start over).
* **CAPTCHA / access challenge:** the run is paused, the event recorded (with an HTML +
  screenshot dump in `data/debug/`), and the browser refuses to start for
  `LASTFM_CAPTCHA_COOLDOWN` seconds (default 6 h). Nothing retries or solves CAPTCHAs.
* Full runs walk the library in calendar-year windows (newest first) starting at the
  profile's "scrobbling since" year; past windows don't shift while new plays arrive.

## Desktop app

```bash
uv pip install --python .venv/bin/python -e '.[dev,desktop]'   # adds PySide6-Essentials
lastfm-scrape app                     # open the window (--hidden: start in the tray)
lastfm-scrape app --install-desktop   # add it to the app list with its icon (--uninstall-desktop removes it)
```

* The Collection screen starts, stops and resumes runs (profile, mode, steps, page budget), and
  shows the current run, recent runs and the event log. It also follows runs started from the CLI.
  Start and Resume wait while a browser has the scraper's profile open (e.g. a manual login).
* The Overview screen shows a profile's stats for a range (all stored, last 12 months / 30 days /
  7 days, or any calendar year with plays): top artist, totals, all-time milestones (all stored:
  first play, busiest year and day, longest streak, most loyal artist), scrobbles per day/week/month/year, a 24-hour listening clock (local
  time) and the top five artists and tracks. Artist photos and album covers come from the image
  URLs already stored, downloaded once from Last.fm's image CDN (a few at a time) into
  `data/images/` (`LASTFM_IMAGE_CACHE_DIR`): first the ones on screen, then, in the background,
  those of every other range and year. Delete that folder to clear the cache.
* The Insights screen adds stories for the range: listening eras, obsessions, slow burners and
  your top albums song by song, plus, for all stored plays, when your top artists hooked you (and
  with which album) and your habits by year. Click a point on the Overview timeline to open that year; the period that hasn't ended is
  dashed.
* Click an artist anywhere for their page; right-click an artist or track to hide it from the
  stats (☰ → Hidden artists and tracks… lists them). Your stored plays and the API don't change.
* ☰ → Search… (Ctrl+F), Compare years…, and Back up database (a dated copy in `data/backups/`).
* The Overview shows what you played on this day in earlier years; Insights adds forgotten
  favorites and can save the page as a picture. The tray tells you when you pass each 10,000
  scrobbles or set a new longest streak.
* It lives in the tray: closing the window keeps the app and any collection running. On GNOME
  the tray needs the AppIndicator extension; without a tray, closing the window quits.
* The ☰ menu holds the six themes (Graphite, Midnight, OLED Black, Rosewood, Violet, Light) and
  **Start at login** (off by default; also in the tray menu), which writes
  `~/.config/autostart/lastfm-scrape.desktop` to start the app in the tray.
* ☰ → **Scraping settings…** sets the app's own delay between pages, CAPTCHA cooldown, retries
  and backoffs (kept in `~/.config/lastfm-scrape/lastfm-scrape.conf`, not `.env`; the CLI and
  `serve` keep using `.env`). They apply to the next run started or resumed in the app; a new
  cooldown length applies at once. During a cooldown it also offers **End cooldown now**, after a
  confirmation. Nothing resumes or starts on its own unless you turn on **Automation** there: it can
  resume a CAPTCHA-paused run when its cooldown ends (at most 3 times in a row), and sync new
  scrobbles every N hours while the app runs. Both are off by default.
* Install/uninstall write or remove `~/.local/share/applications/lastfm-scrape.desktop` and
  its icon (`$XDG_DATA_HOME` / `$XDG_CONFIG_HOME` are honored). Re-run `--install-desktop` if the
  checkout moves.

## API

```bash
lastfm-scrape serve            # http://127.0.0.1:8000/docs  (interactive OpenAPI docs)
```

Every endpoint, parameter, response model and error code is listed in the interactive docs at
`/docs` (machine-readable: `/openapi.json`).

### API security

| Setting | Default | Effect |
|---|---|---|
| bind address (`serve --host`) | `127.0.0.1` | a non-loopback host is refused unless `LASTFM_API_TOKEN` is set (or `--allow-unauthenticated`) |
| `LASTFM_API_TOKEN` | unset | unset: start/stop/resume only from localhost, never cross-origin. Set: they need `Authorization: Bearer <token>` |
| `LASTFM_API_AUTH_READS` | `false` | with a token, also require it for every data endpoint (`/api/health` stays open) |
| `LASTFM_API_ALLOWED_HOSTS` | `["127.0.0.1","localhost","::1"]` | `Host` headers answered (DNS-rebinding protection); add your hostname for remote use, `["*"]` disables |

Errors are always JSON `{"detail": ...}`; unexpected failures return a generic 500 (the
traceback is logged, not returned).

### Endpoints

| Area | Endpoints |
|---|---|
| meta | `GET /api/health` |
| users | `GET /api/users`, `GET /api/users/{u}` (profile + stored counts + coverage), `GET /api/users/{u}/profile-history` |
| scrobbles | `GET /api/users/{u}/scrobbles`, `GET /api/users/{u}/scrobbles/recent` |
| library | `GET /api/users/{u}/artists`, `/albums`, `/tracks`, `/artists/{name}` (aggregated from stored scrobbles) |
| loved | `GET /api/users/{u}/loved` (`include_removed=true` for unloved history) |
| charts | `GET /api/users/{u}/charts`, `/charts/latest?kind=&period=`, `/charts/{id}` |
| reports | `GET /api/users/{u}/reports`, `/reports/{id}` |
| tags | `GET /api/users/{u}/tags` |
| stats | `GET /api/users/{u}/stats/summary`, `/stats/timeline?bucket=day|week|month|year`, `/stats/hours` |
| export | `GET /api/users/{u}/export/{dataset}` (JSON, streamed), `GET /api/users/{u}/export` (everything, one JSON document) |
| collection | `GET /api/collection/status`, `POST /api/collection/start`, `POST /api/collection/stop`, `POST /api/collection/runs/{id}/resume`, `GET /api/collection/runs`, `/runs/{id}`, `/runs/{id}/events`, `GET /api/collection/events?kind=captcha` |

Common query parameters:

* `page` (1-based), `page_size` (≤ 500) → responses are `{items, page, page_size, total, pages}`
* `from` / `to`: `YYYY-MM-DD` (a day in the user's Last.fm timezone; `to` inclusive),
  ISO 8601, or epoch seconds
* `sort`: comma-separated fields, `-` for descending, e.g. `sort=-scrobbles,name`
* `q`: case-insensitive substring search; `artist`, `album`, `track`: exact (case-insensitive)

```bash
curl -X POST localhost:8000/api/collection/start -H 'content-type: application/json' \
     -d '{"username": "emc298", "mode": "incremental"}'
curl 'localhost:8000/api/users/emc298/artists?from=2018-01-01&to=2018-12-31&sort=-scrobbles&page_size=10'
curl -OJ 'localhost:8000/api/users/emc298/export/scrobbles?from=2024-01-01'
```

## Data integrity

* **Repeats vs. duplicates.** Within a page, n identical (track, minute) rows are n plays.
  Across a page boundary, the counts of the boundary minute are carried to the next page
  when the list provably didn't move (same total on both pages, or a closed past window),
  so a repeat split by the boundary is kept; when the list moved (new plays arrived), a row
  seen twice is treated as the same play.
* **No silent gaps.** Every page of every calendar year since "scrobbling since" is read,
  plus one catch-all window for older (imported) plays. Each year's row count is checked
  against the total the site reports for it; a shortfall triggers one rescan and is then
  logged (`window_incomplete`). An empty page mid-list, or a page number the site doesn't
  serve, fails the run (resumable) instead of skipping ahead. Deletions while paging trigger
  a rescan.
* **Between runs.** Incremental runs read down to `users.scrobbles_synced_through`, the
  point the last *completed* scrobble sync reached — not the newest stored play, which may
  come from an unfinished run.
* **Timezones.** Times are stored as UTC; pages are parsed in the timezone they declare,
  falling back to the user's profile timezone. Date filters in the API use the user's zone.
* `lastfm-scrape audit` checks foreign keys, SQLite integrity, minute alignment, seq
  numbering, exact-time consistency, watermark sanity, chart/track artist agreement and
  name-key normalization.

## Reliability

* Access challenges (CAPTCHA, block, cooldown, login failure) pause the run immediately:
  recorded, checkpoint kept, never retried automatically.
* Browser crashes / network errors are retried `LASTFM_FETCH_RETRIES` times (default 2) with
  a fresh browser and backoff, then the run fails (resumable).
* Database errors roll back the current page; the checkpoint still points at it.
* Runs left "running" by a dead process or thread are marked stopped (resumable) on startup.

## Data model (history is never overwritten)

* `artists` → `albums` / `tracks` (unique per artist by a case-insensitive `name_key`;
  compilation albums belong to the album's own artist, e.g. "Various Artists")
* `scrobbles`: append-only; identity `(user, track, minute, seq)`. `played_at` is minute
  precision (what the library shows); `played_at_exact` holds seconds when the profile page
  provided them. `seq` keeps genuine repeats within a minute.
* `loved_tracks`: one row per love event; unloving sets `removed_at`, re-loving adds a row.
* `profile_snapshots`, `chart_snapshots` + `chart_entries`: every capture kept.
* `listening_reports`: one per (user, period, start); the full parsed report is in `data`.
* `user_tags`: soft-removed like loved tracks.
* `collection_runs` (status, checkpoint, per-step stats incl. pages) and `collection_events`
  (operational log: run start/resume/completion, steps, per-year window progress, retries,
  pauses, CAPTCHAs, anomalies, failures; individual page fetches are not logged since 0.3.0).

## Tests

```bash
.venv/bin/pytest -q
```

Saved real pages (`tests/fixtures/html/`) cover the parsers; `tests/fake_site.py` renders
the same markup from in-memory data to drive full/incremental/CAPTCHA/resume collection
and the API without a browser or network.

New fixtures: `python scripts/fetch_fixtures.py <user> name=/path ...` (polite, stops on
CAPTCHA). Pages are sanitized on save — the scraper account's username, CSRF tokens and
avatar are replaced (`scripts/sanitize_fixtures.py`) — and a test rejects unsanitized tokens.

## Known limitations

* A same-minute repeat split across two pages *while new plays arrive* (current year or an
  incremental run) is stored once: counting it could double-count a shifted row instead.
* Scrobbles are append-only: plays deleted on Last.fm stay in the database.
* `played_at` has minute precision (seconds only for plays seen on the profile page).
* Completeness checks rely on the totals Last.fm shows; without them a window is logged as
  `window_unverified`.
* Reports: only the current week/month/year; charts: first 50 rows per period by default.
  Monthly reports need Last.fm Pro on the *profile's* account; a locked report is skipped and
  logged as `report_unavailable` instead of failing the run.
* One collection at a time (SQLite), also across processes: the collecting process holds a lock
  on `data/collector.lock`, and a second `collect` or API start is refused while it runs. The
  API is meant for localhost or behind a TLS proxy.
* CAPTCHAs can still appear: collection pauses and honors the cooldown, never solves them.
* **Software-rendered WebGL.** The browser renders WebGL on the real GPU (ANGLE over EGL,
  `LASTFM_GPU=true`). Where no usable GPU/EGL exists (VMs, containers, headless servers,
  Xvfb, `LASTFM_GPU=false`) Chrome falls back to SwiftShader, which sites can detect and
  which raises the CAPTCHA rate. The scraper only warns at browser start ("WebGL is
  software-rendered …"); it does not spoof the renderer, and fingerprint tuning is out of scope.

[`docs/IMPLEMENTATION_REPORT.md`](docs/IMPLEMENTATION_REPORT.md) records the 0.2.0 QA pass.
