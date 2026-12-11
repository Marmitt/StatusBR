import logging
import os
import re
import signal
import threading
import time
from datetime import UTC, datetime

from dotenv import load_dotenv

from db import connect
from probe import check
from sites import SITES

# Politeness rule: never check a site more often than every 5 minutes.
INTERVAL_SECONDS = 300

INSERT = """
    INSERT INTO checks (url, checked_at, ok, status_code, response_ms, error, edge,
                        location, round_failed)
    VALUES (%(url)s, %(checked_at)s, %(ok)s, %(status_code)s, %(ms)s, %(error)s,
            %(edge)s, %(location)s, %(round_failed)s)
"""

# A round in which every site failed is our checker's problem (no internet,
# DNS), not every site going down at the same moment: the other sites are the
# control group. With fewer sites, "all failed" proves little.
OUR_ROUND_MIN_SITES = 3


def mark_round(results):
    """Adds round_failed to each result of ONE round (one run, one message)."""
    failed = len(results) >= OUR_ROUND_MIN_SITES and not any(r["ok"] for r in results)
    return [r | {"round_failed": failed} for r in results]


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


def save(results):
    # One transaction: either every result of this run is saved, or none.
    with connect("CHECKER_USER", "CHECKER_PASSWORD") as conn:
        conn.cursor().executemany(INSERT, results)


def run_once(location):
    results = mark_round([check(s["url"]) | {"location": location} for s in SITES])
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
