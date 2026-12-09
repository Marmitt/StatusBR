from datetime import UTC, datetime, timedelta

import httpx
import pytest

import checker


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


def fake_get(status_code=None, error=None):
    def get(url, **kwargs):
        if error:
            raise error
        return FakeResponse(status_code)

    return get


@pytest.mark.parametrize(
    ("status", "expected_ok"),
    [(200, True), (301, True), (404, False), (500, False), (503, False)],
)
def test_ok_means_status_below_400(monkeypatch, status, expected_ok):
    monkeypatch.setattr(httpx, "get", fake_get(status))
    result = checker.check("https://example.test")
    assert result["ok"] is expected_ok
    assert result["status_code"] == status
    assert result["error"] is None
    assert result["checked_at"].tzinfo is not None


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectTimeout("timed out"),
        httpx.ConnectError("name not resolved"),
        httpx.ReadTimeout("slow"),
    ],
)
def test_network_errors_are_recorded_not_raised(monkeypatch, error):
    monkeypatch.setattr(httpx, "get", fake_get(error=error))
    result = checker.check("https://example.test")
    assert result["ok"] is False
    assert result["status_code"] is None
    assert type(error).__name__ in result["error"]
    assert result["ms"] >= 0


def test_request_uses_timeout_redirects_and_identifies_itself(monkeypatch):
    seen = {}

    def get(url, **kwargs):
        seen.update(kwargs)
        return FakeResponse(200)

    monkeypatch.setattr(httpx, "get", get)
    checker.check("https://example.test")
    assert seen["timeout"] == checker.TIMEOUT_SECONDS
    assert seen["follow_redirects"] is True
    assert "govwatch" in seen["headers"]["User-Agent"]


def test_interval_is_never_below_five_minutes():
    assert checker.INTERVAL_SECONDS >= 300


def test_wait_after_restart():
    now = datetime.now(UTC)
    assert checker.seconds_until_next(None, now) == 0
    assert checker.seconds_until_next(now - timedelta(seconds=60), now) == 240
    assert checker.seconds_until_next(now - timedelta(seconds=300), now) == 0
    assert checker.seconds_until_next(now - timedelta(hours=1), now) == 0
