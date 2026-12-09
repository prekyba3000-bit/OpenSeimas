"""An id that cannot exist is not found, not a server error.

`GET /api/v2/heroes/<not-a-uuid>` answered 500 on production (2026-12-09):
the id went straight into `%s::uuid` and Postgres refused the cast. Twelve
`/api/mps/{mp_id}/...` routes, `/api/votes/{vote_id}` and
`/api/trust/replies/{mp_id}` did the same. A 500 is retried by the dashboard
client and toasts „nepavyko įkelti"; a 404 is what it renders as „MP not found".

Asserted over the route table rather than a list of paths, so a new route with
an id in its path is covered the day it is added.
"""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from backend.main import app

# Path parameters that are free-form keys, not database ids: the summaries and
# their revision history are keyed by whatever the entity's own id is (a vote
# number, a bill number), and methodology by its metric name. A malformed one
# simply matches nothing, which those routes already answer without a 500.
TEXT_KEYED = {"metric_key", "entity_type", "entity_id"}

MALFORMED = ("not-a-uuid", "1' OR '1'='1", "123")


def _id_routes():
    for route in app.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods:
            continue
        params = set(re.findall(r"{(\w+)}", route.path)) - TEXT_KEYED
        if params:
            yield route.path, params


def test_the_route_table_has_id_routes_to_check():
    paths = {p for p, _ in _id_routes()}
    assert "/api/v2/heroes/{mp_id}" in paths
    assert "/api/mps/{mp_id}/votes" in paths
    assert "/api/votes/{vote_id}" in paths


# "123" is a well-formed vote id, and 2**31 is the first that is not.
CASES = [
    (path, params, bad)
    for path, params in _id_routes()
    for bad in MALFORMED + ("2147483648",)
    if not (params == {"vote_id"} and bad == "123")
]


@pytest.mark.parametrize("path,params,bad", CASES)
def test_a_malformed_id_is_a_404_with_problem_details(path, params, bad):
    url = path
    for p in params:
        url = url.replace("{" + p + "}", bad)
    resp = TestClient(app, raise_server_exceptions=False).get(url)
    assert resp.status_code == 404, f"{url}: {resp.status_code} {resp.text[:200]}"
    body = resp.json()
    assert body["status"] == 404
    assert body["title"] and body["detail"]
