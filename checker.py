import logging
import os
import re
import signal
import threading
import time
from datetime import UTC, datetime

import httpx
from dotenv import load_dotenv

from db import connect
from sites import SITES

TIMEOUT_SECONDS = 10
# Politeness rule: never check a site more often than every 5 minutes.
INTERVAL_SECONDS = 300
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

INSERT = """
    INSERT INTO checks (url, checked_at, ok, status_code, response_ms, error, edge,
                        location)
    VALUES (%(url)s, %(checked_at)s, %(ok)s, %(status_code)s, %(ms)s, %(error)s,
            %(edge)s, %(location)s)
"""

# Where this checker runs, saved with every result: with two checkers, a site
# that fails from one place only points at that place, not at the site.
# Short lowercase codes, the same rule as the database's CHECK.
LOCATION_PATTERN = re.compile(r"^[a-z0-9-]{1,40}$")


def location_from_env():
    """CHECK_LOCATION, e.g. 'ec2-sa-east-1'. Refuses to start without it.

    A checker that does not know where it runs would save results nobody can
    place, so it stops here instead of guessing.
    """
    value = os.environ.get("CHECK_LOCATION", "")
    if not LOCATION_PATTERN.match(value):
        raise SystemExit(f"CHECK_LOCATION must match {LOCATION_PATTERN.pattern}")
    return value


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


def save(results):
    # One transaction: either every result of this run is saved, or none.
    with connect("CHECKER_USER", "CHECKER_PASSWORD") as conn:
        conn.cursor().executemany(INSERT, results)


def run_once(location):
    results = [check(site["url"]) | {"location": location} for site in SITES]
    save(results)
    down = [r["url"] for r in results if not r["ok"]]
    log.info(
        "saved %d results, %d down%s",
        len(results),
        len(down),
        f": {down}" if down else "",
    )


def seconds_until_next(last_checked_at, now):
    """How long to wait so two checks are never closer than the interval.

    Matters after a restart: without it, a crash loop would hit the sites
    again and again.
    """
    if last_checked_at is None:
        return 0
    elapsed = (now - last_checked_at).total_seconds()
    return max(0, INTERVAL_SECONDS - elapsed)


def last_check_time():
    with connect("CHECKER_USER", "CHECKER_PASSWORD") as conn:
        return conn.execute("SELECT max(checked_at) FROM checks").fetchone()[0]


def loop(location):
    stop = threading.Event()
    # `docker compose stop` sends SIGTERM: finish quickly instead of being killed.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    wait = seconds_until_next(last_check_time(), datetime.now(UTC))
    if wait:
        log.info("last check was recent, waiting %.0f s before the first run", wait)
    while not stop.wait(wait):
        started = time.monotonic()
        try:
            run_once(location)
        except Exception:
            # A database hiccup must not stop the monitor.
            log.exception("run failed, will try again next interval")
        wait = max(0, INTERVAL_SECONDS - (time.monotonic() - started))
    log.info("stopped")


log = logging.getLogger("checker")
logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise

if __name__ == "__main__":
    import sys

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    location = location_from_env()
    if "--loop" in sys.argv:
        loop(location)
    else:
        run_once(location)
