import re
from datetime import datetime
from pathlib import Path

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


@pytest.mark.parametrize(
    ("clock", "seconds"),
    [
        ("12:00:00", 600),  # exactly on a slot: the next one, never this again
        ("12:03:20", 400),
        ("12:09:59.500", 0.5),
        ("23:55:00", 300),  # across midnight
    ],
)
def test_the_checker_waits_for_its_next_slot_on_the_clock(clock, seconds):
    now = datetime.fromisoformat(f"2026-12-12T{clock}+00:00")
    assert checker.seconds_until_slot(now) == pytest.approx(seconds)


def test_the_two_places_never_check_closer_than_five_minutes():
    """The server's slots (here) against the Lambda's cron (in Terraform)."""
    tf = (Path(__file__).parent.parent / "infra/main/second_location.tf").read_text()
    start, step = map(
        int, re.search(r"cron\((\d+)/(\d+) \* \* \* \? \*\)", tf).groups()
    )
    lambda_minutes = set(range(start, 60, step))
    server_minutes = {
        (checker.OFFSET_SECONDS + i * checker.INTERVAL_SECONDS) // 60 % 60
        for i in range(3600 // checker.INTERVAL_SECONDS)
    }
    assert not lambda_minutes & server_minutes
    minutes = sorted(lambda_minutes | server_minutes)
    gaps = [
        b - a for a, b in zip(minutes, minutes[1:] + [minutes[0] + 60], strict=True)
    ]
    assert min(gaps) >= 5, minutes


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
