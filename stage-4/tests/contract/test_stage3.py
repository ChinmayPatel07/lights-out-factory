"""Stage 3: `requires` on releases, `via` on exposures, and reading the past with `as_of`."""
import pytest

from contract_api import (ADVISORY, FEED, OPS, T1, T2, get, invalid, ok, post, refused, release,
                          scan)

ANY = {"introduced": None, "fixed": None}


def requirement(package, introduced=None, fixed=None):
    return {"package": package, "range": {"introduced": introduced, "fixed": fixed}}


def publish(package, *requires, version="1.0.0", day=0, **extra):
    return post("/releases", FEED, {"package": package, "version": version, "day": day,
                                    "requires": list(requires), **extra})


@pytest.mark.parametrize("requires", [
    None, {}, "libz", [None], [[]],
    [requirement(f"p{n}") for n in range(11)],
    [{"package": "libz"}], [{"range": ANY}],
    [{**requirement("libz"), "extra": 1}],
    [{"package": "libz", "range": None}],
    [{"package": "libz", "range": {"introduced": None}}],
    [{"package": "libz", "range": {**ANY, "extra": 1}}],
    [requirement("Libz")],
    [requirement("app")],
    [requirement("libz"), requirement("libz", "1.0.0")],
    [requirement("libz", "2.0.0", "2.0.0")],
    [requirement("libz", "2.0.0", "1.0.0")],
    [requirement("libz", "1.0")],
])
def test_bad_requires(requires):
    invalid(post("/releases", FEED,
                 {"package": "app", "version": "1.0.0", "day": 0, "requires": requires}))


def test_requires_is_checked_in_the_releases_ecosystem():
    invalid(publish("app", requirement("libz", "1.0-rc.1"), ecosystem="plain"))
    ok(publish("app", requirement("libz", "2.0rc1", "2.0"), ecosystem="heron", version="1.0"), 201)


def test_release_record_shows_requires_as_given():
    listed = [requirement(f"p{n}", "1.0.0") for n in range(9, -1, -1)]
    assert ok(publish("app", *listed), 201).json()["release"]["requires"] == listed
    assert ok(release("1.0.0"), 201).json()["release"]["requires"] == []
    refused(publish("app"), 409, "already_released")


def fleet_with_a_chain():
    """app -> mid -> libz, worker -> libz; `a` and `b` require each other and libq."""
    ok(publish("libz"), 201)
    ok(publish("libz", version="2.0.0"), 201)
    ok(publish("mid", requirement("libz", "5.0.0")), 201)    # does not hold: still a path
    ok(publish("app", requirement("mid")), 201)
    ok(publish("worker", requirement("libz")), 201)
    ok(publish("worker", version="2.0.0"), 201)
    ok(publish("a", requirement("b"), requirement("libq")), 201)
    ok(publish("b", requirement("a")), 201)
    ok(publish("libq"), 201)
    ok(post("/advisories", FEED, {**ADVISORY, "ranges": [{"introduced": None,
                                                          "fixed": "2.0.0"}]}), 201)
    ok(post("/advisories", FEED, {**ADVISORY, "advisory_id": "A2", "package": "libq",
                                  "ranges": [ANY]}), 201)


def vias(token=OPS, query=""):
    listed = ok(get(f"/exposures{query}", token), 200).json()["exposures"]
    return {(e["deployment_id"], e["package"]): e["via"] for e in listed}


def test_via():
    fleet_with_a_chain()
    ok(scan("d1", {"libz": "1.0.0", "mid": "1.0.0", "app": "1.0.0", "worker": "1.0.0",
                   "a": "1.0.0", "b": "1.0.0", "libq": "1.0.0"}), 200)
    ok(scan("d2", {"libz": "1.0.0", "worker": "2.0.0"}), 200)
    assert vias() == {("d1", "libz"): ["app", "worker"], ("d1", "libq"): [],
                      ("d2", "libz"): ["libz"]}


def test_as_of_reads_that_day():
    fleet_with_a_chain()
    ok(scan("d1", {"libz": "1.0.0", "worker": "1.0.0"}, day=2), 200)
    ok(post("/advisories/A1/exploited", FEED, {"day": 4}), 200)
    ok(post("/deployments/d1/changes", OPS, {"day": 4, "criticality": 5, "windows": [6]}), 200)
    ok(scan("d1", {"libz": "2.0.0"}, day=40), 200)

    assert vias(query="?as_of=1") == {}
    then = ok(get("/exposures?as_of=2", OPS), 200).json()
    assert then["has_more"] is False
    assert [(e["version"], e["via"], e["exploited"], e["overdue"]) for e in then["exposures"]] \
        == [("1.0.0", ["worker"], False, False)]
    late = ok(get("/exposures?as_of=39", OPS), 200).json()["exposures"][0]
    assert late["exploited"] and late["overdue"] and late["fix_by"] == 32
    assert vias(query="?as_of=40") == {} == vias()

    assert ok(get("/summary?as_of=2", OPS), 200).json() == {
        "day": 2, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 3 * 75}
    assert ok(get("/summary?as_of=39", OPS), 200).json() == {
        "day": 39, "open_exposures": 1, "overdue": 1, "exploited_open": 1, "risk": 5 * 75 * 50}

    before = ok(get("/deployments/d1?as_of=1", T1), 200).json()["deployment"]
    assert (before["criticality"], before["windows"], before["packages"],
            before["last_scan_day"]) == (3, [0, 3], [], None)
    after = ok(get("/deployments/d1?as_of=4", OPS), 200).json()["deployment"]
    assert (after["criticality"], after["windows"], after["last_scan_day"]) == (5, [6], 2)
    assert [p["version"] for p in after["packages"]] == ["1.0.0", "1.0.0"]


def test_as_of_keeps_the_other_parameters_and_team_scope():
    fleet_with_a_chain()
    for deployment in ("d1", "d2"):
        ok(scan(deployment, {"libz": "1.0.0", "libq": "1.0.0"}, day=1), 200)
    ok(scan("d1", {}, day=3), 200)
    ok(scan("d2", {}, day=3), 200)
    assert set(vias(T1, "?as_of=1")) == {("d1", "libz"), ("d1", "libq")}
    assert set(vias(OPS, "?as_of=1&deployment_id=d2")) == {("d2", "libz"), ("d2", "libq")}
    page = ok(get("/exposures?as_of=1&limit=1&after=d1/A1", OPS), 200).json()
    assert [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]] == [("d1", "A2")]
    assert page["has_more"] is True
    assert set(vias(OPS, "?as_of=1&ecosystem=plain")) == set(vias(OPS, "?as_of=1"))
    assert vias(OPS, "?as_of=1&ecosystem=wren") == {}
    refused(get("/exposures?as_of=1&deployment_id=d2", T1), 404, "not_found")
    refused(get("/deployments/d2?as_of=1", T1), 404, "not_found")
    ok(get("/deployments/d2?as_of=1", T2), 200)


PATHS = ["/exposures", "/summary", "/deployments/d1"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("value", ["-1", "+1", "abc", "1.0", "", "%201", "%D9%A1", "5",
                                   "9" * 5000])
def test_bad_as_of(path, value):
    ok(release("1.0.0", day=4), 201)
    invalid(get(f"{path}?as_of={value}", OPS))


@pytest.mark.parametrize("path", PATHS)
def test_as_of_bounds(path):
    ok(get(f"{path}?as_of=0", OPS), 200)
    huge = 10**30
    ok(release("1.0.0", day=huge), 201)
    ok(get(f"{path}?as_of={huge}", OPS), 200)
    ok(get(f"{path}?as_of=7", OPS), 200)
    invalid(get(f"{path}?as_of={huge + 1}", OPS))


def test_as_of_is_checked_after_token_permission_and_ids():
    refused(get("/summary?as_of=x"), 401, "unauthenticated")
    refused(get("/summary?as_of=x", T1), 403, "forbidden")
    refused(get("/deployments/zz?as_of=x", OPS), 404, "not_found")
    refused(get("/deployments/d2?as_of=x", T1), 404, "not_found")
    refused(get("/exposures?deployment_id=zz&as_of=x", OPS), 404, "not_found")
