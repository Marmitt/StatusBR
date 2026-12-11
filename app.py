import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.templating import Jinja2Templates

from checker import INTERVAL_SECONDS
from db import connect
from probe import TIMEOUT_SECONDS
from sites import NAMES, SITES

load_dotenv()

# No /docs, /redoc or /openapi.json: nothing to advertise on a public page.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

BRASILIA = ZoneInfo("America/Sao_Paulo")
SLOW_MS = 2000  # above this, a site that answers is shown as "slow"
STALE_AFTER = timedelta(minutes=15)  # 3 missed runs: the monitor itself is stopped
GAP_AFTER = timedelta(minutes=15)  # same rule for past periods without data
DAYS = 90  # daily bars
INCIDENT_DAYS = 30  # outage list
CONFIRM_FAILURES = 2  # one failed check could be our own network; two is an outage
# Flapping: a site that keeps failing and coming back is neither up nor down.
# FLAP_FAILURES or more failures (outages or one-off failures), each starting
# less than FLAP_CALM after the previous one recovered, are one "unstable"
# period. It ends only after FLAP_CALM with no failure at all (hysteresis), so
# the page does not swing between green and red. Chosen from the IBGE night of
# 10-11 Dec 2026: its longest calm stretch was 35 minutes, so 30 would have
# split one problem in two.
FLAP_FAILURES = 3
FLAP_CALM = timedelta(minutes=60)
CHECK_EVERY = timedelta(seconds=INTERVAL_SECONDS)
CACHE_SECONDS = 30  # many visitors, at most one set of queries every 30 s
# Safety cap on failure streaks per page load: far above a normal month.
# Confirmed outages are sorted first, so a flood of one-off failures can
# never push a real outage off the list.
INCIDENT_LIMIT = 1000

LATEST = """
    SELECT DISTINCT ON (url) url, ok, status_code, response_ms, error, checked_at
    FROM checks
    ORDER BY url, checked_at DESC
"""

UPTIME = """
    SELECT url,
           count(*) FILTER (WHERE checked_at > now() - interval '24 hours'),
           count(*) FILTER (WHERE ok AND checked_at > now() - interval '24 hours'),
           count(*),
           count(*) FILTER (WHERE ok)
    FROM checks
    WHERE checked_at > now() - interval '30 days'
    GROUP BY url
"""

DAILY = """
    SELECT url,
           (checked_at AT TIME ZONE 'America/Sao_Paulo')::date AS day,
           count(*),
           count(*) FILTER (WHERE ok)
    FROM checks
    WHERE checked_at > now() - make_interval(days => %(days)s)
    GROUP BY 1, 2
"""

# "Gaps and islands": consecutive failed checks of one site form one outage.
# Subtracting two row numbers gives the same value for every row of a streak.
INCIDENTS = """
    WITH ordered AS (
        SELECT url, ok, checked_at, error, status_code,
               row_number() OVER (PARTITION BY url ORDER BY checked_at)
             - row_number() OVER (PARTITION BY url, ok ORDER BY checked_at) AS streak
        FROM checks
        WHERE checked_at > now() - make_interval(days => %(days)s)
    ),
    failures AS (
        SELECT url,
               min(checked_at) AS started_at,
               max(checked_at) AS last_failed_at,
               count(*) AS failed_checks,
               (array_agg(error ORDER BY checked_at))[1] AS first_error,
               (array_agg(status_code ORDER BY checked_at))[1] AS first_status
        FROM ordered
        WHERE NOT ok
        GROUP BY url, streak
    )
    SELECT f.url, f.started_at, f.last_failed_at, f.failed_checks, f.first_error,
           f.first_status,
           (SELECT min(c.checked_at) FROM checks c
            WHERE c.url = f.url AND c.ok AND c.checked_at > f.last_failed_at)
    FROM failures f
    ORDER BY f.failed_checks >= %(confirm)s DESC, f.started_at DESC
    LIMIT %(limit)s
"""

# Periods where the monitor itself recorded nothing (laptop asleep, crash...).
GAPS = """
    SELECT prev_at, checked_at FROM (
        SELECT checked_at, lag(checked_at) OVER (ORDER BY checked_at) AS prev_at
        FROM checks
        WHERE checked_at > now() - make_interval(days => %(days)s)
    ) t
    WHERE checked_at - prev_at > %(gap)s
    ORDER BY checked_at DESC
    LIMIT 10
"""


def fetch_all(conn):
    """Every query the page needs. Takes a connection so tests can pass theirs."""
    return {
        "latest": conn.execute(LATEST).fetchall(),
        "uptime": conn.execute(UPTIME).fetchall(),
        "daily": conn.execute(DAILY, {"days": DAYS}).fetchall(),
        "incidents": conn.execute(
            INCIDENTS,
            {
                "days": INCIDENT_DAYS,
                "confirm": CONFIRM_FAILURES,
                "limit": INCIDENT_LIMIT,
            },
        ).fetchall(),
        "gaps": conn.execute(
            GAPS, {"days": INCIDENT_DAYS, "gap": GAP_AFTER}
        ).fetchall(),
    }


def state_of(ok, response_ms):
    if not ok:
        return "down"
    return "slow" if response_ms > SLOW_MS else "up"


def percent(up, total):
    return round(100 * up / total, 2) if total else None


def day_state(pct):
    if pct is None:
        return "none"
    if pct == 100:
        return "up"
    return "partial" if pct >= 95 else "down"


def day_bars(counts, today, days=DAYS):
    """One entry per day, oldest first. Days without data are kept, not hidden."""
    bars = []
    for i in range(days - 1, -1, -1):
        day = today - timedelta(days=i)
        total, up = counts.get(day, (0, 0))
        pct = percent(up, total)
        bars.append({"day": day, "pct": pct, "state": day_state(pct)})
    return bars


def format_duration(delta):
    minutes = max(1, round(delta.total_seconds() / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes:02d} min"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h"


def build_page(data, now):
    latest = {r[0]: r for r in data["latest"]}
    uptime = {r[0]: r for r in data["uptime"]}
    daily = {}
    for url, day, total, up in data["daily"]:
        daily.setdefault(url, {})[day] = (total, up)
    today = now.astimezone(BRASILIA).date()

    # Failure streaks: 2+ in a row is a confirmed outage, 1 is an isolated failure.
    outages, isolated, current_streak = [], [], {}
    for url, started, _last, failed, error, status_code, recovered in data["incidents"]:
        latest_ok = latest[url][1] if url in latest else None
        ongoing = recovered is None and latest_ok is False
        if ongoing:
            current_streak[url] = failed
        item = {
            "name": NAMES.get(url, url),
            "url": url,
            "started_at": started,
            "recovered_at": recovered,
            "ongoing": ongoing,
            "duration": format_duration((recovered or now) - started),
            "failed_checks": failed,
            "error": error,
            "status_code": status_code,
            "reason": explain(error, status_code),
        }
        (outages if failed >= CONFIRM_FAILURES else isolated).append(item)

    # Streaks that keep coming back become one unstable period on the page.
    # /api/incidents still lists every streak.
    unstable, absorbed = find_unstable(outages + isolated, now)
    unstable_now = {p["url"]: p for p in unstable if p["ongoing"]}

    # Sites we monitor first, in our order; then any other url found in the data.
    urls = [s["url"] for s in SITES] + [u for u in latest if u not in NAMES]
    sites = []
    for url in urls:
        if url not in latest:
            continue
        _, ok, status_code, response_ms, error, checked_at = latest[url]
        _, total_24h, up_24h, total_30d, up_30d = uptime.get(url, (url, 0, 0, 0, 0))
        state = state_of(ok, response_ms)
        period = unstable_now.get(url)
        # Unstable wins, unless it has now been down for a full FLAP_CALM.
        if period and current_streak.get(url, 0) * CHECK_EVERY < FLAP_CALM:
            state = "unstable"
        sites.append(
            {
                "name": NAMES.get(url, url),
                "url": url,
                "state": state,
                "unstable": period,
                # Down, but only one failed check so far: could be a blip.
                "confirmed": ok or current_streak.get(url, 1) >= CONFIRM_FAILURES,
                "ok": ok,
                "status_code": status_code,
                "response_ms": response_ms,
                "error": error,
                "reason": None if ok else explain(error, status_code),
                "checked_at": checked_at,
                "uptime_24h": percent(up_24h, total_24h),
                "uptime_30d": percent(up_30d, total_30d),
                "days": day_bars(daily.get(url, {}), today),
            }
        )

    gaps = [
        {"from": prev, "to": nxt, "duration": format_duration(nxt - prev)}
        for prev, nxt in data["gaps"]
    ]
    return {
        "sites": sites,
        "summary": summarize(sites, now),
        "incidents": outages,
        "unstable": unstable,
        "incidents_by_site": group_by_site(
            [i for i in outages if id(i) not in absorbed] + unstable, now
        ),
        "isolated": isolated,
        "isolated_by_site": group_by_site(
            [i for i in isolated if id(i) not in absorbed], now
        ),
        "gaps": gaps,
    }


WEEKDAYS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")


def find_unstable(items, now):
    """Join each site's failure streaks into unstable periods (see FLAP_CALM).

    Returns the periods and the ids of the streaks they absorb, which the page
    then stops listing one by one.
    """
    by_url = {}
    for item in sorted(items, key=lambda i: i["started_at"]):
        by_url.setdefault(item["url"], []).append(item)
    periods, absorbed = [], set()
    for streaks in by_url.values():
        clusters = [[streaks[0]]]
        for item in streaks[1:]:
            recovered = clusters[-1][-1]["recovered_at"]
            if recovered is not None and item["started_at"] - recovered < FLAP_CALM:
                clusters[-1].append(item)
            else:
                clusters.append([item])
        for cluster in clusters:
            if len(cluster) >= FLAP_FAILURES:
                periods.append(unstable_period(cluster, now))
                absorbed.update(id(i) for i in cluster)
    return periods, absorbed


def unstable_period(streaks, now):
    first, last = streaks[0], streaks[-1]
    started = first["started_at"]
    recovered = last["recovered_at"]
    over = recovered is not None and now - recovered >= FLAP_CALM
    failed = sum(s["failed_checks"] for s in streaks)
    # One check every 5 minutes, so the time span gives the number of checks.
    if over:
        checks = round((recovered - started) / CHECK_EVERY)
    else:
        checks = int((now - started) / CHECK_EVERY) + 1
    checks = max(checks, failed)
    reasons = Counter(s["reason"] or "motivo desconhecido" for s in streaks)
    return {
        "kind": "instavel",
        "name": first["name"],
        "url": first["url"],
        "started_at": started,
        # While it lasts there is no end yet: the page says "até agora".
        "recovered_at": recovered if over else None,
        "ongoing": not over,
        "duration": format_duration((recovered if over else now) - started),
        "failed_checks": failed,
        "checks": checks,
        "rate": round(100 * failed / checks),
        "streaks": len(streaks),
        "error": last["error"],
        "status_code": last["status_code"],
        "reason": reasons.most_common(1)[0][0],
        "reasons": dict(reasons),
    }


def minute_of_day(at):
    """Where a Brasília time falls on a 0h-24h strip, in percent."""
    return round((at.hour * 60 + at.minute) / 1440 * 100, 2)


def group_by_site(items, now):
    """Outages or isolated failures per site, then per day, so the page stays short.

    Sites keep the order of the list above them; days are newest first; within
    a day, oldest first, like the 24-hour strip they are drawn on. Each item is
    filed under the day it started. Its bar on the strip runs to its end, or to
    midnight if it ended on a later day.
    """
    by_site = {}
    for item in items:
        start = item["started_at"].astimezone(BRASILIA)
        end = (item["recovered_at"] or now).astimezone(BRASILIA)
        same_day = end.date() == start.date()
        group = by_site.setdefault(
            item["url"],
            {
                "name": item["name"],
                "url": item["url"],
                "count": 0,
                "last_at": item["started_at"],
                "outages": 0,
                "down_for": timedelta(0),
                "ongoing": False,  # down right now
                "unstable": 0,
                "unstable_for": timedelta(0),
                "unstable_now": False,
                "days": {},
                "reasons": {},
            },
        )
        group["count"] += 1
        group["last_at"] = max(group["last_at"], item["started_at"])
        kind = item.get("kind", "queda")
        if kind == "instavel":
            group["unstable"] += 1
            group["unstable_for"] += end - start
            group["unstable_now"] = group["unstable_now"] or item["ongoing"]
        else:
            group["outages"] += 1
            group["down_for"] += end - start
            group["ongoing"] = group["ongoing"] or item["ongoing"]
        position = minute_of_day(start)
        group["days"].setdefault(start.date(), []).append(
            {
                "time": start.strftime("%H:%M"),
                # None while it is still down or when the data stops first.
                "end": None
                if item["recovered_at"] is None
                else end.strftime("%H:%M" if same_day else "%d/%m, %H:%M"),
                "same_day": same_day,
                "iso": item["started_at"].isoformat(),
                "position": position,
                "width": round((minute_of_day(end) if same_day else 100) - position, 2),
                "duration": item["duration"],
                "reason": item["reason"],
                "error": item["error"],
                "ongoing": item["ongoing"],
                "kind": kind,
                "failed": item["failed_checks"],
                "rate": item.get("rate"),
                "streaks": item.get("streaks"),
            }
        )
        reasons = item.get("reasons") or {item["reason"] or "motivo desconhecido": 1}
        for reason, n in reasons.items():
            group["reasons"][reason] = group["reasons"].get(reason, 0) + n

    order = {s["url"]: i for i, s in enumerate(SITES)}
    groups = sorted(by_site.values(), key=lambda g: order.get(g["url"], len(order)))
    for group in groups:
        group["down_for"] = format_duration(group["down_for"])
        group["unstable_for"] = format_duration(group["unstable_for"])
        group["days"] = [
            {
                "label": f"{WEEKDAYS[day.weekday()]}, {day:%d/%m}",
                "marks": sorted(marks, key=lambda f: f["time"]),
            }
            for day, marks in sorted(group["days"].items(), reverse=True)
        ]
        group["reasons"] = sorted(group["reasons"].items(), key=lambda r: -r[1])
    return groups


# Codes that Cloudflare writes itself when it sits in front of a site: they are
# about the site's own server behind it, not an error that server reported.
# https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/
VIA_CLOUDFLARE = "a Cloudflare, a rede na frente do site,"
CLOUDFLARE_CODES = {
    520: "o servidor do site deu uma resposta vazia ou inválida à Cloudflare, "
    "a rede na frente dele",
    521: "o servidor do site recusou a conexão da Cloudflare, a rede na frente dele",
    522: f"{VIA_CLOUDFLARE} não conseguiu se conectar ao servidor dele a tempo",
    523: f"{VIA_CLOUDFLARE} não encontrou caminho até o servidor dele",
    524: "o servidor do site não respondeu a tempo à Cloudflare, a rede na frente dele",
    525: f"a conexão segura entre {VIA_CLOUDFLARE} e o servidor dele falhou",
    526: "o certificado do servidor do site foi recusado pela Cloudflare, "
    "a rede na frente dele",
    527: f"{VIA_CLOUDFLARE} não conseguiu falar com o servidor dele",
    530: f"{VIA_CLOUDFLARE} não conseguiu falar com o servidor dele",
}


def explain(error, status_code):
    """Turn a technical error into words a citizen understands."""
    if status_code is not None:
        if status_code in CLOUDFLARE_CODES:
            return f"{CLOUDFLARE_CODES[status_code]} (código {status_code})"
        if status_code >= 500:
            return (
                f"o servidor do site respondeu com erro interno (código {status_code})"
            )
        if status_code in (401, 403):
            return f"o site recusou o acesso (código {status_code})"
        if status_code == 404:
            return "o endereço não foi encontrado no site (código 404)"
        if status_code == 429:
            return "o site pediu para diminuir o ritmo de acessos (código 429)"
        if status_code >= 400:
            return f"o site recusou o pedido (código {status_code})"
    if not error:
        return None
    kind, _, detail = error.partition(":")
    detail = detail.lower()
    seconds = TIMEOUT_SECONDS
    if kind == "ConnectTimeout":
        return f"o site não aceitou a conexão em {seconds} segundos"
    if kind in ("ReadTimeout", "WriteTimeout", "PoolTimeout"):
        return f"o site aceitou a conexão, mas não respondeu em {seconds} segundos"
    if "certificate" in detail or "ssl" in detail:
        return "o certificado de segurança (HTTPS) do site é inválido"
    if kind == "ConnectError" and any(
        w in detail for w in ("name", "resolve", "not known", "nodename")
    ):
        return "o endereço do site não foi encontrado (falha de DNS)"
    if kind == "ConnectError":
        return "o site recusou a conexão"
    if kind in ("RemoteProtocolError", "ReadError"):
        return "o site fechou a conexão no meio da resposta"
    if kind == "TooManyRedirects":
        return "o site ficou redirecionando sem parar"
    return "o site falhou por um motivo técnico"


def summarize(sites, now):
    """One sentence that answers 'is it just me?', and says so when we don't know."""
    if not sites:
        return {"state": "none", "headline": "Ainda sem verificações."}
    last = max(s["checked_at"] for s in sites)
    if now - last > STALE_AFTER:
        return {
            "state": "stale",
            "headline": "Monitor parado.",
            "detail": f"A última verificação foi em {local_time(last)}. "
            "O estado abaixo pode estar desatualizado.",
        }
    down = [s for s in sites if s["state"] == "down" and s["confirmed"]]
    maybe = [s for s in sites if s["state"] == "down" and not s["confirmed"]]
    unstable = [s for s in sites if s["state"] == "unstable"]
    slow = [s for s in sites if s["state"] == "slow"]
    if down:
        headline = (
            f"{down[0]['name']} está fora do ar."
            if len(down) == 1
            else f"{len(down)} de {len(sites)} serviços estão fora do ar."
        )
        return {"state": "down", "headline": headline}
    if unstable:
        calm = f"{FLAP_CALM.seconds // 60} minutos"
        if len(unstable) == 1:
            period = unstable[0]["unstable"]
            return {
                "state": "unstable",
                "headline": f"{unstable[0]['name']} está instável.",
                "detail": f"Falhou em {period['rate']}% das verificações desde "
                f"{local_time(period['started_at'])}. Só dizemos que voltou ao "
                f"normal depois de {calm} sem falhas.",
            }
        return {
            "state": "unstable",
            "headline": f"{len(unstable)} de {len(sites)} serviços estão instáveis.",
            "detail": "Eles falham e voltam várias vezes. Só dizemos que voltaram "
            f"ao normal depois de {calm} sem falhas.",
        }
    if maybe:
        names = " e ".join(s["name"] for s in maybe[:2])
        return {
            "state": "slow",
            "headline": f"{names} pode estar fora do ar.",
            "detail": "Uma verificação falhou. Confirmamos na próxima, "
            "em até 5 minutos.",
        }
    if slow:
        headline = (
            f"{slow[0]['name']} está lento."
            if len(slow) == 1
            else f"{len(slow)} de {len(sites)} serviços estão lentos."
        )
        return {"state": "slow", "headline": headline}
    return {"state": "up", "headline": "Tudo no ar."}


def load():
    with connect("WEB_USER", "WEB_PASSWORD") as conn:
        data = fetch_all(conn)
    return build_page(data, datetime.now(UTC))


_cache = {"at": None, "value": None}
_cache_lock = threading.Lock()


def page_data():
    # The lock also means a burst of visitors triggers one database load, not many.
    with _cache_lock:
        fresh = _cache["at"] and time.monotonic() - _cache["at"] < CACHE_SECONDS
        if not fresh:
            _cache["value"] = load()
            _cache["at"] = time.monotonic()
        return _cache["value"]


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def local_time(dt):
    return dt.astimezone(BRASILIA).strftime("%d/%m às %H:%M")


def pt_seconds(ms):
    return f"{ms / 1000:.2f}".replace(".", ",") + " s"


def pt_percent(value):
    if value is None:
        return "sem dados"
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",") + "%"


templates.env.filters["local_time"] = local_time
templates.env.filters["pt_percent"] = pt_percent
templates.env.filters["pt_seconds"] = pt_seconds


@app.get("/")
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", page_data())


@app.get("/api/status")
def api_status():
    # Returning plain data lets FastAPI convert dates to JSON.
    return page_data()["sites"]


@app.get("/api/incidents")
def api_incidents():
    data = page_data()
    return {k: data[k] for k in ("incidents", "unstable", "isolated", "gaps")}


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
