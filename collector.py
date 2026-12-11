"""Saves the Lambda checker's results on the server.

The Lambda (lambda_handler.py) sends one SQS message per round. This process
waits on the queue (long polling), checks each message strictly, saves its rows
as the checker role (INSERT only) and only then deletes the message:

- saving fails (database down): the message is not deleted, so SQS shows it
  again after its visibility timeout and we try again;
- the message is malformed: it is refused and left alone. After a few tries
  SQS moves it to a dead-letter queue, where it waits for a human (and an
  alarm) instead of being lost or retried forever;
- the same message arrives twice (SQS promises "at least once"): the unique
  index from migration 003 makes the second save a no-op.

Which location the rows came from is our own setting (QUEUE_LOCATION), one per
queue, never something the message says.
"""

import json
import logging
import os
import re
import signal
import threading
from datetime import UTC, datetime, timedelta

from dotenv import load_dotenv

from checker import INSERT, LOCATION_PATTERN, mark_round
from db import connect
from sites import NAMES

# Long polling: one request waits up to 20 s for a message, so a result is
# saved within a second of arriving, at about 3 requests a minute (~130k a
# month, inside SQS's free 1M).
WAIT_SECONDS = 20
RETRY_SECONDS = 30  # after an error (AWS or database), wait before asking again
MAX_BODY = 64 * 1024  # one round is about 2 KB
# Older than the queue keeps messages (4 days), or from the future: not real.
MAX_AGE = timedelta(days=4, hours=1)
MAX_AHEAD = timedelta(minutes=2)  # small clock differences are normal
MAX_ERROR = 500  # characters of error text kept
# What probe.edge_of() can produce, and nothing else.
EDGE = re.compile(
    r"^(Cloudflare [A-Z]{3}|CloudFront [A-Z]{3}[0-9]{1,3}(-[A-Z0-9]{1,4})?)$"
)
FIELDS = {"url", "checked_at", "ok", "status_code", "ms", "error", "edge"}

INSERT_ONCE = INSERT.rstrip() + "\n    ON CONFLICT DO NOTHING\n"


class BadMessage(ValueError):
    """A message we refuse to save."""


def parse(body, location, now):
    """The rows of one message, or BadMessage. Every field is checked."""
    if len(body) > MAX_BODY:
        raise BadMessage(f"too large ({len(body)} characters)")
    try:
        data = json.loads(body)
    except ValueError:
        raise BadMessage("not JSON") from None
    if not isinstance(data, dict) or set(data) != {"v", "results"} or data["v"] != 1:
        raise BadMessage("not a version 1 round")
    results = data["results"]
    if not isinstance(results, list) or not 1 <= len(results) <= len(NAMES):
        raise BadMessage(f"results must list 1 to {len(NAMES)} sites")
    rows = [parse_result(r, location, now) for r in results]
    if len({r["url"] for r in rows}) != len(rows):
        raise BadMessage("a site appears twice")
    # One message is one round, so this place's round is known exactly.
    return mark_round(rows)


def parse_result(r, location, now):
    if not isinstance(r, dict) or set(r) != FIELDS:
        raise BadMessage("unexpected fields in a result")
    url = r["url"]
    if url not in NAMES:  # only the sites we monitor; no new ones from outside
        raise BadMessage("not one of our sites")
    try:
        checked_at = datetime.fromisoformat(r["checked_at"])
    except (TypeError, ValueError):
        raise BadMessage("checked_at is not an ISO 8601 time") from None
    if checked_at.utcoffset() is None:
        raise BadMessage("checked_at has no time zone")
    if not now - MAX_AGE <= checked_at <= now + MAX_AHEAD:
        raise BadMessage("checked_at is too old or in the future")
    ok, status, ms, error, edge = (
        r["ok"], r["status_code"], r["ms"], r["error"], r["edge"]
    )  # fmt: skip
    # type(...) is, not isinstance: in Python True is also an int.
    if type(ok) is not bool:
        raise BadMessage("ok must be true or false")
    if status is not None and (type(status) is not int or not 100 <= status <= 599):
        raise BadMessage("status_code must be empty or 100-599")
    if ok != (status is not None and status < 400):
        raise BadMessage("ok does not match status_code")  # probe.check's rule
    if type(ms) is not int or not 0 <= ms <= 600_000:
        raise BadMessage("ms must be 0-600000")
    if error is not None and not isinstance(error, str):
        raise BadMessage("error must be text")
    if edge is not None and not (isinstance(edge, str) and EDGE.match(edge)):
        raise BadMessage("edge is not a data center code")
    return {
        "url": url,
        "checked_at": checked_at,
        "ok": ok,
        "status_code": status,
        "ms": ms,
        "error": error[:MAX_ERROR] if error else error,
        "edge": edge,
        "location": location,
    }


def save(rows):
    # One transaction per round, like the server's own checker.
    with connect("CHECKER_USER", "CHECKER_PASSWORD") as conn:
        conn.cursor().executemany(INSERT_ONCE, rows)


def collect_once(sqs, queue_url, location, save=save, now=None):
    """One long poll. Returns how many messages were saved."""
    response = sqs.receive_message(
        QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=WAIT_SECONDS
    )
    saved = 0
    for message in response.get("Messages", []):
        try:
            rows = parse(message["Body"], location, now or datetime.now(UTC))
        except BadMessage as e:
            # Left in the queue on purpose: see the module docstring.
            log.warning("refused message %s: %s", message["MessageId"], e)
            continue
        save(rows)  # if this raises, the message is not deleted
        sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=message["ReceiptHandle"])
        down = sum(not r["ok"] for r in rows)
        log.info("saved %d results from %s, %d down", len(rows), location, down)
        saved += 1
    return saved


def settings_from_env():
    """QUEUE_NAME and QUEUE_LOCATION. Refuses to start without valid ones."""
    name = os.environ.get("QUEUE_NAME", "")
    location = os.environ.get("QUEUE_LOCATION", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name):  # SQS's own naming rule
        raise SystemExit("QUEUE_NAME must be an SQS queue name")
    if not LOCATION_PATTERN.match(location):
        raise SystemExit(f"QUEUE_LOCATION must match {LOCATION_PATTERN.pattern}")
    return name, location


def sqs_client():
    import boto3

    return boto3.client("sqs")


def run(name, location, stop, make_client=sqs_client, collect=collect_once):
    """Collect until stop is set. Never gives up: every error is a retry."""
    sqs = queue_url = None
    while not stop.is_set():
        try:
            # Made inside the retry, not once before the loop: boto3 reads the
            # credentials file when the client is made, and on a first deploy
            # or after a reboot (/run is wiped) that file appears a few seconds
            # after this container starts (deploy/host/collector-creds.sh).
            # Made before the loop, a missing file crashed the container.
            sqs = sqs or make_client()
            # Looked up by name, so no account id has to be written anywhere.
            queue_url = queue_url or sqs.get_queue_url(QueueName=name)["QueueUrl"]
            collect(sqs, queue_url, location)
        except Exception:
            # AWS, credentials or the database hiccuped: wait, try again.
            log.exception("collect failed, trying again in %d s", RETRY_SECONDS)
            stop.wait(RETRY_SECONDS)


def loop(name, location):
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    log.info("collecting %s results from queue %s", location, name)
    run(name, location, stop)
    log.info("stopped")


log = logging.getLogger("collector")

if __name__ == "__main__":
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("botocore").setLevel(logging.WARNING)
    loop(*settings_from_env())
