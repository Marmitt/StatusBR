from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app as webapp

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)
FIVE = timedelta(minutes=5)


def site(name, state, **extra):
    base = {
        "name": name,
        "url": f"https://{name}.test",
        "state": state,
        "ok": state != "down",
        "status_code": 200 if state != "down" else None,
        "response_ms": 100,
        "error": None,
        "reason": None,
        "confirmed": True,
        "checked_at": NOW,
        "uptime_24h": 100.0,
        "uptime_30d": 100.0,
        "days": webapp.day_bars({}, NOW.date()),
    }
    return base | extra


def page(sites=(), incidents=(), gaps=(), isolated=()):
    sites = list(sites)
    return {
        "sites": sites,
        "summary": webapp.summarize(sites, NOW),
        "incidents": list(incidents),
        "isolated": list(isolated),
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
    two_days = NOW - timedelta(days=2)
    three_days = NOW - timedelta(days=3)
    data = {
        "latest": [(url, False, None, 10000, "ConnectTimeout", NOW)],
        "uptime": [(url, 10, 4, 10, 4)],
        "daily": [(url, NOW.date(), 10, 4)],
        "incidents": [
            (url, started, NOW, 6, "ConnectTimeout: timed out", None, None),
            (url, two_days, two_days, 3, None, 503, two_days + timedelta(minutes=15)),
            (url, three_days, three_days, 1, "ReadTimeout: x", None, three_days + FIVE),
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
    assert result["sites"][0]["confirmed"] is True
    assert result["summary"]["state"] == "down"
    assert "10 segundos" in current["reason"]
    assert "503" in past["reason"]
    [blip] = result["isolated"]
    assert blip["failed_checks"] == 1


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
    assert c.get("/api/incidents").json() == {
        "incidents": [],
        "isolated": [],
        "gaps": [],
    }


def test_healthz(client):
    assert client(page()).get("/healthz").json() == {"status": "ok"}


def test_one_failed_check_is_not_yet_a_red_alarm():
    blip = site("Correios", "down", confirmed=False)
    summary = webapp.summarize([blip, site("b", "up")], NOW)
    assert summary["state"] == "slow"
    assert "pode estar fora do ar" in summary["headline"]


def test_unconfirmed_down_from_data():
    url = "https://www.correios.com.br"
    data = {
        "latest": [(url, False, None, 10000, "ConnectTimeout: x", NOW)],
        "uptime": [(url, 2, 1, 2, 1)],
        "daily": [],
        "incidents": [(url, NOW, NOW, 1, "ConnectTimeout: x", None, None)],
        "gaps": [],
    }
    result = webapp.build_page(data, NOW)
    assert result["sites"][0]["confirmed"] is False
    assert result["isolated"][0]["ongoing"] is True
    assert result["summary"]["state"] == "slow"


@pytest.mark.parametrize(
    ("error", "status", "words"),
    [
        (None, 503, "erro interno (código 503)"),
        (None, 404, "não foi encontrado"),
        (None, 403, "recusou o acesso"),
        (None, 429, "diminuir o ritmo"),
        ("ConnectTimeout: timed out", None, "não aceitou a conexão"),
        ("ReadTimeout: slow", None, "não respondeu"),
        ("ConnectError: [Errno 8] nodename nor servname provided", None, "DNS"),
        ("ConnectError: [Errno 61] Connection refused", None, "recusou a conexão"),
        ("ConnectError: [SSL: CERTIFICATE_VERIFY_FAILED]", None, "certificado"),
        ("RemoteProtocolError: closed", None, "fechou a conexão"),
        ("SomethingNew: ???", None, "motivo técnico"),
    ],
)
def test_explain_in_plain_words(error, status, words):
    assert words in webapp.explain(error, status)


def test_explain_nothing_when_fine():
    assert webapp.explain(None, None) is None


def test_seconds_in_portuguese():
    assert webapp.pt_seconds(351) == "0,35 s"
    assert webapp.pt_seconds(10031) == "10,03 s"


def test_name_in_title_and_no_status_code_when_up(client):
    html = client(page([site("a", "up")])).get("/").text
    assert "<title>StatusBR" in html
    assert "código 200" not in html


def blip(url, at, error="ReadTimeout: x"):
    """One failed check followed by a good one: an isolated failure."""
    return (url, at, at, 1, error, None, at + FIVE)


def isolated_data(incidents):
    urls = {row[0] for row in incidents}
    return {
        "latest": [(u, True, 200, 100, None, NOW) for u in urls],
        "uptime": [],
        "daily": [],
        "incidents": incidents,
        "gaps": [],
    }


def test_isolated_failures_are_grouped_by_site_then_day():
    gov, correios = webapp.SITES[0]["url"], webapp.SITES[3]["url"]
    data = isolated_data(
        [
            blip(correios, NOW - timedelta(hours=1)),
            blip(gov, NOW - timedelta(hours=2)),
            blip(gov, NOW - timedelta(days=1), "ConnectTimeout: y"),
            blip(gov, NOW - timedelta(hours=3)),
        ]
    )
    gov_group, correios_group = webapp.build_page(data, NOW)["isolated_by_site"]
    # Same order as the site list, even though Correios failed last.
    assert gov_group["name"] == "gov.br"
    assert correios_group["count"] == 1
    assert gov_group["count"] == 3
    assert gov_group["last_at"] == NOW - timedelta(hours=2)
    # Days newest first; times in Brasília, oldest first within the day.
    today, yesterday = gov_group["days"]
    assert today["label"] == "qua, 09/12"
    assert yesterday["label"] == "ter, 08/12"
    assert [f["time"] for f in today["failures"]] == ["09:00", "10:00"]
    assert today["failures"][0]["position"] == 37.5  # 09:00 is 37.5% of a day
    assert gov_group["reasons"] == [
        ("o site aceitou a conexão, mas não respondeu em 10 segundos", 2),
        ("o site não aceitou a conexão em 10 segundos", 1),
    ]


def test_isolated_section_starts_closed_and_escapes_remote_text(client):
    evil = '"><script>alert(1)</script>'
    url = webapp.SITES[0]["url"]
    html = client(webapp.build_page(isolated_data([blip(url, NOW, evil)]), NOW))
    html = html.get("/").text
    assert '<details class="servico">' in html  # closed: no "open" attribute
    assert "12:00" in html
    assert evil not in html
    assert "<script>" not in html
