"""Spec §3-§4, §6-§11: every body and query, and the state refusals."""
import copy

import pytest

from contract_api import (ADVISORY, FEED, OPS, RESET, SCANNER, T1, call, get, invalid, ok, post,
                          refused, release, scan, seed)

MISSING = object()
BAD_DAYS = [-1, 1.5, 1.0, "1", True, None, MISSING, [], {}]
BAD_VERSIONS = ["1.0", "1.0.0.0", "01.0.0", "1.00.0", "1.0.0 ", " 1.0.0", "1.0.0\n", "v1.0.0",
                "1.0.0-rc1", "-1.0.0", "+1.0.0", "1..0", "", "1000000000.0.0", "１.0.0",
                "١.0.0", "1_0.0.0", 1, None, ["1.0.0"]]
BAD_PACKAGES = ["", "Libz", "-libz", "lib_z", "lib.z", "libz\n", "a" * 65, 7, None]
BAD_IDS = ["", "a b", "a/b", "A1\n", "a" * 65, "é", 7, None]

RELEASE = {"package": "libz", "version": "3.0.0", "day": 0}


def bodies(base, field, values):
    for value in values:
        body = copy.deepcopy(base)
        if value is MISSING:
            del body[field]
        else:
            body[field] = value
        yield body


def all_invalid(path, token, cases):
    for body in cases:
        response = post(path, token, body)
        assert response.status == 422, (body, response)
        invalid(response)


RAW = [b"", b"{", b"null", b"[]", b'"x"', b"1", b"\xff\xfe", b"[" * 100000,
       b'{"day":' + b"9" * 6000 + b"}", b'{"day":NaN,"slots":1}', b'{"day":Infinity,"slots":1}']


@pytest.mark.parametrize("path,token", [
    ("/releases", FEED), ("/advisories", FEED), ("/deployments/d1/scans", SCANNER),
    ("/deployments/d1/changes", OPS), ("/plans", OPS), ("/tokens", OPS),
])
def test_malformed_bodies(path, token):
    for raw in RAW:
        response = post(path, token, raw=raw)
        assert response.status == 422, (raw[:40], response)
        invalid(response)


def test_release_validation():
    all_invalid("/releases", FEED, [
        *bodies(RELEASE, "day", BAD_DAYS),
        *bodies(RELEASE, "version", [*BAD_VERSIONS, MISSING]),
        *bodies(RELEASE, "package", [*BAD_PACKAGES, MISSING]),
        {**RELEASE, "extra": 1},
    ])


def test_release_edges_accepted():
    for version in ("0.0.0", "999999999.999999999.999999999", "10.0.1"):
        ok(release(version), 201)
    echo = ok(release("1.0.0", package="a" * 64, day=2), 201).json()
    assert echo == {"release": {"ecosystem": "plain", "package": "a" * 64,
                                "version": "1.0.0", "day": 2, "requires": []}}
    refused(release("0.0.0", day=2), 409, "already_released")


def test_advisory_validation():
    one = {"introduced": None, "fixed": "1.0.0"}
    bad_ranges = [
        [], [one] * 11, None, {}, [None], [[]],
        [{"introduced": "1.0.0", "fixed": "1.0.0"}],
        [{"introduced": "1.10.0", "fixed": "1.9.0"}],
        [{"introduced": "1.0.0"}],
        [{"fixed": "1.0.0"}],
        [{**one, "extra": 1}],
        [{"introduced": "1.0", "fixed": None}],
    ]
    all_invalid("/advisories", FEED, [
        *bodies(ADVISORY, "day", BAD_DAYS),
        *bodies(ADVISORY, "advisory_id", [*BAD_IDS, MISSING]),
        *bodies(ADVISORY, "package", [*BAD_PACKAGES, MISSING]),
        *bodies(ADVISORY, "ranges", [*bad_ranges, MISSING]),
        *bodies(ADVISORY, "severity", [-1, 101, 50.0, "50", True, None, MISSING]),
        *bodies(ADVISORY, "likelihood", [-1, 1001, 1.5, "1", True, None, MISSING]),
        {**ADVISORY, "exploited_day": None},
    ])


def test_advisory_accepted_shape_and_flag():
    body = {**ADVISORY, "advisory_id": "A.b:c_d-1", "package": "unreleased", "severity": 0,
            "likelihood": 1000, "ranges": [{"introduced": None, "fixed": None}] * 10, "day": 3}
    want = {k: v for k, v in body.items() if k != "day"}
    want.update(ecosystem="plain", published_day=3, exploited_day=None, amended_day=None,
                withdrawn_day=None)
    assert ok(post("/advisories", FEED, body), 201).json() == {"advisory": want}
    refused(post("/advisories", FEED, body), 409, "already_exists")
    path = f"/advisories/{body['advisory_id']}"
    assert ok(get(path, OPS), 200).json() == {"advisory": want}
    all_invalid(f"{path}/exploited", FEED,
                [*bodies({"day": 3}, "day", BAD_DAYS), {"day": 3, "extra": 1}])
    flagged = ok(post(f"{path}/exploited", FEED, {"day": 9}), 200).json()
    assert flagged == {"advisory": {**want, "exploited_day": 9}}
    refused(post(f"{path}/exploited", FEED, {"day": 9}), 409, "already_exploited")


def test_unknown_advisory():
    refused(get("/advisories/zz", OPS), 404, "not_found")
    refused(post("/advisories/zz/exploited", FEED, {"day": 0}), 404, "not_found")


def test_scan_validation():
    ok(release("1.0.0"), 201)
    item = {"package": "libz", "version": "1.0.0"}
    base = {"day": 0, "packages": [item]}
    all_invalid("/deployments/d1/scans", SCANNER, [
        *bodies(base, "day", BAD_DAYS),
        *bodies(base, "packages", [None, {}, "libz", [None], [[]], [item, item],
                                   [item, {**item, "version": "2.0.0"}],
                                   [{"package": "libz"}], [{"version": "1.0.0"}],
                                   [{**item, "extra": 1}], [{**item, "version": "1.0"}],
                                   [{**item, "package": "Libz"}], MISSING]),
        {**base, "extra": 1},
    ])
    assert ok(get("/deployments/d1", OPS), 200).json()["deployment"]["last_scan_day"] is None


def test_scan_unknown_release_changes_nothing():
    ok(release("1.0.0"), 201)
    ok(scan("d1", {"libz": "1.0.0"}, day=1), 200)
    for packages in ({"libz": "2.0.0"}, {"ghost": "1.0.0"}):
        refused(scan("d1", packages, day=5), 409, "unknown_release")
    got = ok(get("/deployments/d1", T1), 200).json()
    assert got == {"deployment": {
        "deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3],
        "packages": [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}],
        "last_scan_day": 1}}
    assert ok(scan("d1", {}, day=1), 200).json()["deployment"]["packages"] == []


def test_scan_lists_packages_in_order():
    for name in ("b", "a-1", "a1"):
        ok(release("1.0.0", package=name), 201)
    got = ok(scan("d1", {"b": "1.0.0", "a1": "1.0.0", "a-1": "1.0.0"}), 200).json()
    assert [p["package"] for p in got["deployment"]["packages"]] == ["a-1", "a1", "b"]


def test_change_validation():
    path = "/deployments/d1/changes"
    base = {"day": 0, "criticality": 2, "windows": [1]}
    all_invalid(path, OPS, [
        {"day": 0},
        *bodies(base, "day", BAD_DAYS),
        *bodies(base, "criticality", [0, 6, 2.0, "2", True, None]),
        *bodies(base, "windows", [[], [7], [-1], [1, 1], [1.0], [True], ["1"], None, 1]),
        {**base, "team_id": "t2"},
    ])
    got = ok(post(path, OPS, {"day": 0, "windows": [6, 0]}), 200).json()["deployment"]
    assert got["criticality"] == 3 and got["windows"] == [6, 0]
    refused(post("/deployments/zz/changes", OPS, base), 404, "not_found")


def test_plan_validation_and_one_per_day():
    all_invalid("/plans", OPS, [
        *bodies({"day": 0, "slots": 1}, "day", BAD_DAYS),
        *bodies({"day": 0, "slots": 1}, "slots", [-1, 1001, 1.0, "1", True, None, MISSING]),
        {"day": 0, "slots": 1, "extra": 1},
    ])
    plan = ok(post("/plans", OPS, {"day": 2, "slots": 1000}), 201).json()
    assert plan == {"plan": {"day": 2, "slots": 1000, "upgrades": []}}
    refused(post("/plans", OPS, {"day": 2, "slots": 0}), 409, "already_planned")


@pytest.mark.parametrize("query", [
    "limit=0", "limit=501", "limit=-1", "limit=abc", "limit=1.0", "limit=", "limit=%201",
    "after=d1", "after=d1/A1/x", "after=/A1", "after=d1/", "after=", "after=d%201/A1",
])
def test_exposure_query_validation(query):
    invalid(get(f"/exposures?{query}", OPS))


def test_exposure_paging_and_filter():
    seed()
    first = ok(get("/exposures?limit=1", OPS), 200).json()
    assert [e["deployment_id"] for e in first["exposures"]] == ["d1"] and first["has_more"]
    for after in ("d1/A1", "d1%2FA1", "d1/zzz"):
        rest = ok(get(f"/exposures?limit=500&after={after}", OPS), 200).json()
        assert [e["deployment_id"] for e in rest["exposures"]] == ["d2"], after
        assert rest["has_more"] is False
    only = ok(get("/exposures?deployment_id=d2", OPS), 200).json()
    assert [e["deployment_id"] for e in only["exposures"]] == ["d2"]
    for query in ("deployment_id=zz", "deployment_id=zz&limit=0"):
        refused(get(f"/exposures?{query}", OPS), 404, "not_found")


def bad_resets():
    def edit(change):
        body = copy.deepcopy(RESET)
        change(body)
        return body

    yield edit(lambda b: b.pop("teams"))
    yield edit(lambda b: b.pop("ops_token"))
    yield edit(lambda b: b.update(extra=1))
    yield edit(lambda b: b["teams"][0].update(extra=1))
    yield edit(lambda b: b["teams"][1].update(team_id="t1"))
    yield edit(lambda b: b["teams"][1].update(token="tok-t1"))
    yield edit(lambda b: b.update(feed_token="tok-ops"))
    yield edit(lambda b: b.update(scanner_token=""))
    yield edit(lambda b: b["deployments"][1].update(deployment_id="d1"))
    yield edit(lambda b: b["deployments"][0].update(team_id="t9"))
    yield edit(lambda b: b["deployments"][0].update(extra=1))
    for field, value in [("criticality", 0), ("criticality", 6), ("criticality", True),
                         ("windows", []), ("windows", [7]), ("windows", [1, 1])]:
        yield edit(lambda b: b["deployments"][0].update({field: value}))


def test_invalid_reset_changes_nothing():
    ok(release("1.0.0"), 201)
    for body in bad_resets():
        response = call("POST", "/_test/reset", body=body, key=None)
        assert response.status == 422, (body, response)
        invalid(response)
    invalid(call("POST", "/_test/reset", raw=b"{", key=None))
    refused(release("1.0.0"), 409, "already_released")
