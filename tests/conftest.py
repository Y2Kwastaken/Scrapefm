from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "html"


def load(user: str, name: str) -> str:
    path = FIXTURES / user / f"{name}.html"
    if not path.exists():
        pytest.skip(f"fixture {user}/{name}.html not fetched yet")
    return path.read_text(encoding="utf-8")


@pytest.fixture
def fixture_html():
    return load


# --------------------------------------------------------------------------- database / collector fixtures

@pytest.fixture
def engine(tmp_path):
    from lastfm_scraper.db import Base, make_engine

    eng = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session_factory(engine):
    from lastfm_scraper.db import make_session_factory

    return make_session_factory(engine)


@pytest.fixture
def settings(tmp_path):
    from lastfm_scraper.config import Settings

    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        chart_kinds=["artists", "albums", "tracks"],
        chart_periods=["ALL"],
        chart_max_pages=2,
        report_periods=["week", "year"],
        captcha_state_file=tmp_path / "captcha.json",
        profile_dir=tmp_path / "chrome-profile",       # never the real one (the app reads its SingletonLock)
        collector_lock_file=tmp_path / "collector.lock",
        debug_dump_dir=None,
        image_cache_dir=tmp_path / "images",          # never data/images
        auto_login=False,
        fetch_retries=2,
        fetch_retry_backoff=0,
        api_allowed_hosts=["127.0.0.1", "localhost", "::1", "testserver"],
    )
