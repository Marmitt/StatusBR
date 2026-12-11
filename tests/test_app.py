import re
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
        "unstable": [],
        "incidents_by_site": webapp.group_by_site(incidents, NOW),
        "isolated": list(isolated),
        "isolated_by_site": webapp.group_by_site(isolated, NOW),
        "gaps": list(gaps),
        "monitor": {"checking": [], "stopped": []},
        "our_failures": [],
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
            (url, started, NOW, 6, "ConnectTimeout: timed out", None, None, []),
            (url, two_days, two_days, 3, None, 503, two_days + 3 * FIVE, []),
            (
                url,
                three_days,
                three_days,
                1,
                "ReadTimeout: x",
                None,
                three_days + FIVE,
                [],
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
    assert result["sites"][0]["confirmed"] is True
    assert result["summary"]["state"] == "down"
    assert "10 segundos" in current["reason"]
    assert "503" in past["reason"]
    [blip] = result["isolated"]
    assert blip["failed_checks"] == 1
    # The page groups them per site; /api/incidents keeps the flat lists.
    [correios] = result["incidents_by_site"]
    assert correios["count"] == 2
    assert correios["ongoing"] is True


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
        "reason": evil,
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
        "unstable": [],
        "isolated": [],
        "gaps": [],
        "our_failures": [],
        "monitor": {"checking": [], "stopped": []},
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
        "incidents": [(url, NOW, NOW, 1, "ConnectTimeout: x", None, None, [])],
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
        # Cloudflare's own codes: about the server behind it, not "erro interno".
        (None, 520, "resposta vazia ou inválida à Cloudflare"),
        (None, 522, "Cloudflare, a rede na frente do site, não conseguiu se conectar"),
        (None, 524, "não respondeu a tempo à Cloudflare"),
        (None, 530, "(código 530)"),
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


def test_no_cloudflare_code_is_called_an_internal_error():
    for code in webapp.CLOUDFLARE_CODES:
        reason = webapp.explain(None, code)
        assert "Cloudflare" in reason
        assert "erro interno" not in reason
        assert reason.endswith(f"(código {code})")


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
    return (url, at, at, 1, error, None, at + FIVE, [])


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
    assert [f["time"] for f in today["marks"]] == ["09:00", "10:00"]
    assert today["marks"][0]["position"] == 37.5  # 09:00 is 37.5% of a day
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


def outage(url, start, minutes, error="ConnectTimeout: x", status=None):
    """A confirmed outage: failed checks every 5 minutes, then a good one."""
    end = None if minutes is None else start + timedelta(minutes=minutes)
    last = (end or NOW) - FIVE
    checks = max(2, round(((end or NOW) - start) / FIVE))
    return (url, start, last, checks, error, status, end, [])


def outage_data(incidents, down=()):
    urls = {row[0] for row in incidents}
    return {
        "latest": [(u, u not in down, None, 100, None, NOW) for u in urls],
        "uptime": [],
        "daily": [],
        "incidents": incidents,
        "gaps": [],
    }


def test_outages_are_grouped_by_site_with_a_bar_as_long_as_each_outage():
    gov, inss = webapp.SITES[0]["url"], webapp.SITES[2]["url"]
    # NOW is 12:00 in Brasília (UTC-3).
    data = outage_data(
        [
            outage(gov, NOW - timedelta(hours=6), 30),  # 06:00-06:30
            outage(gov, NOW - timedelta(hours=3), 15, status=503),  # 09:00-09:15
            # 22:00 the day before, until 01:00 today: filed under its first day.
            outage(gov, NOW - timedelta(hours=14), 180),
            outage(inss, NOW - timedelta(minutes=30), None),  # still down
        ],
        down={inss},
    )
    gov_group, inss_group = webapp.build_page(data, NOW)["incidents_by_site"]

    assert gov_group["count"] == 3
    assert gov_group["ongoing"] is False
    assert gov_group["down_for"] == "3 h 45 min"
    today, yesterday = gov_group["days"]
    assert today["label"] == "qua, 09/12"
    first, second = today["marks"]
    assert (first["time"], first["end"], first["duration"]) == (
        "06:00",
        "06:30",
        "30 min",
    )
    assert first["position"] == 25.0  # 06:00 is a quarter of the day
    assert first["width"] == round(30 / 1440 * 100, 2)
    assert second["time"] == "09:00"
    [overnight] = yesterday["marks"]
    assert overnight["same_day"] is False
    assert overnight["end"] == "09/12, 01:00"
    assert overnight["position"] + overnight["width"] == 100  # stops at midnight
    assert gov_group["reasons"][0][1] == 2  # two timeouts, one server error

    assert inss_group["ongoing"] is True
    [[current]] = [d["marks"] for d in inss_group["days"]]
    assert current["end"] is None
    assert current["time"] == "11:30"
    assert current["width"] == round(30 / 1440 * 100, 2)  # up to now


def test_outage_section_opens_only_for_a_site_that_is_down_now(client):
    gov, inss = webapp.SITES[0]["url"], webapp.SITES[2]["url"]
    evil = '"><script>alert(1)</script>'
    data = outage_data(
        [
            outage(gov, NOW - timedelta(hours=3), 15, error=evil),
            outage(gov, NOW - timedelta(hours=14), 180),
            outage(inss, NOW - timedelta(minutes=30), None),
        ],
        down={inss},
    )
    html = client(webapp.build_page(data, NOW)).get("/").text
    quedas = html[html.index("Quedas e instabilidade") : html.index("<footer")]
    assert quedas.count('<details class="servico">') == 1  # gov.br: closed
    assert quedas.count('<details class="servico" open>') == 1  # INSS: down now
    text = re.sub(r"<[^>]+>", "", quedas)
    assert "fora do ar agora" in text
    assert "11:30 até agora (30 min)" in text
    assert "09:00–09:15 (15 min)" in text
    assert "22:00 até 09/12, 01:00 (3 h 00 min)" in text
    assert "Nenhuma queda confirmada" not in html
    assert evil not in html
    assert "<script>" not in html


# The IBGE API, night of 10-11 Dec 2026, one check every 5 minutes from 22:33
# Brasília, as recorded by the live checker (X = HTTP 520, T = timeout), plus
# six calm checks after the data ends, to see the page settle.
IBGE_NIGHT = (
    ".........XXXX..XXX..X.X.....X.XXXX.X.T.......X.XXX.XXX..X.XX"
    "XX.XX...XX.XX.XX..XX.X..X....X.X.X...XXXXXX.XX.X.XX........."
    "......"
)
NIGHT_START = datetime(2026, 12, 11, 1, 33, tzinfo=UTC)  # 22:33 Brasília


def replay(marks, upto, url=None, start=NIGHT_START):
    """The page's data right after check number `upto`, as the database has it."""
    url = url or webapp.SITES[4]["url"]
    checks = [(start + i * FIVE, m) for i, m in enumerate(marks[: upto + 1])]
    streaks, run = [], []
    for at, mark in checks + [(None, ".")]:  # the sentinel closes a last streak
        if mark != ".":
            run.append((at, mark))
        elif run:
            status, error = (520, None) if run[0][1] == "X" else (None, "ReadTimeout")
            streaks.append(
                (url, run[0][0], run[-1][0], len(run), error, status, at, [])
            )
            run = []
    at, mark = checks[-1]
    latest = (url, mark == ".", 200 if mark == "." else 520, 70, None, at)
    data = {"latest": [latest], "uptime": [], "daily": [], "incidents": streaks}
    return webapp.build_page(data | {"gaps": []}, at + timedelta(minutes=1))


def test_the_ibge_night_is_one_unstable_period_not_27_events():
    page = replay(IBGE_NIGHT, len(IBGE_NIGHT) - 1)
    [period] = page["unstable"]
    assert period["started_at"] == NIGHT_START + 9 * FIVE  # 23:18
    assert period["recovered_at"] == NIGHT_START + 111 * FIVE  # 07:48
    assert period["duration"] == "8 h 30 min"
    assert (period["failed_checks"], period["checks"], period["rate"]) == (54, 102, 53)
    assert period["streaks"] == 27
    # On the page: one row, no separate outages or one-off failures.
    [group] = page["incidents_by_site"]
    assert (group["unstable"], group["outages"]) == (1, 0)
    assert group["unstable_for"] == "8 h 30 min"
    assert page["isolated_by_site"] == []
    # /api/incidents keeps every streak.
    assert len(page["incidents"]) + len(page["isolated"]) == 27
    assert page["summary"]["state"] == "up"  # 60 calm minutes after 07:48


def test_replaying_the_ibge_night_the_headline_stops_flapping():
    states = [replay(IBGE_NIGHT, i)["summary"]["state"] for i in range(len(IBGE_NIGHT))]
    changes = [(i, s) for i, s in enumerate(states) if i and s != states[i - 1]]
    # Before: 68 changes. Now the first two outages still look like outages,
    # the third failure (00:13) makes it "instável", and that holds until 08:48.
    assert [state for _, state in changes] == [
        "slow",  # 23:18 one failure: "pode estar fora do ar"
        "down",  # 23:23 confirmed outage
        "up",  # 23:38
        "slow",  # 23:48
        "down",  # 23:53
        "up",  # 00:03
        "unstable",  # 00:13 third failure in under an hour
        "up",  # 08:48, after 60 minutes without a failure
    ]
    at = [NIGHT_START + i * FIVE for i, _ in changes]
    assert at[-2] == datetime(2026, 12, 11, 3, 13, tzinfo=UTC)  # 00:13 Brasília
    assert at[-1] == datetime(2026, 12, 11, 11, 48, tzinfo=UTC)  # 08:48 Brasília


def test_unstable_headline_says_how_often_it_failed():
    summary = replay(IBGE_NIGHT, 60)["summary"]  # 03:33
    assert summary["state"] == "unstable"
    assert summary["headline"] == "IBGE, API de localidades está instável."
    assert "desde 10/12 às 23:18" in summary["detail"]
    assert "60 minutos sem falhas" in summary["detail"]


def test_an_unstable_site_that_stays_down_for_an_hour_is_down():
    marks = "X.X." + "X" * 11  # third failure, now 11 in a row: 55 minutes
    assert replay(marks, len(marks) - 1)["summary"]["state"] == "unstable"
    marks += "X"  # 12 failures in a row: a full hour
    assert replay(marks, len(marks) - 1)["summary"]["state"] == "down"


def test_two_close_outages_are_still_two_outages():
    marks = "XX..XX" + "." * 20
    page = replay(marks, len(marks) - 1)
    assert page["unstable"] == []
    [group] = page["incidents_by_site"]
    assert group["outages"] == 2


def test_unstable_period_on_the_page(client):
    html = client(replay(IBGE_NIGHT, 60)).get("/").text  # 03:33, still unstable
    assert "Instável" in html
    assert "está instável" in html
    quedas = html[html.index("Quedas e instabilidade") : html.index("<footer")]
    text = re.sub(r"<[^>]+>", "", quedas)
    assert '<details class="servico" open>' in quedas
    assert "1 período instável" in text
    assert "instável agora" in text
    assert "23:18 até agora" in text
    assert "falhou 13 vezes; 52% das verificações falharam" in text
    assert "Falhas isoladas" not in html  # absorbed into the period


# Two places taking turns. Marks: "." answered, "X" failed; position i is
# checked at START + i * 5 min, by the server on even i and by Lambda on odd i.
EC2, LAMBDA = "ec2-sa-east-1", "lambda-sa-east-1"
START = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


def two_places(marks, places=(EC2, LAMBDA), last_seen=None):
    url = webapp.SITES[0]["url"]
    checks = [
        (START + i * FIVE, m, places[i % len(places)]) for i, m in enumerate(marks)
    ]
    streaks, run = [], []
    for at, mark, place in checks + [(None, ".", None)]:
        if mark == "X":
            run.append((at, place))
        elif run:
            seen = sorted({p for _, p in run})
            streaks.append(
                (url, run[0][0], run[-1][0], len(run), "ReadTimeout: x", None, at, seen)
            )
            run = []
    at, mark, _ = checks[-1]
    locations = []
    for place in places:
        times = [a for a, _, p in checks if p == place]
        locations.append((place, times[0], (last_seen or {}).get(place, times[-1])))
    data = {
        "latest": [(url, mark == ".", 200 if mark == "." else None, 70, None, at)],
        "uptime": [],
        "daily": [],
        "incidents": streaks,
        "gaps": [],
        "locations": locations,
    }
    return webapp.build_page(data, at + timedelta(minutes=1))


def test_failing_from_one_place_only_is_not_unstable():
    """The server fails the site every round; Lambda sees it answer in between.

    The latest check is the server's failure: without the rule, the headline
    would say "pode estar fora do ar" every other round.
    """
    page = two_places("X." * 6 + "X")
    assert page["unstable"] == []
    [s] = page["sites"]
    assert s["state"] == "up"
    assert s["one_place"] == "servidor (AWS EC2, São Paulo)"
    assert s["reason"] is None
    assert page["summary"]["headline"] == "Tudo no ar."
    assert len(page["isolated"]) == 7  # still listed, not hidden


def test_the_headline_stops_flipping_once_the_pattern_is_clear():
    states = [two_places("X." * 6 + "X"[: i % 2])["summary"]["state"] for i in range(2)]
    assert states == ["up", "up"]


def test_failures_seen_from_both_places_are_still_unstable():
    page = two_places("X..X" + "X.." * 3)  # server, then Lambda, then server...
    assert len(page["unstable"]) == 1


def test_with_one_place_running_the_old_rule_applies():
    page = two_places("X." * 6, places=(EC2,))
    assert len(page["unstable"]) == 1


def test_a_failure_confirmed_from_the_other_place_is_an_outage():
    page = two_places("X." * 4 + "XX")
    [s] = page["sites"]
    assert s["state"] != "up"
    assert s["confirmed"]


def test_a_place_that_stopped_is_announced():
    marks = "." * 12
    stale = {LAMBDA: START + 3 * FIVE}  # Lambda's last check: 45 minutes ago
    page = two_places(marks, last_seen=stale)
    assert page["monitor"]["checking"] == ["servidor (AWS EC2, São Paulo)"]
    [stopped] = page["monitor"]["stopped"]
    assert stopped["name"] == "AWS Lambda (São Paulo)"


def test_maybe_down_says_when_the_next_check_comes():
    sites = [site("a", "down", confirmed=False)]
    both = {"checking": ["x", "y"], "stopped": []}
    one = {"checking": ["x"], "stopped": [{"name": "y", "since": NOW}]}
    assert (
        "do outro ponto, em até 5 minutos"
        in webapp.summarize(sites, NOW, both)["detail"]
    )
    assert "em até 10 minutos" in webapp.summarize(sites, NOW, one)["detail"]
    assert "em até 5 minutos" in webapp.summarize(sites, NOW)["detail"]


def test_our_failed_rounds_become_periods_per_place():
    rows = [
        (EC2, START, 5),
        (EC2, START + 2 * FIVE, 5),  # the server's next round: same period
        (EC2, START + 4 * FIVE, 5),
        (LAMBDA, START + FIVE, 5),
        (EC2, START + 20 * FIVE, 5),  # much later: a new period
    ]
    newest, *rest = webapp.our_failure_periods(rows)
    assert (newest["place"], newest["rounds"]) == ("servidor (AWS EC2, São Paulo)", 1)
    server = [p for p in rest if p["loc"] == EC2]
    assert [(p["rounds"], p["duration"]) for p in server] == [(3, "25 min")]
    assert [p["place"] for p in webapp.our_failure_periods([(None, START, 5)])] == [
        "monitor"
    ]


def test_the_page_explains_two_places(client):
    data = page([site("a", "up", one_place="AWS Lambda (São Paulo)", ok=False)])
    data["monitor"] = {
        "checking": ["servidor (AWS EC2, São Paulo)"],
        "stopped": [{"name": "AWS Lambda (São Paulo)", "since": NOW}],
    }
    data["our_failures"] = webapp.our_failure_periods([(EC2, NOW, 5)])
    html = client(data).get("/").text
    assert "O AWS Lambda (São Paulo) parou de verificar às 09/12 às 12:00" in html
    assert "só nas verificações feitas pelo AWS Lambda (São Paulo)" in html
    assert "nenhum site respondeu ao servidor (AWS EC2, São Paulo)" in html
    assert "Falhas do nosso monitor" in html
    assert "Verificamos de dois pontos" in html
    assert "Verificamos de dois pontos" not in client(page()).get("/").text
