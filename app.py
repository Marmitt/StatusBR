from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.templating import Jinja2Templates

from db import connect
from sites import NAMES, SITES

load_dotenv()

# No /docs, /redoc or /openapi.json: nothing to advertise on a public page.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

BRASILIA = ZoneInfo("America/Sao_Paulo")
SLOW_MS = 2000  # above this, a site that answers is shown as "slow"
HISTORY = 36  # last 36 checks = 3 hours at one check every 5 minutes

LATEST = """
    SELECT DISTINCT ON (url) url, ok, status_code, response_ms, error, checked_at
    FROM checks
    ORDER BY url, checked_at DESC
"""

LAST_24H = """
    SELECT url,
           count(*)                     AS total,
           count(*) FILTER (WHERE ok)   AS up,
           round(avg(response_ms))::int AS avg_ms
    FROM checks
    WHERE checked_at > now() - interval '24 hours'
    GROUP BY url
"""

RECENT = """
    SELECT url, ok, response_ms FROM (
        SELECT url, ok, response_ms, checked_at,
               row_number() OVER (PARTITION BY url ORDER BY checked_at DESC) AS rn
        FROM checks
    ) t
    WHERE rn <= %s
    ORDER BY url, checked_at
"""


def state_of(ok, response_ms):
    if not ok:
        return "down"
    return "slow" if response_ms > SLOW_MS else "up"


def load_status():
    with connect("WEB_USER", "WEB_PASSWORD") as conn:
        latest = {r[0]: r for r in conn.execute(LATEST).fetchall()}
        stats = {r[0]: r for r in conn.execute(LAST_24H).fetchall()}
        recent = conn.execute(RECENT, (HISTORY,)).fetchall()

    history = {}
    for url, ok, response_ms in recent:
        history.setdefault(url, []).append(state_of(ok, response_ms))

    # Sites we monitor first, in our order; then any other url found in the data.
    urls = [s["url"] for s in SITES] + [u for u in latest if u not in NAMES]
    sites = []
    for url in urls:
        if url not in latest:
            continue
        _, ok, status_code, response_ms, error, checked_at = latest[url]
        _, total, up, avg_ms = stats.get(url, (url, 0, 0, None))
        sites.append(
            {
                "name": NAMES.get(url, url),
                "url": url,
                "state": state_of(ok, response_ms),
                "ok": ok,
                "status_code": status_code,
                "response_ms": response_ms,
                "error": error,
                "checked_at": checked_at,
                "uptime_24h": round(100 * up / total, 1) if total else None,
                "avg_ms_24h": avg_ms,
                "history": history.get(url, []),
            }
        )
    return sites


def summarize(sites):
    """One sentence that answers 'is it just me?'."""
    if not sites:
        return {"state": "none", "headline": "Ainda sem verificações."}
    down = [s for s in sites if s["state"] == "down"]
    slow = [s for s in sites if s["state"] == "slow"]
    if down:
        n = len(down)
        headline = (
            f"{down[0]['name']} está fora do ar."
            if n == 1
            else f"{n} de {len(sites)} serviços estão fora do ar."
        )
        return {"state": "down", "headline": headline}
    if slow:
        n = len(slow)
        headline = (
            f"{slow[0]['name']} está lento."
            if n == 1
            else f"{n} de {len(sites)} serviços estão lentos."
        )
        return {"state": "slow", "headline": headline}
    return {"state": "up", "headline": "Tudo no ar."}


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


templates.env.filters["local_time"] = local_time


@app.get("/")
def index(request: Request):
    sites = load_status()
    updated = max((s["checked_at"] for s in sites), default=None)
    return templates.TemplateResponse(
        request,
        "index.html",
        {"sites": sites, "summary": summarize(sites), "updated": updated},
    )


@app.get("/api/status")
def api_status():
    # Returning the list lets FastAPI convert datetimes to JSON.
    return load_status()


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
