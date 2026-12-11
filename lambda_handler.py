"""The second checker. Runs in AWS Lambda, outside our server.

Every 10 minutes, 5 minutes after the server's own round, it checks the same
sites with the same code (probe.py), then sends the round to an SQS queue as
one message. The server reads the queue and saves the rows.

It never touches the database: no network path to it and no password for it.
Its only AWS permission is to send to that one queue. Which location a result
came from is decided by the server (by the queue it read), not by this message.
"""

import json
import logging
import os

from probe import check
from sites import SITES

MESSAGE_VERSION = 1

log = logging.getLogger()
log.setLevel(logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)

_sqs = None


def sqs():
    """Created once per Lambda instance and reused by the next runs.

    boto3 comes with the Lambda runtime, so it is not in our package (and is
    imported here, so the tests do not need it).
    """
    global _sqs
    if _sqs is None:
        import boto3

        _sqs = boto3.client("sqs")
    return _sqs


def to_message(results):
    """One round as compact JSON. Times as ISO 8601 with their UTC offset."""
    return json.dumps(
        {
            "v": MESSAGE_VERSION,
            "results": [
                {
                    "url": r["url"],
                    "checked_at": r["checked_at"].isoformat(),
                    "ok": r["ok"],
                    "status_code": r["status_code"],
                    "ms": r["ms"],
                    "error": r["error"],
                    "edge": r["edge"],
                }
                for r in results
            ],
        },
        separators=(",", ":"),
    )


def handler(event, context):
    # The event (from EventBridge Scheduler) carries nothing we need: what to
    # check is in sites.py, inside the package, not in anything sent to us.
    results = [check(site["url"]) for site in SITES]
    sqs().send_message(
        QueueUrl=os.environ["QUEUE_URL"], MessageBody=to_message(results)
    )
    down = [r["url"] for r in results if not r["ok"]]
    log.info(
        "sent %d results, %d down%s",
        len(results),
        len(down),
        f": {down}" if down else "",
    )
    return {"checked": len(results), "down": len(down)}
