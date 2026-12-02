# Implementation report — QA and production-hardening pass

> Historical record of the 0.2.0 pass. Version 0.3.0 later removed the fingerprint and session
> diagnostics, `docs/API.md` and its generator, some audit checks, CSV/NDJSON exports and
> per-page collection events; the README is current.

Date: 2026-12-01 · Version 0.2.0 · Schema revision `0003`

## Summary

The scraper, database, ingestion, collector and API were audited against the QA brief.
Twelve defects were found and fixed; each fix has a regression test. The complete suite
(188 tests) passes offline; migrations upgrade, downgrade and re-upgrade cleanly, also on
the existing database with data; the data audit of that database is clean.

## Defects found and fixed

| # | Area | Defect | Fix |
|---|---|---|---|
| 1 | Dedup | Same-minute repeats split by a page boundary lost a play (1 + 1 stored as 1) | Boundary-minute counts are carried to the next page when the list provably didn't move (`IngestResult.tail` / `carry`) |
| 2 | Completeness | A paused incremental run followed by a *fresh* incremental run left a permanent gap (it stopped at the newest stored play) | Sync watermark `users.scrobbles_synced_through` (migration 0002), advanced only when a scrobble step completes |
| 3 | Completeness | An empty page mid-window, or a page number the site didn't serve, silently ended the window | `CollectionAnomaly` fails the run (resumable); out-of-range pages are logged as `list_shrank` |
| 4 | Completeness | Plays timestamped before the "scrobbling since" year were never requested | Catch-all window `2002-01-01 … (first year − 1)-12-31` |
| 5 | Completeness | Deletions while paging shifted rows up and skipped them | Page totals compared between pages; a shrink triggers one window rescan |
| 6 | Completeness | No check that a window's rows matched its size | Per-window `seen` vs the site's total; shortfall → one rescan → `window_incomplete` warning with the missing count; no total → `window_unverified` |
| 7 | Timezones | Pages without a timezone footer were parsed as UTC (shifted copies) | Parsers fall back to the user's profile timezone |
| 8 | Parsers | Tags parser read the count link as the tag (`'2 uses'`) on a populated page | Parses the real chartlist layout; loose matcher kept only as fallback |
| 9 | Parsers | `from=YYYY-MM-DD` windows had no `date_from`/`date_to` | ISO dates parsed in the page's timezone (`to` inclusive) |
| 10 | Reliability | A fetcher that failed to start left the run `pending` forever; a dead worker thread could leave it `running` | Marked `failed` / `stopped` (both resumable) |
| 11 | Migrations | Downgrade of the new check-constraint revision double-applied the naming convention | `op.f()` for final names; full round trip tested |
| 12 | Delivery | Saved fixtures contained the scraper account's username (≈ 600×), its avatar and live CSRF tokens | `scripts/sanitize_fixtures.py` (also run on every fetch); a test rejects unsanitized tokens |

## Hardening added

* **API security** — localhost-only by default; optional bearer token for start/stop/resume
  (and optionally reads); Origin check against cross-site requests; Host allow-list against
  DNS rebinding; `serve` refuses a public bind without a token; constant-time token compare.
* **Error handling** — every error is JSON `{"detail": ...}`; unexpected exceptions return a
  generic 500 and are logged; error responses are declared on every route.
* **Collection reliability** — bounded retries with a fresh browser and interruptible backoff
  for crashes/network errors; access challenges are never retried; the failure handler falls
  back to a fresh DB session; crashed browsers are discarded even if `quit()` fails.
* **Data validation** — CHECK constraints (migration 0003) on seq, ranks, counters and every
  enumeration; `lastfm-scrape audit` with 17 consistency checks.
* **Documentation** — `docs/API.md` endpoint inventory generated from OpenAPI (30 operations,
  0 undocumented parameters or error codes), enforced by tests.
* **Delivery** — Git repository, `.gitignore` covering secrets, `data/` (DB, browser profile,
  debug dumps) and tooling; `.env.example`; install procedure in the README.

## Verification

| Check | Result |
|---|---|
| Test suite | 188 passed (parsers 35, ingest/DB/audit 28, collector/integrity/reliability 48, API/contract/security 63, browser 14) |
| New real-page fixtures | 8 pages fetched live without a challenge: populated tags, chart page 2, last chart page (40 rows), 30-day charts of an active user, a year window (3,234 plays / 65 pages), library pages 200 and 477 |
| Migrations | empty → head, head → base → head, `alembic check` clean; existing `data/lastfm.db` 0001 → 0003 with data preserved |
| Data audit | `data/lastfm.db`: 17/17 checks ok |
| API inventory | 30 operations; every GET route answers 200 with real data; 14 error cases return `{"detail"}` |
| Live collection | incremental run on emc298 completed (profile + library page 1, no challenge) |
| Clean install | the exact tree to be committed (`git checkout-index` into an empty directory, no `.env`/`data/`) → new venv → `uv pip install -e '.[dev]'` → `db upgrade` (0001→0003) → audit 17/17 ok → 188 tests pass → inventory current |

## Remaining limitations

1. **Moving-list edge case.** If a track is played twice in the same minute, *and* those two
   rows straddle a page boundary, *and* new plays arrive between those two page loads, one of
   the two is treated as a duplicate (the safe choice — counting it would double-count the far
   more common shifted row). This can only happen in the current-year window or an
   incremental run, and the next full run does not repair it.
2. **Append-only scrobbles.** Plays deleted on Last.fm after collection stay in the database.
3. **Timestamps.** Library pages show minutes; `played_at` is minute precision
   (`played_at_exact` is filled only for plays seen on the profile page). Plays dated after
   Dec 31 of the current year (bad clocks) are not requested.
4. **Coverage depends on Last.fm markup.** Window verification uses the header totals; if
   they disappear the run logs `window_unverified` rather than failing.
5. **Not yet run at full scale.** A full emc298 collection (~480 pages, ~3 h at the polite
   pacing) has not been run; live checks were limited to a handful of pages. The existing
   `data/lastfm.db` has no sync watermark yet, so its next incremental run performs a full sync.
6. **Reports and charts.** Only the current week/month/year reports are collected (no
   back-fill of older periods); charts default to the first 50 rows per period
   (`LASTFM_CHART_MAX_PAGES`). The tags parser is verified against one populated page with a
   single tag (multi-page tag lists not seen).
7. **Profile page.** Top artists/albums/tracks on the profile are lazy-loaded and not parsed
   (charts come from the library pages); loved-track totals aren't in the profile header.
8. **Concurrency.** SQLite, one collection at a time; API reads run concurrently via WAL.
9. **API auth scope.** One shared token, no roles, no rate limiting, no TLS — put a reverse
   proxy with TLS in front for anything beyond localhost.
10. **Fixtures contain public profile data** of emc298 and Y2K_Ends (≈ 12 MB of HTML).
    They are sanitized of the scraper's identity, but consider this before pushing the
    repository anywhere public.
11. **Bot protection.** CAPTCHAs can still appear; collection pauses and honours a 6 h
    cooldown, and never solves them.
12. **Environment.** Tested on Python 3.14 / Fedora 44 / Chromium 158 only. One test
    warning remains (Starlette recommends `httpx2` for its test client; installing it was not
    permitted in this session).
