"""The list and the profile divide by the same numbers.

Charter §1.4: one source of truth per metric, and the agreement test between
list and profile is permanent. There was no such test, and on 2026-09-07 the
two disagreed in production — one member's published `experience` dimension
read 12.35 on the profile and 61.98 on the leaderboard, on the same day, from
the same database.

Every published dimension is a normalized score: a member's value divided by
the cohort maximum. So the maxima are the agreement. `_fetch_metric_maxima`
computed its own set in SQL over every row of `politicians`, with
`COALESCE(0, 0) AS max_years_in_parliament` — a literal zero, which
`_normalize` maps to 0.0, deleting the seniority half of `experience` from the
profile while the leaderboard's real maximum kept it there.
"""
from __future__ import annotations

import datetime as dt
import os
import re

import psycopg2
import psycopg2.extras
import pytest

from backend import hero_engine as he

TODAY = dt.date.today()

ROWS = [
    {
        "mp_id": "a", "is_active": True,
        "bills_authored_count": 4, "committee_leadership_roles": 1,
        "speeches_given": 120, "amendment_votes": 30,
        "amendments_proposed_count": 7, "total_votes_cast": 900,
        "first_vote_date": TODAY - dt.timedelta(days=365 * 12),
    },
    {
        "mp_id": "b", "is_active": True,
        "bills_authored_count": 16, "committee_leadership_roles": 0,
        "speeches_given": 40, "amendment_votes": 9,
        "amendments_proposed_count": 2, "total_votes_cast": 1500,
        # A member with no recorded vote yet — must not poison the maximum.
        "first_vote_date": None,
    },
]

SHARED = (
    "max_bills_authored", "max_committee_leadership", "max_speeches_given",
    "max_amendments_proposed_proxy", "max_amendments_proposed_count",
    "max_total_votes_cast", "max_years_in_parliament",
)


DSN = os.environ.get("DB_DSN")


def _real_maxima(rows):
    """`_fetch_metric_maxima` against real Postgres, over these rows.

    A temporary table named like the view shadows it for this session only
    (`pg_temp` comes first in the search path), so the engine's own SQL runs
    with real NULL and aggregate semantics. A fake cursor cannot check the
    query; it hands back whatever rows it was given.
    """
    conn = psycopg2.connect(DSN)
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(
            """CREATE TEMP TABLE mp_leaderboard_metrics (
                   mp_id TEXT, is_active BOOLEAN,
                   bills_authored_count INTEGER, committee_leadership_roles INTEGER,
                   speeches_given INTEGER, amendment_votes INTEGER,
                   amendments_proposed_count INTEGER, total_votes_cast INTEGER,
                   first_vote_date DATE)"""
        )
        cols = ("mp_id", "is_active", "bills_authored_count", "committee_leadership_roles",
                "speeches_given", "amendment_votes", "amendments_proposed_count",
                "total_votes_cast", "first_vote_date")
        for r in rows:
            cur.execute(
                f"INSERT INTO mp_leaderboard_metrics ({', '.join(cols)}) "
                f"VALUES ({', '.join(['%s'] * len(cols))})",
                [r[c] for c in cols],
            )
        executed = []
        real_execute = cur.execute
        cur.execute = lambda sql, *a: (executed.append(sql), real_execute(sql, *a))[1]
        return he._fetch_metric_maxima(cur), executed
    finally:
        conn.rollback()
        conn.close()


FORMER = {
    "mp_id": "c", "is_active": False,
    "bills_authored_count": 99, "committee_leadership_roles": 9,
    "speeches_given": 999, "amendment_votes": 99,
    "amendments_proposed_count": 99, "total_votes_cast": 99999,
    "first_vote_date": TODAY - dt.timedelta(days=365 * 40),
}


@pytest.mark.skipif(not DSN, reason="DB_DSN not set")
def test_the_profile_divides_by_the_same_maxima_as_the_list():
    """The one assertion that would have caught the production disagreement."""
    profile_maxima, _ = _real_maxima(ROWS)
    list_maxima = he._maxima_from_rows(ROWS)
    for key in SHARED:
        assert profile_maxima[key] == list_maxima[key], key


def test_seniority_is_not_normalized_against_zero():
    """The specific defect: a maximum of 0 makes `_normalize` return 0.0, so
    half of `experience` disappears without any value looking wrong."""
    maxima = he._maxima_from_rows(ROWS)
    assert maxima["max_years_in_parliament"] > 11
    assert he._normalize(6.0, maxima["max_years_in_parliament"]) > 0


def test_a_member_with_no_recorded_vote_does_not_set_the_maximum():
    """`_years_since(None)` is 0.0, which is correct as a member's value and
    would be wrong as the cohort's."""
    assert he._maxima_from_rows([ROWS[1]])["max_years_in_parliament"] == 0.0


@pytest.mark.skipif(not DSN, reason="DB_DSN not set")
def test_experience_scores_identically_on_both_paths_for_one_member():
    """Agreement asserted through the scorer, not only the inputs."""
    profile_maxima, _ = _real_maxima(ROWS)
    list_maxima = he._maxima_from_rows(ROWS)
    row = ROWS[0]
    args = lambda m: (
        he._years_since(row["first_vote_date"]), m["max_years_in_parliament"],
        float(row["total_votes_cast"]), m["max_total_votes_cast"],
        float(row["amendments_proposed_count"]), m["max_amendments_proposed_count"],
    )
    assert he.score_experience(*args(profile_maxima)) == he.score_experience(*args(list_maxima))


def test_no_maximum_is_a_hardcoded_constant():
    """`COALESCE(0, 0) AS max_years_in_parliament` compiled, ran, and returned a
    number for months. A constant standing in for a cohort maximum is not a
    typo class that a value check finds — it produces a plausible score."""
    import inspect

    source = inspect.getsource(he._fetch_metric_maxima)
    aliases = re.findall(r"AS\s+(max_\w+|earliest_\w+)", source)
    assert aliases, "the fallback query stopped aliasing its maxima"
    for match in re.finditer(r"AS\s+(?:max_\w+|earliest_\w+)", source):
        clause = source[source.rfind("\n", 0, match.start()):match.end()]
        assert re.search(r"\b(MAX|MIN)\s*\(", clause), (
            f"a cohort maximum that queries nothing: {clause.strip()}"
        )


def test_one_predicate_decides_whether_a_choice_was_recorded():
    """Migration 015 exists because `!= 'Nedalyvavo'` counted LRS's empty
    `kaip_balsavo=""` as a vote, showing every member 100% attendance. It
    fixed the two materialized views and left six copies of the same
    expression in hero_engine.py, so the leaderboard and the profile ran
    different definitions of participation until 2026-09-07."""
    import inspect

    source = inspect.getsource(he)
    # Comments stripped first: the constant's own docstring quotes the old
    # predicate, and a guard that forbids writing down what was fixed pushes
    # the project toward forgetting why.
    code = re.sub(r"^\s*#.*$", "", source, flags=re.M)
    assert "!~* '^nedalyvavo$'" not in code, (
        "the pre-015 participation predicate is back in the engine"
    )
    # Deferred to, not retyped: six copies drifting from the views is exactly
    # how this happened. ARC-01 moved the profile's rollups into the published
    # view, so fewer queries need the predicate at all; the count of uses is not
    # the point. The shape is: no query here spells a participation test itself.
    assert source.count("_CHOICE_RECORDED = (") == 1
    assert source.count("{_CHOICE_RECORDED}") >= 1
    # A participation test names the against/abstain/absent choices; a "voted
    # for" filter (`IN ('už', 'uz')`) is a different question and may stand.
    definition = re.search(r"_CHOICE_RECORDED = \(.*?\n\)", code, re.S).group(0)
    retyped = [
        line.strip() for line in code.replace(definition, "").splitlines()
        if "vote_choice" in line and re.search(r"prie[sš]|susilaik|nedalyvavo", line, re.I)
    ]
    assert not retyped, (
        f"hero_engine retypes the participation predicate instead of deferring to "
        f"_CHOICE_RECORDED: {retyped}"
    )


def test_the_engine_predicate_matches_the_materialized_view_definition():
    """Same three values, whatever the spelling. The view uses
    `LIKE 'susilaik%'` and the engine `~ '^susilaik'` — identical matches, and
    the engine avoids the `%` because psycopg2 interpolates parameterized
    queries whole."""
    view = (
        __import__("pathlib").Path(he.__file__).resolve().parent.parent
        / "migrations" / "015_fix_cast_vote_filter.sql"
    ).read_text()
    assert "IN ('už', 'uz', 'prieš', 'pries')" in view
    assert "IN ('už', 'uz', 'prieš', 'pries')" in he._CHOICE_RECORDED
    assert "LIKE 'susilaik%'" in view
    assert "~ '^susilaik'" in he._CHOICE_RECORDED
    assert "%" not in he._CHOICE_RECORDED


@pytest.mark.skipif(not DSN, reason="DB_DSN not set")
def test_the_profile_maxima_from_postgres_equal_the_list_reduction():
    """The agreement, with the profile's query actually run. The former member
    holds every maximum and must not count: the list reduces over active rows."""
    profile_maxima, _ = _real_maxima(ROWS + [FORMER])
    list_maxima = he._maxima_from_rows(ROWS)
    for key in SHARED:
        assert profile_maxima[key] == pytest.approx(list_maxima[key]), key


@pytest.mark.skipif(not DSN, reason="DB_DSN not set")
def test_the_profile_maxima_of_an_empty_cohort_are_zero():
    profile_maxima, _ = _real_maxima([])
    for key in SHARED:
        assert profile_maxima[key] == 0.0, key


@pytest.mark.skipif(not DSN, reason="DB_DSN not set")
def test_each_profile_reads_the_cohort_maxima_not_every_member_row():
    """Every profile request pulled every column of every active member's row
    (`SELECT * ... WHERE is_active`) to keep seven maxima. The maxima are the
    agreement; the rows are not needed for it. One aggregate row comes back,
    and it goes through the same `_maxima_from_rows` the list uses."""
    _, executed = _real_maxima(ROWS)
    reads = [s for s in executed if "mp_leaderboard_metrics" in s and "to_regclass" not in s]
    assert reads, "the profile stopped reading the view"
    for sql in reads:
        assert not re.search(r"SELECT\s+\*", sql), f"a full-row read per profile: {sql.strip()}"
        assert re.search(r"\bMAX\s*\(", sql), f"not an aggregate: {sql.strip()}"
