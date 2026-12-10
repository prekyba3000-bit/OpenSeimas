"""The SQL that defines attendance, executed (real Postgres).

Evaluation TST-02: attendance is the headline figure about each named member,
and its definition lives in SQL: the eligible window is the member's own
mandate, a day counts as present by registration OR by a vote cast, a
percentage needs three eligible days, and v2 applies only once its published
`effective_from` has passed. Every read-path test answered queries from a
MagicMock routed by substring, so none of that was ever evaluated, and seven
SQL-level edits (floor, presence, window, methodology gate, status filter,
trajectory window, list vote count) each passed the whole suite while
changing published figures.

This module seeds a cohort whose every figure can be worked out by hand, runs
the real publish, and checks the view, the list, the profile and the monthly
trajectory against those figures. The dates are in 1995 and every measured
mandate ends inside them; the fixture refuses to run if another test's
sitting day falls in that window, and seeds one of its own after it.
"""
from __future__ import annotations

import datetime as dt
import os
import uuid

import psycopg2
import psycopg2.extras
import pytest
from fastapi.testclient import TestClient

from backend import core
from backend.hero_engine import effective_attendance_version
from backend.main import app
from backend.publish import PUBLISH_STEPS, publish

DSN = os.environ.get("DB_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="DB_DSN not set")

# Six sitting days inside the measured mandates, Tuesdays: four in March 1995,
# two in April. Votes on the first five; the sixth sat with registrations and
# no vote, so it is a sitting day only through sitting_registrations. A seventh,
# in May, falls after every measured mandate has ended: it is in the database
# and must stay out of their denominators.
DAYS = [dt.date(1995, 3, 7) + dt.timedelta(days=7 * i) for i in range(6)] + [dt.date(1995, 5, 2)]
VOTE_DAYS = DAYS[:5] + DAYS[6:]
YES, NO, ABSTAIN, ABSENT = "Už", "Prieš", "Susilaikė", "Nedalyvavo"

# member -> mandate (start, end), choice on each day (None = no row; read only
#           on vote days), registration on each day (None = no row)
COHORT = {
    # Present every day: by four different vote choices, then by registration.
    # The May registration is after the mandate ended and must not count.
    "FULL": ((DAYS[0], DAYS[5]), [YES, NO, ABSTAIN, YES, YES, None, None],
             [None, None, None, None, None, True, True]),
    # Never casts a vote; registered on four days, and an explicit
    # `registered = FALSE` on the fifth that must not count.
    "REGONLY": ((DAYS[0], DAYS[5]), [ABSENT] * 5 + [None, None],
                [True, True, True, True, False, None, None]),
    # A replacement sworn in on day four: three eligible days, exactly the floor.
    "REPLACEMENT": ((DAYS[3], DAYS[5]), [None, None, None, YES, YES, None, None],
                    [None, None, None, None, None, True, None]),
    # Two eligible days: below the floor, so unknown.
    "SHORT": ((DAYS[4], DAYS[5]), [None, None, None, None, YES, None, None],
              [None] * 7),
    # Still serving (no end date): only its list membership is checked, since
    # every later sitting day in the database is inside its window.
    "SERVING": ((DAYS[0], None), [YES] * 5 + [None, YES], [None] * 7),
}
MEASURED = ("FULL", "REGONLY", "REPLACEMENT", "SHORT")

# (eligible_days, days_present, attendance_percentage, votes cast)
EXPECTED = {
    "FULL": (6, 6, 100.0, 10),
    "REGONLY": (6, 4, 66.67, 0),
    "REPLACEMENT": (3, 3, 100.0, 4),
    "SHORT": (2, 1, None, 2),
}
# member -> {month: (eligible_days, days_present, attendance)}; floor 3 per month
TRAJECTORY = {
    "FULL": {"1995-03": (4, 4, 100.0), "1995-04": (2, 2, None)},
    "REGONLY": {"1995-03": (4, 4, 100.0), "1995-04": (2, 0, None)},
    "REPLACEMENT": {"1995-03": (1, 1, None), "1995-04": (2, 2, None)},
    "SHORT": {"1995-04": (2, 1, None)},
}


@pytest.fixture(scope="module")
def cohort():
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute(
        """SELECT count(*) AS n FROM (
               SELECT sitting_date FROM votes WHERE sitting_date BETWEEN %(a)s AND %(b)s
               UNION SELECT sitting_date FROM sitting_registrations
                     WHERE sitting_date BETWEEN %(a)s AND %(b)s) d""",
        {"a": DAYS[0], "b": DAYS[-1]})
    assert cur.fetchone()["n"] == 0, (
        "another test left sitting days in March-May 1995; this module's "
        "denominators assume it owns that window")

    cur.execute("SELECT check_key FROM dq_checks WHERE enabled")
    were_enabled = [r["check_key"] for r in cur.fetchall()]
    cur.execute("UPDATE dq_checks SET enabled = FALSE WHERE enabled")

    base = uuid.uuid4().int % 100_000 + 8_300_000
    token = f"Apskaita{base}"
    ids, mp_numbers, votes, regs = {}, {}, [], []
    for n, (key, ((start, end), _, _)) in enumerate(COHORT.items()):
        ids[key] = str(uuid.uuid4())
        mp_numbers[key] = base * 10 + n
        cur.execute(
            """INSERT INTO politicians (id, display_name, full_name_normalized, seimas_mp_id,
                                        is_active, mandate_start_date, mandate_end_date)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (ids[key], f"{token} {key}", f"{token.lower()} {key.lower()}",
             mp_numbers[key], end is None, start, end),
        )
    for d, day in enumerate(DAYS):
        if day in VOTE_DAYS:
            for n in range(2):
                vote_id = base * 100 + d * 10 + n
                votes.append(vote_id)
                cur.execute("INSERT INTO votes (seimas_vote_id, sitting_date, title) "
                            "VALUES (%s, %s, %s)", (vote_id, day, f"Apskaita {d}-{n}"))
                for key, (_, choices, _) in COHORT.items():
                    if choices[d] is not None:
                        cur.execute("INSERT INTO mp_votes (vote_id, politician_id, vote_choice) "
                                    "VALUES (%s, %s, %s)", (vote_id, ids[key], choices[d]))
        reg_id = base * 100 + d
        regs.append(reg_id)
        cur.execute("INSERT INTO sitting_registrations (reg_id, sitting_date) VALUES (%s, %s)",
                    (reg_id, day))
        for key, (_, _, registered) in COHORT.items():
            if registered[d] is not None:
                cur.execute("INSERT INTO mp_registrations (reg_id, seimas_mp_id, registered) "
                            "VALUES (%s, %s, %s)", (reg_id, mp_numbers[key], registered[d]))

    publish(DSN, job_id="test-attendance-sql")
    core._leaderboard_cache["entries"].clear()
    try:
        yield ids, cur
    finally:
        if were_enabled:
            cur.execute("UPDATE dq_checks SET enabled = TRUE WHERE check_key = ANY(%s)", (were_enabled,))
        cur.execute("DELETE FROM mp_votes WHERE politician_id = ANY(%s::uuid[])", (list(ids.values()),))
        cur.execute("DELETE FROM votes WHERE seimas_vote_id = ANY(%s)", (votes,))
        cur.execute("DELETE FROM mp_registrations WHERE reg_id = ANY(%s)", (regs,))
        cur.execute("DELETE FROM sitting_registrations WHERE reg_id = ANY(%s)", (regs,))
        cur.execute("DELETE FROM politicians WHERE id = ANY(%s::uuid[])", (list(ids.values()),))
        for view, sql in PUBLISH_STEPS:
            cur.execute("SELECT ispopulated FROM pg_matviews WHERE matviewname = %s", (view,))
            row = cur.fetchone()
            if row:
                cur.execute(sql if row["ispopulated"] else sql.replace(" CONCURRENTLY", ""))
        core._leaderboard_cache["entries"].clear()
        conn.close()


def _num(v):
    return None if v is None else float(v)


def test_the_view_counts_each_member_by_hand(cohort):
    """Window = own mandate; present = registered OR voted; floor = 3 days."""
    ids, cur = cohort
    cur.execute("SELECT mp_id::text AS id, eligible_days, days_present, attendance_percentage "
                "FROM mp_attendance_v2 WHERE mp_id = ANY(%s::uuid[])",
                ([ids[k] for k in MEASURED],))
    got = {r["id"]: (r["eligible_days"], r["days_present"], _num(r["attendance_percentage"]))
           for r in cur.fetchall()}
    for key in MEASURED:
        assert got[ids[key]] == EXPECTED[key][:3], key


def test_the_list_serves_the_view(cohort):
    ids, _ = cohort
    with TestClient(app) as client:
        former = {r["id"]: r for r in client.get("/api/mps?status=former").json()}
    for key in MEASURED:
        _, _, attendance, cast = EXPECTED[key]
        row = former[ids[key]]
        assert (_num(row["attendance"]), row["vote_count"]) == (attendance, cast), key


def test_the_profile_serves_the_view(cohort):
    ids, _ = cohort
    with TestClient(app) as client:
        for key in MEASURED:
            metrics = client.get(f"/api/v2/heroes/{ids[key]}").json()["metrics"]
            _, _, attendance, cast = EXPECTED[key]
            assert (_num(metrics["attendance_percentage"]),
                    _num(metrics["total_votes_cast"])) == (attendance, cast), key


def test_the_status_filter_follows_the_mandate_dates(cohort):
    ids, _ = cohort
    with TestClient(app) as client:
        listed = {s: {r["id"] for r in client.get(f"/api/mps?status={s}").json()}
                  for s in ("active", "former", "all")}
    assert ids["SERVING"] in listed["active"] and ids["SERVING"] not in listed["former"]
    for key in MEASURED:
        assert ids[key] in listed["former"] and ids[key] not in listed["active"], key
    assert set(ids.values()) <= listed["all"]


def test_the_trajectory_buckets_the_same_days_by_month(cohort):
    """A second SQL definition of the same counts: month by month it must
    reproduce the hand-worked buckets, and its totals must equal the view's."""
    ids, _ = cohort
    with TestClient(app) as client:
        for key in MEASURED:
            body = client.get(f"/api/mps/{ids[key]}/attendance-trajectory").json()
            got = {b["period"]: (b["eligible_days"], b["days_present"], _num(b["attendance"]))
                   for b in body["buckets"]}
            assert got == TRAJECTORY[key], key
            eligible, present, _, _ = EXPECTED[key]
            assert (sum(v[0] for v in got.values()), sum(v[1] for v in got.values())) == (
                eligible, present), key


def test_v2_waits_for_its_effective_date(cohort):
    """A version announced but not yet in force must not apply (the 14-day
    convention), and one whose date has passed must. Both inside a rolled-back
    transaction, so the published rows are untouched."""
    conn = psycopg2.connect(DSN)
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        in_force = effective_attendance_version(cur)
        assert in_force >= 2, "migration 061 publishes v2 effective 2026-08-26"
        cur.execute(
            """INSERT INTO methodology_versions
                   (metric_key, version, title_lt, body_lt, announced_at, effective_from)
               VALUES ('attendance', %s, 'Testas', 'Testas', NOW(), NOW() + interval '14 days')""",
            (in_force + 1,))
        assert effective_attendance_version(cur) == in_force
        cur.execute("UPDATE methodology_versions SET effective_from = NOW() - interval '1 second' "
                    "WHERE metric_key = 'attendance' AND version = %s", (in_force + 1,))
        assert effective_attendance_version(cur) == in_force + 1
    finally:
        conn.rollback()
        conn.close()
