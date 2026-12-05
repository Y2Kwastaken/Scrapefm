# Knowledge base — Last.fm profile scraper

Briefing for a PM / orchestrator that delegates work to coding agents. Distilled from the
sessions that built 0.1–0.3.0 (Dec 2026). The README is the user-facing manual; this file is
the *why*, the rules, the traps and the backlog. Keep it current when decisions change.

---

## 1. What this is

A personal tool that collects a Last.fm user's **complete public listening history** by
scraping the website with a headless browser, stores it in **SQLite**, and serves it through a
**FastAPI** REST API (stats, library, exports, collection control).

* Owner: a single user, running it on their own Linux desktop (Fedora 44, GNOME Wayland,
  NVIDIA RTX 3060). Localhost use; no deployment target.
* Primary profile: `emc298`. Second test profile: `Y2K_Ends` (≈ 187k scrobbles, no Pro).
* Version **0.3.0** (signed `11fdd10`), then `60e9006` (Pro-locked reports, this file) and
  `7a2654d` (parse retry). The cross-process collector lock is staged on top.
* Size: ~5.4k lines of app code, ~2.5k lines of tests (470 tests, all offline; Qt desktop tests skip without PySide6), 10 runtime deps.

## 2. Non-negotiable rules (hand these to every agent)

**Scraping ethics / site relationship**
1. **Never use the official Last.fm API.** The user explicitly rejected it; prefer improving
   scraping over switching.
2. **Never solve, bypass or outsource CAPTCHAs.** On a CAPTCHA or access challenge: record the
   event, keep collection state, **pause** — never retry in a loop. The one exception is the user's
   own opt-in (Dec 2026): the desktop app's **auto-resume**, which is off by default. It resumes a
   CAPTCHA-paused run only once its cooldown has run out, at most 3 times in a row, and never after
   the cooldown is ended by hand (`desktop/automation.py`). Agents never turn it on.
3. Defaults stay **15–30 s pacing and a 6 h CAPTCHA cooldown**. The user may change them in the
   desktop app's Scraping settings or in `.env`; agents never change the defaults, and never run
   faster than the defaults on their own.
   *Finding (Dec 2026, user):* logged in, the app ran at one page every 2–5 s through ~70,000
   scrobbles with no CAPTCHA; the account sign-in seems to be what matters (the early CAPTCHAs
   came without a stable login). The defaults stay conservative on purpose; faster pacing is the
   user's own setting.
4. Live runs during development stay tiny (a handful of pages). Test against fixtures and the
   fake site, not Last.fm.
5. A CAPTCHA starts the cooldown (`data/captcha-state.json`); agents don't delete it to "unblock"
   (the user can, with the app's confirmed "End cooldown now").

**Secrets & privacy**
6. Scraper-account credentials live **only** in gitignored `.env`
   (`LASTFM_LOGIN_USERNAME`, `LASTFM_LOGIN_PASSWORD`). The scraper account's **username must
   not appear anywhere in the repo** — logged-in pages contain it, so every saved fixture
   goes through `scripts/sanitize_fixtures.py` (→ `fixture-viewer`). Verify with a grep of
   the staged tree before any commit.
7. Never stage `data/` (DB, Chrome profile with session cookies, debug dumps), `.env`,
   `.venv*`, `captcha-state.json`.
8. Don't put the user's email or name into anything sent to external services.

**Git**
9. Commits are **GPG-signed**; pinentry times out inside agent sessions. Agents **stage** and
   hand the user a `! git commit -F <msgfile>` command. **Never** bypass signing
   (`--no-gpg-sign`, `-c commit.gpgsign=false`). Only commit/push when the user asks.

**Product decisions already made**
10. **Data integrity first.** No change may lose or double-count scrobbles.
11. **Keep DB schema and API responses compatible.** Breaking changes must be *explained and
    approved before* implementation.
12. The **stats endpoints are core features** (`/stats/summary`, `/stats/timeline`,
    `/stats/hours`, profile stats). Never propose removing them.
13. Exports are **JSON only** (per dataset + whole collection). CSV/NDJSON were removed on
    purpose; `format=json` is still accepted, other formats → 422.
14. Event log keeps operational events only (no per-page events).
15. **Fingerprint tuning is closed.** Software-rendered WebGL is a documented limitation;
    don't spend time on stealth unless the user reopens it.
16. Debloat mindset: personal tool, no enterprise machinery, fewer deps, targeted changes over
    rewrites, no stylistic rewrites of working code, don't delete useful tests to cut counts.

## 3. Architecture

```
headless Chrome ──► browser/ ──► collector/fetcher ──► collector/collector ──► parsers ──► ingest ──► SQLite
 (undetected-       stealth,      BrowserFetcher        steps, windows,         HTML→         dedupe,     (Alembic
  chromedriver)     auth, errors  (error → pause)       checkpoints, events     dataclasses   normalize   0001–0003)
                                                                                                             │
                                          cooldown.py (CAPTCHA state file) ◄── shared ──► api/ (FastAPI) ◄───┘
```

| Package | Role | Notes |
|---|---|---|
| `browser/` | `StealthBrowser`: launch, load page, detect challenge/CAPTCHA, login | Raises `BrowserError` subclasses, each with a `kind` |
| `cooldown.py` | Read/write CAPTCHA cooldown file | No Selenium import; used by browser and API |
| `scraper/parsers/` | Pure functions HTML → dataclasses | No network, no DB; tested on saved pages |
| `collector/` | Runs: steps, checkpoints, retries, pause/resume, events | `Fetcher` protocol keeps it browser-independent |
| `ingest/` | Writes parsed data; dedup and name normalization | |
| `db/` | Models, engine (WAL, FKs), migrations, audit | SQLite only |
| `api/` | FastAPI app, routes, schemas, security | Errors always `{"detail": ...}` |
| `cli.py` | `lastfm-scrape` fetch, manual-login, db, collect, status, audit, import-html, serve, app | |

Independence requirement: parsers, DB, ingest and API must work and be testable **without**
a browser or network. Live collection is the fragile part.

## 4. Data model & integrity invariants

* **Scrobble identity** = `(user, track, played_at minute, seq)`. Last.fm library pages show
  minute precision; `seq` numbers repeats of the same track in the same minute. Seconds
  (`played_at_exact`) exist only for plays seen on the profile page.
* **Page-boundary carry:** same-minute repeats split across two pages are counted via a carry
  of the previous page's tail — only when the list provably didn't move (page totals equal).
* **Full runs** walk the library in **calendar-year windows**, newest first, from the profile's
  "scrobbling since" year, plus one catch-all window 2002 → (first year − 1) for imported plays.
  Each window's rows are checked against the site's total; shortfall → one rescan →
  `window_incomplete` warning. No total shown → `window_unverified`.
* **Incremental runs** page newest-first down to the **sync watermark**
  `users.scrobbles_synced_through`, advanced only when a scrobbles step completes.
* Anomalies (served page ≠ requested, empty mid-list page) **fail the run** (resumable) rather
  than silently ending a window.
* Scrobbles are **append-only** (deletions on Last.fm stay). Loved tracks keep history
  (`removed_at`); charts are snapshots; profile has snapshot history.
* Every page commits **data + checkpoint together** → crash/Ctrl-C/CAPTCHA lose at most the
  in-flight page.
* `lastfm-scrape audit` runs 11 checks (FKs, SQLite integrity, minute precision, exact-time
  mismatch, seq gaps, watermark ahead of data, chart artist mismatch, 4× name_key drift).
  It must stay clean; exit 1 on errors.

**Run lifecycle:** `pending → running → completed | paused | stopped | failed`.
Resumable: paused, stopped, failed. `paused` = access challenge or page budget;
`stopped` = stop request or process died; `failed` = exception (traceback in the event).
Steps: `profile, scrobbles, loved, charts, reports, tags`. Modes: `full`, `incremental`
(falls back to full when nothing is synced yet). One collection at a time, across processes:
the collecting process holds an `fcntl.flock` on `data/collector.lock` (`collector/lock.py`).

**Event kinds** (table `collection_events`): run_created/started/resumed/completed,
step_started/completed, window_completed, fetch_retry, captcha/blocked/challenge/
rate_limited/login/cooldown (pause reasons), budget, run_stopped, stop_requested, error,
run_interrupted, list_grew/list_shrank, rows_skipped, window_incomplete/unverified, coverage,
loved_removed, report_unavailable, info.

**Error mapping** (`collector/fetcher.py`): a `BrowserError` with a `kind` →
`AccessChallengeError` (pause, never retried); without `kind` → `FetchError` (retried
`fetch_retries` times with backoff); anything else → `FetchError`.

## 5. API surface (all under `/api`)

* Health: `GET /health` (no auth).
* Users: `/users`, `/users/{u}`, `/users/{u}/profile-history`.
* Listening: `/scrobbles` (filters, from/to, sort, paging), `/scrobbles/recent`, `/artists`,
  `/artists/{name}`, `/albums`, `/tracks`, `/loved`, `/charts`, `/charts/latest`,
  `/charts/{id}`, `/reports`, `/reports/{id}`, `/tags`.
* Stats (core): `/stats/summary`, `/stats/timeline` (day/week/month/year, user's TZ),
  `/stats/hours`.
* Export: `/export/{dataset}` (JSON stream), `/export` (everything, one JSON document).
* Collection: `GET /collection/status`, `POST /collection/start`, `POST /collection/stop`,
  `POST /collection/runs/{id}/resume`, `GET /collection/runs`, `/runs/{id}`,
  `/runs/{id}/events`, `GET /collection/events?kind=captcha`.
* Conventions: lists return `{items, page, page_size, total, pages}` (max page_size 500);
  dates accept `YYYY-MM-DD` (user's timezone, `to` inclusive), ISO 8601 or epoch seconds;
  sort is `sort=-scrobbles,name` with whitelisted keys; errors are `{"detail": ...}`.
* Security: localhost-only by default; optional bearer token (`LASTFM_API_TOKEN`) for control
  endpoints (and reads with `LASTFM_API_AUTH_READS`); Origin check on control endpoints;
  Host-header allowlist (DNS-rebinding). `serve` refuses a non-loopback host without a token.
* Live docs: `/docs`, `/openapi.json` (the only API reference; `docs/API.md` was removed).

## 6. Last.fm / site knowledge (hard-won)

* Plain HTTP clients get **406**; plain headless Playwright gets stuck on Fastly's
  "Client Challenge". undetected-chromedriver passes it.
* Fastly escalates to an **image CAPTCHA** after bursts (~5 requests in ~20 s), even on
  `/login`. Detection uses `#captchaContainer` / `#capInput`, not just page titles.
* Guests also get a `sessionid` cookie → login state is checked from the page header
  ("Log In" link), not the cookie.
* `manual-login` must launch Chromium with `--password-store=basic` (same as the scraper),
  otherwise the scraper can't decrypt the session cookie.
* Fingerprint approach: report the machine's **real, consistent values** via launch flags —
  real GPU through ANGLE/EGL in headless, `--screen-info` 1920×1080, `--user-agent` at launch
  (so Web Workers agree). selenium-stealth was removed: on Chromium 158 its JS patches were
  themselves detectable.
* Library: 50 rows/page, minute precision, page footer carries the timezone (fallback: the
  profile's timezone). Charts: `?date_preset=LAST_7_DAYS|LAST_30_DAYS|LAST_365_DAYS|ALL`.
* **Monthly listening reports need Last.fm Pro on the profile's account**; otherwise the page
  shows "Report locked" (`.no-scrobbles-container`). Weekly and current-year reports were
  available for Y2K_Ends. Handled as `ReportUnavailable` → `report_unavailable` event.
* Scale: Y2K_Ends ≈ 3,750 library pages → **about a day** for a full history at polite pace.

## 6a. The scraper account, and where the collector can run

* **Only collection uses the account.** API and any website read SQLite only; if the account
  is logged out, banned or in CAPTCHA cooldown, the site keeps serving stored data — only
  freshness stops. Stored data never depends on the viewer: the viewer-specific love flag
  is parsed but not stored; loved tracks come from the profile's own `/loved` page.
* **Login is optional.** All collected pages are public; the browser logs in only when `.env`
  has credentials. Whether login lowers the CAPTCHA rate was never measured (candidate
  experiment: short, capped logged-out run).
* Pro-locked reports depend on the *profile owner's* Pro status, not the scraper account.
* Risks: Last.fm's terms very likely prohibit automated scraping → enforcement hits the scraper
  account and the IP (keep it a throwaway account, never the user's own). One account + one
  IP + one machine = single point of failure; session expiry with a CAPTCHA on `/login` pauses
  collection until `manual-login`.
* **Website rules** (superseded: the web frontend was dropped for the desktop app, §12; kept in case a site returns): public pages read-only; collection control only behind the token or
  localhost; no visitor-entered usernames (curated profile list); show data freshness, run
  state and cooldown so a stalled collector looks like old data, not a broken site.
* **The collector is not tied to this desktop**, it needs: Chrome/Chromium + chromedriver
  (x86-64 Linux is easiest; ARM boards are awkward), ideally a real GPU (without it WebGL is
  software-rendered → more CAPTCHAs, still works), a **residential IP** (datacenter/VPS IPs
  are likely challenged far more by Fastly — inference, not measured), the Chrome profile
  dir (login cookie; re-login or `manual-login` on a new machine), and the same SQLite file
  as the API (SQLite is single-host: run API + collector together, or ship the DB file to
  wherever the site is served). Realistic options: this desktop, or an always-on x86 mini-PC
  at home. A cloud VPS is the weakest option.

## 7. Dev environment & workflow

* Python **3.14 (system)** venv in `.venv`. `/usr/local` Python 3.12 lacks `_sqlite3` — never
  build venvs with it (`uv venv --python "$(readlink -f .venv/bin/python)"` is safe).
* **Editable install only:** `uv pip install --python .venv/bin/python -e '.[dev,desktop]'`
  (`desktop` = PySide6-Essentials, ~244 MB, for `lastfm-scrape app`; never the PySide6
  metapackage). The app
  resolves `alembic/`, `data/` and `.env` from the checkout; a non-editable install can't find
  its migrations.
* Tests: `.venv/bin/pytest -q` (≈ 25 s, offline). `tests/fake_site.py` renders real Last.fm
  markup from in-memory data and can inject CAPTCHAs; saved pages live in
  `tests/fixtures/html/{emc298,Y2K_Ends}/` with a `manifest.json`.
* Test settings use `report_periods=["week","year"]` and small page sizes — read
  `tests/conftest.py` before writing count-based assertions.
* New fixtures: `python scripts/fetch_fixtures.py <user> name=/path ...` (polite, sanitizes).
* Config: everything in `lastfm_scraper/config.py`, overridable via `LASTFM_*` env / `.env`.
* No linter is configured in the repo.
* **American English** in UI text, docs and code: favorite, color, gray, behavior; dates as
  "Dec 3, 2026" / "Dec 3" (Qt "MMM d, yyyy"), percentages without a space ("17%"). Parsers keep
  Last.fm's own "3 Dec 2026" format.

## 8. Definition of done (verification checklist)

Every change an agent hands back should report:
1. `pytest -q` — all pass (currently 470).
2. `lastfm-scrape audit` on `data/lastfm.db` — all ok (11/11).
3. If API code changed: OpenAPI diff (`create_app().openapi()` before/after) shows only
   intended changes. **Do this against a temp DB** (see §9, trap 1).
4. If deps/packaging changed: fresh editable install from staged files
   (`git checkout-index -a --prefix=<tmp>/`), migrate, audit, tests.
5. Secrets check: no `.env` credential value and no `data/`/profile paths in the staged tree.
6. Breaking changes listed explicitly and approved by the user before implementation.
7. Staged, with a commit message file; the user commits (signed).

## 9. Known issues, traps & limitations

**Open bugs / traps**
1. **Fixed: live runs in another process were marked stopped.** `CollectionManager` startup
   recovery used to mark every `running` run as `stopped` (with a false `run_interrupted`
   event), even one live in another process; a second `collect` could then start a second,
   concurrent collection. Now the collecting process holds an `fcntl.flock` on
   `collector_lock_file` (`data/collector.lock`, PID inside for humans) from launch until its
   worker thread ends. Startup recovery only runs when it can take that lock (then any
   `running` row is truly dead) and releases it right after; otherwise it logs at info and
   leaves the run alone. `start`/`resume` raise `CollectionBusyError` (API: 409, CLI: exit 1)
   while another process holds it. The kernel drops the lock when a process dies, so a stale
   file never blocks. `GET /collection/status` → `running` covers every process (Dec 2026); the
   added `in_this_process` and `other_pid` say where, and `POST /collection/stop` answers 409
   naming the other PID (only a run in this process can be stopped here).
2. **One-off bad page loads** happen (≈ 1 in 50 library pages on a live Y2K_Ends run: the
   page didn't parse, the same URL was fine moments later). Since the fix, an unparseable
   page is saved to `data/debug/*-unparsed-*.html`, logged as `parse_retry`, and loaded once
   more; a second failure fails the run (resumable). Inspect the dumps to learn what Last.fm
   served — it may be an undetected soft block.
3. Starlette deprecation warning in tests (`httpx` → `httpx2` for TestClient); harmless. Fix:
   install `httpx2` in `.venv` and swap it into the `dev` extra (needs the user's OK to install).
4. Name shadowing: parser modules import a helper called `text`; don't name locals `text`.

**Accepted limitations** (documented in README)
* Same-minute repeat split across pages *while new plays arrive* is stored once.
* Deleted plays on Last.fm stay in the DB; `played_at` minute precision.
* Reports: current week/month/year only; charts: first 50 rows per period.
* One collection at a time (SQLite); API meant for localhost or behind a TLS proxy.
* CAPTCHAs still occur; collection pauses and cools down.
* Software-rendered WebGL (VMs, containers, Xvfb, `LASTFM_GPU=false`) raises CAPTCHA rate;
  only a warning at browser start. Machine has no Xvfb; headed windows can't be hidden on
  Wayland.

## 10. Backlog / open decisions

| Item | Status | Needs |
|---|---|---|
| **Desktop app** (replaces the web frontend) | **Approved (Dec 2026)**, design in §12. Svelte web frontend abandoned and removed. Phase 1 done (core seams + `desktop/model.py`); Phase 2a done (`lastfm-scrape app`: shell, six themes, worker thread, status card); Phase 2b done (tray icon + menu, notifications, single instance, close to tray, safe quit, `--hidden`); Phase 3 done (Collection screen: start form, banners, run card, recent runs, filtered event log; Quit in the ☰ menu; browser closed-for-good flag); Phase 4 done (app icon, `app --install-desktop`/`--uninstall-desktop`, "Start at login" in both menus, browser-profile-in-use guard, README section); Phase 5 done (Overview screen: hero, tiles, timeline, listening clock, top 5s; image cache); Phase 6 done (Insights screen). Phase 7 done (Scraping settings dialog: the app's own pacing/cooldown/retry overrides in QSettings, "End cooldown now"). | — (new desktop work = new backlog items) |
| Y2K_Ends full scrobble history | **Done (3 Dec 2026)**: run 3 completed (4,259 pages, logged in, 2–5 s pacing, no CAPTCHA). 187,313 of 187,313 stored; `audit` all ok; every year 2019–2026 present, year boundaries continuous, only multi-day gaps ≤ 12 days in 2019–2020. One `unparsed` dump (Dec 1) = the logged-out `/login` redirect, now a login pause. At full size the desktop "All stored" Overview takes ≈ 0.8 s and Insights ≈ 0.2 s on the backend thread (≈ 40 MiB): no optimization needed. | — |
| Logged-out collection test | **Done (Dec 2026).** Logged out, `/user/<u>/library` (unfiltered) serves 50 rows, but **date-filtered library pages (`?from=…&to=…`) redirect to `/login`**. So full runs (year windows) **need the account**; incremental runs (unfiltered, newest first) would work logged out. Run with a separate profile dir (`LASTFM_PROFILE_DIR=data/chrome-profile-guest LASTFM_AUTO_LOGIN=false`). Y2K_Ends job therefore runs logged in. | Done (Dec 2026): a redirect to `/login` raises `LoginError` → "login needed" pause (logged out), or logs in again once (logged in). |
| Fix live-run recovery (trap 1) | Done: cross-process `fcntl.flock` collector lock; staged, message in `.git/COMMIT_MSG_collector_lock` | User runs `git commit -F` |
| Delete `.venv.old-nosqlite` | Done (Dec 2026) | — |
| Non-editable install support | Out of scope (checkout-based app) | Only if packaging is wanted |

## 11. Guidance for orchestrating agents

* **Split along the package seams**: parsers (fixture-driven), collector (fake-site-driven),
  API (TestClient), browser (live, rare). Frontend work only needs the API contract.
* **Agents must not run live collections** unless the task is explicitly about live behavior;
  then cap with `--max-pages` and check the cooldown first (`cooldown_state(settings)`).
* Never run two collections at once, and see trap 1 before touching the real DB from tests.
* Give agents the rules in §2 verbatim; require the §8 checklist in every report.
* Ask the user — don't decide — on: breaking API/schema changes, removing features, live
  multi-hour runs, anything touching credentials, commits.
* History of decisions: `docs/IMPLEMENTATION_REPORT.md` (0.2.0 QA pass, 12 fixed defects);
  0.3.0 debloat removed fingerprint/session diagnostics, selenium-stealth, xvfb, proxy/TZ
  settings, docs/API.md, 6 audit checks, CSV/NDJSON exports and per-page events.

## 12. Desktop app (approved design, Dec 2026)

Design review page (private to the user): https://claude.ai/artifact/2SUm8b61fMtyvNww5mKwJY

**Decided by the user:** native desktop app, no website · PySide6 + QML (Qt Quick) · lives in
the system tray; closing the window keeps the app and any collection running · collection
controls first, stats later · **dark by default** with six themes kept: Graphite (default),
Midnight, OLED Black, Rosewood, Violet, Light · stylized hand-made charts · artist images and
album covers · an Insights view (chart gallery). All PM recommendations accepted.

**Key choices**
* Toolkit: `PySide6-Essentials>=6.8` as an optional extra `.[desktop]` (≈ 244 MB installed).
  **Never** the `PySide6` metapackage (pulls Addons, WebEngine, PDF). Core/CLI/API deps unchanged.
* Architecture: in-process, no HTTP. A `BackendWorker` QThread owns `CollectionManager` and the
  session factory, polls SQLite (1 s while running, 5 s idle) via a Qt-free
  `lastfm_scraper/desktop/model.py`, and sends snapshots to typed QML singletons through queued
  signals. The GUI thread never touches the DB. CLI and REST API unchanged.
* A CLI `collect` elsewhere is detected via `CollectorLock.holder_pid()` (reads `/proc/locks`,
  **never acquires** to probe). Controls are disabled in that state; progress still shows.
* Tray: Python `QSystemTrayIcon` + `QMenu` under `QApplication` (verified working on GNOME
  Wayland with the AppIndicator extension). Five icon states: error > cooldown > collecting >
  paused > idle. Menu: status line, Show, Collect now ▸, Resume #N, Stop after current page,
  Start at login, Quit. Click toggles the window. No tray → closing quits.
* Notifications: `QSystemTrayIcon.showMessage()`, for runs from any process: CAPTCHA pause,
  login needed, finished, failed, budget pause, cooldown over, and a stop. Each halt adds "This
  session: N pages, +M scrobbles, K retries, duration". **Auto-resume is the user's opt-in** (rule 2),
  and so is the **scheduled sync**: an incremental run every N hours for the profile collected
  longest ago, only while the app is idle with no cooldown, never in its first 2 minutes. Both live
  in the Scraping settings dialog under "Automation" (QSettings group `automation`); the CLI and
  `serve` do neither. The run card shows pages/min and the time left to the profile's total
  (measured over the last 10 minutes).
* Quit while collecting: stop after current page, no confirmation dialog; force-quit after 150 s.
* Style: Qt Quick Controls **Fusion** + our own palette from `Theme.qml`. Layout: toolbar view
  switcher Collection | Overview | Insights. Collection screen = stacked layout (controls,
  status card, recent runs | event log). Preferences in QSettings, not `.env`.
* Charts: hand-made QML (QtQuick.Shapes): gradient area timeline with crosshair, 24-hour
  listening clock, ranked bars, sparkline; Insights adds artist streamgraph, weekday×hour punch
  card, calendar heatmap, album wall, discovery bars, longest sessions, on-repeat. Chart colors
  validated per theme (dataviz validator; Light has its own gold and calendar ramp).
* Ranges: All stored, last 12 months / 30 / 7 days, and each calendar year with plays (`y2023`,
  local Jan 1 to Jan 1; the years come from the profile's first/last play). A year range gets the
  recap ("Your 2023 in music" etc.) and a whole-year calendar (366 days in a leap year, 53–54
  columns). "All stored" adds a milestones row: first play, busiest year and day, longest streak
  of days with plays, the artist played in the most years (`overview.milestones`).
* Timeline: a bucket that hasn't ended is `partial` and drawn dashed ("so far" in the tooltip);
  outside a year range a click on a point opens that point's year.
* Insights stories (`desktop/stories.py`, Qt-free, rows ready to show; ≈ 0.2 s on 187k plays):
  listening eras (months in a row led by one artist at ≥ 10%, ≥ 2 months, the 8 strongest),
  obsessions (≥ 15 plays, ≥ 70% in 14 days, ≤ 10% after, and ≥ 30 days settled), slow burners
  (≥ 15 plays over ≥ 12 months, ≤ 25% in any month), "Your top albums, song by song" (album
  depth: the 6 most played albums, how many different songs were played and the favorite's share),
  and for "All stored" only: "When they hooked you" (each top-8 artist's first run of 50 plays
  within 30 days, in time order, with the album most of those plays came from and the month they
  were first heard if earlier; the first-ever play alone misleads: one song in 2020, the album that
  got you in 2023) and habits by year. A story without data hides its card. Album depth counts
  songs *played*; album tracklists aren't stored.
* Hidden artists and tracks (☰ → "Hidden artists and tracks…", or right-click a row): QSettings
  `stats/hiddenArtists` (JSON names) and `stats/hiddenTracks` (JSON `{artist, track}`), matched by
  `name_key`; resolved to ids by `plays.hidden_ids()` → `plays.Hidden`. Left out of every Overview
  and Insights number, search and the year comparison (services `summary`/`artists_query`/
  `tracks_query` take `hidden`/`hidden_tracks` ids; `plays.load` filters; the plays cache keys on
  them). The artist page still opens a hidden artist. Only the stored count/coverage counts them.
  The API never hides anything and the database is untouched.
* Rows naming an artist (top lists, on repeat, stories, search): click opens the artist page,
  right-click opens the one shared menu (open / hide track / hide artist) via `Explore.showMenu`.
* Explore (`desktop/explore.py`, `ExploreWorker`, `Explore` singleton): search (Ctrl+F; names
  containing the text, 6 per kind), artist page (rank, share, first/last, best day/year, plays per
  month, top tracks/albums), compare two years (stats, top 5, risers/fallers). Each ≈ 0.1–0.2 s
  on 187k plays; a stale answer is dropped by its echoed request.
* Eras survive one month where the artist slips to 2nd/3rd (≥ 5%) if they lead again the month
  after. Forgotten favorites (all stored): ≥ 100 plays, none in the 365 days before the newest
  play. On this day (Overview, all stored): today's local date in earlier years, plays and the
  top track.
* ☰ → Back up database: SQLite online backup from a read-only connection to
  `data/backups/lastfm-YYYYMMDD-HHMMSS.db` (`desktop/backup.py`); never overwrites or deletes.
* Milestone notes (`desktop/milestones.py`, tray): the Last.fm total passing each 10,000, and a new
  longest streak (≥ 7 days) when the newest stored play moves. Baselines are taken at start, so
  nothing fires for what was already true or for backfilled old plays.
* Insights → "Save as picture": the whole page via `grabToImage` to
  `<Pictures>/Last.fm Scrape/<profile>-<range>-<time>.png`.
* Tray tooltip: today's stored plays and the newest stored play of the shown profile (as fresh
  as the last sync). Theme menu: "Match system" follows the desktop's light/dark preference
  (Light, else Graphite).
* Images: use stored `artists.image_url` / `albums.image_url` (no schema change; all albums and
  ~40% of artists have one). Download each once, from Last.fm's image
  server into `data/images/`. Fallback: artist photo → most-played album cover → monogram.
  No extra page scraping for images. **Image cache** (`desktop/images.py`, Qt-free):
  `Settings.image_cache_dir` (default `data/images/`, `LASTFM_IMAGE_CACHE_DIR`); files
  `sha1(url)` + extension, written atomically (temp `.part` + rename; leftovers removed at start).
  Only https on `lastfm-img.freetls.fastly.net` (the only host stored) or
  `lastfm.freetls.fastly.net`, path `/i/u/<size>/<32-hex hash>[.ext]`, no query/port/userinfo;
  redirects only to such URLs; no cookies, no browser, UA `lastfm-scrape/<version>`, 10 s
  timeout, 2 MB cap, Content-Type `image/{jpeg,png,gif,webp}` + `QImage` must load it. Blank
  placeholders = "no image": `2a96cbd8…` (artist star; not in the DB today) and `c6f59c1e…`
  (album record; 11 stored albums). Size rewritten to `300x300` (stored: `64s` covers,
  `avatar70s` photos), with the stored size as the next candidate (some covers 404 at 300x300).
  Downloader (Dec 2026, user-approved speed-up): 4 daemon threads (quitting never waits), starts
  ≥ 0.2 s apart (the CDN serves every visitor's page; it is not the bot-protected site),
  duplicates ignored while queued/in flight. Screen requests first; a background queue
  (`ImagePrefetcher` on the backend thread) warms the cache with every range's rows (rolling
  ranges, then each year), one range per 1.5 s tick, starting 20 s after launch and again after a
  run changes a profile's stored count. Failures in `failures.json` (`[at, ttl, reason]`): 24 h,
  15 min for network trouble/5xx/429, 90 days for 404/410 (the CDN lacks that size: straight to
  the next candidate).
* No REST API inside the app in v1. Launch: `lastfm-scrape app [--hidden]`,
  `--install-desktop`, "Start at login" toggle (off by default). No packaging.

**Phases** (one agent task each; every phase: tests pass, audit clean, OpenAPI unchanged, CLI
unchanged, no live scraping)
1. Core seams + Qt-free model: `holder_pid()`, public `manager.recover()`, optional
   `max_pages` on start/resume, shared `USERNAME_PATTERN`, `desktop/model.py`.
2. App shell, bridge, tray, six themes, notifications, single instance, close to tray, safe quit.
   The app's "page budget" field means *N more pages*: pass `run.pages_fetched + N` as
   `max_pages` (the manager's budget counts a run's pages across resumes). The worker computes
   it (Phase 3): Resume reads the run's `pages_fetched`; Start with "continue unfinished" finds
   the run it would continue (`collector.continuable_run`, shared with `manager.start`) and
   resumes it by id with that budget, else starts a new run with budget N.
3. Full Collection screen. `StealthBrowser.quit()` / `BrowserFetcher.close()` now close for
   good (no relaunch, a Chrome still starting is closed once up); internal discards after a
   failure don't.
4. Desktop integration: icons, `--install-desktop`, autostart, README. **Done:** Qt-free
   `desktop/integration.py` (XDG paths, Exec quoting per the Desktop Entry spec, launcher + icon,
   autostart entry `Exec=… app --hidden`); `Autostart` QML singleton shared by the ☰ and tray
   menus (state = the autostart file exists, re-read when a menu opens). `model.snapshot()` has
   `profile_in_use`: Chrome's `SingletonLock` in `profile_dir` names a live PID on this host while
   nobody collects (manual login from the app or a CLI) → Start/Resume off + neutral banner.
5. Overview stats + image cache. **Done:** Qt-free `desktop/overview.py` reuses `api/services.py`
   (`DateRange`/`user_tz` moved to FastAPI-free `lastfm_scraper/daterange.py`, re-exported by
   `api/query.py`; `timeline`/`hours` take an optional `tz`; OpenAPI byte-identical). Dates are
   bucketed in the **machine's local zone** (`$TZ`, else /etc/localtime); "Last N days" = N local
   calendar days incl. today. Default bucket by span: ≤ 92 d day, ≤ 2 y week, else month; plays
   are counted per local day once and rolled up, so a bucket switch needs no query.
   `OverviewWorker` (child of `BackendWorker`, same thread) queries on a profile/range selection
   (first when the page is on screen) and when the profile's stored count changes
   (`profilesReady`, sent only when the profile list changed; at most every 30 s), never on a
   poll. ≈ 1.6 s for "All stored" on a synthetic 190k-scrobble DB (Python-side tz bucketing of
   `timeline` + `hours` ≈ 0.8 s of it); no index added. Effects (`QtQuick.Effects` MultiEffect,
   in PySide6-Essentials) only render on a GPU RHI: offscreen tests use the software renderer
   (square images, no blur/shadow); one test renders on offscreen OpenGL (`QT_QUICK_BACKEND=rhi`).
6. Insights view. **Done:** Qt-free `desktop/insights.py` + `desktop/plays.py`. `plays.load` reads a
   range's plays once (epoch seconds from SQLite's `strftime('%s')`, local time via a UTC offset
   memoized per 15-min block) and `PlaysCache` (on `BackendWorker.plays`, last 2 reads, keyed by
   profile, bounds, stored count, zone) shares it with the Overview, which now uses it for its days
   and clock instead of `services.timeline/hours` (same results, tested). One Python pass gives the
   recap, streams (top 5 artists, Overview's bucket rule), punch card, calendar (≤ 45 days: month
   grid; else the last 365 days in 53 weeks; bin edges = 20/40/60/80th percentiles of days with
   plays, rounded, capped so the busiest day is in step 5; ≤ 5 plays/day: one step per count),
   discovery ("new" = the artist's first play in the whole stored history, via SQL `MIN` per
   artist), sessions (a gap > 30 min ends one; exactly 30 stays), on repeat (≥ 5 plays of a track on
   one local day, each track once). Headline rules, first match: no plays → "Nothing played in this
   range"; night 20–04 ≥ 50% → "A <week|month|year|stretch> of late nights"; morning 05–12 ≥ 40% →
   "Early starts"; top artist ≥ 15% → "The <artist> <period>"; else "Your <period> in music" ("Your
   music so far" for All stored); integer arithmetic, % rounded half up. Selection (profile, range)
   is the Overview's (`Insights.follow`), so tabs share it; `InsightsWorker` follows the Overview
   worker's rules and caches results per (profile, range, local date) while the stored count holds.
   Timings on a synthetic 190k DB (All stored): plays read ≈ 0.36 s, Insights ≈ 0.67 s, then
   Overview ≈ 0.5 s with the shared read (alone ≈ 0.9 s, was 1.6 s); no index added. Chart colors:
   dataviz validator per theme card; Light gets gold `#C08405` and its own ramp (`Theme.series`,
   `heatRamp`, `heatRampText`). Year-view calendar cells are small (≈ 4–5 px) at the default
   window width, as the 1fr column is narrow.
7. Scraping settings (user decision, Dec 2026). **Done:** ☰ → "Scraping settings…" (also "Settings…"
   on the cooldown banner) edits min/max delay (1–300 s, max ≥ min), CAPTCHA cooldown (0–24 h, 0 =
   none), retries after a page error (0–10), retry and 503 backoff (0–600 s × attempt), and under
   Advanced the challenge timeout (5–300 s) and retries (0–10). Qt-free `desktop/scraping.py` holds the
   fields, bounds and validation (QML only shows the verdict; invalid → Save off, with the reason); a
   warning line shows while a delay or the cooldown is shorter than the built-in default. **Storage:**
   QSettings group `scraping` (keys = `Settings` field names, seconds), only values that differ from
   `.env`; effective = override, else `.env`/built-in. CLI and `serve` read `.env` only. **Applying:**
   `BackendWorker` holds `overrides` + `effective` (`ScrapingSettings.overridesChanged` → `setOverrides`,
   queued); `manager.start/resume(..., overrides=)` → `_settings_for` copies them into the run's
   Settings (with the budget), which the Collector and, via `manager.run_settings`, the browser get.
   A running run keeps its settings; the next start/resume uses the new ones. The snapshot is built
   from `effective`, and `cooldown_state()` reads "until" = CAPTCHA time + cooldown live, so a new
   length (banner, tray, `can_start`) applies at the next poll (sent at once on save); shortening it
   ends a cooldown early and sends the usual "Cooldown over" note. "End cooldown now" (only during a
   cooldown, after a confirmation) → `cooldown.clear_cooldown()` deletes the state file. Reset to
   defaults clears every override. Nothing ever starts or resumes on its own.

**Risks to watch:** visible Qt Quick on NVIDIA + Wayland **verified Dec 2026** (Qt picks the
OpenGL RHI on its own, frames render; `QSG_RHI_BACKEND=opengl` stays the fallback). Without the
`.desktop` file (`lastfm-scrape app --install-desktop`) Qt logs a harmless portal warning "App info
not found for 'lastfm-scrape'". GNOME focus on second launch (Dec 2026: `raise()` + `requestActivate()` got the window shown *and* focused, no workaround needed); tray depends on the
AppIndicator extension; QML errors only at runtime (smoke tests must fail on QML warnings).
