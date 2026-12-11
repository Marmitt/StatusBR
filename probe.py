"""One check of one site, and nothing else.

Shared by the checker on the server and the Lambda checker, so both locations
ask the same way and name errors the same way. No database code here: the
Lambda package carries only this, sites.py and httpx.
"""

import re
import time
from datetime import UTC, datetime

import httpx

TIMEOUT_SECONDS = 10
HEADERS = {
    "User-Agent": "StatusBR/0.1 (public uptime monitor; github.com/Marmitt/StatusBR)"
}

# Delivery networks (CDNs) say which of their data centers answered. Kept so a
# report can say where an error was seen. The values come from the remote site,
# so only a short, plain code that matches exactly is kept.
EDGE_HEADERS = (
    # cf-ray: a684a18979efb7f1-GRU (the data center is after the last dash)
    ("cf-ray", "Cloudflare", re.compile(r"^[0-9a-f]{8,32}-([A-Z]{3})$")),
    # x-amz-cf-pop: GRU1-P8
    (
        "x-amz-cf-pop",
        "CloudFront",
        re.compile(r"^([A-Z]{3}[0-9]{1,3}(?:-[A-Z0-9]{1,4})?)$"),
    ),
)


def edge_of(headers):
    """'Cloudflare GRU', 'CloudFront GRU1-P8', or None."""
    for name, network, pattern in EDGE_HEADERS:
        match = pattern.match(headers.get(name, "").strip())
        if match:
            return f"{network} {match.group(1)}"
    return None


def check(url):
    checked_at = datetime.now(UTC)  # when we asked, not when we saved
    start = time.perf_counter()
    try:
        response = httpx.get(
            url, timeout=TIMEOUT_SECONDS, follow_redirects=True, headers=HEADERS
        )
        ms = round((time.perf_counter() - start) * 1000)
        return {
            "url": url,
            "checked_at": checked_at,
            "ok": response.status_code < 400,
            "status_code": response.status_code,
            "ms": ms,
            "error": None,
            "edge": edge_of(response.headers),
        }
    except httpx.HTTPError as e:
        ms = round((time.perf_counter() - start) * 1000)
        return {
            "url": url,
            "checked_at": checked_at,
            "ok": False,
            "status_code": None,
            "ms": ms,
            "error": f"{type(e).__name__}: {e}",
            "edge": None,
        }
