"""No figure about a member defaults to zero, and none is a 100-minus complement,
in any SQL the API runs: the backend's query strings and the deployed views.

Evaluation TST-01: the guards matched the previous incident's exact spelling in
the file where it happened. `COALESCE(s.attendance_percentage, 0)` was banned
in `routes_*.py` only; the same thing without the space, or in hero_engine.py,
or inside a materialized view, passed every test. A guard for a failure class
has to recognise the class's shape wherever the class can live.

Shape 1, a zero default: `COALESCE(<expr>, 0)`, with the zero written any way
SQL can write it (`0`, `0.0`, `(0)::bigint`, `0::numeric`). Unknown is not zero
(charter §1.1), so each existing use carries a reason below. A reason is a
claim someone checked, not a pass: where the honest reason is "known debt",
it says so.

Shape 2, a complement: `100 - <column>`. Charter §1.3 forbids publishing the
inverse of a metric as a figure about a person.
"""
from __future__ import annotations

import ast
import os
import pathlib
import re

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"

_EVENT_COUNT = (
    "A count of recorded events over a LEFT JOIN: a member with no joined row has "
    "none recorded. KNOWN LIMIT (follow-up TST-01-F1): if the source table was "
    "never ingested, every member reads 0 here rather than unknown."
)
_MAXIMA = (
    "Cohort maximum used as a normalisation denominator by the maxima fallback, "
    "not a figure about a member; the dimension scorers treat a 0 maximum as "
    "'nothing to compare against'."
)
_FORENSIC = (
    "Retired forensic-engine internals (ARC-07): public_breakdown removes their "
    "scores before the wire, and test_unmeasured_forensics_stay_null pins the "
    "nulls that are served."
)

# (file, coalesced expression) -> reason
BACKEND_ALLOWED = {
    ("hero_engine.py", "{risk_column}"): _FORENSIC,
    ("hero_engine.py", "AVG({risk_column})"): _FORENSIC,
    ("hero_engine.py", "{count_column}"): _FORENSIC,
    ("hero_engine.py", "{procurement_count_column}"): _FORENSIC,
    ("hero_engine.py", "{debtor_count_column}"): _FORENSIC,
    ("hero_engine.py", "a.eligible_days"):
        "A day count, not the figure: a member with no row in mp_attendance_v2 has "
        "0 eligible days, which the floor turns into a suppressed (null) attendance.",
    ("hero_engine.py", "COUNT(sp.id) FILTER (WHERE sp.speech_type='floor_speech') * 2 "
                       "+ COUNT(sp.id) FILTER (WHERE sp.speech_type='press_release')"): _EVENT_COUNT,
    ("hero_engine.py", "COUNT(cm.id) FILTER ( WHERE LOWER(COALESCE(cm.role, '')) "
                       "IN ('chair', 'deputy chair') )"): _EVENT_COUNT,
    ("hero_engine.py", "p.bills_authored_count"): _EVENT_COUNT,
    ("hero_engine.py", "cr.committee_leadership_roles"): _EVENT_COUNT,
    ("hero_engine.py", "sr.speeches_given"): _EVENT_COUNT,
    ("hero_engine.py", "vr.votes_for_passed"): _EVENT_COUNT,
    ("hero_engine.py", "vr.amendment_votes"): _EVENT_COUNT,
    ("hero_engine.py", "MAX(bills_authored_count)"): _MAXIMA,
    ("hero_engine.py", "MAX(committee_leadership_roles)"): _MAXIMA,
    ("hero_engine.py", "MAX(speeches_given)"): _MAXIMA,
    ("hero_engine.py", "MAX(amendment_votes)"): _MAXIMA,
    ("hero_engine.py", "(SELECT MAX(amendments_proposed_count) FROM mp_stats_summary)"): _MAXIMA,
    ("hero_engine.py", "(SELECT MAX(total_votes_cast) FROM mp_stats_summary)"): _MAXIMA,
    ("hero_engine.py", "MAX(amendment_count)"): _MAXIMA,
    ("routes_trust.py", "MAX(version)"):
        "Next methodology version number for an admin write; not a figure about anyone.",
    ("routes_trust.py", "MAX(revision)"):
        "Next summary revision number for an admin write; not a figure about anyone.",
    ("routes_public.py", "s.total_votes_cast"):
        "KNOWN DEBT (TST-04 follow-up): /api/mps serves vote_count as a non-null "
        "integer, so a member missing from mp_stats_summary would read 0. Making it "
        "nullable is a coupled wire change (payload, model, zod schema, card).",
}

# (view, coalesced expression) -> reason, against pg_get_viewdef's spelling
VIEW_ALLOWED = {
    ("mp_leaderboard_metrics", "p.bills_authored_count"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "s.amendments_proposed_count"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "sr.speeches_given"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "cr.committee_leadership_roles"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "vr.votes_participated"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "vr.votes_for_passed"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "vr.active_vote_days"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "vr.amendment_votes"): _EVENT_COUNT,
    ("mp_leaderboard_metrics", "s.total_votes_cast"):
        "mp_stats_summary has a row for every politician (GROUP BY p.id over a "
        "LEFT JOIN) and both views refresh in the same publish unit, so the zero "
        "default never meets a missing row.",
    ("mp_leaderboard_metrics", "s.attendance_percentage"):
        "KNOWN DEBT, masked: the profile reads mp_stats_summary instead, and the "
        "leaderboard replaces this column through attendance_overrides, which "
        "covers every politician; test_served_values_agree pins the null on every "
        "path. Drop the COALESCE at the view's next redefinition.",
    ("mp_leaderboard_metrics", "s.party_loyalty"):
        "Not read: both member paths take agreement from faction_alignment "
        "(migration 049). Drop at the view's next redefinition.",
    ("mp_leaderboard_metrics", "mvg.max_deviation_sigma"): _FORENSIC,
    ("mp_leaderboard_metrics", "mvg.anomalous_vote_count"): _FORENSIC,
    ("mp_stats_summary", "ac.amendments_proposed_count"): _EVENT_COUNT,
    ("mp_stats_summary", "mac.amendments_proposed_count"): _EVENT_COUNT,
    ("mp_stats_summary", "CASE WHEN (lr.total_party_majority_votes > 0) THEN "
                         "round((((lr.aligned_votes)::numeric / (lr.total_party_majority_votes)"
                         "::numeric) * (100)::numeric), 2) ELSE (0)::numeric END"):
        "Not read: the older loyalty definition, superseded by faction_alignment "
        "(migration 049); see s.party_loyalty above.",
}


# ---------------------------------------------------------------- recognisers

_ZERO = re.compile(r"^\(?\s*0+(?:\.0+)?\s*\)?(?:\s*::\s*\w+)?$")
_COMPLEMENT = re.compile(r"\(?\b100(?:\.0+)?\)?(?:\s*::\s*\w+)?\s*-\s*\(*\s*[A-Za-z_]")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def zero_defaults(sql: str) -> list[str]:
    """The first argument of every `COALESCE(<expr>, <zero>)` in `sql`."""
    found = []
    for match in re.finditer(r"\bCOALESCE\s*\(", sql, re.IGNORECASE):
        depth, args, start = 1, [], match.end()
        for i in range(match.end(), len(sql)):
            ch = sql[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append(sql[start:i])
                    break
            elif ch == "," and depth == 1:
                args.append(sql[start:i])
                start = i + 1
        if len(args) >= 2 and _ZERO.match(args[-1].strip()):
            found.append(_norm(args[0]))
    return found


def complements(sql: str) -> list[str]:
    return [_norm(sql[m.start():m.end() + 30]) for m in _COMPLEMENT.finditer(sql)]


def sql_strings(path: pathlib.Path) -> list[str]:
    """Every string literal in a module except docstrings; f-string fields
    become `{expr}` so the shape survives."""
    tree = ast.parse(path.read_text())
    skip = set()  # docstrings, and the parts of an f-string (read whole below)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip.update(id(p) for p in node.values)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr):
                skip.add(id(node.body[0].value))
    out = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.JoinedStr):
            out.append("".join(
                p.value if isinstance(p, ast.Constant) else "{" + ast.unparse(p.value) + "}"
                for p in node.values))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append(node.value)
    return out


# --------------------------------------------------------------------- guards

def test_no_backend_query_defaults_a_figure_to_zero():
    offenders, seen = [], set()
    for path in sorted(BACKEND.glob("*.py")):
        for text in sql_strings(path):
            for expr in zero_defaults(text):
                key = (path.name, expr)
                seen.add(key)
                if key not in BACKEND_ALLOWED:
                    offenders.append(key)
    assert offenders == [], f"zero default with no recorded reason: {offenders}"
    stale = set(BACKEND_ALLOWED) - seen
    assert not stale, f"allowlist entries that no longer match anything: {stale}"


def test_no_backend_query_computes_a_complement():
    offenders = [(path.name, hit)
                 for path in sorted(BACKEND.glob("*.py"))
                 for text in sql_strings(path)
                 for hit in complements(text)]
    assert offenders == [], f"100-minus a metric in SQL: {offenders}"


@pytest.mark.skipif(not os.environ.get("DB_DSN"), reason="DB_DSN not set")
def test_no_deployed_view_defaults_a_figure_to_zero_or_inverts_one():
    """The views as Postgres holds them after every migration, not as the
    migration files spell them: a later migration can redefine a view, and a
    file scan would read the superseded text."""
    import psycopg2

    with psycopg2.connect(os.environ["DB_DSN"]) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT c.relname, pg_get_viewdef(c.oid)
               FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE n.nspname = 'public' AND c.relkind IN ('v', 'm')"""
        )
        views = cur.fetchall()
    assert any(name == "mp_attendance_v2" for name, _ in views)
    offenders, inverted, seen = [], [], set()
    for name, definition in views:
        for expr in zero_defaults(definition):
            seen.add((name, expr))
            if (name, expr) not in VIEW_ALLOWED:
                offenders.append((name, expr))
        inverted.extend((name, hit) for hit in complements(definition))
    assert offenders == [], f"zero default with no recorded reason: {offenders}"
    assert inverted == [], f"100-minus a metric in a view: {inverted}"
    stale = set(VIEW_ALLOWED) - seen
    assert not stale, f"allowlist entries that no longer match anything: {stale}"


# ------------------------------------------------- the recognisers themselves

@pytest.mark.parametrize("sql", [
    "COALESCE(s.attendance_percentage, 0)",
    "coalesce(s.attendance_percentage,0)",
    "COALESCE(lm.party_loyalty, 0.0)",
    "COALESCE(s.total_votes_cast, (0)::bigint)",
    "COALESCE(x, 0::numeric)",
    "COALESCE((SELECT MAX(a) FROM t), 0)",
    "COALESCE(CASE WHEN n > 0 THEN round(a / n, 2) ELSE 0 END, 0)",
])
def test_the_zero_default_shape_is_recognised(sql):
    assert len(zero_defaults(sql)) == 1, sql


@pytest.mark.parametrize("sql", [
    "COALESCE(mv.vote_choice, '')",
    "COALESCE(p.current_party, 'Unknown')",
    "COALESCE(x, 10)",
    "COALESCE(x, 0, y)",
    "COALESCE(a.updated_at, NOW())",
])
def test_other_defaults_are_not_mistaken_for_zero(sql):
    assert zero_defaults(sql) == [], sql


@pytest.mark.parametrize("sql", [
    "SELECT 100 - s.attendance_percentage",
    "round(100.0 - party_loyalty, 2)",
    "((100)::numeric - fa.agreement_pct)",
    "100-(lm.party_loyalty)",
])
def test_the_complement_shape_is_recognised(sql):
    assert complements(sql), sql


@pytest.mark.parametrize("sql", [
    "* (100)::numeric), 2)",
    "LIMIT 100 OFFSET 0",
    "WHERE n >= 100 - 1",
    "1100 - x",
])
def test_other_arithmetic_is_not_mistaken_for_a_complement(sql):
    assert complements(sql) == [], sql


def test_fstring_fields_keep_their_shape(tmp_path):
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""COALESCE(documented, 0)"""\n'
        'def q(col):\n'
        '    return f"SELECT COALESCE({col}, 0), COALESCE(s.x,0) FROM t"\n'
    )
    found = [e for text in sql_strings(sample) for e in zero_defaults(text)]
    assert found == ["{col}", "s.x"]
