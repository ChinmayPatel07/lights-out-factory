"""How long one plan takes: exposure.planner against the §14 starting policy, on one core.

    python bench/timing.py

* quarter: the input of the day with the most open exposures in world_1's largest quarter;
* full: spec §2's volume in every dimension at once (300 deployments running 30 of 100
  packages, 3,000 releases, 600 advisories), running versions mostly recent;
* worst: the same fleet with every advisory covering what every deployment runs (54,000 open
  exposures) and no release clear of all of them, so every pair needs the full search.
"""

import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sim  # noqa: E402  (first: puts the service package on the path)
import baseline  # noqa: E402
from exposure import planner  # noqa: E402
from exposure.model import Advisory, Deployment, Exposure, PlanInput, Range  # noqa: E402

DEPLOYMENTS, PACKAGES, PER_DEPLOYMENT, RELEASES, ADVISORIES = 300, 100, 30, 30, 600
DAY, SLOTS = 90, 36


def busiest_day():
    seen = []

    def keep(inp):
        seen.append(inp)
        return baseline.plan(inp)

    sim.play(keep, 1, "largest")
    return max(seen, key=lambda inp: len(inp.exposures))


def synthetic(worst):
    rng = random.Random(7)
    names = [f"lib{i:03}" for i in range(PACKAGES)]
    releases = {p: [(1, 0, k) for k in range(RELEASES)] for p in names}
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
                                           rng.randint(1, 100), rng.randrange(DAY), None)
    by_package = {p: [a for a in advisories.values() if a.package == p] for p in names}
    deployments, exposures = {}, []
    for number in range(DEPLOYMENTS):
        deployment_id = f"d{number:03}"
        running = {}
        for package in rng.sample(names, PER_DEPLOYMENT):
            back = min(int(rng.expovariate(0.5)) + 1, RELEASES - 1)
            running[package] = (1, 0, 0) if worst else (1, 0, RELEASES - 1 - back)
            exposures.extend(
                Exposure(deployment_id, a.advisory_id, rng.randrange(DAY), DAY + rng.randint(-30, 60))
                for a in by_package[package] if a.affects(running[package]))
        deployments[deployment_id] = Deployment(deployment_id, rng.randint(1, 5),
                                                frozenset(range(7)), running)
    return PlanInput(DAY, SLOTS, deployments, releases, advisories, exposures)


def milliseconds(plan, inp, repeats=15):
    took = []
    for _ in range(repeats):
        started = time.perf_counter()
        plan(inp)
        took.append((time.perf_counter() - started) * 1000)
    took.sort()
    return took[len(took) // 2], took[-1]


def main():
    print(f"{'input':<8}{'exposures':>10}{'starting policy':>28}{'planner.py':>28}")
    for name, inp in (("quarter", busiest_day()), ("full", synthetic(False)),
                      ("worst", synthetic(True))):
        cells = ["median {:.1f} max {:.1f} ms".format(*milliseconds(f, inp))
                 for f in (baseline.plan, planner.plan)]
        print(f"{name:<8}{len(inp.exposures):>10,}{cells[0]:>28}{cells[1]:>28}")


if __name__ == "__main__":
    main()
