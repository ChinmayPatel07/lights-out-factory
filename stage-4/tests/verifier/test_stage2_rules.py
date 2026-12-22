"""Ecosystems, yanks, freezes and shared slots at their corners."""
import json

import pytest

from v_client import FEED, OPS, SCANNER

ALL_DAYS = list(range(7))


def fleet(api, count=5):
    api.reset(deployments=[(f"d{i}", "t1" if i % 2 else "t2", 3, ALL_DAYS)
                           for i in range(1, count + 1)])


def ok(r, status=201):
    assert r.status == status, r
    return r


def planned(r):
    ok(r)
    return {(u["deployment_id"], u["ecosystem"], u["package"]): u["version"]
            for u in r.body["plan"]["upgrades"]}


def heron_fleet(api):
    fleet(api)
    for version in ("1.0", "2.0", "2.1"):
        ok(api.release("heron/libz", version))
    for version in ("1.0", "2.0"):
        ok(api.release("crane/libz", version))
    ok(api.advisory("H1", "heron/libz", [(None, "2.0")]))
    ok(api.advisory("H2", "heron/libz", [("2.0.0", "2.1")]))
    ok(api.advisory("C1", "crane/libz", [(None, "2.0")]))
    return api


def test_shared_slots_as_the_specification_counts_them(api):
    heron_fleet(api)
    for d in ("d1", "d2", "d3"):
        ok(api.scan(d, {"heron/libz": "1.0"}), 200)
    ok(api.scan("d4", {"heron/libz": "2.0"}), 200)
    ok(api.scan("d5", {"crane/libz": "1.0"}), 200)
    got = planned(api.plan(0, 3))
    assert len(got) == 5, got
    assert got[("d4", "heron", "libz")] == "2.1" and got[("d5", "crane", "libz")] == "2.0"
    two = planned(api.plan(1, 2))
    slots = {(e, p, v) for (_, e, p), v in two.items()}
    assert len(slots) == 2, two
    for d in ("d1", "d2", "d3"):  # one slot taken by d1's version must carry all three
        if (d, "heron", "libz") in two:
            assert all((x, "heron", "libz") in two for x in ("d1", "d2", "d3")), two
    assert planned(api.plan(2, 0)) == {}


def test_plain_upgrades_never_share(api):
    fleet(api)
    ok(api.release("p", "1.0.0"))
    ok(api.release("p", "2.0.0"))
    ok(api.advisory("A", "p", [(None, "2.0.0")]))
    for i in range(1, 6):
        ok(api.scan(f"d{i}", {"p": "1.0.0"}), 200)
    assert len(planned(api.plan(0, 3))) == 3
    assert len(planned(api.plan(1, 5))) == 5


def test_yank(api):
    heron_fleet(api)
    ok(api.scan("d1", {"heron/libz": "1.0"}), 200)
    r = ok(api.yank("heron/libz", "2.1.0", 3), 200)
    assert r.body == {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.1",
                               "day": 3}}
    assert api.yank("heron/libz", "2.1", 3).code == "already_yanked"
    assert api.yank("heron/libz", "9.9", 3).code == "unknown_release"
    assert api.yank("plain/libz", "1.0.0", 3).code == "unknown_release"
    assert api.release("heron/libz", "2.1", 3).code == "already_released"
    assert planned(api.plan(3, 5)) == {("d1", "heron", "libz"): "2.0"}
    ok(api.scan("d2", {"heron/libz": "2.1.0"}, 4), 200)  # a scan may report a yanked one
    ok(api.yank("heron/libz", "2.0", 4), 200)
    assert planned(api.plan(4, 5)) == {}
    assert len(api.exposures()) == 1  # a yank changes no exposure
    for token, status in ((OPS, 403), (SCANNER, 403), ("tok-t1", 403), ("nobody", 401)):
        r = api.post("/yanks", {"package": "p", "version": "1.0.0", "day": 4}, token=token)
        assert r.status == status, (token, r)


def test_freeze_days_are_inclusive_and_add_up(api):
    fleet(api, 2)
    ok(api.release("p", "1.0.0"))
    ok(api.release("p", "2.0.0"))
    ok(api.advisory("A", "p", [(None, "2.0.0")]))
    ok(api.scan("d1", {"p": "1.0.0"}), 200)
    r = ok(api.freeze("d1", 2, 3, 1))
    assert r.body == {"freeze": {"deployment_id": "d1", "from": 2, "until": 3, "day": 1}}
    ok(api.freeze("d1", 5, 5, 1, token="tok-t1"))
    before = api.summary()
    for day, frozen in zip(range(1, 8), [False, True, True, False, True, False, False]):
        assert bool(planned(api.plan(day, 5))) is not frozen, day
    assert api.summary()["open_exposures"] == before["open_exposures"] == 1


def test_freeze_refusals(api):
    fleet(api, 2)  # d1 belongs to t1, d2 to t2
    body = {"deployment_id": "d1", "from": 5, "until": 5, "day": 5}
    for wrong in ({"from": 4}, {"until": 4}, {"from": True}, {"from": "5"}, {"until": None},
                  {"deployment_id": "no/slash"}, {"deployment_id": None}, {"x": 1}):
        r = api.post("/freezes", {**body, **wrong}, token=OPS)
        assert (r.status, r.code) == (422, "validation_failed"), (wrong, r)
    for token in (FEED, SCANNER):
        assert api.post("/freezes", body, token=token).status == 403
    assert api.post("/freezes", body, token="nobody").status == 401
    other = api.post("/freezes", body, token="tok-t2", key="k")
    assert (other.status, other.code) == (404, "not_found")
    assert api.post("/freezes", {**body, "deployment_id": "zz"}, token=OPS).status == 404
    assert api.post("/freezes", body, token=OPS).status == 201
    r = api.post("/freezes", {**body, "deployment_id": "zz", "day": 1}, token=OPS)
    assert r.code == "stale_time", r  # D-12: the 404 is decided after stale_time
    again = api.post("/freezes", body, token="tok-t2", key="k")
    assert (again.status, again.raw) == (other.status, other.raw)
    # D-13: each team has its own keys
    assert api.post("/freezes", body, token="tok-t1", key="k").status == 201
    assert api.call("POST", "/freezes", body, token=OPS).status == 422  # no key


def test_team_keys_follow_a_new_token(api):
    fleet(api, 2)
    body = {"deployment_id": "d1", "from": 0, "until": 1, "day": 0}
    first = ok(api.post("/freezes", body, token="tok-t1", key="f"))
    ok(api.post("/tokens", {"team_id": "t1", "token": "t1-new", "day": 0}), 200)
    again = api.post("/freezes", body, token="t1-new", key="f")
    assert (again.status, again.raw) == (201, first.raw)


@pytest.mark.parametrize("bad", [None, "", "Plain", "pip", "plain ", 1, ["plain"]])
def test_unknown_ecosystem_is_refused_everywhere(api, bad):
    fleet(api, 1)
    ok(api.release("p", "1.0.0"))
    entry = {"ecosystem": bad, "package": "p", "version": "1.0.0"}
    for path, token, body in (
            ("/releases", FEED, {**entry, "day": 0}), ("/yanks", FEED, {**entry, "day": 0}),
            ("/advisories", FEED, {"advisory_id": "A", "ecosystem": bad, "package": "p",
                                   "ranges": [{"introduced": None, "fixed": None}],
                                   "severity": 1, "likelihood": 1, "day": 0}),
            ("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [entry]})):
        r = api.post(path, body, token=token)
        assert (r.status, r.code) == (422, "validation_failed"), (path, bad, r)


def test_ecosystem_query_and_scan_duplicates(api):
    fleet(api, 1)
    for q in ("ecosystem=", "ecosystem=pip", "ecosystem=Wren"):
        r = api.get("/exposures?" + q)
        assert (r.status, r.code) == (422, "validation_failed"), (q, r)
    assert api.get("/exposures?ecosystem=pip&deployment_id=zz").status == 404  # D-14
    ok(api.release("p", "1.0.0"))
    ok(api.release("wren/p", "1.0.0"))
    r = api.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"package": "p", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "p", "version": "1.0.0"}]}, token=SCANNER)
    assert r.status == 422, r
    ok(api.scan("d1", {"wren/p": "1.0.0+b", "plain/p": "1.0.0"}), 200)
    got = api.get("/deployments/d1").body["deployment"]["packages"]
    assert got == [{"ecosystem": "plain", "package": "p", "version": "1.0.0"},
                   {"ecosystem": "wren", "package": "p", "version": "1.0.0+b"}]


def test_a_rewritten_version_keeps_the_exposure_and_shows_the_new_text(api):
    fleet(api, 1)
    ok(api.release("crane/p", "1.0"))
    ok(api.advisory("A", "crane/p", [("0:1.0-0", None)]))
    ok(api.scan("d1", {"crane/p": "1.00"}, 2), 200)
    ok(api.scan("d1", {"crane/p": "0:1.0-0"}, 9), 200)
    [row] = api.exposures()
    assert (row["opened_day"], row["version"]) == (2, "0:1.0-0")


@pytest.mark.parametrize("ecosystem,a,b", [("plain", "1.0.0", "1.0.0"), ("wren", "1.0.0+a", "1.0.0+b"),
                                           ("heron", "2", "0!2.0.0"), ("crane", "1.0", "0:1.00-0")])
def test_a_range_needs_two_different_versions(api, ecosystem, a, b):
    api.reset()
    r = api.advisory("A", f"{ecosystem}/p", [(a, b)])
    assert (r.status, r.code) == (422, "validation_failed"), r


def test_new_state_survives_export_import_and_replays(api):
    heron_fleet(api)
    ok(api.scan("d1", {"heron/libz": "1.0"}), 200)
    log = []
    for path, token, body in (
            ("/yanks", FEED, {"ecosystem": "heron", "package": "libz", "version": "2.1", "day": 1}),
            ("/freezes", "tok-t1", {"deployment_id": "d1", "from": 2, "until": 4, "day": 1}),
            ("/plans", OPS, {"day": 1, "slots": 3})):
        r = api.post(path, body, token=token, key="x" + path)
        log.append((path, token, body, r.status, r.raw))
    document = api.export()
    api.reset()
    ok(api.call("POST", "/_test/import", raw=json.dumps(document, sort_keys=True).encode()), 204)
    for path, token, body, status, raw in log:
        r = api.post(path, body, token=token, key="x" + path)
        assert (r.status, r.raw) == (status, raw), (path, r)
    assert api.yank("heron/libz", "2.1", 2).code == "already_yanked"
    assert planned(api.plan(3, 5)) == {}
    assert planned(api.plan(5, 5)) == {("d1", "heron", "libz"): "2.0"}
