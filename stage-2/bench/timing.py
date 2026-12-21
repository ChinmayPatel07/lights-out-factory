"""How long one plan takes: exposure.planner against the §14 starting policy, on one core.

    python bench/timing.py

Inputs:

* quarter: the day with the most open exposures in world_1's largest quarter;
* full: spec §2's volume in every dimension at once (300 deployments running 30 of 100
  packages, 3,000 releases, 600 advisories), running versions mostly recent;
* worst: the same fleet with every advisory covering what every deployment runs (54,000 open
  exposures, all opened on day 0, so their fix-by days fall together) and no release clear of all
  of them, so every pair needs the full search.

Planner columns: cold (no memo: the first plan after a restart or import), then warm, with the
memo of the plan before: the same day again; each of the 50 days after day 10; and after a scan
of one deployment.
"""

import random
import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sim  # noqa: E402  (first: puts the service package on the path)
import baseline  # noqa: E402
from exposure import planner  # noqa: E402
from exposure.model import Advisory, Deployment, Exposure, PlanInput, Range  # noqa: E402

DEPLOYMENTS, PACKAGES, PER_DEPLOYMENT, RELEASES, ADVISORIES = 300, 100, 30, 30, 600
SLOTS = 1000


def busiest_day():
    seen = []

    def keep(inp):
        seen.append(inp)
        return baseline.plan(inp)

    sim.play(keep, 1, "largest")
    return max(seen, key=open_exposures)


def open_exposures(inp):
    return sum(map(len, inp.exposures.values()))


def synthetic(worst):
    rng = random.Random(7)
    names = [f"lib{i:03}" for i in range(PACKAGES)]
    releases = {p: tuple((1, 0, k) for k in range(RELEASES)) for p in names}
    advisories = {}
    for number in range(ADVISORIES):
        package = names[number % PACKAGES]
        if worst:       # covers all but one release, a different one each time
            hole = 1 + number // PACKAGES * 4
            ranges = (Range(None, (1, 0, hole)), Range((1, 0, hole + 1), None))
        else:
            start = rng.randrange(RELEASES - 2)
            stop = rng.randrange(start + 1, RELEASES)
            ranges = (Range((1, 0, start), (1, 0, stop)),)
        advisory_id = f"ADV-{number:04}"
        advisories[advisory_id] = Advisory(advisory_id, package, ranges, rng.randint(5, 100),
                                           rng.randint(1, 100), 0, None)
    by_package = {p: [a for a in advisories.values() if a.package == p] for p in names}
    deployments, exposures = {}, {}
    for number in range(DEPLOYMENTS):
        deployment_id = f"d{number:03}"
        running, held = {}, []
        for package in rng.sample(names, PER_DEPLOYMENT):
            back = min(int(rng.expovariate(0.5)) + 1, RELEASES - 1)
            running[package] = (1, 0, 0) if worst else (1, 0, RELEASES - 1 - back)
            for a in by_package[package]:
                if a.affects(running[package]):
                    opened = 0 if worst else rng.randrange(10)
                    held.append(Exposure(deployment_id, a.advisory_id, opened,
                                         sim.world_1.fix_by(opened, a.severity)))
        deployments[deployment_id] = Deployment(deployment_id, rng.randint(1, 5),
                                                frozenset(range(7)), running)
        exposures[deployment_id] = tuple(held)
    return PlanInput(10, SLOTS, deployments, releases, advisories, exposures)


def after_scan(inp, number):
    """The input after one deployment reports that it now runs the newest release of a package."""
    deployment_id = sorted(inp.exposures)[number]
    held = inp.exposures[deployment_id]
    package = inp.advisories[held[0].advisory_id].package
    deployment = inp.deployments[deployment_id]
    newest = inp.releases[package][-1]
    running = {**deployment.packages, package: newest}
    still = tuple(e for e in held if inp.advisories[e.advisory_id].package != package
                  or inp.advisories[e.advisory_id].affects(newest))
    return replace(inp, deployments={**inp.deployments,
                                     deployment_id: replace(deployment, packages=running)},
                   exposures={**inp.exposures, deployment_id: still})


def timed(plan, *args):
    started = time.perf_counter()
    plan(*args)
    return (time.perf_counter() - started) * 1000


def measure(inp):
    """Milliseconds: (starting policy, cold, warm same day, warm new day, warm after a scan), each
    as the median and the slowest of its calls."""
    memo = planner.Memo()
    rows = [[timed(baseline.plan, inp) for _ in range(7)],
            [timed(planner.plan, inp) for _ in range(7)]]
    planner.plan(inp, memo)
    rows.append([timed(planner.plan, inp, memo) for _ in range(15)])
    rows.append([timed(planner.plan, replace(inp, day=inp.day + k), memo) for k in range(1, 51)])
    later = replace(inp, day=inp.day + 50)
    after = []
    for number in range(15):
        later = after_scan(later, number)
        after.append(timed(planner.plan, later, memo))
    rows.append(after)
    return [(sorted(row)[len(row) // 2], max(row)) for row in rows]


def main():
    heads = ("starting policy", "cold", "same day", "new day", "after a scan")
    print(f"{'input':<8}{'open':>8}" + "".join(f"{h:>17}" for h in heads))
    for name, inp in (("quarter", busiest_day()), ("full", synthetic(False)),
                      ("worst", synthetic(True))):
        cells = [f"{median:.1f} / {worst:.1f}" for median, worst in measure(inp)]
        print(f"{name:<8}{open_exposures(inp):>8,}" + "".join(f"{c:>17}" for c in cells))
    print("(ms: median / slowest)")


if __name__ == "__main__":
    main()
