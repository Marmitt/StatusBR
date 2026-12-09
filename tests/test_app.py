from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app as webapp

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


def site(name, state, **extra):
    base = {
        "name": name,
        "url": f"https://{name}.test",
        "state": state,
        "ok": state != "down",
        "status_code": 200 if state != "down" else None,
        "response_ms": 100,
        "error": None,
        "checked_at": NOW,
        "uptime_24h": 100.0,
        "uptime_30d": 100.0,
        "days": webapp.day_bars({}, NOW.date()),
    }
    return base | extra


def page(sites=(), incidents=(), gaps=()):
    sites = list(sites)
    return {
        "sites": sites,
        "summary": webapp.summarize(sites, NOW),
        "incidents": list(incidents),
        "gaps": list(gaps),
    }


@pytest.mark.parametrize(
    ("ok", "ms", "expected"),
    [
        (True, 100, "up"),
        (True, webapp.SLOW_MS, "up"),
        (True, webapp.SLOW_MS + 1, "slow"),
        (False, 100, "down"),
    ],
)
def test_state_of(ok, ms, expected):
    assert webapp.state_of(ok, ms) == expected


def test_summary_all_up():
    assert webapp.summarize([site("a", "up")], NOW)["state"] == "up"


def test_summary_down_wins_over_slow():
    summary = webapp.summarize([site("a", "slow"), site("B", "down")], NOW)
    assert summary["state"] == "down"
    assert "B" in summary["headline"]


def test_summary_counts_several_problems():
    sites = [site("a", "down"), site("b", "down"), site("c", "up")]
    assert "2 de 3" in webapp.summarize(sites, NOW)["headline"]


def test_old_data_is_never_shown_as_up():
    """If the monitor stopped, saying 'Tudo no ar' would be a lie."""
    old = site("a", "up", checked_at=NOW - timedelta(minutes=20))
    summary = webapp.summarize([old], NOW)
    assert summary["state"] == "stale"
    assert "parado" in summary["headline"]


def test_summary_without_data():
    assert webapp.summarize([], NOW)["state"] == "none"


def test_day_bars_keep_days_without_data():
    today = date(2026, 12, 9)
    counts = {today: (288, 288), today - timedelta(days=1): (288, 280)}
    bars = webapp.day_bars(counts, today, days=5)
    assert [b["state"] for b in bars] == ["none", "none", "none", "partial", "up"]
    assert bars[-1]["day"] == today


@pytest.mark.parametrize(
    ("pct", "state"),
    [(None, "none"), (100, "up"), (99.5, "partial"), (95, "partial"), (94.9, "down")],
)
def test_day_state(pct, state):
    assert webapp.day_state(pct) == state


@pytest.mark.parametrize(
    ("minutes", "text"),
    [(0, "1 min"), (5, "5 min"), (59, "59 min"), (65, "1 h 05 min"), (1500, "1 d 1 h")],
)
def test_format_duration(minutes, text):
    assert webapp.format_duration(timedelta(minutes=minutes)) == text


def test_percent_in_portuguese():
    assert webapp.pt_percent(100.0) == "100%"
    assert webapp.pt_percent(99.5) == "99,5%"
    assert webapp.pt_percent(None) == "sem dados"


def test_build_page_marks_ongoing_and_finished_outages():
    url = "https://www.correios.com.br"
    started = NOW - timedelta(minutes=30)
    data = {
        "latest": [(url, False, None, 10000, "ConnectTimeout", NOW)],
        "uptime": [(url, 10, 4, 10, 4)],
        "daily": [(url, NOW.date(), 10, 4)],
        "incidents": [
            (url, started, NOW, 6, "ConnectTimeout", None),
            (
                url,
                NOW - timedelta(days=2),
                NOW - timedelta(days=2),
                3,
                "x",
                NOW - timedelta(days=2) + timedelta(minutes=15),
            ),
        ],
        "gaps": [(NOW - timedelta(hours=5), NOW - timedelta(hours=3))],
    }
    result = webapp.build_page(data, NOW)
    current, past = result["incidents"]
    assert current["ongoing"] is True
    assert current["duration"] == "30 min"
    assert past["ongoing"] is False
    assert past["duration"] == "15 min"
    assert result["gaps"][0]["duration"] == "2 h 00 min"
    assert result["sites"][0]["name"] == "Correios"
    assert result["summary"]["state"] == "down"


def test_cache_limits_database_load(monkeypatch):
    calls = []
    monkeypatch.setattr(webapp, "load", lambda: calls.append(1) or page())
    monkeypatch.setattr(webapp, "_cache", {"at": None, "value": None})
    for _ in range(50):
        webapp.page_data()
    assert len(calls) == 1


@pytest.fixture
def client(monkeypatch):
    def make(data):
        monkeypatch.setattr(webapp, "page_data", lambda: data)
        return TestClient(webapp.app)

    return make


def test_error_text_from_a_remote_site_is_escaped(client):
    evil = "<script>alert(1)</script>"
    incident = {
        "name": "a",
        "url": "https://a.test",
        "started_at": NOW,
        "recovered_at": NOW,
        "ongoing": False,
        "duration": "5 min",
        "failed_checks": 2,
        "error": evil,
    }
    html = client(page([site("a", "down", error=evil)], [incident])).get("/").text
    assert evil not in html
    assert "&lt;script&gt;" in html


def test_security_headers_are_present(client):
    response = client(page([site("a", "up")])).get("/")
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert response.headers["x-content-type-options"] == "nosniff"


def test_api_docs_are_not_exposed(client):
    c = client(page())
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert c.get(path).status_code == 404


def test_page_renders_empty_and_full(client):
    assert "Ainda sem verificações" in client(page()).get("/").text
    gap = {"from": NOW, "to": NOW, "duration": "1 h 00 min"}
    html = client(page([site("a", "up")], gaps=[gap])).get("/").text
    assert "Nenhuma queda confirmada" in html
    assert "Períodos sem dados" in html


def test_json_endpoints(client):
    c = client(page([site("a", "up")]))
    assert c.get("/api/status").json()[0]["name"] == "a"
    assert c.get("/api/incidents").json() == {"incidents": [], "gaps": []}


def test_healthz(client):
    assert client(page()).get("/healthz").json() == {"status": "ok"}
