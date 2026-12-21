"""Exposure lifecycle and the arithmetic edges of days, versions and weights."""
import pytest

from v_client import OPS


def setup(api, severity=75, ranges=(("1.0.0", "2.0.0"),), versions=("1.0.0", "1.5.0", "2.0.0")):
    api.reset()
    for v in versions:
        assert api.release("libz", v).status == 201
    assert api.advisory("A1", "libz", ranges, severity=severity).status == 201


def only(api):
    rows = api.exposures()
    assert len(rows) == 1, rows
    return rows[0]


def test_version_change_inside_keeps_opened_day_and_reopening_is_new(api):
    setup(api)
    api.scan("d1", {"libz": "1.0.0"}, 2)
    api.scan("d1", {"libz": "1.5.0"}, 9)
    e = only(api)
    assert (e["opened_day"], e["fix_by"], e["version"]) == (2, 32, "1.5.0")
    api.scan("d1", {"libz": "2.0.0"}, 10)
    assert api.exposures() == []
    api.scan("d1", {"libz": "1.0.0"}, 10)  # closed and reopened on the same day
    e = only(api)
    assert (e["opened_day"], e["fix_by"]) == (10, 40)


@pytest.mark.parametrize("severity,days", [(100, 7), (90, 7), (89, 30), (70, 30), (69, 90),
                                           (40, 90), (39, 180), (0, 180)])
def test_fix_by_and_overdue_boundary(api, severity, days):
    setup(api, severity=severity)
    api.scan("d1", {"libz": "1.0.0"}, 3)
    assert only(api)["fix_by"] == 3 + days
    api.release("x", "1.0.0", 3 + days)
    assert only(api)["overdue"] is False
    assert api.summary()["risk"] == 3 * severity
    api.release("x", "1.0.1", 4 + days)
    assert only(api)["overdue"] is True
    assert api.summary() == {"day": 4 + days, "open_exposures": 1, "overdue": 1,
                             "exploited_open": 0, "risk": 3 * severity * 5}


def test_exploited_and_overdue_multiply_and_change_keeps_fix_by(api):
    setup(api, severity=95)
    api.scan("d1", {"libz": "1.0.0"}, 0)
    assert api.exploited("A1", 1).status == 200
    assert api.change("d1", 100, criticality=5).status == 200
    e = only(api)
    assert (e["fix_by"], e["overdue"], e["exploited"]) == (7, True, True)
    assert api.summary()["risk"] == 5 * 95 * 50


def test_advisory_before_any_release_opens_on_scan_day(api):
    api.reset()
    assert api.advisory("A1", "later", [(None, None)], day=1).status == 201
    assert api.release("later", "1.0.0", 4).status == 201
    assert api.exposures() == []
    api.scan("d1", {"later": "1.0.0"}, 6)
    assert only(api)["opened_day"] == 6


def test_publication_opens_on_publication_day(api):
    api.reset()
    api.release("libz", "1.0.0")
    api.scan("d1", {"libz": "1.0.0"}, 2)
    api.advisory("A1", "libz", [(None, "1.0.1")], day=20)
    e = only(api)
    assert (e["opened_day"], e["fix_by"]) == (20, 50)


def test_versions_compare_as_numbers(api):
    api.reset()
    for v in ["1.9.0", "1.10.0", "999999999.999999999.999999999", "0.0.0"]:
        assert api.release("libz", v).status == 201
    api.advisory("A1", "libz", [("1.10.0", None)])
    api.scan("d1", {"libz": "1.9.0"})
    assert api.exposures() == []
    api.scan("d1", {"libz": "999999999.999999999.999999999"})
    assert len(api.exposures()) == 1


@pytest.mark.parametrize("bad", ["1.0", "01.0.0", "1.00.0", "1.0.0 ", " 1.0.0", "1.0.0\n",
                                 "1.0.0-rc1", "1000000000.0.0", "١.0.0", "+1.0.0",
                                 "1_0.0.0", "1..0", ""])
def test_version_text_is_exact(api, bad):
    api.reset()
    r = api.release("libz", bad)
    assert (r.status, r.code) == (422, "validation_failed"), (bad, r)
    assert api.summary()["day"] == 0


@pytest.mark.parametrize("field,value", [("package", "libz\n"), ("package", "-a"),
                                         ("package", "A"), ("package", "a" * 65)])
def test_names_are_full_matches(api, field, value):
    api.reset()
    body = {"package": "libz", "version": "1.0.0", "day": 0, field: value}
    r = api.post("/releases", body, token="feed-tok")
    assert r.status == 422, (value, r)


@pytest.mark.parametrize("day", [10 ** 12, 2 ** 63, 10 ** 30])
def test_very_large_days_stay_exact(api, day):
    """The specification gives no upper bound on a day."""
    setup(api)
    r = api.scan("d1", {"libz": "1.0.0"}, day)
    assert r.status == 200, r
    e = only(api)
    assert (e["opened_day"], e["fix_by"]) == (day, day + 30)
    assert api.summary()["day"] == day
    assert api.importing(api.export()).status == 204
    assert only(api)["fix_by"] == day + 30


def test_refusals_do_not_raise_the_day(api):
    setup(api)
    for r in (api.release("libz", "1.0.0", 50), api.advisory("A1", "libz", [(None, None)], day=50),
              api.scan("d1", {"libz": "9.9.9"}, 50), api.plan(50, -1)):
        assert r.status in (409, 422), r
    assert api.summary()["day"] == 0
    assert api.release("libz", "3.0.0", 0).status == 201


def test_scan_refusal_changes_nothing(api):
    setup(api)
    api.scan("d1", {"libz": "1.0.0"}, 1)
    before = api.get("/deployments/d1").body
    assert api.scan("d1", {"libz": "2.0.0", "ghost": "1.0.0"}, 5).code == "unknown_release"
    assert api.get("/deployments/d1").body == before
    assert len(api.exposures()) == 1


def test_after_is_a_pair_not_a_string(api):
    """'d1' sorts before 'd1.x', although 'd1/' sorts after 'd1.'."""
    api.reset(deployments=[("d1", "t1", 1, [0]), ("d1.x", "t1", 1, [0])])
    api.release("libz", "1.0.0")
    for a in ("A", "A.b", "B"):
        api.advisory(a, "libz", [(None, None)])
    api.scan("d1", {"libz": "1.0.0"})
    api.scan("d1.x", {"libz": "1.0.0"})
    keys = [(e["deployment_id"], e["advisory_id"]) for e in api.exposures(limit=1)]
    assert keys == sorted(keys) and len(keys) == 6
    for after, expect in [("d1/A", keys[1:]), ("d1/B", keys[3:]), ("d0/zz", keys),
                          ("d1/zzz", keys[3:]), ("zz/A", [])]:
        r = api.get(f"/exposures?after={after}", token=OPS)
        assert r.status == 200, r
        got = [(e["deployment_id"], e["advisory_id"]) for e in r.body["exposures"]]
        assert got == expect, after


def test_has_more_at_the_exact_limit(api):
    setup(api)
    api.scan("d1", {"libz": "1.0.0"})
    api.scan("d2", {"libz": "1.0.0"})
    assert api.get("/exposures?limit=2").body["has_more"] is False
    assert api.get("/exposures?limit=1").body["has_more"] is True
    r = api.get("/exposures?limit=1&after=d1/A1")
    assert r.body["has_more"] is False and len(r.body["exposures"]) == 1
