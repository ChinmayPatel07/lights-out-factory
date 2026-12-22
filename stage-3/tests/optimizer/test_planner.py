"""The planner against rules 3 and 4 on random small states, and on the two shapes that matter
most in stage 3: a pair that only a set of upgrades closes, and a cohort's bundle.

Every plan is checked against the rules (rule 4 by exhausting every set of one deployment's
upgrades), against itself with its input shuffled, and, on states that change one thing at a
time, against a plan made with a cold Memo.
"""

import itertools
import random
from dataclasses import replace
from types import MappingProxyType

from exposure import planner
from exposure.model import (Advisory, Deployment, Exposure, PlanInput, Range, Requirement,
                            shares_slots)

FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))
POOL = [("plain", "a"), ("plain", "b"), ("plain", "c"), ("wren", "a"), ("wren", "b"),
        ("wren", "c"), ("heron", "a"), ("heron", "b"), ("crane", "a"), ("crane", "b")]


def fix_by(opened, severity):
    return opened + next(days for floor, days in FIX_DAYS if severity >= floor)


class World:
    """A tiny random state that changes one thing at a time."""

    def __init__(self, rng, dense=False):
        self.rng = rng
        self.dense = dense
        self.day = rng.randrange(0, 20)
        ecosystems = rng.sample(["plain", "wren", "heron", "crane"], rng.randint(1, 3))
        self.packages = []
        for eco in ecosystems:
            names = [p for p in POOL if p[0] == eco]
            self.packages += rng.sample(names, rng.randint(2, min(3, len(names))))
        self.releases = {p: sorted(rng.sample(range(12), rng.randint(1, 6))) for p in self.packages}
        self.yanked = {p: set() for p in self.packages}
        self.reqs = {p: {} for p in self.packages}
        for p in self.packages:
            for v in self.releases[p]:
                self.require(p, v)
        self.advisories = {}
        self.deployments = {}
        self.exposures = {}
        self.freezes = {}
        for _ in range(rng.randint(0, 8)):
            self.advise()
        for number in range(rng.randint(1, 5)):
            self.deployments[f"d{number}"] = [rng.randint(1, 5), self.windows(), {}]
            self.scan(f"d{number}")

    def require(self, package, version):
        rng = self.rng
        peers = [q for q in self.packages if q != package and q[0] == package[0]]
        if not peers or rng.random() < (0.25 if self.dense else 0.5):
            self.reqs[package].pop((version,), None)
            return
        found = []
        for q in rng.sample(peers, rng.randint(1, min(3, len(peers)))):
            low = rng.choice([None, (rng.randrange(8),)])
            high = rng.choice([None, (rng.randint(2, 12),)])
            if low is not None and high is not None and not low < high:
                low = None
            found.append(Requirement(q, Range(low, high)))
        self.reqs[package][(version,)] = tuple(found)

    def windows(self):
        return frozenset(self.rng.sample(range(7), self.rng.choice((1, 4, 7, 7, 7, 7))))

    def bound(self):
        return None if self.rng.random() < 0.15 else (self.rng.randrange(13),)

    def advise(self):
        rng = self.rng
        ranges = []
        for _ in range(rng.choice((1, 1, 2))):
            low, high = self.bound(), self.bound()
            if low and high and low >= high:
                low, high = high, (high[0] + 1,) if low == high else low
            ranges.append(Range(low, high))
        advisory_id = f"A{len(self.advisories)}"
        exploited = self.day if rng.random() < 0.2 else None
        self.advisories[advisory_id] = Advisory(
            advisory_id, rng.choice(self.packages), tuple(ranges), rng.randint(0, 100),
            rng.randint(1, 100), self.day, exploited)
        for deployment_id in self.deployments:
            self.reconsider(deployment_id)

    def scan(self, deployment_id):
        rng = self.rng
        self.deployments[deployment_id][2] = {
            p: (rng.randrange(rng.choice((3, 6, 12))),)
            for p in rng.sample(self.packages, rng.randint(max(1, len(self.packages) // 2),
                                                           len(self.packages)))}
        self.reconsider(deployment_id)

    def reconsider(self, deployment_id):
        running = self.deployments[deployment_id][2]
        for advisory_id, advisory in self.advisories.items():
            key = deployment_id, advisory_id
            holds = advisory.package in running and advisory.affects(running[advisory.package])
            if holds and key not in self.exposures:
                self.exposures[key] = self.day
            elif not holds:
                self.exposures.pop(key, None)

    def change(self):
        rng = self.rng
        kind = rng.randrange(13)
        if kind == 0:
            package = rng.choice(self.packages)
            free = [v for v in range(12) if v not in self.releases[package]]
            if free:
                v = rng.choice(free)
                self.releases[package] = sorted(self.releases[package] + [v])
                self.require(package, v)
        elif kind == 1:
            package = rng.choice(self.packages)
            self.yanked[package].add(rng.choice(self.releases[package]))
        elif kind == 2:
            self.advise()
        elif kind == 3 and self.advisories:
            advisory_id = rng.choice(sorted(self.advisories))
            if self.advisories[advisory_id].exploited_day is None:
                self.advisories[advisory_id] = replace(self.advisories[advisory_id],
                                                       exploited_day=self.day)
        elif kind == 4:
            self.scan(rng.choice(sorted(self.deployments)))
        elif kind == 5:
            row = self.deployments[rng.choice(sorted(self.deployments))]
            row[0] = rng.randint(1, 5)
            row[1] = self.windows()
        elif kind == 6:
            self.freezes.setdefault(rng.choice(sorted(self.deployments)), []).append(
                (self.day, self.day + rng.randrange(3)))
        elif kind == 7:
            self.day += rng.choice((1, 1, 2, 7, 30))
        elif kind == 8:
            package = rng.choice(self.packages)
            v = rng.choice(self.releases[package])
            self.require(package, v)
        else:       # a new day, or the same one, with nothing else happening
            self.day += rng.choice((0, 1, 1, 7))

    def input(self, slots, shuffle=None):
        def ordered(items):
            items = list(items)
            if shuffle:
                shuffle.shuffle(items)
            return items
        deployments = {d: Deployment(d, row[0], row[1], dict(ordered(row[2].items())))
                       for d, row in ordered(self.deployments.items())}
        releases = {p: tuple((v,) for v in vs if v not in self.yanked[p])
                    for p, vs in ordered(self.releases.items())}
        advisories = dict(ordered(self.advisories.items()))
        exposures = {}
        for d in ordered(self.deployments):
            held = tuple(Exposure(d, a, opened, fix_by(opened, self.advisories[a].severity))
                         for (one, a), opened in sorted(self.exposures.items()) if one == d)
            if held:
                exposures[d] = held
        frozen = frozenset(d for d, spans in self.freezes.items()
                           if any(s <= self.day <= u for s, u in spans))
        requirements = {p: MappingProxyType(dict(ordered(self.reqs[p].items())))
                        for p, _ in ordered(self.releases.items())}
        return PlanInput(self.day, slots, deployments, releases, advisories, exposures, frozen,
                         requirements)


def slots_of(upgrades):
    plain = sum(not shares_slots(u.package) for u in upgrades)
    return plain + len({(u.package, u.version) for u in upgrades if shares_slots(u.package)})


def broken(running, moved, reqs):
    """world_3.World.broken over keys."""
    post = {**running, **moved}
    for key, v in post.items():
        for r in reqs.get(key, {}).get(v, ()):
            if key in moved or r.package in moved:
                there = post.get(r.package)
                if there is None or not r.range.contains(there):
                    return key, v, r
    return None


def check(inp, upgrades):
    """Rules 3 and 4, rule 4 by exhaustion."""
    weekday, done, moves = inp.day % 7, set(), {}
    for u in upgrades:
        deployment = inp.deployments[u.deployment_id]
        assert weekday in deployment.windows, "outside window"
        assert u.deployment_id not in inp.frozen, "frozen"
        assert u.package in deployment.packages, "not run"
        assert u.version in inp.releases[u.package], "not installable"
        assert u.version > deployment.packages[u.package], "not newer"
        assert (u.deployment_id, u.package) not in done, "twice"
        done.add((u.deployment_id, u.package))
        moves.setdefault(u.deployment_id, {})[u.package] = u.version
    for d, moved in moves.items():
        problem = broken(inp.deployments[d].packages, moved, inp.requirements)
        assert problem is None, f"rule 3: {d} {moved}: {problem}"
    used = slots_of(upgrades)
    assert used <= inp.slots, f"{used} slots of {inp.slots}"
    if used == inp.slots:
        return
    plan_pairs = {(u.package, u.version) for u in upgrades}
    for d, held in inp.exposures.items():
        deployment = inp.deployments[d]
        if weekday not in deployment.windows or d in inp.frozen:
            continue
        running = deployment.packages
        for e in held:
            advisory = inp.advisories[e.advisory_id]
            p = advisory.package
            if (d, p) in done:
                continue
            closers = [v for v in inp.releases.get(p, ()) if v > running[p] and not advisory.affects(v)]
            others = [q for q in running if q != p and (d, q) not in done and inp.releases.get(q)]
            options = [[None, *[v for v in inp.releases[q] if v > running[q]]] for q in others]
            for first in closers:
                for pick in itertools.product(*options):
                    extra = {p: first, **{q: v for q, v in zip(others, pick) if v is not None}}
                    pairs = set(plan_pairs)
                    pairs.update((q, v) for q, v in extra.items() if shares_slots(q))
                    cost = sum(not shares_slots(u.package) for u in upgrades) + \
                        sum(not shares_slots(q) for q in extra) + \
                        len({pair for pair in pairs if shares_slots(pair[0])})
                    if cost > inp.slots:
                        continue
                    if broken(running, {**moves.get(d, {}), **extra}, inp.requirements) is None:
                        raise AssertionError(
                            f"{used} of {inp.slots} slots while {d} could add {extra} to close "
                            f"{e.advisory_id}")


def test_random_states_keep_rules_3_and_4():
    rng = random.Random(7)
    for case in range(150):
        world = World(random.Random(rng.getrandbits(64)), dense=case % 2 == 0)
        inp = world.input(rng.choice((0, 1, 2, 3, 5, 8, 1000)))
        got = planner.plan(inp)
        check(inp, got)
        assert planner.plan(world.input(inp.slots, random.Random(case))) == got, "input order"


def test_a_warm_memo_plans_what_a_cold_one_does():
    rng = random.Random(11)
    memo, world = planner.Memo(), World(random.Random(1))
    for step in range(500):
        if step % 100 == 0:
            world, memo = World(random.Random(rng.getrandbits(64)), dense=step % 200 == 0), planner.Memo()
        world.change()
        inp = world.input(rng.choice((1, 2, 3, 8, 1000)))
        warm = planner.plan(inp, memo)
        assert warm == planner.plan(inp), f"step {step}"
        check(inp, warm)


V = lambda n: (n,)      # noqa: E731


def _state(packages, requirements, advisories, deployments, slots, day=5):
    """A PlanInput from {package: releases}, {package: {version: requirements}}, advisories and
    {deployment id: (criticality, running)} where every deployment has a window every day."""
    held, running = {}, {}
    for deployment_id, (criticality, runs) in deployments.items():
        running[deployment_id] = Deployment(deployment_id, criticality, frozenset(range(7)),
                                            MappingProxyType(runs))
        found = tuple(Exposure(deployment_id, a.advisory_id, 0, 30)
                      for a in advisories.values()
                      if a.package in runs and a.affects(runs[a.package]))
        if found:
            held[deployment_id] = found
    return PlanInput(day, slots, MappingProxyType(running), MappingProxyType(packages),
                     MappingProxyType(advisories), MappingProxyType(held), frozenset(),
                     MappingProxyType(requirements))


def test_a_pair_that_needs_its_dependent_gets_both_upgrades():
    q, p = ("plain", "q"), ("plain", "p")
    singles = {("plain", f"s{n}"): (V(1), V(2)) for n in range(3)}
    packages = {q: (V(1), V(2), V(3)), p: (V(1), V(2)), **singles}
    requirements = {q: {}, p: {V(1): (Requirement(q, Range(None, V(3))),),
                               V(2): (Requirement(q, Range(V(3), None)),)},
                    **{s: {} for s in singles}}
    advisories = {"BIG": Advisory("BIG", q, (Range(None, V(3)),), 95, 900, 0, 1)}
    deployments = {"big": (5, {q: V(1), p: V(1)})}
    for n, s in enumerate(singles):
        advisories[f"S{n}"] = Advisory(f"S{n}", s, (Range(None, V(2)),), 20, 100, 0, None)
        deployments[f"s{n}"] = (1, {s: V(1)})
    plan = planner.plan(_state(packages, requirements, advisories, deployments, slots=2))
    assert {(u.deployment_id, u.package, u.version) for u in plan} == {
        ("big", q, V(3)), ("big", p, V(2))}, plan


def test_a_cohort_bundle_is_bought_once_for_everyone_even_when_singles_could_use_the_slots():
    wren = "wren"
    lib, api, worker = (wren, "lib"), (wren, "api"), (wren, "worker")
    packages = {lib: tuple(V(n) for n in (1, 2, 3, 4)), api: (V(1), V(2)),
                worker: (V(1), V(2), V(3))}
    requirements = {
        lib: {},
        api: {V(1): (Requirement(lib, Range(None, V(2))),),
              V(2): (Requirement(lib, Range(V(3), None)),)},
        worker: {V(1): (Requirement(lib, Range(None, V(2))),),
                 V(2): (Requirement(lib, Range(V(3), V(4))),),
                 V(3): (Requirement(lib, Range(V(5), None)),)}}
    advisories = {"BUNDLE": Advisory("BUNDLE", lib, (Range(None, V(2)),), 90, 900, 0, 1)}
    deployments = {f"c{n}": (3, {lib: V(1), api: V(1), worker: V(1)}) for n in range(6)}
    for n in range(8):
        package = ("plain", f"p{n}")
        packages[package], requirements[package] = (V(1), V(2)), {}
        advisories[f"S{n}"] = Advisory(f"S{n}", package, (Range(None, V(2)),), 70, 500, 0, None)
        deployments[f"s{n}"] = (5, {package: V(1)})
    plan = planner.plan(_state(packages, requirements, advisories, deployments, slots=4))
    moved = {(u.deployment_id, u.package[1], u.version) for u in plan if u.package[0] == wren}
    assert moved == {(f"c{n}", name, version) for n in range(6)
                     for name, version in (("lib", V(3)), ("api", V(2)), ("worker", V(2)))}
    assert slots_of(plan) <= 4
