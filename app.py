from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.templating import Jinja2Templates

from db import connect

load_dotenv()

# No /docs, /redoc or /openapi.json: nothing to advertise on a public page.
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

LATEST = """
    SELECT DISTINCT ON (url) url, ok, status_code, response_ms, error, checked_at
    FROM checks
    ORDER BY url, checked_at DESC
"""

LAST_24H = """
    SELECT url,
           count(*)                       AS total,
           count(*) FILTER (WHERE ok)     AS up,
           round(avg(response_ms))::int   AS avg_ms
    FROM checks
    WHERE checked_at > now() - interval '24 hours'
    GROUP BY url
"""


def load_status():
    with connect("WEB_USER", "WEB_PASSWORD") as conn:
        latest = conn.execute(LATEST).fetchall()
        stats = {r[0]: r for r in conn.execute(LAST_24H).fetchall()}
    sites = []
    for url, ok, status_code, response_ms, error, checked_at in latest:
        _, total, up, avg_ms = stats.get(url, (url, 0, 0, None))
        sites.append(
            {
                "url": url,
                "ok": ok,
                "status_code": status_code,
                "response_ms": response_ms,
                "error": error,
                "checked_at": checked_at,
                "uptime_24h": round(100 * up / total, 1) if total else None,
                "avg_ms_24h": avg_ms,
            }
        )
    return sites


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


@app.get("/")
def index(request: Request):
    return templates.TemplateResponse(
        request, "index.html", {"sites": load_status()}
    )


@app.get("/api/status")
def api_status():
    # Returning the list lets FastAPI convert datetimes to JSON.
    return load_status()


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
