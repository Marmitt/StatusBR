"""The Lambda checker: what it sends, and what its package may contain."""

import ast
import json
import re
from datetime import datetime
from pathlib import Path

import httpx
import pytest

import lambda_handler
from sites import SITES

ROOT = Path(__file__).parent.parent
# The modules that go into the Lambda package (see deploy/lambda/build.py).
PACKAGE = ("lambda_handler.py", "probe.py", "sites.py")


class FakeSQS:
    def __init__(self):
        self.sent = []

    def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return {"MessageId": "test"}


class FakeResponse:
    status_code = 200
    headers = httpx.Headers({"cf-ray": "a684a18979efb7f1-GRU"})


@pytest.fixture
def sqs(monkeypatch):
    fake = FakeSQS()
    monkeypatch.setattr(lambda_handler, "_sqs", fake)
    monkeypatch.setenv("QUEUE_URL", "https://sqs.test/queue")
    monkeypatch.setattr(httpx, "get", lambda url, **kw: FakeResponse())
    return fake


def test_one_round_is_one_message_with_every_site(sqs):
    result = lambda_handler.handler({}, None)
    [sent] = sqs.sent
    assert sent["QueueUrl"] == "https://sqs.test/queue"
    body = json.loads(sent["MessageBody"])
    assert body["v"] == 1
    assert [r["url"] for r in body["results"]] == [s["url"] for s in SITES]
    assert result == {"checked": len(SITES), "down": 0}


def test_the_message_carries_results_but_not_a_location(sqs):
    """The server labels the rows by the queue it read, not by the message."""
    lambda_handler.handler({}, None)
    [first, *_] = json.loads(sqs.sent[0]["MessageBody"])["results"]
    assert set(first) == {
        "url",
        "checked_at",
        "ok",
        "status_code",
        "ms",
        "error",
        "edge",
    }
    assert datetime.fromisoformat(first["checked_at"]).utcoffset() is not None
    assert first["edge"] == "Cloudflare GRU"


def test_the_event_cannot_choose_what_gets_checked(sqs):
    lambda_handler.handler({"url": "http://169.254.169.254/"}, None)
    urls = [r["url"] for r in json.loads(sqs.sent[0]["MessageBody"])["results"]]
    assert "http://169.254.169.254/" not in urls


def test_nothing_is_sent_when_a_check_crashes(sqs, monkeypatch):
    """Half a round is never sent: the run fails and shows in the error alarm."""

    def broken(url, **kw):
        raise RuntimeError("bug")

    monkeypatch.setattr(httpx, "get", broken)
    with pytest.raises(RuntimeError):
        lambda_handler.handler({}, None)
    assert sqs.sent == []


def imports_of(path):
    names = set()
    for node in ast.walk(ast.parse((ROOT / path).read_text())):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module.split(".")[0])
    return names


def test_the_package_needs_only_httpx_and_the_runtime():
    """No psycopg or dotenv sneaking in through a shared module."""
    allowed = {"json", "logging", "os", "re", "time", "datetime"}  # standard
    allowed |= {"httpx", "boto3"}  # ours / the runtime's
    allowed |= {"probe", "sites"}  # the package's own modules
    used = set().union(*(imports_of(p) for p in PACKAGE))
    assert used <= allowed, used - allowed


def pins(path):
    return dict(
        re.findall(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", (ROOT / path).read_text(), re.M)
    )


def test_lambda_requirements_are_hashed_and_match_the_server():
    text = (ROOT / "requirements-lambda.txt").read_text()
    packages = pins("requirements-lambda.txt")
    assert text.count("--hash=sha256:") == len(packages)
    assert packages["httpx"] == pins("requirements.txt")["httpx"]
