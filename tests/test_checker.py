from datetime import UTC, datetime, timedelta

import httpx
import pytest

import checker
import probe


class FakeResponse:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = httpx.Headers(headers or {})


def fake_get(status_code=None, error=None, headers=None):
    def get(url, **kwargs):
        if error:
            raise error
        return FakeResponse(status_code, headers)

    return get


@pytest.mark.parametrize(
    ("status", "expected_ok"),
    [(200, True), (301, True), (404, False), (500, False), (503, False)],
)
def test_ok_means_status_below_400(monkeypatch, status, expected_ok):
    monkeypatch.setattr(httpx, "get", fake_get(status))
    result = probe.check("https://example.test")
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
    result = probe.check("https://example.test")
    assert result["ok"] is False
    assert result["status_code"] is None
    assert type(error).__name__ in result["error"]
    assert result["ms"] >= 0
    assert result["edge"] is None  # no answer, so no data center either


def test_request_uses_timeout_redirects_and_identifies_itself(monkeypatch):
    seen = {}

    def get(url, **kwargs):
        seen.update(kwargs)
        return FakeResponse(200)

    monkeypatch.setattr(httpx, "get", get)
    probe.check("https://example.test")
    assert seen["timeout"] == probe.TIMEOUT_SECONDS
    assert seen["follow_redirects"] is True
    assert "StatusBR" in seen["headers"]["User-Agent"]


def test_interval_is_never_below_five_minutes():
    assert checker.INTERVAL_SECONDS >= 300


def test_wait_after_restart():
    now = datetime.now(UTC)
    assert checker.seconds_until_next(None, now) == 0
    assert checker.seconds_until_next(now - timedelta(seconds=60), now) == 240
    assert checker.seconds_until_next(now - timedelta(seconds=300), now) == 0
    assert checker.seconds_until_next(now - timedelta(hours=1), now) == 0


@pytest.mark.parametrize(
    ("headers", "edge"),
    [
        ({"CF-RAY": "a684a18979efb7f1-GRU"}, "Cloudflare GRU"),  # any case
        ({"x-amz-cf-pop": "GRU1-P8"}, "CloudFront GRU1-P8"),
        ({"x-amz-cf-pop": "GIG51-C1"}, "CloudFront GIG51-C1"),
        ({"server": "Zope"}, None),  # no delivery network
        ({}, None),
    ],
)
def test_the_answering_data_center_is_saved(monkeypatch, headers, edge):
    monkeypatch.setattr(httpx, "get", fake_get(520, headers=headers))
    assert probe.check("https://example.test")["edge"] == edge


@pytest.mark.parametrize(
    "value",
    [
        "a684a18979efb7f1-<script>",
        "a684a18979efb7f1-GRU; injected=1",
        "-GRU",
        "a684a18979efb7f1-" + "X" * 100,
    ],
)
def test_odd_header_values_from_a_site_are_not_kept(value):
    assert probe.edge_of(httpx.Headers({"cf-ray": value})) is None
    assert probe.edge_of(httpx.Headers({"x-amz-cf-pop": value})) is None


@pytest.mark.parametrize("value", ["", "EC2", "ec2 sa", "a" * 41, "ec2;drop"])
def test_the_checker_refuses_to_start_without_a_valid_location(monkeypatch, value):
    monkeypatch.setenv("CHECK_LOCATION", value)
    with pytest.raises(SystemExit):
        checker.location_from_env()


def test_the_checker_refuses_to_start_when_location_is_missing(monkeypatch):
    monkeypatch.delenv("CHECK_LOCATION", raising=False)
    with pytest.raises(SystemExit):
        checker.location_from_env()


def test_every_saved_result_says_where_it_ran(monkeypatch):
    monkeypatch.setenv("CHECK_LOCATION", "ec2-sa-east-1")
    monkeypatch.setattr(httpx, "get", fake_get(200))
    saved = []
    monkeypatch.setattr(checker, "save", saved.extend)
    checker.run_once(checker.location_from_env())
    assert saved
    assert {r["location"] for r in saved} == {"ec2-sa-east-1"}


@pytest.mark.parametrize(
    ("oks", "ours"),
    [
        ([False] * 5, True),  # nothing answered: our network, not 5 sites at once
        ([False] * 4 + [True], False),  # one site answered: we were online
        ([False] * 2, False),  # too few sites to tell
        ([True] * 5, False),
    ],
)
def test_a_round_where_every_site_failed_is_marked(oks, ours):
    marked = checker.mark_round([{"url": str(i), "ok": ok} for i, ok in enumerate(oks)])
    assert {r["round_failed"] for r in marked} == {ours}
