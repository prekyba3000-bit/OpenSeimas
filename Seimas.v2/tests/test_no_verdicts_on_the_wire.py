"""The public API ships evidence and descriptive dimensions. Verdicts ship nowhere.

Three things travelled that should not have:

  * an RPG morality layer — `alignment: "Lawful Good"`, `level`, `xp`,
    `artifacts` — attached to named members of parliament. "Nothing rendered
    them" was written here and was false: `share_card_renderer.py` drew all
    four onto a PNG served at `/api/v2/heroes/{mp_id}/share-card`, live and
    unauthenticated, behind a „Dalintis kortele" button on every profile.
    Removing the keys from the JSON made it worse — the renderer read a dict
    that no longer had them and published its defaults, Level 0 and
    "True Neutral", as facts about a named person. Retired 2026-09-07.
  * the composite itself: `final_integrity_score`, `base_risk_score` and its
    penalty, demoted to the methodology page.
  * `/api/accountability/heroes-villains`, which sorted real people into
    „heroes" and a „watchlist" by `100 - risk_score + attendance * 0.15`.

The sin is aggregation, not measurement. The dimensions stay; the verdict does
not.
"""
import ast
import pathlib

import pytest
from httpx import AsyncClient, ASGITransport

from backend.main import app
from backend.hero_engine import public_breakdown

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"

RPG_KEYS = ("alignment", "level", "xp", "xp_current_level", "xp_next_level", "artifacts", "attributes")
COMPOSITE_KEYS = ("final_integrity_score", "base_risk_score", "base_risk_penalty", "integrity_score", "risk_score")


def test_response_model_declares_no_rpg_or_composite_fields():
    """`extra="ignore"` means the model is the wire contract: a field absent
    here is silently dropped, which is exactly the mechanism relied on."""
    from backend.models import HeroProfileResponse

    declared = set(HeroProfileResponse.model_fields)
    assert declared & set(RPG_KEYS) == set()
    assert "dimensions" in declared


def test_dimensions_are_named_for_what_they_measure():
    from backend.models import HeroDimensionsResponse

    assert set(HeroDimensionsResponse.model_fields) == {
        "legislative_activity",
        "experience",
        "visibility",
    }


def test_the_payload_carries_no_verdict_one_level_down():
    """The hole the model-fields check could not see.

    `test_response_model_declares_no_rpg_or_composite_fields` reads
    `HeroProfileResponse.model_fields` and finds `metrics` and
    `forensic_breakdown` — both `Dict[str, Any]`. It stops there, so it asserted
    the top level was clean while the payload carried `risk_score`,
    `high_risk_alerts`, `forensic_penalties`, `social_bonus`,
    `raw_forensic_penalty_sum` and `capped_forensic_penalty` about every named
    member, live, for however long they had been there.

    Written against the built payload rather than the model, and recursively,
    because the failure was precisely that a verdict does not need a top-level
    field to reach a reader.
    """
    from tests.degraded import empty_cursor
    from backend.hero_engine import calculate_hero_profile

    NOT_NULL = {
        "id": "00000000-0000-0000-0000-000000000000",
        "mp_id": "00000000-0000-0000-0000-000000000000",
        "display_name": "Testinis Narys",
        "full_name_normalized": "testinis narys",
    }
    payload = calculate_hero_profile(NOT_NULL["id"], empty_cursor(present=NOT_NULL))

    banned = set(COMPOSITE_KEYS) | {
        "high_risk_alerts", "forensic_penalties", "social_bonus",
        "raw_forensic_penalty_sum", "capped_forensic_penalty",
    }

    def paths(obj, prefix=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield f"{prefix}.{k}" if prefix else k
                yield from paths(v, f"{prefix}.{k}" if prefix else k)
        elif isinstance(obj, list):
            for v in obj:
                yield from paths(v, f"{prefix}[]")

    found = [p for p in paths(payload) if p.rsplit(".", 1)[-1] in banned]
    assert found == [], (
        f"verdict-shaped keys on the public payload: {found}. The public API "
        f"ships evidence and descriptive dimensions; a score about a named "
        f"person ships nowhere, however deeply nested and whatever its value."
    )


def test_public_breakdown_drops_the_composite_but_keeps_the_evidence():
    raw = {
        "_composite_base_risk_score": 0.22,
        "_composite_base_risk_penalty": -11,
        "_composite_final_integrity_score": 72,
        "total_forensic_adjustment": -3,
        "benford": {"status": "clean"},
        "chrono": {"status": "warning"},
    }
    out = public_breakdown(raw)
    assert "benford" in out and "chrono" in out
    assert not any(k.startswith("_composite_") for k in out)
    for key in ("final_integrity_score", "base_risk_score", "base_risk_penalty"):
        assert key not in out
    # Dropped by name, not by prefix: these two are the same aggregation and
    # were written without the `_composite_` that would have caught them.
    for key in ("raw_forensic_penalty_sum", "capped_forensic_penalty"):
        assert key not in public_breakdown({key: 0, "benford": {"status": "clean"}})


@pytest.mark.asyncio
async def test_heroes_villains_is_gone():
    """Retired, not demoted. A number a reader can inspect is one thing; a
    league table of named people is another, and this was the league table."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.get("/api/accountability/heroes-villains")
    assert resp.status_code == 404


def test_no_route_file_still_routes_or_computes_a_verdict():
    """A route is a decorator argument, not a substring.

    The first version matched the text "heroes-villains" anywhere outside a `#`
    comment. That is the right intent expressed the wrong way: the tombstone
    explaining the retirement, and any docstring describing what a replacement
    endpoint no longer does, both name it as documentation. Prose about a
    retired verdict is how a project remembers why it retired it, and a guard
    that forbids writing it down pushes toward silence.

    The formula check strips comments and docstrings for the same reason.
    """
    import re

    def registered_paths(tree):
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                for arg in dec.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        yield arg.value

    def strip_docstrings(tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if (node.body and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Constant)
                        and isinstance(node.body[0].value.value, str)):
                    node.body[0].value.value = ""
        return ast.unparse(tree)

    for path in BACKEND.glob("routes_*.py"):
        source = path.read_text()
        tree = ast.parse(source)

        for route in registered_paths(tree):
            assert "heroes-villains" not in route, f"{path.name} still routes {route}"

        code = re.sub(r"^\s*#.*$", "", strip_docstrings(ast.parse(source)), flags=re.M)
        assert not re.search(r"100(?:\.0)?\s*-\s*[A-Za-z_]", code), (
            f"{path.name} still computes a metric complement"
        )


def test_the_leaderboard_is_not_ranked_by_an_aggregate():
    """Sorting by level and xp made this a league table: whoever the
    aggregation happened to favour appeared first, and a screenshot of the top
    of it is a partisan artefact."""
    text = (BACKEND / "hero_engine.py").read_text()
    assert 'key=lambda p: (p["level"], p["xp"])' not in text
    assert 'profiles.sort(key=lambda p: (p["mp"]["name"] or "").lower())' in text


def test_no_public_route_renders_a_card_about_a_person():
    """The hole the JSON guards could not see.

    Everything above reads payloads. A PNG is a public surface too, and the
    one that existed carried a level number, a D&D alignment, five RPG stat
    axes and an XP bar about a named member of parliament — for months, while
    these tests passed. Asserted at the route table, because that is what a
    reader can reach.
    """
    import ast

    for path in BACKEND.glob("routes_*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                for arg in dec.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        assert "share-card" not in arg.value, (
                            f"{path.name} routes {arg.value} again"
                        )


def test_the_rpg_renderer_is_gone_from_the_tree():
    """Deleted rather than left unrouted: an importable renderer of levels and
    alignments is one decorator away from being public again, and this one was
    re-pointed at a live endpoint once already."""
    backend_files = {p.name for p in BACKEND.glob("*")}
    assert "share_card_renderer.py" not in backend_files
    assert "share_card_template.html" not in backend_files
    with pytest.raises(ImportError):
        __import__("backend.share_card_renderer")


def test_voter_guide_scoring_recommender_is_prohibited_and_absent():
    """Charter §0, §1.3, §4.6: No voter-to-MP alignment ranking, score, or match
    recommender endpoint, CLI entrypoint, or pipeline module may exist anywhere
    under Seimas.v2/.
    """
    import ast
    import os

    seimas_root = BACKEND.parent
    this_file = pathlib.Path(__file__).resolve()

    # 1. Pipeline module must not exist
    pipeline_dir = seimas_root / "pipeline"
    assert not (pipeline_dir / "voter_guide.py").exists(), (
        "pipeline/voter_guide.py exists! Personal scoring/ranking pipelines violate Charter §0 and §1.3."
    )

    # 2. No route may declare voter-guide, recommend, or personal scoring endpoints
    forbidden_route_substrings = ("voter-guide", "recommend", "alignment_pct")
    for path in BACKEND.glob("routes_*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                for arg in dec.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        for sub in forbidden_route_substrings:
                            assert sub not in arg.value, (
                                f"{path.name} routes '{arg.value}' containing forbidden '{sub}'. "
                                f"No route may serve personal scores or recommendation tiers for named persons."
                            )

    # 3. No file anywhere under Seimas.v2/ (excluding .venv, node_modules, dist, docs/reviews)
    # may contain 'voter_guide' or 'VoterGuideEngine'
    excluded_dirs = {".venv", "node_modules", "dist", ".git", "__pycache__", ".pytest_cache", "build"}
    banned_patterns = ("voter_guide", "VoterGuideEngine", "voterGuideEngine", "VoterGuideAgent")
    found_violations = []

    for dirpath, dirnames, filenames in os.walk(seimas_root):
        dirnames[:] = [d for d in dirnames if d not in excluded_dirs]
        rel_dir = pathlib.Path(dirpath).relative_to(seimas_root)
        if str(rel_dir).startswith("docs/reviews"):
            dirnames.clear()
            continue
        for f in filenames:
            p = pathlib.Path(dirpath) / f
            # No exemption but this file. The list once named the
            # recommender's own files, so the test passed while the thing it
            # bans sat in the tree.
            if p.resolve() == this_file:
                continue
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for pattern in banned_patterns:
                if pattern in content:
                    found_violations.append((str(p.relative_to(seimas_root)), pattern))

    assert not found_violations, (
        f"Forbidden voter guide / scoring recommender patterns found in codebase: {found_violations}. "
        f"No file under Seimas.v2/ may contain 'voter_guide' or 'VoterGuideEngine' (Charter §0, §1.3)."
    )




SCORING_KEYS = {"bonus", "penalty", "loyalty_bonus"}
VERDICT_STATUSES = {"warning", "flagged", "critical"}


def _walk(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            path = f"{prefix}.{k}" if prefix else k
            yield path, k, v
            yield from _walk(v, path)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, f"{prefix}[]")


@pytest.mark.parametrize("loyalty", [None, 75.0, 95.0])
def test_a_populated_breakdown_carries_no_score_about_the_person(loyalty):
    """Evaluation CORB-07 (2026-11-22).

    The guard above runs on an empty cursor, so the loyalty sub-object it saw
    was always "unavailable" with a bonus of 0. With a real faction agreement
    of 75 %, the payload carried `loyalty_bonus: {status: "warning", bonus: 10}`
    and every profile drew it as a flag. Checked here on the populated engine
    output, recursively, for scoring keys and verdict statuses.
    """
    from backend.hero_engine import _build_forensic_breakdown_fast

    out = public_breakdown(_build_forensic_breakdown_fast({"mp_id": "x", "display_name": "T"}, loyalty))
    scoring = [p for p, k, _ in _walk(out) if k in SCORING_KEYS]
    graded = [p for p, k, v in _walk(out) if k == "status" and v in VERDICT_STATUSES]
    assert scoring == [], f"a score about a named person on the wire: {scoring}"
    assert graded == [], f"a verdict status on the wire: {graded}"


def test_no_captured_profile_fixture_carries_a_score():
    """The same rule over every committed /api/v2/heroes fixture."""
    import json

    fixtures = sorted((BACKEND.parent / "contracts" / "fixtures").glob("heroes-*.json"))
    assert fixtures
    for path in fixtures:
        payload = json.loads(path.read_text())["payload"]
        scoring = [p for p, k, _ in _walk(payload) if k in SCORING_KEYS]
        assert scoring == [], f"{path.name}: {scoring}"


def test_the_engine_no_longer_computes_the_rpg_layer():
    """Removed from the payload in September, still computed on every request
    until 2026-12-09: `xp`, `level`, a D&D alignment („True Neutral") and the
    XP-bar bounds, in both the profile and the list path, assigned to locals
    nothing read. Dead code that computes a verdict about a named person is
    one dictionary key away from shipping it again — the share card proved
    that once.
    """
    import re

    from backend import hero_engine

    for name in ("_xp_progress", "_derive_alignment", "_award_artifacts"):
        assert not hasattr(hero_engine, name), f"hero_engine.{name} is back"

    source = (BACKEND / "hero_engine.py").read_text()
    code = re.sub(r"#.*$", "", source, flags=re.M)
    for pattern in (r"\bxp\s*=", r"\blevel\s*=", r"\balignment\s*=",
                    r"Neutral", r"Lawful", r"Chaotic", r"Gavel of Command"):
        assert not re.search(pattern, code), f"hero_engine still computes {pattern!r}"
