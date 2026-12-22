"""Stage 3: requirements, `via`, plans that keep requirements holding, and reading the past."""
import json
import os
import random

import pytest

from v_client import FEED, OPS, SCANNER, Container, required
from v_oracle import Oracle, key_of


class Twin:
    """The service and the reference model, told the same things; each answer is compared."""

    def __init__(self, api, deployments, mode="both"):
        self.api, self.o, self.mode = api, Oracle(deployments), mode
        api.reset(deployments=deployments)

    def release(self, package, version, day=0, requires=()):
        assert self.o.release(package, version, day, requires)[0] == 201
        r = self.api.release(package, version, day, list(requires))
        assert r.status == 201 and r.body["release"]["requires"] == required(requires), r

    def yank(self, package, version, day=0):
        want = self.o.yank(package, version, day)[0]
        assert self.api.yank(package, version, day).status == want

    def advisory(self, aid, package, ranges, day=0, severity=75):
        assert self.o.advisory(aid, package, ranges, severity, 100, day)[0] == 201
        r = self.api.advisory(aid, package, ranges, severity, 100, day)
        assert r.status == 201, r

    def scan(self, d, packages, day=0):
        assert self.o.scan(d, packages, day)[0] == 200
        r = self.api.scan(d, packages, day)
        assert r.status == 200, r

    def freeze(self, d, start, until, day):
        assert self.o.freeze(d, start, until, day, None)[0] == 201
        assert self.api.freeze(d, start, until, day).status == 201

    def plan(self, day, slots):
        assert self.o.plan_status(day)[0] == 201
        r = self.api.plan(day, slots)
        assert r.status == 201, r
        upgrades = r.body["plan"]["upgrades"]
        self.o.check_plan(day, slots, upgrades, self.mode)
        return {(u["deployment_id"], u["ecosystem"], u["package"]): u["version"] for u in upgrades}

    def check(self, as_of=None):
        q = {} if as_of is None else {"as_of": as_of}
        assert self.api.exposures(**q) == self.o.exposure_list(as_of=as_of), as_of
        r = self.api.get("/summary" + ("" if as_of is None else f"?as_of={as_of}"))
        assert r.status == 200 and r.body == self.o.summary(as_of), (as_of, r, self.o.summary(as_of))


def fleet(n=2, windows=range(7)):
    return [(f"d{i}", f"t{1 + i % 2}", 3, list(windows)) for i in range(1, n + 1)]


# -- requires -------------------------------------------------------------------------

def rng_(a, b):
    return {"introduced": a, "fixed": b}


BAD_REQUIRES = [
    None, {}, "libz", 1,
    [None], ["libz"],
    [{"package": "libz"}], [{"range": rng_(None, None)}],
    [{"package": "libz", "range": rng_(None, None), "ecosystem": "wren"}],
    [{"package": "libz", "range": rng_(None, None), "x": 1}],
    [{"package": "app", "range": rng_(None, None)}],                       # its own
    [{"package": "libz", "range": rng_(None, None)}] * 2,                  # twice
    [{"package": "Libz", "range": rng_(None, None)}],
    [{"package": "", "range": rng_(None, None)}],
    [{"package": 5, "range": rng_(None, None)}],
    [{"package": "wren/libz", "range": rng_(None, None)}],
    [{"package": "libz", "range": None}], [{"package": "libz", "range": []}],
    [{"package": "libz", "range": {"introduced": None}}],
    [{"package": "libz", "range": {"fixed": None}}],
    [{"package": "libz", "range": {}}],
    [{"package": "libz", "range": {"introduced": None, "fixed": None, "x": None}}],
    [{"package": "libz", "range": rng_("2.0.0", "1.0.0")}],
    [{"package": "libz", "range": rng_("1.0.0", "1.0.0")}],
    [{"package": "libz", "range": rng_("1.0.0+a", "1.0.0+b")}],            # the same version
    [{"package": "libz", "range": rng_("1.0", None)}],                     # not wren
    [{"package": "libz", "range": rng_(1, None)}],
    [{"package": "libz", "range": rng_("", None)}],
    [{"package": f"p{i}", "range": rng_(None, None)} for i in range(11)],
]


@pytest.mark.parametrize("requires", BAD_REQUIRES, ids=lambda r: json.dumps(r)[:60])
def test_bad_requires_is_refused_and_changes_nothing(api, requires):
    api.reset()
    body = {"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 0,
            "requires": requires}
    r = api.post("/releases", body, token=FEED, key="k")
    assert (r.status, r.code) == (422, "validation_failed"), r
    del body["requires"]
    r = api.post("/releases", body, token=FEED, key="k")     # the key was not used up
    assert r.status == 201 and r.body["release"]["requires"] == [], r


def test_requires_at_the_limit_and_order_kept(api):
    api.reset()
    requires = [{"package": f"p{9 - i}", "range": rng_("1.0.0", None)} for i in range(10)]
    body = {"package": "app", "version": "1.0.0", "day": 0, "requires": requires}
    r = api.post("/releases", body, token=FEED, key="k")
    assert r.status == 201 and r.body["release"]["requires"] == requires, r   # none released yet
    assert api.post("/releases", body, token=FEED, key="k").raw == r.raw
    other = {**body, "requires": requires[::-1]}
    r = api.post("/releases", other, token=FEED, key="k")
    assert (r.status, r.code) == (409, "idempotency_key_reuse"), r


# -- via ------------------------------------------------------------------------------

def test_via_follows_requirements_to_the_top(api):
    t = Twin(api, fleet())
    for name, requires in [("libz", ()), ("mid", [("libz", None, None)]),
                           ("api", [("mid", None, None)]),
                           ("worker", [("libz", "9.0.0", None)]),       # does not hold
                           ("c1", [("c2", None, None), ("libz", None, None)]),
                           ("c2", [("c1", None, None)]), ("solo", [("absent", None, None)])]:
        t.release(name, "1.0.0", 0, requires)
    for i, name in enumerate(["libz", "mid", "api", "worker", "c1", "c2", "solo"]):
        t.advisory(f"A{i}", name, [(None, None)])
    everything = {n: "1.0.0" for n in ["libz", "mid", "api", "worker", "c1", "c2", "solo"]}
    t.scan("d1", everything, 1)
    via = {e["package"]: e["via"] for e in api.exposures()}
    assert via == {"libz": ["api", "worker"], "mid": ["api"], "api": ["api"],
                   "worker": ["worker"], "c1": [], "c2": [], "solo": ["solo"]}, via
    t.check()
    t.scan("d1", {n: "1.0.0" for n in ["libz", "c1", "c2"]}, 2)
    assert {e["package"]: e["via"] for e in api.exposures()} == {"libz": [], "c1": [], "c2": []}
    t.scan("d1", {"libz": "1.0.0"}, 3)
    assert [e["via"] for e in api.exposures()] == [["libz"]]
    for day in range(4):
        t.check(day)


def test_via_uses_the_release_that_is_the_same_version(api):
    """A scan may write the version another way; requirements stay the release's."""
    t = Twin(api, fleet())
    t.release("wren/libz", "1.0.0")
    t.release("wren/app", "1.0.0+build.1", 0, [("libz", None, None)])
    t.advisory("A", "wren/libz", [(None, None)])
    t.scan("d1", {"wren/libz": "1.0.0+x", "wren/app": "1.0.0"}, 1)
    assert api.exposures()[0]["via"] == ["app"]
    t.release("libz", "1.0.0", 1)              # plain libz is another package
    t.scan("d2", {"libz": "1.0.0", "wren/libz": "1.0.0"}, 2)
    t.check()


# -- plans ----------------------------------------------------------------------------

def bundle(t, eco, deployments, day=0):
    """The specification's example."""
    p = lambda name: f"{eco}/{name}"
    for version in ("1.0.0", "1.1.0", "2.0.0"):
        t.release(p("libz"), version, day)
    t.release(p("api"), "1.0.0", day, [("libz", None, "1.1.0")])
    t.release(p("api"), "2.0.0", day, [("libz", "1.1.0", None)])
    t.release(p("worker"), "1.0.0", day, [("libz", None, "1.1.0")])
    t.release(p("worker"), "2.0.0", day, [("libz", "1.1.0", "2.0.0")])
    t.advisory("A1", p("libz"), [(None, "1.1.0")], day, severity=95)
    for d in deployments:
        t.scan(d, {p(n): "1.0.0" for n in ("libz", "api", "worker")}, day)


@pytest.mark.parametrize("eco", ["plain", "wren"])
def test_the_specification_bundle(api, eco):
    t = Twin(api, fleet(1))
    bundle(t, eco, ["d1"])
    assert t.plan(0, 2) == {}
    assert t.plan(1, 3) == {("d1", eco, "libz"): "1.1.0", ("d1", eco, "api"): "2.0.0",
                            ("d1", eco, "worker"): "2.0.0"}


def test_a_shared_bundle_takes_its_slots_once(api):
    t = Twin(api, fleet(6))
    bundle(t, "wren", [f"d{i}" for i in range(1, 7)])
    plan = t.plan(0, 3)      # rules 3 and 4 are checked by `plan`; more upgrades ride free
    assert len(plan) >= 3 and set(plan.values()) == {"1.1.0", "2.0.0"}, plan
    print("upgrades riding on three slots:", len(plan), "of 18")


def test_a_plain_bundle_needs_slots_of_its_own_each_time(api):
    t = Twin(api, fleet(4))
    bundle(t, "plain", [f"d{i}" for i in range(1, 5)])
    assert len(t.plan(0, 7)) == 6           # two whole sets, the seventh slot fits no third


def test_yanked_member_of_a_bundle(api):
    t = Twin(api, fleet(1))
    bundle(t, "plain", ["d1"])
    t.yank("plain/worker", "2.0.0")
    assert t.plan(0, 10) == {}
    t.release("plain/worker", "3.0.0", 1, [("libz", "2.0.0", None)])
    plan = t.plan(1, 10)
    assert plan[("d1", "plain", "libz")] == "2.0.0" and len(plan) == 3, plan


def test_requirement_on_a_package_the_deployment_does_not_run(api):
    t = Twin(api, fleet(1))
    t.release("app", "1.0.0")
    t.release("app", "2.0.0", 0, [("newdep", None, None)])
    t.release("newdep", "1.0.0")
    t.advisory("A", "app", [(None, "2.0.0")])
    t.scan("d1", {"app": "1.0.0"})
    assert t.plan(0, 10) == {}


def test_already_broken_requirements_of_others_do_not_block(api):
    t = Twin(api, fleet(1))
    t.release("lib", "1.0.0")
    t.release("app", "1.0.0", 0, [("lib", "5.0.0", None)])          # broken as it runs
    t.release("other", "1.0.0")
    t.release("other", "2.0.0")
    t.advisory("A", "other", [(None, "2.0.0")])
    t.scan("d1", {"lib": "1.0.0", "app": "1.0.0", "other": "1.0.0"})
    assert t.plan(0, 1) == {("d1", "plain", "other"): "2.0.0"}


def dense(api, seed):
    """A few packages that require one another tightly; every plan checked by exhaustion."""
    rng = random.Random(seed)
    n = rng.randrange(1, 5)
    t = Twin(api, [(f"d{i}", "t1", rng.randrange(1, 6), rng.sample(range(7), rng.choice((3, 7, 7))))
                   for i in range(1, n + 1)])
    ecos = rng.choice((["plain"], ["wren"], ["wren"], ["plain", "wren"]))
    packages = [f"{rng.choice(ecos)}/{x}" for x in "abcde"[:rng.randrange(2, 6)]]
    released = {p: 0 for p in packages}
    day, aid = 0, 0

    def release(p):
        released[p] += 1
        number = released[p]
        peers = [key_of(q)[1] for q in packages if q != p and key_of(q)[0] == key_of(p)[0]]
        requires = []
        for q in rng.sample(peers, rng.randrange(min(len(peers), 3) + 1)):
            low = max(0, number + rng.choice((-2, -1, 0, 0, 1)))
            high = low + rng.choice((1, 1, 2, 3))
            requires.append((q, f"{low}.0.0" if low else None,
                             f"{high}.0.0" if rng.random() < .7 else None))
        t.release(p, f"{number}.0.0", day, requires)

    for p in packages:
        for _ in range(rng.randrange(2, 5)):
            release(p)
    for _ in range(rng.randrange(3, 14)):
        for d in t.o.deployments:
            if rng.random() < .6:
                chosen = rng.sample(packages, rng.randrange(1, len(packages) + 1))
                t.scan(d, {p: f"{rng.randrange(1, min(released[p], 3) + 1)}.0.0" for p in chosen},
                       day)
        for _ in range(rng.randrange(3)):
            aid += 1
            low = rng.randrange(1, 4)
            t.advisory(f"A{aid}", rng.choice(packages),
                       [(None if rng.random() < .6 else f"{low}.0.0", f"{low + 1}.0.0")], day,
                       severity=rng.randrange(101))
        roll = rng.random()
        p = rng.choice(packages)
        if roll < .2 and released[p] < 5:
            release(p)
        elif roll < .3:
            t.yank(p, f"{rng.randrange(1, released[p] + 1)}.0.0", day)
        elif roll < .37:
            t.freeze(rng.choice(list(t.o.deployments)), day, day + rng.randrange(3), day)
        t.plan(day, rng.choice((0, 1, 2, 3, 4, 5, 8, 100)))
        t.check()
        t.check(rng.randrange(day + 1))
        day += rng.choice((1, 1, 2, 7))


@pytest.mark.parametrize("seed", range(120))
def test_dense_requirement_plans(api, seed):
    dense(api, seed)


def test_a_long_chain_is_upgraded_together(api):
    """Ten packages in a ring of exact requirements move together or not at all."""
    for eco in ("plain", "wren"):
        t = Twin(api, fleet(1))
        names = [f"p{i}" for i in range(10)]
        for i, name in enumerate(names):
            for major in (1, 2):
                t.release(f"{eco}/{name}", f"{major}.0.0", 0,
                          [(names[(i + 1) % 10], f"{major}.0.0", f"{major + 1}.0.0")])
        t.advisory("A", f"{eco}/p0", [(None, "2.0.0")])
        t.scan("d1", {f"{eco}/{n}": "1.0.0" for n in names})
        r = api.plan(0, 9)
        assert r.status == 201 and r.body["plan"]["upgrades"] == [], r
        r = api.plan(1, 10)
        assert r.status == 201 and len(r.body["plan"]["upgrades"]) == 10, r


# -- as_of ----------------------------------------------------------------------------

BAD_AS_OF = ["", "-1", "-0", "%2B1", "1.0", "1e0", "%201", "1%20", "x", "true", "null",
             "0x1", "%EF%BC%91", "%D9%A1", "6", "1000000000000000000000", "9" * 5000]


def seeded(api):
    t = Twin(api, fleet())
    t.release("p", "1.0.0")
    t.advisory("A1", "p", [(None, None)])
    t.scan("d1", {"p": "1.0.0"}, 2)
    t.scan("d2", {"p": "1.0.0"}, 5)
    return t


@pytest.mark.parametrize("path", ["/summary", "/exposures", "/deployments/d1"])
def test_bad_as_of(api, path):
    seeded(api)
    for bad in BAD_AS_OF:
        r = api.get(f"{path}?as_of={bad}")
        assert (r.status, r.code) == (422, "validation_failed"), (path, bad[:30], r)
    for good in ("0", "5"):
        assert api.get(f"{path}?as_of={good}").status == 200, (path, good)


def test_as_of_check_order(api):
    seeded(api)
    for path in ("/summary", "/exposures", "/deployments/d1"):
        assert api.get(path + "?as_of=x", token=None).status == 401
        assert api.get(path + "?as_of=x", token="nope").status == 401
        assert api.get(path + "?as_of=x", token=SCANNER).status == 403
    assert api.get("/summary?as_of=x", token="tok-t1").status == 403
    assert api.get("/deployments/ghost?as_of=x").status == 404
    assert api.get("/deployments/d1?as_of=x", token="tok-t1").status == 404     # t2's
    assert api.get("/deployments/d1?as_of=999", token="tok-t1").status == 404
    assert api.get("/exposures?deployment_id=d1&as_of=x", token="tok-t1").status == 404
    assert api.get("/exposures?limit=0&as_of=x").status == 422
    assert api.get("/exposures?deployment_id=ghost&as_of=999").status == 404
    r = api.get("/deployments/d2?as_of=1", token="tok-t1")
    assert r.status == 200 and r.body["deployment"]["last_scan_day"] is None, r


def test_the_past_of_a_new_fleet(api):
    t = Twin(api, fleet())
    t.check(0)
    assert api.get("/summary?as_of=1").status == 422
    r = api.get("/deployments/d1?as_of=0")
    assert r.status == 200 and r.body == {"deployment": t.o.deployment("d1", 0)}, r
    t.o.release("p", "1.0.0", 4)
    assert api.release("p", "1.0.0", 4).status == 201
    for day in range(5):
        t.check(day)
    assert api.release("p", "1.0.0", 9).status == 409      # refused: the highest day stays 4
    assert api.get("/summary?as_of=5").status == 422


def test_huge_and_sparse_days_survive_restart_and_transfer(box):
    far = 10 ** 15
    t = Twin(box.api, fleet(3))
    t.release("p", "1.0.0")
    t.release("p", "2.0.0")
    t.advisory("A1", "p", [(None, "2.0.0")], severity=95)
    t.scan("d1", {"p": "1.0.0"}, 3)
    t.scan("d2", {"p": "1.0.0"}, far)
    assert t.o.change("d1", far + 5, criticality=5, windows=[1])[0] == 200
    assert box.api.change("d1", far + 5, criticality=5, windows=[1]).status == 200
    assert t.o.exploited("A1", far + 9)[0] == 200
    assert box.api.exploited("A1", far + 9).status == 200
    t.scan("d1", {"p": "2.0.0"}, far + 9)
    days = [0, 2, 3, 4, 10, 11, far - 1, far, far + 4, far + 5, far + 8, far + 9]

    def check():
        for day in days:
            t.check(day)
            r = box.api.get(f"/deployments/d1?as_of={day}")
            assert r.body == {"deployment": t.o.deployment("d1", day)}, (day, r)
            assert r.elapsed < 1
        assert box.api.get(f"/summary?as_of={far + 10}").status == 422

    check()
    box.restart_hard()
    check()
    document = box.api.export()
    box.api.reset()
    assert box.api.importing(document).status == 204
    check()
    box.restart_hard()
    check()


# -- documents of earlier stages ------------------------------------------------------

def older_quarter(api, stage):
    """Requests of the earlier stage, returning each with its exact answer."""
    api.reset()
    log = []

    def run(path, token, body, key):
        r = api.post(path, body, token=token, key=key)
        log.append((path, token, body, key, r.status, r.raw))
        return r

    for v in ("1.0.0", "1.1.0", "2.0.0"):
        run("/releases", FEED, {"package": "p", "version": v, "day": 0}, "r" + v)
    run("/releases", FEED, {"package": "p", "version": "1.0.0", "day": 0}, "dup")
    run("/advisories", FEED, {"advisory_id": "A1", "package": "p", "severity": 95,
                              "likelihood": 10, "day": 0,
                              "ranges": [{"introduced": None, "fixed": "2.0.0"}]}, "a1")
    run("/deployments/d1/scans", SCANNER,
        {"day": 1, "packages": [{"package": "p", "version": "1.0.0"}]}, "s1")
    run("/deployments/d2/scans", SCANNER,
        {"day": 2, "packages": [{"package": "p", "version": "1.1.0"}]}, "s2")
    run("/advisories/A1/exploited", FEED, {"day": 3}, "x")
    run("/deployments/d1/changes", OPS, {"day": 4, "criticality": 5}, "c")
    run("/plans", OPS, {"day": 4, "slots": 2}, "plan4")
    if stage == 2:
        for v in ("1.0.0+b", "1.0.1"):
            run("/releases", FEED, {"ecosystem": "wren", "package": "w", "version": v, "day": 4},
                "w" + v)
        run("/yanks", FEED, {"ecosystem": "wren", "package": "w", "version": "1.0.0", "day": 5}, "y")
        run("/freezes", OPS, {"deployment_id": "d1", "from": 6, "until": 8, "day": 5}, "f")
        run("/freezes", "tok-t1", {"deployment_id": "d2", "from": 6, "until": 8, "day": 5}, "f404")
    run("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 12}, "tok")
    run("/plans", OPS, {"day": 1, "slots": 2}, "stale")
    run("/releases", "feed-2", {"package": "q", "version": "1.0.0", "day": 12}, "late")
    return log


def replays(api, log):
    for path, token, body, key, status, raw in log:
        r = api.post(path, body, token="feed-2" if token == FEED else token, key=key)
        assert (r.status, r.raw) == (status, raw), (path, body, r.raw, raw)


def snapshot(api):
    return (api.exposures(), api.summary(),
            [api.get(f"/deployments/{d}").body["deployment"] for d in ("d1", "d2")])


def as_stage_3(seen):
    rows, summary, deployments = seen
    named = lambda row: {**row, "ecosystem": row.get("ecosystem", "plain")}
    return ([{**named(r), "via": [r["package"]]} for r in rows], summary,
            [{**d, "packages": [named(p) for p in d["packages"]]} for d in deployments])


def floor_holds(api, floor, seen):
    for early in (0, floor - 1):
        for path in ("/summary", "/exposures", "/deployments/d1"):
            r = api.get(f"{path}?as_of={early}")
            assert (r.status, r.code) == (422, "validation_failed"), (early, path, r)
    rows, summary, deployments = seen
    assert api.exposures(as_of=floor) == rows
    assert api.get(f"/summary?as_of={floor}").body == summary
    for d in deployments:
        r = api.get(f"/deployments/{d['deployment_id']}?as_of={floor}")
        assert r.body == {"deployment": d}, r


def carry_over(old_api, new_box, stage, via_stage_2=None):
    log = older_quarter(old_api, stage)
    seen = as_stage_3(snapshot(old_api))
    floor = seen[1]["day"]
    assert floor == 12
    document = old_api.export()
    if via_stage_2 is not None:
        via_stage_2.reset()
        assert via_stage_2.importing(document).status == 204
        document = via_stage_2.export()
    new = new_box.api
    new.reset()
    r = new.importing(document)
    assert r.status == 204, r
    assert snapshot(new) == seen
    floor_holds(new, floor, seen)
    replays(new, log)
    new_box.restart_hard()
    floor_holds(new, floor, seen)
    replays(new, log)
    assert new.release("p", "1.0.0", 12, token="feed-2").code == "already_released"
    # stage 3 goes on; the floor travels with a stage 3 export
    r = new.release("app", "1.0.0", 14, [("p", None, None)], token="feed-2")
    assert r.status == 201 and r.body["release"]["requires"], r
    assert new.scan("d1", {"app": "1.0.0", "p": "1.0.0"}, 15).status == 200
    assert {e["package"]: e["via"] for e in new.exposures()
            if e["deployment_id"] == "d1"} == {"p": ["app"]}
    floor_holds(new, floor, seen)
    assert new.exposures(as_of=14) == seen[0]
    again, later = new.export(), snapshot(new)
    new.reset()
    assert new.get("/summary?as_of=0").status == 200         # a reset clears the floor
    assert new.importing(again).status == 204
    assert snapshot(new) == later
    floor_holds(new, floor, seen)
    replays(new, log)


def _box(variable):
    name = os.environ.get(variable)
    if not name:
        pytest.skip(f"needs {variable}")
    return Container(name)


def test_stage_2_document(box):
    old = _box("STAGE2_IMAGE")
    try:
        carry_over(old.api, box, 2)
    finally:
        old.remove()


@pytest.mark.parametrize("chain", [False, True], ids=["direct", "through-stage-2"])
def test_stage_1_document(box, chain):
    old = _box("STAGE1_IMAGE")
    middle = _box("STAGE2_IMAGE") if chain else None
    try:
        carry_over(old.api, box, 1, middle and middle.api)
    finally:
        old.remove()
        if middle:
            middle.remove()


def test_a_request_on_the_floor_day_is_part_of_it(box):
    old = _box("STAGE2_IMAGE")
    try:
        older_quarter(old.api, 2)
        document = old.api.export()
    finally:
        old.remove()
    new = box.api
    new.reset()
    assert new.importing(document).status == 204
    assert new.scan("d1", {}, 12).status == 200
    assert new.get("/deployments/d1?as_of=12").body["deployment"]["packages"] == []
    assert all(e["deployment_id"] != "d1" for e in new.exposures(as_of=12))


def ring(api, seed):
    """Packages that require one another in a ring, version band by version band, so that a
    fix means moving the whole ring; rule 4 checked by mending (exact, and it scales)."""
    rng = random.Random(seed)
    n, versions = rng.randrange(4, 13), rng.randrange(3, 8)
    eco = rng.choice(("plain", "wren"))
    t = Twin(api, [(f"d{i}", "t1", rng.randrange(1, 6), list(range(7))) for i in range(1, 4)],
             "mend")
    names = [f"{eco}/r{i}" for i in range(n)]
    for k in range(1, versions + 1):
        for i, name in enumerate(names):
            t.release(name, f"{k}.0.0", 0, [(names[(i + 1) % n].split("/")[1],
                                              f"{k}.0.0", f"{k + 1}.0.0")]
                      + ([(names[(i + 2) % n].split("/")[1], f"{k}.0.0", None)]
                         if rng.random() < .3 else []))
    for d in t.o.deployments:
        low = rng.randrange(1, versions)
        t.scan(d, {name: f"{rng.randrange(1, low + 1)}.0.0" for name in names
                   if rng.random() < .85}, 0)
    for i in range(rng.randrange(1, 4)):
        t.advisory(f"A{i}", rng.choice(names), [(None, f"{rng.randrange(2, versions + 1)}.0.0")], 0)
    for day, slots in enumerate((n - 1, n, n + 1, 2 * n, 3 * n, 1, 100)):
        t.plan(day, slots)
        t.check(day)


@pytest.mark.parametrize("seed", range(40))
def test_rings_that_must_move_together(api, seed):
    ring(api, seed)
