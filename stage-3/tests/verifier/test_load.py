"""Full data volume under the stated limits, 50 requests in flight, every one timed."""
import json
import os
import random
from concurrent.futures import ThreadPoolExecutor

import pytest

from v_client import Container

LIMIT = 1.0
TEAMS = [f"t{i:02}" for i in range(20)]
FLEET = [(f"d{i:03}", TEAMS[i % 20], 1 + i % 5, list(range(7))) for i in range(300)]
ECOSYSTEMS = ["plain", "wren", "heron", "crane"]
# 100 packages; each name exists in all four ecosystems.
PACKAGES = [f"{ECOSYSTEMS[i % 4]}/pkg-{i // 4:03}" for i in range(100)]
TEXT = {"plain": "1.{}.0", "wren": "1.{}.0", "heron": "1.{}", "crane": "1.{}-1"}


def version(package, i):
    return TEXT[package.split("/")[0]].format(i)


def together(fn, items):
    with ThreadPoolExecutor(50) as pool:
        return list(pool.map(fn, items))


def assert_fast(replies, label, limit=LIMIT, status=None):
    worst = max(r.elapsed for r in replies)
    print(f"{label}: n={len(replies)} worst={worst:.3f}s bytes={len(replies[0].raw)}")
    assert worst < limit, f"{label}: worst {worst:.3f}s"
    if status:
        assert {r.status for r in replies} == {status}, (label, replies[0])


def build(api, exposed):
    """Worst case: every deployment runs 30 packages, each with six open advisories."""
    api.reset(teams=TEAMS, deployments=FLEET)
    rng = random.Random(1)
    releases = [(p, version(p, i)) for p in PACKAGES for i in range(30)]
    assert_fast(together(lambda r: api.release(*r), releases), "releases", status=201)
    top = 29 if exposed == "all" else 10
    advisories = [(f"ADV-{i:03}", PACKAGES[i % 100], [(None, version(PACKAGES[i % 100], top))],
                   rng.randrange(101),
                   rng.randrange(1001)) for i in range(600)]
    assert_fast(together(lambda a: api.advisory(*a), advisories), "advisories", status=201)
    scans = [(d, {p: version(p, rng.randrange(5)) for p in rng.sample(PACKAGES, 30)})
             for d, *_ in FLEET]
    assert_fast(together(lambda s: api.scan(*s), scans), "scans", status=200)
    yanks = [(p, version(p, i)) for p in PACKAGES for i in (7, 28)]
    assert_fast(together(lambda y: api.yank(*y), yanks), "yanks", status=200)
    freezes = [(d, start, start + 3) for d, *_ in FLEET for start in (2, 20, 40, 90)]
    assert_fast(together(lambda f: api.freeze(*f), freezes), "freezes", status=201)


@pytest.fixture(scope="module", params=["all", "some"])
def full(request, api):
    build(api, request.param)
    if request.param == "all":
        assert api.summary()["open_exposures"] == 300 * 30 * 6
    return api


def test_reads_in_parallel(full):
    for path in ["/summary", "/exposures?limit=500", "/exposures?after=d250/ADV-100&limit=500",
                 "/exposures?ecosystem=crane&limit=500", "/exposures?ecosystem=heron&limit=50",
                 "/exposures?ecosystem=wren&after=d299/ADV-599&limit=500", "/dashboard",
                 "/deployments/d123", "/exposures?deployment_id=d299&limit=500"]:
        assert_fast([full.get(path)], path + " alone", status=200)
        assert_fast(together(lambda _: full.get(path), range(50)), path + " x50", status=200)
    assert_fast(together(lambda i: full.get("/exposures", token=f"tok-t{i % 20:02}"),
                         range(100)), "team exposures", status=200)


def test_plans(full):
    for i, slots in enumerate([1000, 1, 300, 1000, 0, 20]):
        assert_fast([full.plan(1 + i, slots)], f"plan slots={slots}", status=201)
    assert_fast(together(lambda _: full.plan(10, 1000), range(50)), "plans, one day x50")
    days = together(lambda i: full.plan(11 + i, 1000), range(50))
    assert_fast(days, "plans, fifty days at once")


def test_mixed_load(full):
    def one(i):
        d = f"d{i % 300:03}"
        kind = i % 10
        if kind == 8:
            return full.freeze(d, 100 + i // 8, 102 + i // 8, 100 + i // 8)
        if kind == 9:
            return full.yank(PACKAGES[i % 100], version(PACKAGES[i % 100], 9 + i // 100),
                             100 + i // 8)
        if kind == 0:
            return full.plan(100 + i // 8, 50)
        if kind == 1:
            return full.scan(d, {PACKAGES[i % 100]: version(PACKAGES[i % 100], 2)}, 100 + i // 8)
        if kind == 2:
            return full.change(d, 100 + i // 8, criticality=1 + i % 5)
        if kind == 3:
            return full.get("/summary")
        if kind == 4:
            return full.get("/exposures?limit=500")
        if kind == 5:
            return full.exploited(f"ADV-{i // 8 % 600:03}", 100 + i // 8)
        if kind == 6:
            return full.get(f"/deployments/{d}")
        return full.advisory(f"X{i}", PACKAGES[i % 100], [(None, version(PACKAGES[i % 100], 29))],
                             day=100 + i // 8)

    replies = together(one, range(400))
    assert all(r.status < 500 for r in replies)
    assert_fast(replies, "mixed")


def test_export_import_at_volume(full):
    exported = full.get("/_test/export", token=None)
    assert_fast([exported], "export", status=200)
    seen = full.summary()
    imported = full.call("POST", "/_test/import", raw=exported.raw)
    assert_fast([imported], "import", limit=10.0, status=204)
    assert full.summary() == seen


def test_a_whole_quarter_of_large_plans_at_volume(image):
    """180 daily plans of 1,000 slots, then export, restart and import of that export."""
    box = Container(image)
    try:
        build(box.api, "all")
        for day in range(1, 181):
            assert box.api.plan(day, 1000, timeout=60).status == 201
        seen = box.api.summary()
        took = box.restart_hard()
        print(f"healthy after restart in {took:.2f}s")
        assert box.api.summary() == seen
        exported = box.api.get("/_test/export", token=None, timeout=60)
        print(f"export after 180 plans: {exported.elapsed:.3f}s, {len(exported.raw)} bytes")
        imported = box.api.call("POST", "/_test/import", raw=exported.raw, timeout=60)
        assert imported.status == 204, imported
        assert_fast([imported], "import after 180 plans", limit=10.0)
        assert_fast([exported], "export after 180 plans")
    finally:
        box.remove()


def test_importing_a_whole_stage_1_quarter_at_volume(image):
    """A full stage 1 quarter (180 plans of 1,000 slots) imports within the import limit."""
    name = os.environ.get("STAGE1_IMAGE")
    if not name:
        pytest.skip("needs STAGE1_IMAGE")
    old, new = Container(name), Container(image)
    try:
        old.api.reset(teams=TEAMS, deployments=FLEET)
        rng = random.Random(1)
        names = [f"pkg-{i:03}" for i in range(100)]
        together(lambda r: old.api.release(*r),
                 [(p, f"1.{i}.0") for p in names for i in range(30)])
        together(lambda a: old.api.advisory(*a),
                 [(f"ADV-{i:03}", names[i % 100], [(None, "1.29.0")], rng.randrange(101),
                   rng.randrange(1001)) for i in range(600)])
        together(lambda s: old.api.scan(*s),
                 [(d, {p: f"1.{rng.randrange(5)}.0" for p in rng.sample(names, 30)})
                  for d, *_ in FLEET])
        for day in range(1, 181):
            assert old.api.plan(day, 1000, key=f"day{day}", timeout=60).status == 201
        seen = old.api.summary()
        first = old.api.plan(1, 1000, key="day1", timeout=60)
        document = old.api.get("/_test/export", token=None, timeout=60)
        imported = new.api.call("POST", "/_test/import", raw=document.raw, timeout=60)
        print(f"stage 1 export: {len(document.raw)} bytes, {document.elapsed:.2f}s to write")
        assert imported.status == 204, imported
        assert_fast([imported], "stage 1 import", limit=10.0)
        assert new.api.summary() == seen
        again = new.api.plan(1, 1000, key="day1", timeout=60)
        assert (again.status, again.raw) == (first.status, first.raw)
        exported = new.api.get("/_test/export", token=None, timeout=60)
        assert_fast([exported], "stage 2 export of it")
        new.restart_hard()
        assert new.api.summary() == seen
    finally:
        old.remove()
        new.remove()


@pytest.mark.parametrize("rest_days", [0, 1], ids=["every-day", "six-days-a-week"])
@pytest.mark.parametrize("ecosystems", [["plain"], ["heron"], ECOSYSTEMS], ids="-".join)
def test_plans_when_hardly_two_exposures_are_alike(image, ecosystems, rest_days):
    """Varied ranges, versions and fix-by days, a cold start and changes between plans: what
    a planner can reuse from an earlier plan is at its smallest."""
    packages = [f"{ecosystems[i % len(ecosystems)]}/pkg-{i:03}" for i in range(100)]
    box = Container(image)
    try:
        api, rng = box.api, random.Random(7)
        # With a rest day, no two consecutive days have the same deployments to upgrade.
        api.reset(teams=TEAMS, deployments=[
            (d, t, c, [day for day in w if not rest_days or day != i % 7])
            for i, (d, t, c, w) in enumerate(FLEET)])
        together(lambda r: api.release(*r),
                 [(p, version(p, i)) for p in packages for i in range(30)])
        scans = [(d, {p: version(p, rng.randrange(15)) for p in rng.sample(packages, 30)})
                 for d, *_ in FLEET]
        assert_fast(together(lambda s: api.scan(*s), scans), "scans", status=200)
        for day in range(6):
            batch = []
            for i in range(day * 100, day * 100 + 100):
                p = packages[i % 100]
                low = version(p, rng.randrange(1, 6)) if i % 2 else None
                batch.append((f"ADV-{i:03}", p, [(low, version(p, 15 + rng.randrange(15)))],
                              rng.randrange(101), rng.randrange(1001), day))
            together(lambda a: api.advisory(*a), batch)
        print("open exposures", api.summary()["open_exposures"])
        box.restart_hard()
        assert_fast([api.plan(6, 1000)], "first plan after a restart", status=201)
        box.restart_hard()
        assert_fast(together(lambda i: api.plan(7 + i, 1000), range(50)),
                    "cold, fifty days at once")

        def one(i):
            day = 60 + i // 4
            if i % 2:
                return api.exploited(f"ADV-{i:03}", day)
            return api.plan(day, 1000)

        assert_fast(together(one, range(200)), "plans between exploit flags")
        for k in range(12):         # one at a time, each after a change of another package
            assert api.exploited(f"ADV-{300 + k:03}", 130 + k).status == 200
            assert_fast([api.plan(130 + k, 1000)], "plan after a flag", status=201)
    finally:
        box.remove()
