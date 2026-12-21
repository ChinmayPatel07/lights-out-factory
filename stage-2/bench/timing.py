"""How long one plan takes: exposure.planner against the stage-2 starting policy, on one core.

    nice python bench/timing.py

Inputs:

* quarter: the day with the most open exposures in world_2's largest quarter (seed 1);
* full: spec §2's volume in every dimension at once (300 deployments running 30 of 100 packages
  in four ecosystems, 3,000 releases, 600 advisories), with mostly recent running versions;
* alike: the same volume with ranges, running versions and fix-by days that hardly repeat, the
  shape of the verifier's hardest load test (about 48,000 open exposures);
* worst: every advisory covers what every deployment runs (54,000 open, all opened on day 0, so
  their fix-by days fall together) and no release is clear of all of them.

Planner columns, as median / slowest ms: cold (no memo: the first plan after a restart or
import); then with the memo of the plans before: the same day again, each of the 50 days after,
and each of 30 plans made after one more advisory has been flagged as exploited.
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
from exposure.versions import key  # noqa: E402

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


def timed(plan, *args):
    started = time.perf_counter()
    out = plan(*args)
    return (time.perf_counter() - started) * 1000, out


def measure(inp):
    """(upgrades in the first plan, then ms as (median, slowest): starting policy, cold, same day,
    new day, after an exploit flag)."""
    rows = [[timed(baseline.plan, inp)[0] for _ in range(5)],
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
    return upgrades, [(sorted(row)[len(row) // 2], max(row)) for row in rows]


def main():
    heads = ("starting policy", "cold", "same day", "new day", "after a flag")
    print(f"{'input':<8}{'open':>8}{'upgrades':>10}" + "".join(f"{h:>17}" for h in heads))
    for name in ("quarter", "full", "alike", "worst"):
        inp = busiest_day() if name == "quarter" else synthetic(name)
        upgrades, rows = measure(inp)
        cells = [f"{median:.1f} / {worst:.1f}" for median, worst in rows]
        print(f"{name:<8}{open_exposures(inp):>8,}{upgrades:>10,}"
              + "".join(f"{c:>17}" for c in cells))
    print("(ms: median / slowest)")


if __name__ == "__main__":
    main()
