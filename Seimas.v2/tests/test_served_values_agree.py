"""Every API path serves a member the same figures (real Postgres).

Evaluation TST-04: the "permanent" list/profile agreement test compared two
maxima helpers, so it stayed green while the paths that actually serve a
member's figures could disagree. This test seeds a small cohort, runs the real
publish, and reads each member back through every route that carries their
attendance or vote count: the members list, the leaderboard, the profile, the
search and the member detail. The values must be the same everywhere, and
"unknown" must be null everywhere, never 0.

Found by running it: /api/mps/{id} counted every recorded row in mp_votes,
"did not take part" included, as `vote_count`, while every other path counts
votes cast. On production that was 146 of 150 members (Bilotaitė 5629 against
1420 on the list).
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
from backend.main import app
from backend.publish import PUBLISH_STEPS, publish

DSN = os.environ.get("DB_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="DB_DSN not set")

# Four sitting days, two votes each, long before any other test's data.
DAYS = [dt.date(2019, 3, 5) + dt.timedelta(days=7 * i) for i in range(4)]
CAST, ABSENT = "Už", "Nedalyvavo"

# member -> (mandate start, choice on each day, registered on these day indexes)
COHORT = {
    "A": (DAYS[0], [CAST, CAST, CAST, CAST], []),       # present every day
    "B": (DAYS[0], [CAST, CAST, ABSENT, ABSENT], [2]),  # day 3 by registration only
    "C": (DAYS[0], [ABSENT] * 4, []),                   # recorded, never present
    "D": (DAYS[3], [None, None, None, CAST], []),       # one eligible day: suppressed
}
EXPECTED = {  # attendance, votes cast
    "A": (100.0, 8),
    "B": (75.0, 4),
    "C": (0.0, 0),   # a measured zero over four eligible days, not an unknown
    "D": (None, 2),  # under the three-day floor: unknown, on every path
}


@pytest.fixture(scope="module")
def cohort():
    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT check_key FROM dq_checks WHERE enabled")
    were_enabled = [r["check_key"] for r in cur.fetchall()]
    cur.execute("UPDATE dq_checks SET enabled = FALSE WHERE enabled")

    base = uuid.uuid4().int % 100_000 + 8_100_000
    token = f"Sutapimas{base}"
    ids, votes, regs = {}, [], []
    for key, (start, _, _) in COHORT.items():
        ids[key] = str(uuid.uuid4())
        cur.execute(
            """INSERT INTO politicians (id, display_name, full_name_normalized, seimas_mp_id,
                                        is_active, mandate_start_date, current_party)
               VALUES (%s, %s, %s, %s, TRUE, %s, %s)""",
            (ids[key], f"{token} {key}", f"{token.lower()} {key.lower()}",
             str(base * 10 + len(ids)), start, f"Testinė frakcija {base}"),
        )
    for d, day in enumerate(DAYS):
        for n in range(2):
            vote_id = base * 100 + d * 10 + n
            votes.append(vote_id)
            cur.execute("INSERT INTO votes (seimas_vote_id, sitting_date, title) VALUES (%s, %s, %s)",
                        (vote_id, day, f"Testas {d}-{n}"))
            for key, (_, choices, _) in COHORT.items():
                if choices[d] is not None:
                    cur.execute("INSERT INTO mp_votes (vote_id, politician_id, vote_choice) "
                                "VALUES (%s, %s, %s)", (vote_id, ids[key], choices[d]))
        reg_id = base * 100 + d
        regs.append(reg_id)
        cur.execute("INSERT INTO sitting_registrations (reg_id, sitting_date) VALUES (%s, %s)",
                    (reg_id, day))
        for i, (key, (_, _, registered)) in enumerate(COHORT.items()):
            if d in registered:
                cur.execute("INSERT INTO mp_registrations (reg_id, seimas_mp_id, registered) "
                            "VALUES (%s, %s, TRUE)", (reg_id, base * 10 + i + 1))

    cur.execute(
        "SELECT count(DISTINCT sitting_date) AS n FROM votes "
        "WHERE sitting_date >= %s AND seimas_vote_id <> ALL(%s)", (DAYS[0], votes))
    foreign_days = cur.fetchone()["n"]
    publish(DSN, job_id="test-served-values")
    core._leaderboard_cache["entries"].clear()
    try:
        yield ids, token, foreign_days
    finally:
        if were_enabled:
            cur.execute("UPDATE dq_checks SET enabled = TRUE WHERE check_key = ANY(%s)", (were_enabled,))
        cur.execute("DELETE FROM mp_votes WHERE politician_id = ANY(%s::uuid[])", (list(ids.values()),))
        cur.execute("DELETE FROM votes WHERE seimas_vote_id = ANY(%s)", (votes,))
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


def _served(ids, token):
    """member key -> path -> (attendance, votes), as each route serves it."""
    with TestClient(app) as client:
        listed = {r["id"]: r for r in client.get("/api/mps?status=all").json()}
        board = {r["mp"]["id"]: r for r in client.get("/api/v2/heroes/leaderboard?limit=1000").json()}
        found = {r["mp"]["id"]: r for r in client.get(
            "/api/v2/heroes/search", params={"q": token, "limit": 50}).json()["results"]}
        out = {}
        for key, mp_id in ids.items():
            profile = client.get(f"/api/v2/heroes/{mp_id}").json()
            detail = client.get(f"/api/mps/{mp_id}").json()
            out[key] = {
                "list": (_num(listed[mp_id]["attendance"]), _num(listed[mp_id]["vote_count"])),
                "leaderboard": (_num(board[mp_id]["metrics"]["attendance_percentage"]),
                                _num(board[mp_id]["metrics"]["total_votes_cast"])),
                "search": (_num(found[mp_id]["metrics"]["attendance_percentage"]),
                           _num(found[mp_id]["metrics"]["total_votes_cast"])),
                "profile": (_num(profile["metrics"]["attendance_percentage"]),
                            _num(profile["metrics"]["total_votes_cast"])),
                "detail": (None, _num(detail["vote_count"])),
            }
    return out


def test_every_path_serves_the_same_attendance(cohort):
    ids, token, _ = cohort
    for key, paths in _served(ids, token).items():
        seen = {p: v[0] for p, v in paths.items() if p != "detail"}
        assert len(set(seen.values())) == 1, f"member {key}: attendance differs by path: {seen}"


def test_every_path_serves_the_same_vote_count(cohort):
    ids, token, _ = cohort
    for key, paths in _served(ids, token).items():
        seen = {p: v[1] for p, v in paths.items()}
        assert len(set(seen.values())) == 1, f"member {key}: vote count differs by path: {seen}"


def test_the_agreed_values_are_the_right_ones(cohort):
    """Agreement on a wrong value would pass the two tests above. These are
    the figures the seeded records define."""
    ids, token, foreign_days = cohort
    served = _served(ids, token)
    for key, (attendance, cast) in EXPECTED.items():
        assert served[key]["profile"][1] == cast, key
        if foreign_days and key != "D":
            continue  # another test's sitting days would change the denominators
        assert served[key]["profile"][0] == attendance, (key, served[key]["profile"])


def test_unknown_attendance_is_null_on_every_path(cohort):
    """Charter §1.1, end to end: the suppressed member is null, never 0."""
    ids, token, _ = cohort
    for path, (attendance, _) in _served(ids, token)["D"].items():
        assert attendance is None, f"{path} served {attendance!r} for an unknown attendance"
