"""The collector: what it accepts from the queue, and the order of save/delete."""

import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import botocore.session
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import CredentialRetrievalError
from botocore.stub import Stubber

import collector
import lambda_handler
from sites import SITES

NOW = datetime(2026, 12, 11, 15, 5, tzinfo=UTC)
LOCATION = "lambda-sa-east-1"
QUEUE = "https://sqs.sa-east-1.amazonaws.com/000000000000/statusbr-test"


def result(**extra):
    return {
        "url": SITES[0]["url"],
        "checked_at": NOW - timedelta(seconds=30),
        "ok": True,
        "status_code": 200,
        "ms": 180,
        "error": None,
        "edge": "CloudFront GRU1-P8",
    } | extra


def body(*results):
    """A message exactly as the Lambda would send it."""
    return lambda_handler.to_message(list(results) or [result()])


def raw(**changes):
    """A message with one field changed, bypassing the Lambda's own code."""
    data = json.loads(body())
    data["results"][0].update(changes)
    return json.dumps(data)


def test_a_round_from_the_lambda_is_accepted_and_labelled_by_us():
    rows = collector.parse(body(), LOCATION, NOW)
    assert rows == [result() | {"location": LOCATION, "round_failed": False}]


def test_a_round_where_every_site_failed_is_marked_as_ours():
    down = [
        result(
            url=s["url"], ok=False, status_code=None, error="ConnectError: x", edge=None
        )
        for s in SITES
    ]
    rows = collector.parse(body(*down), LOCATION, NOW)
    assert {r["round_failed"] for r in rows} == {True}


def test_a_failed_check_round_trips_too():
    failed = result(ok=False, status_code=None, error="ConnectTimeout: x", edge=None)
    [row] = collector.parse(body(failed), LOCATION, NOW)
    assert row["error"] == "ConnectTimeout: x"


def test_a_message_cannot_choose_its_location():
    with pytest.raises(collector.BadMessage):
        collector.parse(raw(location="ec2-sa-east-1"), LOCATION, NOW)


@pytest.mark.parametrize(
    "change",
    [
        {"url": "http://169.254.169.254/"},  # not one of our sites
        {"checked_at": "2026-12-11T15:04:30"},  # no time zone
        {"checked_at": "yesterday"},
        {"checked_at": "2026-12-01T00:00:00+00:00"},  # older than the queue keeps
        {"checked_at": "2026-12-11T16:00:00+00:00"},  # in the future
        {"ok": 1},  # true/false only
        {"status_code": True},  # True is an int in Python
        {"status_code": 999},
        {"status_code": "200"},
        {"ok": True, "status_code": 520},  # does not match probe.check's rule
        {"ms": -1},
        {"ms": 1.5},
        {"error": ["not", "text"]},
        {"edge": "<script>"},
        {"edge": "Cloudflare GRU; x=1"},
    ],
)
def test_odd_values_are_refused(change):
    with pytest.raises(collector.BadMessage):
        collector.parse(raw(**change), LOCATION, NOW)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"v": 2, "results": []}),
        json.dumps({"v": 1, "results": []}),
        json.dumps({"v": 1, "results": [], "location": "ec2-sa-east-1"}),
        "x" * (collector.MAX_BODY + 1),
    ],
)
def test_odd_messages_are_refused(text):
    with pytest.raises(collector.BadMessage):
        collector.parse(text, LOCATION, NOW)


def test_a_site_twice_in_one_round_is_refused():
    with pytest.raises(collector.BadMessage):
        collector.parse(body(result(), result()), LOCATION, NOW)


def test_long_error_text_is_cut_not_refused():
    long = result(ok=False, status_code=None, error="E" * 5000, edge=None)
    [row] = collector.parse(body(long), LOCATION, NOW)
    assert len(row["error"]) == collector.MAX_ERROR


# The SQS calls below go through boto3's Stubber, which checks every call
# against the real SQS API description: a wrong parameter name fails here.


@pytest.fixture
def sqs():
    # Unsigned: no keys at all, not even fake ones (a secret scanner would
    # rightly flag those). Nothing is sent anyway: the Stubber answers first.
    client = boto3.client(
        "sqs", region_name="sa-east-1", config=Config(signature_version=UNSIGNED)
    )
    with Stubber(client) as stub:
        yield client, stub
        stub.assert_no_pending_responses()


def receive(stub, *bodies):
    stub.add_response(
        "receive_message",
        {
            "Messages": [
                {"MessageId": f"m{i}", "ReceiptHandle": f"r{i}", "Body": b}
                for i, b in enumerate(bodies)
            ]
        },
        {"QueueUrl": QUEUE, "MaxNumberOfMessages": 10, "WaitTimeSeconds": 20},
    )


def test_saved_first_then_deleted(sqs):
    client, stub = sqs
    events = []
    receive(stub, body())
    stub.add_response("delete_message", {}, {"QueueUrl": QUEUE, "ReceiptHandle": "r0"})
    saved = collector.collect_once(
        client, QUEUE, LOCATION, save=lambda rows: events.append(rows), now=NOW
    )
    assert saved == 1
    assert events[0][0]["location"] == LOCATION


def test_a_bad_message_is_neither_saved_nor_deleted(sqs):
    """It stays in the queue; after a few tries SQS moves it to the dead letters."""
    client, stub = sqs
    receive(stub, "not json")
    saved = collector.collect_once(
        client, QUEUE, LOCATION, save=lambda rows: pytest.fail("saved"), now=NOW
    )
    assert saved == 0  # and no delete_message was stubbed, so none was made


def test_when_saving_fails_the_message_is_kept(sqs):
    client, stub = sqs
    receive(stub, body())

    def database_down(rows):
        raise ConnectionError("database down")

    with pytest.raises(ConnectionError):
        collector.collect_once(client, QUEUE, LOCATION, save=database_down, now=NOW)


def test_the_lambda_sends_what_sqs_accepts(sqs, monkeypatch):
    client, stub = sqs
    monkeypatch.setenv("QUEUE_URL", QUEUE)
    monkeypatch.setattr(lambda_handler, "_sqs", client)
    monkeypatch.setattr(lambda_handler, "check", lambda url: result(url=url))
    stub.add_response(
        "send_message",
        {"MessageId": "m0"},
        {
            "QueueUrl": QUEUE,
            "MessageBody": body(*[result(url=s["url"]) for s in SITES]),
        },
    )
    lambda_handler.handler({}, None)


@pytest.mark.parametrize(
    ("name", "location"),
    [("", LOCATION), ("bad name!", LOCATION), ("q", ""), ("q", "Lambda")],
)
def test_the_collector_refuses_to_start_without_valid_settings(
    monkeypatch, name, location
):
    monkeypatch.setenv("QUEUE_NAME", name)
    monkeypatch.setenv("QUEUE_LOCATION", location)
    with pytest.raises(SystemExit):
        collector.settings_from_env()


def test_the_collector_waits_for_its_credentials_instead_of_crashing(sqs, monkeypatch):
    """First deploy and every reboot: the container starts before the host
    timer has written its credentials file. It must retry, not exit."""
    client, stub = sqs
    stub.add_response(
        "get_queue_url", {"QueueUrl": QUEUE}, {"QueueName": "statusbr-test"}
    )
    monkeypatch.setattr(collector, "RETRY_SECONDS", 0)
    stop = threading.Event()
    tries, collected = [], []

    def make_client():
        tries.append(1)
        if len(tries) < 3:  # what boto3 raises when the file is not there yet
            raise CredentialRetrievalError(provider="custom-process", error_msg="cat")
        return client

    def collect(sqs_client, queue_url, location):
        collected.append((sqs_client, queue_url, location))
        stop.set()

    collector.run("statusbr-test", LOCATION, stop, make_client, collect)
    assert len(tries) == 3
    assert collected == [(client, QUEUE, LOCATION)]


def test_the_collector_aws_config_holds_its_region_and_credentials(monkeypatch):
    """The container's whole AWS setup is the file it mounts. boto3 ignores
    AWS_REGION: a region set only there once left the deployed collector
    retrying "You must specify a region", never reaching the queue."""
    for name in [n for n in os.environ if n.startswith("AWS_")]:
        monkeypatch.delenv(name)
    config = Path(__file__).parent.parent / "deploy" / "collector" / "aws-config"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    session = botocore.session.Session()
    assert session.get_config_variable("region") == "sa-east-1"
    assert session.get_scoped_config()["credential_process"] == (
        "/bin/cat /run/statusbr-collector/credentials.json"
    )
