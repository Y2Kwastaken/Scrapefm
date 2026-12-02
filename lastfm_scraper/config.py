"""Application settings, overridable via environment variables prefixed ``LASTFM_``
or a ``.env`` file in the project root."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"

# A Last.fm profile name as the API and the desktop app accept it.
USERNAME_PATTERN = r"^[A-Za-z0-9_\-]+$"
USERNAME_MAX_LENGTH = 64


def is_valid_username(name: object) -> bool:
    """1-64 characters from USERNAME_PATTERN (the same rule as the API's StartRequest)."""
    return (isinstance(name, str) and 1 <= len(name) <= USERNAME_MAX_LENGTH
            and re.fullmatch(USERNAME_PATTERN, name) is not None)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LASTFM_", env_file=PROJECT_ROOT / ".env", extra="ignore")

    base_url: str = "https://www.last.fm"

    # --- browser -----------------------------------------------------------
    # Headless Chrome launched to look like this machine's headed Chrome: real GPU, a real-sized
    # screen, no "HeadlessChrome" anywhere. Real, stable values beat spoofed or randomized ones.
    browser_binary: str | None = None          # autodetected when unset
    chromedriver_path: str | None = None       # undetected-chromedriver downloads/patches one when unset
    chrome_version_main: int | None = None     # autodetected from the browser binary when unset
    # Persistent profile: login and challenge-clearance cookies survive between runs.
    profile_dir: Path = DATA_DIR / "chrome-profile"
    screen_size: tuple[int, int] = (1920, 1080)  # also the window size; headless default 800x600 is a tell
    gpu: bool = True                           # render WebGL on the real GPU (ANGLE/EGL), not SwiftShader
    languages: list[str] = ["en-US", "en"]

    page_load_timeout: float = 45.0
    challenge_timeout: float = 45.0            # how long to wait for the Client Challenge to clear
    challenge_retries: int = 2                 # reloads (then full browser restarts) before giving up

    # Politeness / pacing between page loads (seconds, uniformly jittered).
    # Fastly served a CAPTCHA after ~5 requests in ~20s, so the defaults are deliberately slow.
    min_delay: float = 15.0
    max_delay: float = 30.0
    unavailable_backoff: float = 60.0           # multiplied by the attempt number on 503 pages
    # After a CAPTCHA, refuse to start a browser for this long (seconds). Retrying soon after
    # one keeps the IP flagged; 0 disables the guard.
    captcha_cooldown: float = 6 * 3600
    captcha_state_file: Path = DATA_DIR / "captcha-state.json"
    # Held (fcntl.flock) by the process that is collecting: one collection at a time across processes.
    collector_lock_file: Path = DATA_DIR / "collector.lock"

    # --- login ---------------------------------------------------------------
    # Credentials live in .env (LASTFM_LOGIN_USERNAME / LASTFM_LOGIN_PASSWORD), never in code.
    # The session cookie is kept in profile_dir, so login normally happens once.
    login_username: str | None = None
    login_password: SecretStr | None = None
    auto_login: bool = True                    # log in on start() when credentials are configured

    # --- collection ----------------------------------------------------------
    # Steps run in order; a run can be limited to a subset.
    collect_steps: list[str] = ["profile", "scrobbles", "loved", "charts", "reports", "tags"]
    chart_kinds: list[str] = ["artists", "albums", "tracks"]
    chart_periods: list[str] = ["LAST_7_DAYS", "LAST_30_DAYS", "LAST_365_DAYS", "ALL"]
    chart_max_pages: int = 1                   # 50 rows per page; per kind x period
    report_periods: list[str] = ["week", "month", "year"]
    max_pages_per_run: int | None = None       # pause the run (resumable) after this many page loads
    # Browser crashes / network errors (NOT access challenges, which pause immediately):
    # retry the page this many times with a fresh browser, waiting backoff * attempt seconds.
    fetch_retries: int = 2
    fetch_retry_backoff: float = 30.0

    # --- api security ------------------------------------------------------
    # Without a token, collection control (start/stop/resume) is accepted only from localhost
    # and never cross-origin. With one, control needs "Authorization: Bearer <token>".
    api_token: SecretStr | None = None
    api_auth_reads: bool = False               # with a token: also require it for data endpoints
    # Host headers the server answers to (DNS-rebinding protection); add your hostname when
    # serving remotely, or "*" to disable the check.
    api_allowed_hosts: list[str] = ["127.0.0.1", "localhost", "::1"]

    # --- storage / api -----------------------------------------------------
    database_url: str = f"sqlite:///{DATA_DIR / 'lastfm.db'}"
    debug_dump_dir: Path | None = DATA_DIR / "debug"   # HTML + screenshot when a challenge isn't cleared
    # Desktop app: artist photos and album covers downloaded from the stored image URLs.
    image_cache_dir: Path = DATA_DIR / "images"


@lru_cache
def get_settings() -> Settings:
    return Settings()
