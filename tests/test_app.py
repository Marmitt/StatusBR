from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

import app as webapp


def site(name, state, **extra):
    base = {
        "name": name,
        "url": f"https://{name}.test",
        "state": state,
        "ok": state != "down",
        "status_code": 200 if state != "down" else None,
        "response_ms": 100,
        "error": None,
        "checked_at": datetime(2026, 12, 9, 15, 0, tzinfo=UTC),
        "uptime_24h": 100.0,
        "avg_ms_24h": 100,
        "history": [state],
    }
    return base | extra


@pytest.mark.parametrize(
    ("ok", "ms", "expected"),
    [
        (True, 100, "up"),
        (True, webapp.SLOW_MS, "up"),
        (True, webapp.SLOW_MS + 1, "slow"),
        (False, 100, "down"),
        (False, 10000, "down"),
    ],
)
def test_state_of(ok, ms, expected):
    assert webapp.state_of(ok, ms) == expected


def test_summary_all_up():
    assert webapp.summarize([site("a", "up"), site("b", "up")])["state"] == "up"


def test_summary_down_wins_over_slow():
    summary = webapp.summarize([site("a", "slow"), site("B", "down")])
    assert summary["state"] == "down"
    assert "B" in summary["headline"]


def test_summary_counts_several_problems():
    summary = webapp.summarize([site("a", "down"), site("b", "down"), site("c", "up")])
    assert "2 de 3" in summary["headline"]


def test_summary_without_data():
    assert webapp.summarize([])["state"] == "none"


@pytest.fixture
def client(monkeypatch):
    def make(sites):
        monkeypatch.setattr(webapp, "load_status", lambda: sites)
        return TestClient(webapp.app)

    return make


def test_error_text_from_a_remote_site_is_escaped(client):
    evil = site("a", "down", error="<script>alert(1)</script>")
    html = client([evil]).get("/").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_security_headers_are_present(client):
    response = client([site("a", "up")]).get("/")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_api_docs_are_not_exposed(client):
    c = client([])
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path).status_code == 404


def test_empty_page_still_renders(client):
    response = client([]).get("/")
    assert response.status_code == 200
    assert "Ainda sem verificações" in response.text


def test_healthz(client):
    assert client([]).get("/healthz").json() == {"status": "ok"}
