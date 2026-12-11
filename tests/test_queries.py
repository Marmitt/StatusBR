"""The SQL that finds outages and gaps, run against the real Postgres.

Every test runs inside a transaction that is always rolled back, so nothing
is ever saved and other connections never see the test rows.
Skipped when the database is not running, except in CI (REQUIRE_DB=1), where
a skipped test would look green while testing nothing.
"""

import os
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from dotenv import load_dotenv

import app as webapp
import checker
import collector

URL = "https://teste-integracao.invalid"


def connect_as(user_var, password_var, default_user):
    load_dotenv()
    try:
        c = psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "localhost"),
            port=os.environ.get("POSTGRES_PORT", "5433"),
            dbname=os.environ.get("POSTGRES_DB", "statusbr"),
            user=os.environ.get(user_var, default_user),
            password=os.environ.get(password_var, ""),
            connect_timeout=3,
        )
    except (psycopg.OperationalError, KeyError):
        if os.environ.get("REQUIRE_DB"):
            raise
        pytest.skip("database not running")
    try:
        yield c
    finally:
        c.rollback()
        c.close()


@pytest.fixture
def conn():
    yield from connect_as("POSTGRES_USER", "POSTGRES_PASSWORD", "statusbr")


@pytest.fixture
def checker_conn():
    """As the checker's own role, which may only insert."""
    yield from connect_as("CHECKER_USER", "CHECKER_PASSWORD", "checker")


def insert(conn, rows, url=URL, location=None, round_failed=None):
    """rows: (minutes, ok). Times are minutes after a slot start 20 days ago."""
    for minutes, ok in rows:
        conn.execute(
            """INSERT INTO checks (url, ok, response_ms, error, checked_at, location,
                                   round_failed)
               VALUES (%s, %s, 100, %s,
                       date_bin('5 minutes', now() - interval '20 days',
                                '2000-01-01')
                       + make_interval(mins => %s), %s, %s)""",
            (
                url,
                ok,
                None if ok else "ConnectTimeout",
                minutes,
                location,
                round_failed,
            ),
        )


def ours(rows):
    return [r for r in rows if r[0] == URL]


def test_two_failures_in_a_row_are_one_outage(conn):
    insert(conn, [(0, True), (5, False), (10, False), (15, False), (20, True)])
    incidents = ours(webapp.fetch_all(conn)["incidents"])
    assert len(incidents) == 1
    url, started, last_failed, failed, error, status, recovered, seen = incidents[0]
    assert failed == 3
    assert seen == []  # rows from before locations
    assert error == "ConnectTimeout"
    assert recovered - started == timedelta(minutes=15)


def test_a_single_failure_is_a_streak_of_one(conn):
    """The SQL returns it; build_page lists it as isolated, not as an outage."""
    insert(conn, [(0, True), (5, False), (10, True)])
    [streak] = ours(webapp.fetch_all(conn)["incidents"])
    assert streak[3] == 1


def test_separate_streaks_are_separate_outages(conn):
    insert(conn, [(0, False), (5, False), (10, True), (15, False), (20, False)])
    assert len(ours(webapp.fetch_all(conn)["incidents"])) == 2


def test_missing_data_is_a_gap_not_an_outage(conn):
    insert(conn, [(0, True), (5, True), (125, True)])
    data = webapp.fetch_all(conn)
    assert ours(data["incidents"]) == []
    gaps = [g for g in data["gaps"] if g[1] - g[0] == timedelta(minutes=120)]
    assert len(gaps) == 1


def test_daily_counts(conn):
    insert(conn, [(0, True), (5, False), (10, True), (15, True)])
    rows = [r for r in webapp.fetch_all(conn)["daily"] if r[0] == URL]
    assert sum(r[2] for r in rows) == 4
    assert sum(r[3] for r in rows) == 3


def test_one_off_failures_never_push_out_an_outage(conn, monkeypatch):
    before = webapp.fetch_all(conn)["incidents"]
    outages = sum(1 for s in before if s[3] >= webapp.CONFIRM_FAILURES)
    # One outage, then five newer one-off failures; the cap only has room for
    # the outages. Sorted by time alone, the newer blips would take the slots.
    rows = [(0, True), (5, False), (10, False), (15, True)]
    for start in range(100, 150, 10):
        rows += [(start, False), (start + 5, True)]
    insert(conn, rows)
    monkeypatch.setattr(webapp, "INCIDENT_LIMIT", outages + 1)
    streaks = ours(webapp.fetch_all(conn)["incidents"])
    assert [s[3] for s in streaks] == [2]


def check_row(**extra):
    return {
        "url": URL,
        "checked_at": datetime.now(UTC) - timedelta(days=20),
        "ok": False,
        "status_code": 520,
        "ms": 70,
        "error": None,
        "edge": "Cloudflare GRU",
        "location": "ec2-sa-east-1",
        "round_failed": False,
    } | extra


def test_migrations_ran_and_the_checker_can_save_data_center_and_location(
    checker_conn,
):
    # The exact statement the checker uses, as the checker: proves the columns
    # exist (migrations applied) and that its INSERT-only grant covers them.
    checker_conn.execute(checker.INSERT, check_row())


@pytest.mark.parametrize("location", ["EC2", "a" * 41, "ec2; DROP TABLE checks"])
def test_an_odd_location_is_refused(conn, location):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(checker.INSERT, check_row(location=location))


def test_rows_from_before_locations_stay_unlabelled(conn):
    """NULL means "not recorded": the first rows came from the laptop."""
    conn.execute(checker.INSERT, check_row(location=None))


def test_a_long_data_center_value_is_refused(conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(checker.INSERT, check_row(edge="X" * 41))


def test_the_same_round_saved_twice_is_one_row(checker_conn):
    """SQS may deliver a message twice; the second save must change nothing.

    As the checker role, which may only INSERT: ON CONFLICT DO NOTHING needs
    no other right (DO UPDATE would).
    """
    row = check_row(location="lambda-sa-east-1")
    checker_conn.execute(collector.INSERT_ONCE, row)
    checker_conn.execute(collector.INSERT_ONCE, row)
    checker_conn.execute(collector.INSERT_ONCE, row | {"location": "ec2-sa-east-1"})
    # The checker role cannot SELECT, so count through the insert's own result.
    again = checker_conn.execute(collector.INSERT_ONCE, row)
    assert again.rowcount == 0


def test_old_unlabelled_rows_never_clash(conn):
    """NULLs are never equal in a unique index, so history cannot block it."""
    conn.execute(checker.INSERT, check_row(location=None))
    conn.execute(checker.INSERT, check_row(location=None))


# Our own failures: a round in which one location saw every site fail.
OTHERS = [f"https://outro-{i}.invalid" for i in range(3)]


def round_of(conn, minutes, ok_by_url, location):
    """One round from one place, marked the way the checker marks it."""
    results = checker.mark_round([{"url": u, "ok": ok} for u, ok in ok_by_url.items()])
    for r in results:
        insert(conn, [(minutes, r["ok"])], r["url"], location, r["round_failed"])


def test_a_round_where_every_site_failed_is_ours_not_an_outage(conn):
    every = [URL, *OTHERS]
    round_of(conn, 0, dict.fromkeys(every, True), "teste-ec2")
    round_of(conn, 5, dict.fromkeys(every, False), "teste-ec2")  # no internet
    round_of(conn, 10, dict.fromkeys(every, False), "teste-ec2")
    round_of(conn, 15, dict.fromkeys(every, True), "teste-ec2")
    data = webapp.fetch_all(conn)
    assert ours(data["incidents"]) == []  # not 4 sites down for 10 minutes
    ours_rounds = [r for r in data["our_failures"] if r[0] == "teste-ec2"]
    assert len([r for r in ours_rounds if r[2] == 4]) >= 2
    total = sum(r[2] for r in data["daily"] if r[0] == URL)
    assert total == 2  # the two good rounds only: uptime is not dragged down


def test_a_round_where_only_some_sites_failed_counts(conn):
    every = [URL, *OTHERS]
    round_of(conn, 0, {u: u != URL for u in every}, "teste-ec2")
    round_of(conn, 5, {u: u != URL for u in every}, "teste-lambda")
    [outage] = ours(webapp.fetch_all(conn)["incidents"])
    assert outage[3] == 2
    assert sorted(outage[7]) == ["teste-ec2", "teste-lambda"]


def test_the_two_locations_take_turns_in_one_timeline(conn):
    """Two failures in a row = one from each place: the outage rule is unchanged."""
    insert(conn, [(0, True), (10, False), (20, True)], location="teste-ec2")
    insert(conn, [(5, True), (15, False), (25, True)], location="teste-lambda")
    [outage] = ours(webapp.fetch_all(conn)["incidents"])
    assert outage[3] == 2


def test_failures_from_one_place_only_are_separate_blips(conn):
    insert(conn, [(0, False), (10, False), (20, False)], location="teste-ec2")
    insert(conn, [(5, True), (15, True), (25, True)], location="teste-lambda")
    streaks = ours(webapp.fetch_all(conn)["incidents"])
    assert [s[3] for s in streaks] == [1, 1, 1]
    assert {tuple(s[7]) for s in streaks} == {("teste-ec2",)}


def test_locations_say_when_each_place_checked(conn):
    insert(conn, [(0, True), (10, True)], location="teste-lambda")
    rows = {r[0]: r for r in webapp.fetch_all(conn)["locations"]}
    _, first, last = rows["teste-lambda"]
    assert last - first == timedelta(minutes=10)
