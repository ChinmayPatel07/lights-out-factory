"""How long one plan takes: exposure.planner against the starting policy, on one core.

    nice python bench/timing.py [shape ...]

Inputs:

* quarter: the day with the most open exposures in world_2's largest quarter (seed 1);
* full: spec §2's volume in every dimension at once (300 deployments running 30 of 100 packages
  in four ecosystems, 3,000 releases, 600 advisories), with mostly recent running versions;
* alike: the same volume with ranges, running versions and fix-by days that hardly repeat, the
  shape of the verifier's hardest load test (about 48,000 open exposures);
* worst: every advisory covers what every deployment runs (54,000 open, all opened on day 0, so
  their fix-by days fall together) and no release is clear of all of them;
* trios, heron-trios, knots, wren-knots: the verifier's stage-3 bundle shapes at full volume: 100
  packages in clusters (a library and two clients of it, or five that all require one another) in
  one band of versions per release, 600 advisories, every deployment running 30 packages; nearly
  every exposure needs a bundle. No starting policy column: its set search cannot finish.

Planner columns, as median / slowest ms: cold (no memo: the first plan after a restart or
import); then with the memo of the plans before: the same day again, each of the 50 days after,
and each of 30 plans made after one more advisory has been flagged as exploited. The last column
is the verifier's "fifty days at once, tight and ample slots" after a restart: plans for 50 days
in a row with 1, 3, 8, 40 and 1000 slots in turn, as the sum and the slowest, ms (the service
answers them one after the other, so the sum is what the last of 50 requests waits).
"""

import importlib
import os
import random
import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sim  # noqa: E402  (first: puts the service package on the path)
import baseline  # noqa: E402
from exposure.model import (Advisory, Deployment, Exposure, PlanInput, Range,  # noqa: E402
                            Requirement)
from exposure.versions import key  # noqa: E402

planner = importlib.import_module(os.environ.get("PLANNER", "exposure.planner"))

DEPLOYMENTS, PACKAGES, PER_DEPLOYMENT, RELEASES, ADVISORIES = 300, 100, 30, 30, 600
SLOTS = 1000
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
TEXT = {"plain": "1.{}.0", "wren": "1.{}.0", "heron": "1.{}", "crane": "1.{}-1"}


def busiest_day():
    seen = []

    def keep(inp):
        seen.append(inp)
        return baseline.plan(inp)

    sim.play(keep, 1, "largest")
    return max(seen, key=open_exposures)


def open_exposures(inp):
    return sum(map(len, inp.exposures.values()))


def synthetic(shape):
    """A state at spec §2's volume: `shape` is "full", "alike" or "worst"."""
    rng = random.Random(7)
    packages = [(ECOSYSTEMS[i % 4], f"pkg-{i:03}") for i in range(PACKAGES)]
    versions = {p: [key(p[0], TEXT[p[0]].format(i)) for i in range(RELEASES)] for p in packages}
    releases = {p: tuple(sorted(found)) for p, found in versions.items()}
    advisories = {}
    for number in range(ADVISORIES):
        package = packages[number % PACKAGES]
        have = versions[package]
        published = number * 6 // ADVISORIES if shape == "alike" else 0
        if shape == "worst":        # covers all but one release, a different one each time
            hole = 1 + number // PACKAGES * 4
            ranges = (Range(None, have[hole]), Range(have[hole + 1], None))
        elif shape == "alike":
            low = have[rng.randrange(1, 6)] if number % 2 else None
            ranges = (Range(low, have[15 + rng.randrange(15)]),)
        else:
            start = rng.randrange(RELEASES - 2)
            ranges = (Range(have[start], have[rng.randrange(start + 1, RELEASES)]),)
        advisory_id = f"ADV-{number:03}"
        advisories[advisory_id] = Advisory(advisory_id, package, ranges, rng.randrange(101),
                                           rng.randrange(1001), published, None)
    by_package = {p: [a for a in advisories.values() if a.package == p] for p in packages}
    deployments, exposures = {}, {}
    for number in range(DEPLOYMENTS):
        deployment_id = f"d{number:03}"
        running, held = {}, []
        for package in rng.sample(packages, PER_DEPLOYMENT):
            if shape == "worst":
                index = 0
            elif shape == "alike":
                index = rng.randrange(15)
            else:
                index = RELEASES - 1 - min(int(rng.expovariate(0.5)) + 1, RELEASES - 1)
            running[package] = versions[package][index]
            for a in by_package[package]:
                if a.affects(running[package]):
                    opened = rng.randrange(10) if shape == "full" else a.published_day
                    held.append(Exposure(deployment_id, a.advisory_id, opened,
                                         sim.world_1.fix_by(opened, a.severity)))
        deployments[deployment_id] = Deployment(deployment_id, rng.randint(1, 5),
                                                frozenset(range(7)), running)
        if held:
            exposures[deployment_id] = tuple(sorted(held, key=lambda e: e.advisory_id))
    return PlanInput(10, SLOTS, deployments, releases, advisories, exposures, frozenset())


BAND = 5


def bundles(size, ecosystems):
    """The verifier's `build_bundles` state at day 6: clusters of `size` packages that require
    one another within one band of versions, 600 advisories, 300 deployments of 30 packages."""
    rng = random.Random(3)
    names = [f"c{i:02}p{j}" for i in range(100 // size) for j in range(size)]
    groups = [[(ecosystems[i % len(ecosystems)], n) for n in names[i * size:(i + 1) * size]]
              for i in range(100 // size)]
    packages = [p for g in groups for p in g]
    version = lambda p, i: key(p[0], TEXT[p[0]].format(i))
    releases, requirements = {}, {}
    for cluster in groups:
        for member, package in enumerate(cluster):
            if size == 3:
                needed = [] if member == 0 else [cluster[0]]
            else:
                needed = [p for k, p in enumerate(cluster) if k != member]
            releases[package] = tuple(version(package, i) for i in range(30))
            requirements[package] = {
                version(package, i): tuple(
                    Requirement(p, Range(version(p, i // BAND * BAND),
                                         version(p, i // BAND * BAND + BAND))) for p in needed)
                for i in range(30)}
    advisories, by_package = {}, {}
    for number in range(600):
        package = packages[(number * 7) % len(packages)]
        fixed = version(package, 5 + rng.randrange(24))
        advisory_id = f"ADV-{number:03}"
        advisories[advisory_id] = Advisory(advisory_id, package, (Range(None, fixed),),
                                           rng.randrange(101), rng.randrange(1001),
                                           number // 100, None)
        by_package.setdefault(package, []).append(advisories[advisory_id])
    deployments, exposures = {}, {}
    for number in range(DEPLOYMENTS):
        deployment_id = f"d{number:03}"
        running, held = {}, []
        band = rng.randrange(0, 3)
        for cluster in rng.sample(groups, 30 // size):
            for package in cluster:
                running[package] = version(package, band + rng.randrange(BAND))
        for package, there in running.items():
            for a in by_package.get(package, ()):
                if a.affects(there):
                    held.append(Exposure(deployment_id, a.advisory_id, a.published_day,
                                         sim.world_1.fix_by(a.published_day, a.severity)))
        deployments[deployment_id] = Deployment(deployment_id, 1 + number % 5, frozenset(range(7)),
                                                running)
        if held:
            exposures[deployment_id] = tuple(sorted(held, key=lambda e: e.advisory_id))
    return PlanInput(6, SLOTS, deployments, releases, advisories, exposures, frozenset(),
                     {p: requirements[p] for p in packages})


BUNDLE_SHAPES = {"trios": (3, ECOSYSTEMS), "heron-trios": (3, ("heron",)),
                 "knots": (5, ECOSYSTEMS), "wren-knots": (5, ("wren",))}


def timed(plan, *args):
    started = time.perf_counter()
    out = plan(*args)
    return (time.perf_counter() - started) * 1000, out


def measure(inp, policy=True):
    """(upgrades in the first plan, then ms as (median, slowest): starting policy, cold, same day,
    new day, after an exploit flag)."""
    rows = [[timed(baseline.plan, inp)[0] for _ in range(5)] if policy else [float("nan")],
            [timed(planner.plan, inp)[0] for _ in range(5)]]
    memo = planner.Memo()
    upgrades = len(planner.plan(inp, memo))
    rows.append([timed(planner.plan, inp, memo)[0] for _ in range(15)])
    rows.append([timed(planner.plan, replace(inp, day=inp.day + k), memo)[0]
                 for k in range(1, 51)])
    advisories, after = dict(inp.advisories), []
    for number, advisory_id in enumerate(sorted(advisories)[:30]):
        day = inp.day + 50 + number // 4
        advisories[advisory_id] = replace(advisories[advisory_id], exploited_day=day)
        later = replace(inp, day=day, advisories=dict(advisories))
        after.append(timed(planner.plan, later, memo)[0])
    rows.append(after)
    # Fifty days at once after a restart, slots tight and ample in turn (the verifier's load test):
    # all are served one after the other, so what matters is the total.
    fresh = planner.Memo()
    tight = [timed(planner.plan, replace(inp, day=inp.day + 100 + k,
                                         slots=(1, 3, 8, 40, 1000)[k % 5]), fresh)[0]
             for k in range(50)]
    medians = [(sorted(row)[len(row) // 2], max(row)) for row in rows]
    return upgrades, medians, (sum(tight), max(tight))


def main():
    heads = ("starting policy", "cold", "same day", "new day", "after a flag", "50 tight (sum/max)")
    print(f"{'input':<8}{'open':>8}{'upgrades':>10}" + "".join(f"{h:>19}" for h in heads))
    wanted = sys.argv[1:] or ["quarter", "full", "alike", "worst", *BUNDLE_SHAPES]
    for name in wanted:
        if name in BUNDLE_SHAPES:
            inp = bundles(*BUNDLE_SHAPES[name])
        else:
            inp = busiest_day() if name == "quarter" else synthetic(name)
        upgrades, rows, tight = measure(inp, policy=name not in BUNDLE_SHAPES)
        cells = [f"{median:.1f} / {worst:.1f}" for median, worst in rows]
        cells.append(f"{tight[0]:.0f} / {tight[1]:.0f}")
        print(f"{name:<8}{open_exposures(inp):>8,}{upgrades:>10,}"
              + "".join(f"{c:>19}" for c in cells))
    print("(ms: median / slowest)")


if __name__ == "__main__":
    main()
