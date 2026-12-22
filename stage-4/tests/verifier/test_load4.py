"""Stage 4 at full volume (20 teams, 300 deployments, 100 packages, 3,000 releases, 600
advisories, 30 packages per deployment, 180 days), 50 requests in flight, every one timed.
The shapes were fixed before the first verdict (D-36):

  hot         amendments, severity moves and withdrawals of advisories that run on all 300
              deployments, fifty at a time
  revised     a quarter of scans, flags with `since`, amendments, withdrawals, acceptances,
              changes and a few late scans every day; then reads by `as_of` and `known`,
              late scans, acceptances and plans at volume, fifty at a time
  transfer    export, import and restart with all of that; a stage-3 quarter imported
  simulator   world_4's largest quarters of every profile, played over HTTP
"""
import os
import random
import sys

import pytest

from test_load import (ECOSYSTEMS, FLEET, LIMIT, PACKAGES, TEAMS, assert_fast, clusters,
                       requires_of, together, version)
from v_client import Container

KIT = "/Users/chinmaysmac/starfield-buildathon-2026/challenges/exposure/test"


def need(variable):
    name = os.environ.get(variable)
    if not name:
        pytest.skip(f"needs {variable}")
    return name


# -- amendments and withdrawals of advisories that run everywhere ---------------------------

HOT = PACKAGES[:5]


@pytest.fixture(scope="module")
def hot(image):
    """Five packages run by all 300 deployments, twelve advisories on each."""
    box = Container(image)
    api, rng = box.api, random.Random(2)
    api.reset(teams=TEAMS, deployments=FLEET)
    assert_fast(together(lambda r: api.release(*r), [(p, version(p, i)) for p in PACKAGES
                                                     for i in range(30)]), "releases", status=201)
    advisories = [(f"HOT-{i:03}", HOT[i % 5], [(None, version(HOT[i % 5], 2 + i % 7))],
                   rng.randrange(101), rng.randrange(1001), 0) for i in range(60)]
    advisories += [(f"ADV-{i:03}", PACKAGES[5 + i % 95], [(None, version(PACKAGES[5 + i % 95], 20))],
                    rng.randrange(101), rng.randrange(1001), 0) for i in range(540)]
    assert_fast(together(lambda a: api.advisory(*a), advisories), "advisories", status=201)
    scans = [(d, {p: version(p, rng.randrange(30))
                  for p in HOT + rng.sample(PACKAGES[5:], 25)}) for d, *_ in FLEET]
    assert_fast(together(lambda s: api.scan(*s, 1), scans), "scans", status=200)
    yield box
    box.remove()


def test_amendments_and_withdrawals_at_volume(hot):
    api = hot.api
    before = api.summary()["open_exposures"]
    # widen: each of 60 advisories now covers every version, on all 300 deployments
    widen = together(lambda i: api.amend(f"HOT-{i:03}", 2, ranges=[(None, version(HOT[i % 5], 99))]),
                     range(60))
    assert_fast(widen, "widening amendments", status=200)
    assert api.summary()["open_exposures"] > before
    assert_fast([api.get("/summary")], "summary after widening", status=200)
    assert_fast(together(lambda i: api.get(f"/exposures?limit=500&after=d{i * 5:03}/ADV-000"),
                         range(50)), "exposure pages after widening", status=200)
    # severity moves fix-by days of every open exposure of the advisory
    severity = together(lambda i: api.amend(f"HOT-{i:03}", 3, severity=(i * 37) % 101), range(60))
    assert_fast(severity, "severity amendments", status=200)
    both = together(lambda i: api.amend(f"ADV-{i:03}", 3, ranges=[(None, version(
        PACKAGES[5 + i % 95], 30 + i % 9))], severity=(i * 11) % 101), range(0, 540, 6))
    assert_fast(both, "amendments of ordinary advisories", status=200)
    # narrowing closes them, and a second widening opens new ones
    narrow = together(lambda i: api.amend(f"HOT-{i:03}", 4, ranges=[(None, version(HOT[i % 5], 1))]),
                      range(60))
    assert_fast(narrow, "narrowing amendments", status=200)
    again = together(lambda i: api.amend(f"HOT-{i:03}", 5, ranges=[(None, version(HOT[i % 5], 99))]),
                     range(60))
    assert_fast(again, "widening again", status=200)
    mixed = together(lambda i: api.amend(f"HOT-{i % 60:03}", 6, severity=i % 101) if i % 2 else
                     api.get(f"/exposures?as_of={i % 6}&limit=500"), range(100))
    assert_fast(mixed, "amendments between past reads")
    assert_fast(together(lambda i: api.withdraw(f"HOT-{i:03}", 7), range(60)),
                "withdrawals", status=200)
    assert api.exposures(deployment_id="d007", limit=500) is not None
    assert_fast(together(lambda i: api.exploited(f"HOT-{i:03}", 8), range(60)),
                "flags of withdrawn advisories", status=409)
    for as_of in (1, 2, 4, 5, 6, 7):
        assert_fast([api.get(f"/summary?as_of={as_of}")], f"summary as of {as_of}", status=200)
        assert_fast([api.get(f"/exposures?as_of={as_of}&limit=500")], f"page as of {as_of}",
                    status=200)


# -- a revised quarter ------------------------------------------------------------------------

def churn(api, rng, stage4=True):
    """Scans every day over the full fleet; flags, changes; and for stage 4 amendments,
    withdrawals, flags with since, acceptances and late scans besides."""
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

    def scan(row, day):
        return api.scan(row[0], {p: version(p, rng.randrange(30))
                                 for g in rng.sample(packages, 10) for p in g}, day)

    withdrawn = 0
    for day in range(180):
        batch = rng.sample(FLEET, 40)
        together(lambda row: scan(row, day), batch)
        if day % 9 == 0:
            if stage4:
                api.exploited(f"ADV-{day:03}", day, since=max(0, day - rng.randrange(8)))
            else:
                api.exploited(f"ADV-{day:03}", day)
        if day % 4 == 0:
            api.change(batch[0][0], day, criticality=1 + day % 5)
        if day % 6 == 0:
            api.change(batch[1][0], day, windows=[day % 7, (day + 2) % 7])
        if not stage4:
            continue
        # 3 late scans a day, up to 14 behind
        together(lambda row: scan(row, max(0, day - 1 - rng.randrange(14))), rng.sample(FLEET, 3))
        if day % 5 == 0:
            together(lambda i: api.amend(f"ADV-{300 + i:03}", day, severity=rng.randrange(101)),
                     rng.sample(range(100), 8))
        if day % 7 == 0:
            together(lambda i: api.amend(f"ADV-{300 + i:03}", day, ranges=[(None, version(
                flat[((300 + i) * 7) % len(flat)], 10 + rng.randrange(20)))]),
                rng.sample(range(100), 8))
        if day % 11 == 0 and withdrawn < 30:
            api.withdraw(f"ADV-{500 + withdrawn:03}", day)
            withdrawn += 1
        for row in rng.sample(FLEET, 8):
            rows = api.get(f"/exposures?deployment_id={row[0]}&limit=4").body["exposures"]
            if rows:
                api.accept(row[0], rows[0]["advisory_id"], day + rng.randrange(1, 60), day)


@pytest.fixture(scope="module")
def revised(image):
    box = Container(image)
    churn(box.api, random.Random(5))
    box.api.plan(179, 1000)
    print("open exposures", box.api.summary()["open_exposures"])
    yield box
    box.remove()


def test_reads_by_known_and_as_of_at_volume(revised):
    api, rng = revised.api, random.Random(9)
    days = [0, 1, 89, 90, 177, 178, 179] + [rng.randrange(180) for _ in range(43)]

    def read(i):
        as_of = days[i % len(days)]
        known = min(179, as_of + (0, 1, 5, 14, 100)[i % 5])
        kind = i % 6
        if kind == 0:
            return api.get(f"/summary?as_of={as_of}&known={known}")
        if kind == 1:
            return api.get(f"/exposures?as_of={as_of}&known={known}&limit=500")
        if kind == 2:
            return api.get(f"/exposures?as_of={as_of}&known={known}&limit=500&after=d150/ADV-100")
        if kind == 3:
            return api.get(f"/deployments/d{rng.randrange(300):03}?as_of={as_of}")
        if kind == 4:
            return api.get(f"/exposures?as_of={as_of}&known={known}&ecosystem=crane&limit=500",
                           token=f"tok-t{rng.randrange(20):02}")
        return api.get(f"/exposures?as_of={as_of}&known={known}&deployment_id="
                       f"d{rng.randrange(300):03}")

    for _ in range(3):
        assert_fast(together(read, range(300)), "reads of what was known", status=200)
    for as_of, known in ((0, 0), (0, 179), (89, 90), (179, 179), (90, 91)):
        assert_fast([api.get(f"/exposures?as_of={as_of}&known={known}&limit=500")],
                    f"page as of {as_of} known {known}", status=200)
        assert_fast(together(lambda _: api.get(f"/summary?as_of={as_of}&known={known}"),
                             range(50)), f"summary as of {as_of} known {known} x50", status=200)


def test_late_scans_and_acceptances_at_volume(revised):
    api, rng = revised.api, random.Random(11)
    packages = clusters(3, ECOSYSTEMS)

    def late(i):
        row = FLEET[i % 300]
        return api.scan(row[0], {p: version(p, rng.randrange(30)) for g in rng.sample(packages, 10)
                                 for p in g}, 179 - rng.randrange(15))
    for _ in range(3):
        assert_fast(together(late, range(300)), "late scans of 30-package deployments", status=200)
    assert_fast(together(lambda i: api.scan(FLEET[i][0], {}, 179 - 15), range(50)),
                "scans too late", status=409)
    assert api.summary()["day"] == 179

    def accept(i):
        row = FLEET[(i * 7) % 300]
        rows = api.get(f"/exposures?deployment_id={row[0]}&limit=200").body["exposures"]
        if not rows:
            return api.accept(row[0], "ADV-000", 200, 179)
        return api.accept(row[0], rows[(i * 13) % len(rows)]["advisory_id"], 179 + 30 + i % 90, 179)
    replies = together(accept, range(300))
    assert_fast(replies, "acceptances")
    assert {r.status for r in replies} <= {201, 409}, replies[0]
    for path in ("/summary", "/exposures?limit=500", "/exposures?after=d250/ADV-100&limit=500",
                 "/deployments/d123", "/dashboard"):
        assert_fast([api.get(path)], path + " after acceptances", status=200)


def test_plans_reads_and_flags_between_each_other_at_volume(revised):
    api, rng = revised.api, random.Random(13)
    top = api.summary()["day"]
    days = [top + 1 + i * 3 for i in range(50)]
    plans = together(lambda i: api.plan(days[i], (1, 5, 40, 1000)[i % 4]), range(50))
    assert_fast(plans, "fifty plans on fifty days")
    assert {r.status for r in plans} <= {201, 409}
    top = api.summary()["day"]

    def mixed(i):
        if i % 3 == 0:
            return api.plan(top + 1 + i, 1000)
        if i % 3 == 1:
            return api.get(f"/exposures?as_of={rng.randrange(top)}&known={top}&limit=500")
        return api.get(f"/summary?as_of={rng.randrange(top)}")
    assert_fast(together(mixed, range(150)), "plans between known and as_of reads")


# -- transfer ---------------------------------------------------------------------------------

def test_history_survives_restart_and_transfer_at_volume(revised):
    api = revised.api
    window = [(d, k) for d in (0, 45, 90, 175) for k in (d, 179)]
    seen = [api.get(f"/exposures?as_of={d}&known={k}&limit=500").raw for d, k in window]
    summaries = [api.get(f"/summary?as_of={d}&known={k}").raw for d, k in window]
    exported = api.get("/_test/export", token=None, timeout=60)
    assert_fast([exported], "export with a quarter of revisions", status=200)
    print("export bytes", len(exported.raw))
    took = revised.restart_hard()
    print(f"healthy after restart in {took:.2f}s")
    assert took < 60
    assert [api.get(f"/exposures?as_of={d}&known={k}&limit=500").raw for d, k in window] == seen
    imported = api.call("POST", "/_test/import", raw=exported.raw, timeout=60)
    assert_fast([imported], "import with revisions", limit=10.0, status=204)
    assert [api.get(f"/exposures?as_of={d}&known={k}&limit=500").raw for d, k in window] == seen
    assert [api.get(f"/summary?as_of={d}&known={k}").raw for d, k in window] == summaries


def test_importing_a_whole_stage_3_quarter_at_volume(image):
    old, new = Container(need("STAGE3_IMAGE")), Container(image)
    try:
        churn(old.api, random.Random(7), stage4=False)
        expected = old.api.summary()
        exported = old.api.get("/_test/export", token=None, timeout=60)
        assert exported.status == 200
        print("stage-3 export bytes", len(exported.raw))
        imported = new.api.call("POST", "/_test/import", raw=exported.raw, timeout=60)
        assert_fast([imported], "import of a stage-3 quarter", limit=10.0, status=204)
        assert new.api.summary() == expected
        top = expected["day"]
        # the quarter goes on from where it was left: no late scan below the highest day
        assert_fast([new.api.scan("d001", {}, top - 1)], "late scan below the floor", status=409)
        assert_fast([new.api.scan("d001", {}, top)], "scan on the floor", status=200)
        assert new.api.get(f"/summary?as_of={top}&known={top - 1}").status == 422
        assert_fast([new.api.get(f"/summary?as_of={top - 5}&known={top}")], "known after import",
                    status=200)
        assert_fast(together(lambda i: new.api.plan(top + 1 + i, 1000), range(50)),
                    "fifty plans after the import")
        document = new.api.export()
        new.api.reset()
        assert new.api.importing(document).status == 204
    finally:
        old.remove()
        new.remove()


# -- the simulator --------------------------------------------------------------------------

def test_the_simulator_quarters_play_in_time(image):
    """world_4's largest quarters of every profile: its own rule checks, every answer timed."""
    sys.path.insert(0, KIT)
    import world_1
    import world_4
    for profile in world_4.PROFILES:
        box = Container(image)
        try:
            service = world_1.Http(box.api.base, limit=1.0)
            world = world_4.World(world_4.make_quarter(11, profile=profile,
                                                       **world_4.largest(profile)), service)
            result = world.play()
            world_4.audit(world, "all")
            print(f"{profile}: loss {result.loss:,}, slowest answer {service.slowest:.3f}s")
            assert service.slowest < 1.0
        finally:
            box.remove()
