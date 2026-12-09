"""Charter §1.1/§1.4: a forensic figure the source did not record is null.

`_build_forensic_breakdown` selected `COALESCE(max_deviation_sigma, 0)` and
`COALESCE(speed_anomaly_zscore, 0)`, then `float(... or 0)` on top. Both
sub-objects travel on `/api/v2/heroes/{id}`, the profile's own endpoint, so a
NULL in the source would have reached the reader as a measured 0.0 — and for
the z-score, as status „clean": a check that never ran, clearing someone.

Neither table has rows on production today (their writers were removed
2026-11-14), so this was latent. It is the same defect as
test_benford_unanalysed_is_not_clean.py, one engine over.
"""
import re

from backend import hero_engine

MP = "00000000-0000-0000-0000-000000000000"


class _Cursor:
    def __init__(self, row):
        self.row = row
        self.sql = []

    def execute(self, sql, *a, **k):
        self.sql.append(sql)

    def fetchone(self):
        return self.row

    def fetchall(self):
        return []


def _breakdown(monkeypatch, table, columns, row):
    monkeypatch.setattr(hero_engine, "_table_exists", lambda cur, t: t == table)
    monkeypatch.setattr(hero_engine, "_fetch_table_columns", lambda cur, t: set(columns))
    cur = _Cursor(row)
    return hero_engine._build_forensic_breakdown(MP, cur, 0.0, None), cur


def _no_zeroed_measure(sql, column):
    assert not re.search(rf"COALESCE\(\s*{column}\s*,\s*0\s*\)", sql), (
        f"{column} is coalesced to 0 in a read path: {sql.strip()}"
    )


def test_a_null_sigma_is_null_on_the_wire_not_zero(monkeypatch):
    out, cur = _breakdown(
        monkeypatch, "mp_vote_geometry",
        {"mp_id", "max_deviation_sigma", "anomalous_vote_count", "computed_at"},
        {"max_deviation_sigma": None, "anomalous_vote_count": 3},
    )
    geo = hero_engine.public_breakdown(out)["vote_geometry"]
    assert geo["max_deviation_sigma"] is None
    # The count is NOT NULL in the table and decides the status; it stands.
    assert geo["anomalous_vote_count"] == 3
    assert geo["status"] == "clean"
    for sql in cur.sql:
        _no_zeroed_measure(sql, "max_deviation_sigma")


def test_a_recorded_sigma_still_travels(monkeypatch):
    out, _ = _breakdown(
        monkeypatch, "mp_vote_geometry",
        {"mp_id", "max_deviation_sigma", "anomalous_vote_count"},
        {"max_deviation_sigma": 2.5, "anomalous_vote_count": 3},
    )
    assert out["vote_geometry"]["max_deviation_sigma"] == 2.5


def test_a_null_sigma_without_a_count_is_unavailable_not_clean(monkeypatch):
    """The per-vote table has no count; sigma alone decides, so no sigma means
    nothing was measured."""
    out, cur = _breakdown(
        monkeypatch, "vote_geometry", {"mp_id", "max_deviation_sigma"},
        {"max_deviation_sigma": None},
    )
    assert out["vote_geometry"]["status"] == "unavailable"
    assert out["vote_geometry"]["max_deviation_sigma"] is None
    for sql in cur.sql:
        _no_zeroed_measure(sql, "max_deviation_sigma")


def test_a_null_zscore_is_unavailable_not_clean(monkeypatch):
    out, cur = _breakdown(
        monkeypatch, "amendment_profiles",
        {"politician_id", "speed_anomaly_zscore", "computed_at"},
        {"worst_zscore": None},
    )
    assert out["chrono"]["status"] == "unavailable"
    assert out["chrono"]["worst_zscore"] is None
    for sql in cur.sql:
        _no_zeroed_measure(sql, "speed_anomaly_zscore")


def test_a_member_without_a_chrono_row_is_unavailable_not_clean(monkeypatch):
    out, _ = _breakdown(
        monkeypatch, "amendment_profiles", {"politician_id", "speed_anomaly_zscore"}, None,
    )
    assert out["chrono"]["status"] == "unavailable"


def test_the_list_path_does_not_zero_a_null_sigma():
    row = {"has_geometry_row": True, "geometry_max_deviation_sigma": None,
           "geometry_anomalous_vote_count": 0}
    assert hero_engine._build_geometry_from_row(row)["max_deviation_sigma"] is None
