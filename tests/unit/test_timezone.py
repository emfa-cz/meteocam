"""Local timezone resolution: TZ env, invalid values and the system fallback."""
from datetime import tzinfo
from zoneinfo import ZoneInfo

import pytest

from backend import utils


@pytest.fixture(autouse=True)
def _clear_tz_cache():
    utils._tz_cache.clear()
    yield
    utils._tz_cache.clear()


def test_tz_env_is_honoured(monkeypatch):
    monkeypatch.setenv('TZ', 'Europe/Prague')
    tz = utils.get_local_timezone()
    assert tz == ZoneInfo('Europe/Prague')


def test_invalid_tz_falls_back_to_a_zone(monkeypatch):
    monkeypatch.setenv('TZ', 'Not/A_Zone')
    tz = utils.get_local_timezone()
    assert isinstance(tz, tzinfo)


def test_unset_tz_uses_the_system_zone(monkeypatch):
    monkeypatch.delenv('TZ', raising=False)
    tz = utils.get_local_timezone()
    # Must be a usable tzinfo — never a crash and never a bare None.
    assert isinstance(tz, tzinfo)
    # get_now() must stay timezone-aware.
    assert utils.get_now().tzinfo is not None


def test_system_local_timezone_returns_tzinfo():
    assert isinstance(utils._system_local_timezone(), tzinfo)


def test_timezone_is_cached_per_value(monkeypatch):
    monkeypatch.setenv('TZ', 'UTC')
    assert utils.get_local_timezone() is utils.get_local_timezone()
