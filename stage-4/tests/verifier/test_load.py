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


# ---- stage 3 load shapes, fixed before the first verdict (D-22) -----------------------------
# Uniform worst case: full volume where every release requires its cluster's other packages
# (trios: two clients of one library, as in the specification; knots: five that all require
# one another), requirement bands that force bundles, tight and ample slots, a rest day each.
# Simulator-like: world_3's largest quarters of every profile played over HTTP.
# History: a whole quarter of changes, then reads of every part of it, fifty at a time.

BAND = 5


def clusters(size, ecosystems):
    """100 packages in clusters of `size` that share an ecosystem: [[package, ...], ...]."""
    names = [f"c{i:02}p{j}" for i in range(100 // size) for j in range(size)]
    out = []
    for i in range(100 // size):
        eco = ecosystems[i % len(ecosystems)]
        out.append([f"{eco}/{n}" for n in names[i * size:(i + 1) * size]])
    return out


def requires_of(cluster, member, i, size):
    """Release `i` of `member` requires what keeps its cluster in one band of versions."""
    eco = cluster[0].split("/")[0]
    low, high = i // BAND * BAND, i // BAND * BAND + BAND
    if size == 3:       # a library and two clients of it
        needed = [] if member == 0 else [cluster[0]]
    else:               # all require one another
        needed = [p for k, p in enumerate(cluster) if k != member]
    return [(p.split("/")[1], TEXT[eco].format(low), TEXT[eco].format(high)) for p in needed]


def build_bundles(api, size, ecosystems, rest_days):
    rng = random.Random(3)
    groups = clusters(size, ecosystems)
    packages = [p for g in groups for p in g]
    api.reset(teams=TEAMS, deployments=[
        (d, t, c, [day for day in w if not rest_days or day != i % 7])
        for i, (d, t, c, w) in enumerate(FLEET)])

    def release(job):
        g, member, i = job
        package = groups[g][member]
        return api.release(package, version(package, i), 0,
                           requires_of(groups[g], member, i, size))

    jobs = [(g, m, i) for g in range(len(groups)) for m in range(size) for i in range(30)]
    assert_fast(together(release, jobs), "releases with requirements", status=201)
    scans = []
    for d, *_ in FLEET:
        chosen = rng.sample(groups, 30 // size)
        band = rng.randrange(0, 3)
        scans.append((d, {p: version(p, band + rng.randrange(BAND)) for g in chosen for p in g}))
    assert_fast(together(lambda s: api.scan(*s), scans), "scans", status=200)
    for day in range(6):
        batch = []
        for i in range(day * 100, day * 100 + 100):
            p = packages[(i * 7) % len(packages)]
            batch.append((f"ADV-{i:03}", p, [(None, version(p, 5 + rng.randrange(24)))],
                          rng.randrange(101), rng.randrange(1001), day))
        assert_fast(together(lambda a: api.advisory(*a), batch), "advisories", status=201)
    return packages


@pytest.mark.parametrize("rest_days", [0, 1], ids=["every-day", "six-days-a-week"])
@pytest.mark.parametrize("size,ecosystems", [(3, ECOSYSTEMS), (3, ["heron"]), (5, ECOSYSTEMS),
                                             (5, ["wren"])],
                         ids=["trios", "heron-trios", "knots", "wren-knots"])
def test_plans_that_need_bundles(image, size, ecosystems, rest_days):
    box = Container(image)
    try:
        api = box.api
        build_bundles(api, size, ecosystems, rest_days)
        print("open exposures", api.summary()["open_exposures"])
        box.restart_hard()
        assert_fast([api.plan(6, 1000)], "first plan after a restart", status=201)
        for i, slots in enumerate((1, 2, 3, 5, 8, 13, 40, 200, 0, 1000)):
            assert_fast([api.plan(7 + i, slots)], f"plan, {slots} slots", status=201)
        box.restart_hard()
        assert_fast(together(lambda i: api.plan(20 + i, 1000), range(50)),
                    "cold, fifty days at once")
        assert_fast(together(lambda i: api.plan(100 + i, (1, 3, 8, 40, 1000)[i % 5]), range(50)),
                    "fifty days at once, tight and ample slots")
        assert_fast(together(lambda i: api.plan(200 + i // 2, 1000) if i % 2
                             else api.exploited(f"ADV-{i // 2:03}", 200 + i // 2), range(100)),
                    "plans between exploit flags")
    finally:
        box.remove()


@pytest.mark.parametrize("size,ecosystems", [(3, ["heron"]), (5, ["wren"])],
                         ids=["heron-trios", "wren-knots"])
def test_a_bundle_plan_at_volume_leaves_nothing_closable(image, size, ecosystems):
    """Rule 4 at full volume: the planner may not stop short because it ran out of search.
    The same state goes to my reference model; for a sample of the open exposures it tries
    to add to the plan what would close them (a plan that used all its slots is not asked)."""
    from v_oracle import Oracle
    box = Container(image)
    try:
        api = box.api
        rng = random.Random(3)
        groups = clusters(size, ecosystems)
        packages = [p for g in groups for p in g]
        oracle = Oracle(FLEET)
        oracle._remember = lambda: None   # the past is not read here; copying it per op is slow
        api.reset(teams=TEAMS, deployments=FLEET)
        for g, member, i in [(g, m, i) for g in range(len(groups)) for m in range(size)
                             for i in range(30)]:
            package = groups[g][member]
            need = requires_of(groups[g], member, i, size)
            assert oracle.release(package, version(package, i), 0, need)[0] == 201
            assert api.release(package, version(package, i), 0, need).status == 201
        for d, *_ in FLEET:
            chosen = rng.sample(groups, 30 // size)
            band = rng.randrange(0, 3)
            have = {p: version(p, band + rng.randrange(BAND)) for g in chosen for p in g}
            assert oracle.scan(d, have, 0)[0] == 200
            assert api.scan(d, have).status == 200
        for day in range(6):
            for i in range(day * 100, day * 100 + 100):
                p = packages[(i * 7) % len(packages)]
                a = (f"ADV-{i:03}", p, [(None, version(p, 5 + rng.randrange(24)))],
                     rng.randrange(101), rng.randrange(1001), day)
                assert oracle.advisory(*a)[0] == 201
                assert api.advisory(*a).status == 201
        del oracle._remember
        print("open exposures", api.summary()["open_exposures"], len(oracle.open))
        every = dict(oracle.open)
        for day, slots in ((7, 1000), (8, 300)):
            reply = api.plan(day, slots)
            assert reply.status == 201
            upgrades = reply.body["plan"]["upgrades"]
            sample = rng.sample(sorted(every), min(300, len(every)))
            oracle.open = {k: every[k] for k in sample}
            oracle.check_plan(day, slots, upgrades, "mend")
            print(f"{slots} slots: {len(upgrades)} upgrades, rule 4 held on {len(sample)} exposures")
    finally:
        box.remove()


@pytest.fixture(scope="module")
def churned():
    """The full fleet through a quarter: scans every day, flags, changes, freezes, releases."""
    import os
    image = os.environ.get("IMAGE")
    if not image:
        pytest.skip("needs IMAGE")
    box = Container(image)
    api, rng = box.api, random.Random(5)
    packages = clusters(3, ECOSYSTEMS)
    flat = [p for g in packages for p in g]
    api.reset(teams=TEAMS, deployments=FLEET)

    def release(job):
        g, member, i = job
        package = packages[g][member]
        return api.release(package, version(package, i), 0, requires_of(packages[g], member, i, 3))

    together(release, [(g, m, i) for g in range(len(packages)) for m in range(3)
                       for i in range(30)])
    together(lambda a: api.advisory(*a),
             [(f"ADV-{i:03}", flat[(i * 7) % len(flat)],
               [(None, version(flat[(i * 7) % len(flat)], 5 + rng.randrange(24)))],
               rng.randrange(101), rng.randrange(1001), 0) for i in range(600)])
    for day in range(180):
        batch = rng.sample(FLEET, 40)
        together(lambda row: api.scan(row[0], {p: version(p, rng.randrange(30))
                                               for g in rng.sample(packages, 10) for p in g}, day),
                 batch)
        if day % 9 == 0:
            api.exploited(f"ADV-{day:03}", day)
        if day % 4 == 0:
            api.change(batch[0][0], day, criticality=1 + day % 5)
        if day % 6 == 0:
            api.change(batch[1][0], day, windows=[day % 7, (day + 2) % 7])
    api.plan(179, 1000)
    yield box
    box.remove()


def test_reads_of_the_past_at_volume(churned):
    api, rng = churned.api, random.Random(9)
    print("open exposures at the end", api.summary()["open_exposures"])
    days = [0, 1, 89, 90, 177, 178, 179] + [rng.randrange(180) for _ in range(43)]

    def read(i):
        day, kind = days[i % len(days)], i % 6
        if kind == 0:
            return api.get(f"/summary?as_of={day}")
        if kind == 1:
            return api.get(f"/exposures?as_of={day}&limit=500")
        if kind == 2:
            return api.get(f"/exposures?as_of={day}&limit=500&after=d150/ADV-100")
        if kind == 3:
            return api.get(f"/deployments/d{rng.randrange(300):03}?as_of={day}")
        if kind == 4:
            return api.get(f"/exposures?as_of={day}&ecosystem=crane&limit=500",
                           token=f"tok-t{rng.randrange(20):02}")
        return api.get(f"/exposures?as_of={day}&deployment_id=d{rng.randrange(300):03}")

    for _ in range(2):
        assert_fast(together(read, range(300)), "reads of the past", status=200)
    for day in (0, 90, 179):
        assert_fast([api.get(f"/exposures?as_of={day}&limit=500")], f"page as of day {day}",
                    status=200)
        assert_fast(together(lambda _: api.get(f"/summary?as_of={day}"), range(50)),
                    f"summary as of day {day} x50", status=200)
    mixed = together(lambda i: read(i) if i % 3 else api.plan(180 + i, 1000), range(150))
    assert all(r.status in (200, 201, 409) for r in mixed)
    plans = [r for i, r in enumerate(mixed) if i % 3 == 0]
    reads = [r for i, r in enumerate(mixed) if i % 3]
    print(f"plans: worst {max(r.elapsed for r in plans):.3f}s statuses {sorted({r.status for r in plans})}; "
          f"reads: worst {max(r.elapsed for r in reads):.3f}s")
    assert_fast(mixed, "reads of the past between plans")


def test_history_survives_restart_and_transfer_at_volume(churned):
    api = churned.api
    seen = [api.get(f"/summary?as_of={d}").body for d in (0, 45, 90, 179)]
    exported = api.get("/_test/export", token=None, timeout=60)
    assert_fast([exported], "export with a quarter's history", status=200)
    print("export bytes", len(exported.raw))
    took = churned.restart_hard()
    print(f"healthy after restart in {took:.2f}s")
    assert [api.get(f"/summary?as_of={d}").body for d in (0, 45, 90, 179)] == seen
    imported = api.call("POST", "/_test/import", raw=exported.raw, timeout=60)
    assert_fast([imported], "import with history", limit=10.0, status=204)
    assert [api.get(f"/summary?as_of={d}").body for d in (0, 45, 90, 179)] == seen


@pytest.mark.parametrize("variable", ["STAGE1_IMAGE", "STAGE2_IMAGE"])
def test_importing_a_whole_earlier_quarter_at_volume_into_stage_3(image, variable):
    name = os.environ.get(variable)
    if not name:
        pytest.skip(f"needs {variable}")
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
        seen, first = old.api.summary(), old.api.plan(1, 1000, key="day1", timeout=60)
        document = old.api.get("/_test/export", token=None, timeout=60)
        imported = new.api.call("POST", "/_test/import", raw=document.raw, timeout=60)
        print(f"{variable} export: {len(document.raw)} bytes")
        assert_fast([imported], f"{variable} import", limit=10.0, status=204)
        assert new.api.summary() == seen
        again = new.api.plan(1, 1000, key="day1", timeout=60)
        assert (again.status, again.raw) == (first.status, first.raw)
        assert new.api.get("/summary?as_of=0").status == 422
        assert_fast([new.api.get("/_test/export", token=None, timeout=60)], "export of it")
        new.restart_hard()
        assert new.api.summary() == seen
    finally:
        old.remove()
        new.remove()


def test_the_simulator_quarters_play_in_time(image):
    """world_3's largest quarters, every profile: its own rule checks, every answer timed."""
    import sys
    sys.path.insert(0, "/Users/chinmaysmac/starfield-buildathon-2026/challenges/exposure/test")
    import world_1
    import world_3
    for profile in world_3.PROFILES:
        box = Container(image)
        try:
            service = world_1.Http(box.api.base, limit=1.0)
            world = world_3.World(world_3.make_quarter(11, profile=profile,
                                                       **world_3.largest(profile)), service)
            result = world.play()
            world_3.audit(world, "all")
            print(f"{profile}: loss {result.loss:,}, slowest answer {service.slowest:.3f}s")
            assert service.slowest < 1.0
        finally:
            box.remove()
