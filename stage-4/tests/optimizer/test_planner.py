"""The planner against rules 3 and 4 on random small states, and on the shapes that matter most
in stage 3: a pair that only a set of upgrades closes, a cohort's bundle, and the verifier's
densest fleet at full volume, which no budget of search may cut short.

Every plan is checked against the rules (rule 4 by exhausting every set of one deployment's
upgrades), against itself with its input shuffled, and, on states that change one thing at a
time, against a plan made with a cold Memo. Stage 4's events (an amended advisory, a withdrawn
one, a flag dated back, a late scan, an acceptance) are among the things a state changes by.
"""

import itertools
import random
from dataclasses import replace
from types import MappingProxyType

from exposure import planner
from exposure.model import (Advisory, Deployment, Exposure, PlanInput, Range, Requirement,
                            shares_slots)
from exposure.requires import Rules

FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))
POOL = [("plain", "a"), ("plain", "b"), ("plain", "c"), ("wren", "a"), ("wren", "b"),
        ("wren", "c"), ("heron", "a"), ("heron", "b"), ("crane", "a"), ("crane", "b")]


def fix_by(opened, severity):
    return opened + next(days for floor, days in FIX_DAYS if severity >= floor)


class World:
    """A tiny random state that changes one thing at a time."""

    def __init__(self, rng, dense=False, stage4=False):
        self.rng = rng
        self.dense = dense
        self.stage4 = stage4
        self.serial = 0         # advisory ids are never used again, as in the service
        self.accepted = {}      # (deployment, advisory) -> the last day it is accepted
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
        advisory_id = f"A{self.serial}"
        self.serial += 1
        exploited = self.day if rng.random() < 0.2 else None
        self.advisories[advisory_id] = Advisory(
            advisory_id, rng.choice(self.packages), tuple(ranges), rng.randint(0, 100),
            rng.randint(1, 100), self.day, exploited)
        for deployment_id in self.deployments:
            self.reconsider(deployment_id)

    def scan(self, deployment_id, late=False):
        rng = self.rng
        self.deployments[deployment_id][2] = {
            p: (rng.randrange(rng.choice((3, 6, 12))),)
            for p in rng.sample(self.packages, rng.randint(max(1, len(self.packages) // 2),
                                                           len(self.packages)))}
        self.reconsider(deployment_id, late)

    def reconsider(self, deployment_id, late=False):
        """The deployment's exposures after a scan or an amendment; a late report opens them days
        ago."""
        running = self.deployments[deployment_id][2]
        for advisory_id, advisory in self.advisories.items():
            key = deployment_id, advisory_id
            holds = advisory.package in running and advisory.affects(running[advisory.package])
            if holds and key not in self.exposures:
                self.exposures[key] = self.day - self.rng.randint(0, 14) if late else self.day
            elif not holds:
                self.exposures.pop(key, None)
                self.accepted.pop(key, None)

    def some_ranges(self):
        rng = self.rng
        ranges = []
        for _ in range(rng.choice((1, 1, 2))):
            low, high = self.bound(), self.bound()
            if low and high and low >= high:
                low, high = high, (high[0] + 1,) if low == high else low
            ranges.append(Range(low, high))
        return tuple(ranges)

    def event(self, kind):
        """What stage 4 adds: the service's plan input is the day's view of these."""
        rng = self.rng
        advisory_id = rng.choice(sorted(self.advisories)) if self.advisories else None
        if kind == 13 and advisory_id:      # amended: other ranges, other severity
            old = self.advisories[advisory_id]
            ranges = self.some_ranges() if rng.random() < 0.6 else old.ranges
            severity = rng.randint(0, 100) if rng.random() < 0.6 else old.severity
            self.advisories[advisory_id] = replace(old, ranges=ranges, severity=severity)
            for deployment_id in self.deployments:
                self.reconsider(deployment_id, late=rng.random() < 0.3)
        elif kind == 14 and advisory_id:    # withdrawn: it and its exposures leave the input
            del self.advisories[advisory_id]
            for key in [key for key in self.exposures if key[1] == advisory_id]:
                del self.exposures[key]
                self.accepted.pop(key, None)
        elif kind == 15 and advisory_id:    # flagged, dated some days back
            if self.advisories[advisory_id].exploited_day is None:
                self.advisories[advisory_id] = replace(
                    self.advisories[advisory_id], exploited_day=self.day - rng.randint(0, 10))
        elif kind == 16:                    # a scan that arrives late: exposures opened days ago
            self.scan(rng.choice(sorted(self.deployments)), late=True)
        elif kind == 17 and self.exposures:     # accepted for a while: left out of the input
            self.accepted[rng.choice(sorted(self.exposures))] = self.day + rng.randint(0, 30)

    def change(self):
        rng = self.rng
        kind = rng.randrange(18 if self.stage4 else 13)
        if kind >= 13 and self.stage4:
            self.event(kind)
        elif kind == 0:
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

    def input(self, slots, shuffle=None, reuse=False):
        """The state as a PlanInput. With `reuse`, a deployment that has not changed since the
        last one is the very same object, as the service hands it over."""
        def ordered(items):
            items = list(items)
            if shuffle:
                shuffle.shuffle(items)
            return items
        if reuse:
            made = self.__dict__.setdefault("made", {})
            deployments = {}
            for d, row in self.deployments.items():
                found = made.get(d)
                if (found is None or found.criticality != row[0] or found.windows != row[1]
                        or found.packages != row[2]):
                    found = made[d] = Deployment(d, row[0], row[1], dict(row[2]))
                deployments[d] = found
        else:
            deployments = {d: Deployment(d, row[0], row[1], dict(ordered(row[2].items())))
                           for d, row in ordered(self.deployments.items())}
        releases = {p: tuple((v,) for v in vs if v not in self.yanked[p])
                    for p, vs in ordered(self.releases.items())}
        advisories = dict(ordered(self.advisories.items()))
        exposures = {}
        for d in ordered(self.deployments):
            held = tuple(Exposure(d, a, opened, fix_by(opened, self.advisories[a].severity))
                         for (one, a), opened in sorted(self.exposures.items())
                         if one == d and self.accepted.get((one, a), -1) < self.day)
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


def test_a_warm_memo_plans_what_a_cold_one_does_when_the_deployments_are_the_same_objects():
    """As the service plans: a deployment that has not changed is the object it was before, and
    what the memo kept of its moves (the ones dropped to keep rule 3, the ones brought along)
    is read again for it."""
    rng = random.Random(12)
    memo, world = planner.Memo(), World(random.Random(2))
    kept = planner.STATS["along_kept"]
    for step in range(600):
        if step % 100 == 0:
            world, memo = World(random.Random(rng.getrandbits(64)), dense=step % 200 == 0), planner.Memo()
        world.change()
        inp = world.input(rng.choice((1, 2, 3, 8, 1000)), reuse=True)
        warm = planner.plan(inp, memo)
        assert warm == planner.plan(inp), f"step {step}"
        check(inp, warm)
    assert planner.STATS["along_kept"] > kept, "no deployment was read from the memo"


def test_a_warm_memo_plans_what_a_cold_one_does_through_the_events_of_stage_4():
    """An amended advisory, a withdrawn one (its exposures leave with it), a flag dated back, a
    scan that arrives late (exposures opened days ago) and an exposure accepted for a while (left
    out of the input) change the state like the rest: what the memo kept is read again, or not,
    exactly as a plan from nothing would."""
    rng = random.Random(41)
    memo, world = planner.Memo(), World(random.Random(3), stage4=True)
    for step in range(700):
        if step % 100 == 0:
            world = World(random.Random(rng.getrandbits(64)), dense=step % 200 == 0, stage4=True)
            memo = planner.Memo()
        world.change()
        inp = world.input(rng.choice((1, 2, 3, 8, 1000)), reuse=True)
        if rng.random() < 0.25:     # a plan for another day than the state's: before it, or after
            inp = replace(inp, day=max(0, inp.day + rng.choice((-9, -4, -1, 1, 3))))
        warm = planner.plan(inp, memo)
        assert warm == planner.plan(inp), f"step {step}"
        check(inp, warm)
        shuffled = replace(world.input(inp.slots, random.Random(step)), day=inp.day)
        assert planner.plan(shuffled) == warm, "input order"


def same_upgrades(a, b):
    """The same upgrades, in whatever order (the spec does not fix the order of the list)."""
    key = lambda u: (u.deployment_id, u.package)  # noqa: E731
    return sorted(a, key=key) == sorted(b, key=key)


def test_the_short_way_of_the_fill_makes_the_plans_the_fill_of_the_slots_makes(monkeypatch):
    """With slots to spare the fill takes a short way (`_fill_free`); it must make the plan the
    fill that weighs every set against the slots left makes: the same upgrades of the same
    releases, on random states and, with the memo warm and the deployments the same objects, on
    states that change one thing at a time. The pairs it reads come in that fill's order too."""
    rng = random.Random(41)
    free = planner.STATS["free"]
    never = lambda *args: False  # noqa: E731
    for case in range(200):
        world = World(random.Random(rng.getrandbits(64)), dense=case % 2 == 0)
        inp = world.input(rng.choice((3, 8, 40, 1000)))
        got = planner.plan(inp)
        with monkeypatch.context() as patch:
            patch.setattr(planner, "_fill_free", never)
            want = planner.plan(inp)
        assert same_upgrades(got, want), f"case {case}"
    memo = planner.Memo()
    for step in range(400):
        if step % 100 == 0:
            world, memo = World(random.Random(rng.getrandbits(64)), dense=step % 200 == 0), planner.Memo()
        world.change()
        inp = world.input(rng.choice((8, 40, 1000)), reuse=True)
        got = planner.plan(inp, memo)
        with monkeypatch.context() as patch:
            patch.setattr(planner, "_fill_free", never)
            want = planner.plan(inp)
        assert same_upgrades(got, want), f"step {step}"
        for fleet in memo.fleet.values():
            first = {p: fleet.tie(memo.rules, p)[1][0] for p in fleet.pairs}
            keys = [(first[pair.package], fleet.criticality * pair.negtop, pair.package)
                    for pair in fleet.group(memo.rules)[0]]
            assert keys == sorted(keys), f"step {step}: the pairs are not in the order of the fill"
            assert sorted(fleet.group(memo.rules)[0], key=id) == sorted(fleet.closing, key=id)
    assert planner.STATS["free"] > free, "the short way was never taken"


def test_a_release_the_plan_buys_already_is_taken_by_a_deployment_that_moves_the_package_alone():
    """`_fill` gives a deployment that moves a shared package alone, on its own, a release the
    plan buys already if one closes (it costs no slot), not the newest that does; the short way
    takes the newest, so it must give way where the two differ: where a release other than the
    one it took is bought, in the stretch that closes."""
    package = ("wren", "w")
    rules = Rules()
    rules.sync({package: tuple(V(i) for i in range(6))}, {package: {}})
    at = rules.info(package).index
    stretch = sum(1 << at[V(i)] for i in (2, 3, 4))         # what closes and is allowed alone
    entry = type("Entry", (), {"probes": [(package, stretch, at[V(4)])]})()
    found = [("d0", entry)]
    assert not planner._bought_instead(rules, {}, set(), found), "nothing is bought"
    assert planner._bought_instead(rules, {package: {V(3): 2}}, set(), found), "3 is bought"
    assert planner._bought_instead(rules, {}, {(package, V(2))}, found), "the fill buys 2"
    assert not planner._bought_instead(rules, {package: {V(4): 1}}, set(), found), "only 4 is bought"
    assert not planner._bought_instead(rules, {package: {V(1): 1, V(5): 1}}, set(), found), (
        "bought, but outside the stretch")


def test_a_move_is_checked_against_the_rules_without_looking_at_the_others_again():
    """`violates_with(running, moved, package, version)` is `violates` of the moves and one more,
    for moves that rule 3 allows."""
    rng = random.Random(23)
    agreed = {True: 0, False: 0}
    for case in range(120):
        world = World(random.Random(rng.getrandbits(64)), dense=case % 2 == 0)
        inp = world.input(1000)
        rules = Rules()
        rules.sync(inp.releases, inp.requirements)
        for deployment in inp.deployments.values():
            running = deployment.packages
            for _ in range(12):
                moved = {}
                for package in rng.sample(sorted(running), rng.randint(0, len(running))):
                    newer = [v for v in inp.releases.get(package, ()) if v > running[package]]
                    if newer:
                        moved[package] = rng.choice(newer)
                if rules.violates(running, moved):
                    continue
                for package in running:
                    if package in moved:
                        continue
                    for version in inp.releases.get(package, ()):
                        exact = rules.violates(running, {**moved, package: version})
                        assert rules.violates_with(running, moved, package, version) == exact, (
                            running, moved, package, version)
                        agreed[exact] += 1
    assert all(agreed.values()), agreed      # both answers came up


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


def test_what_is_dropped_to_keep_rule_3_is_the_same_when_the_memo_is_warm():
    """Two upgrades of one deployment that are each allowed alone, not together: the one chosen
    last goes. Planned again on the same deployment with other slots (so the plan is made afresh),
    the memo has what went, and the plan is the same."""
    p, q = ("plain", "p"), ("plain", "q")
    packages = {p: (V(1), V(2)), q: (V(1), V(2), V(3))}
    requirements = {p: {V(2): (Requirement(q, Range(None, V(2))),)}, q: {}}
    advisories = {"P": Advisory("P", p, (Range(None, V(2)),), 90, 600, 0, None),
                  "Q": Advisory("Q", q, (Range(None, V(3)),), 50, 300, 0, None)}
    inp = _state(packages, requirements, advisories, {"d": (3, {p: V(1), q: V(1)})}, slots=5)
    memo, kept = planner.Memo(), planner.STATS["settled_kept"]
    first = planner.plan(inp, memo)
    assert {(u.package, u.version) for u in first} == {(p, V(2))}, first
    for slots in (6, 7, 5):
        again = replace(inp, slots=slots)
        assert planner.plan(again, memo) == planner.plan(again) == first
        check(again, first)
    assert planner.STATS["settled_kept"] == kept + 3, "the memo was not read"


def test_what_a_deployment_brings_along_is_the_same_when_the_memo_is_warm():
    """One deployment is exposed and takes the clear release of a shared package; two others run
    the clear release before it and take it too, at no slot, but the one whose api needs the
    older one. Planned again on the same deployments with other slots, the memo has what each
    brought along, and the plan is the same."""
    lib, api = ("wren", "lib"), ("wren", "api")
    packages = {lib: (V(1), V(2), V(3)), api: (V(1), V(2))}
    requirements = {lib: {}, api: {V(1): (Requirement(lib, Range(None, V(3))),),
                                   V(2): (Requirement(lib, Range(V(2), None)),)}}
    advisories = {"L": Advisory("L", lib, (Range(None, V(2)),), 90, 900, 0, None)}
    deployments = {"d0": (3, {lib: V(1)}), "d1": (3, {lib: V(2), api: V(2)}),
                   "d2": (3, {lib: V(2), api: V(1)})}
    inp = _state(packages, requirements, advisories, deployments, slots=3)
    memo, kept = planner.Memo(), planner.STATS["along_kept"]
    first = planner.plan(inp, memo)
    assert {(u.deployment_id, u.package, u.version) for u in first} == {
        ("d0", lib, V(3)), ("d1", lib, V(3))}, first
    for slots in (4, 3, 5):
        again = replace(inp, slots=slots)
        assert planner.plan(again, memo) == planner.plan(again) == first
        check(again, first)
    assert planner.STATS["along_kept"] == kept + 2 * 3, "the memo was not read"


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


def test_a_bundle_bought_with_the_last_slots_is_taken_by_every_deployment_that_runs_it():
    """The verifier's case: three slots buy a bundle of three shared releases, and six
    deployments run the same old versions. The other five upgrades of each release cost no slot,
    so all six take the bundle (the starting policy adds them too)."""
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
    for slots in (3, 4):
        inp = _state(packages, requirements, advisories, deployments, slots=slots)
        plan = planner.plan(inp)
        assert {u.deployment_id for u in plan} == set(deployments), (slots, plan)
        assert len(plan) == 18 and slots_of(plan) == 3, (slots, plan)
        check(inp, plan)


def test_a_tie_between_deployments_goes_by_their_ids_not_by_the_order_of_the_input():
    """Found by fuzzing: d1 and d2 could each take the same set of upgrades with the slots left,
    and which one did depended on the order the deployments were listed in."""
    pa, pb, pc, ha, hb = ("plain", "a"), ("plain", "b"), ("plain", "c"), ("heron", "a"), \
        ("heron", "b")

    def need(package, low=None, high=None):
        return Requirement(package, Range(None if low is None else V(low),
                                          None if high is None else V(high)))

    def span(*bounds):
        return Range(*[None if b is None else V(b) for b in bounds])

    releases = {pa: (V(2), V(10), V(11)), pc: (V(1), V(6), V(9)), pb: (V(7), V(10)),
                hb: tuple(map(V, (1, 5, 7, 8, 9))), ha: tuple(map(V, (1, 2, 4, 9, 10, 11)))}
    requirements = {
        pa: {V(2): (need(pb), need(pc, None, 3)), V(10): (need(pc),), V(11): (need(pc, None, 6),)},
        pc: {V(1): (need(pb, 3), need(pa)), V(6): (need(pb, None, 10),), V(9): (need(pb, 0),)},
        pb: {V(7): (need(pa, 5),)},
        hb: {V(1): (need(ha, 4, 8),), V(7): (need(ha, None, 10),)},
        ha: {V(2): (need(hb, None, 10),), V(4): (need(hb, 6),)}}
    advisories = {a.advisory_id: a for a in (
        Advisory("A0", pa, (span(0, 7),), 0, 66, 12, None),
        Advisory("A1", pb, (span(1, 3), span(10, 11)), 50, 100, 12, 12),
        Advisory("A2", pa, (span(None, 4),), 97, 15, 12, None),
        Advisory("A3", ha, (span(0, 7),), 78, 54, 12, None),
        Advisory("A4", pc, (span(3, 12),), 26, 1, 12, 12),
        Advisory("A5", pb, (span(6, 12), span(3, 8)), 54, 65, 12, None),
        Advisory("A6", hb, (span(1, 5),), 57, 69, 12, None))}
    running = {"d0": (4, {pa: 5, pb: 5, hb: 2, pc: 5}),
               "d1": (5, {pa: 1, hb: 2, pc: 5, pb: 1, ha: 0}),
               "d2": (5, {pc: 0, pa: 0, hb: 3, ha: 10, pb: 2}),
               "d3": (2, {hb: 2, pa: 4, pb: 2})}
    held = {"d0": (("A0", 192), ("A4", 192), ("A5", 102), ("A6", 102)),
            "d1": (("A0", 192), ("A1", 102), ("A2", 19), ("A3", 42), ("A4", 192), ("A6", 102)),
            "d2": (("A0", 192), ("A1", 102), ("A2", 19), ("A6", 102)),
            "d3": (("A0", 192), ("A1", 102), ("A6", 102))}
    plans = []
    for order in itertools.permutations(running):
        deployments = {d: Deployment(d, running[d][0], frozenset(range(7)) if d != "d3"
                                     else frozenset((0, 2, 4, 6)),
                                     MappingProxyType({p: V(v) for p, v in running[d][1].items()}))
                       for d in order}
        exposures = {d: tuple(Exposure(d, a, 12, by) for a, by in held[d]) for d in order}
        inp = PlanInput(12, 3, MappingProxyType(deployments), MappingProxyType(releases),
                        MappingProxyType(advisories), MappingProxyType(exposures), frozenset(),
                        MappingProxyType(requirements))
        got = planner.plan(inp)
        check(inp, got)
        plans.append(got)
    assert all(got == plans[0] for got in plans), "the plan depends on the order of the input"


def dense_fleet(deployments=300, groups=33, releases=30, day=20, slots=1000):
    """The verifier's heron trios at spec §2's volume: a library and two clients of it, each
    release of a client requiring the library inside one band of five versions, so nearly every
    exposure needs a set of upgrades; 600 advisories, every deployment running 10 trios."""
    rng = random.Random(3)
    names = [[("heron", f"c{g:02}p{m}") for m in range(3)] for g in range(groups)]
    packages = [p for trio in names for p in trio]
    available = {p: tuple(V(i) for i in range(releases)) for p in packages}
    requirements = {}
    for trio in names:
        for member, package in enumerate(trio):
            requirements[package] = {
                V(i): () if member == 0 else
                (Requirement(trio[0], Range(V(i // 5 * 5), V(i // 5 * 5 + 5))),)
                for i in range(releases)}
    running = {}
    for number in range(deployments):
        band = rng.randrange(0, 3)
        running[f"d{number:03}"] = (1 + number % 5, {
            p: V(band + rng.randrange(5)) for trio in rng.sample(names, 10) for p in trio})
    advisories = {}
    for published in range(6):
        for i in range(published * 100, published * 100 + 100):
            package = packages[(i * 7) % len(packages)]
            advisories[f"ADV-{i:03}"] = Advisory(
                f"ADV-{i:03}", package, (Range(None, V(5 + rng.randrange(24))),),
                rng.randrange(101), rng.randrange(1001), published, None)
    held = {}
    for d, (_, runs) in running.items():
        found = tuple(Exposure(d, a.advisory_id, a.published_day, fix_by(a.published_day,
                                                                         a.severity))
                      for a in advisories.values() if a.package in runs
                      and a.affects(runs[a.package]))
        if found:
            held[d] = found
    deployed = {d: Deployment(d, crit, frozenset(range(7)), MappingProxyType(runs))
                for d, (crit, runs) in running.items()}
    return PlanInput(day, slots, MappingProxyType(deployed), MappingProxyType(available),
                     MappingProxyType(advisories), MappingProxyType(held), frozenset(),
                     MappingProxyType(requirements))


def closed_to_the_end(inp, got, rules, left_over=5):
    """Rule 3 holds, and with the slots the plan leaves no set of one deployment's upgrades that
    rule 3 allows closes an exposure the plan leaves open (rule 4, by the search itself)."""
    moves = {}
    for u in got:
        moves.setdefault(u.deployment_id, {})[u.package] = u.version
    for d, moved in moves.items():
        assert broken(inp.deployments[d].packages, moved, inp.requirements) is None, d
    left = inp.slots - slots_of(got)
    assert left > left_over, f"{left} slots left of {inp.slots}"
    for d, held in inp.exposures.items():
        running = inp.deployments[d].packages
        for package in {inp.advisories[e.advisory_id].package for e in held}:
            if package in moves.get(d, {}):
                continue
            index = rules.info(package).index
            closers = sum(1 << index[v] for v in inp.releases[package] if v > running[package]
                          and any(not inp.advisories[e.advisory_id].affects(v) for e in held
                                  if inp.advisories[e.advisory_id].package == package))
            assert rules.closing(running, moves.get(d, {}), package, closers, {}, left,
                                 [10 ** 9]) is None, f"{d} could close an exposure of {package}"


def test_a_dense_fleet_at_full_volume_is_closed_to_the_end():
    """Rule 4 where the search is hardest: with 1,000 slots, most of them left, every exposure
    that some rule-3 set of its deployment's upgrades closes is closed. The planner's search has
    a budget for the whole plan; running out of it left most of such a fleet open."""
    inp = dense_fleet()
    stopped = planner.STATS["short"]
    memo = planner.Memo()
    got = planner.plan(inp, memo)
    assert planner.STATS["short"] == stopped, "the search budget ran out"
    closed_to_the_end(inp, got, memo.rules)
    tomorrow = replace(inp, day=inp.day + 1)
    assert planner.plan(tomorrow, memo) == planner.plan(tomorrow), "a warm memo plans differently"


def test_two_hundred_days_on_one_memo_are_the_plans_of_each_day_alone():
    """The load the service sees: the same state asked for a plan a day later each time, with an
    exploit flag now and then. Whatever the memo keeps from one day to the next (what each
    deployment's fill found, the pairs, the sets) never changes a plan: each is the plan a fresh
    memo makes for that day, and rules 3 and 4 hold on the days looked at, with room to spare
    (slots 400) and without (slots 60)."""
    stopped, free = planner.STATS["short"], planner.STATS["free"]
    for slots in (400, 60):
        inp = dense_fleet(deployments=60, groups=12, releases=20, day=10, slots=slots)
        memo, advisories = planner.Memo(), dict(inp.advisories)
        for number in range(200):
            day = inp.day + number
            if number % 9 == 8:         # an exploit flag
                target = sorted(advisories)[number * 7 % len(advisories)]
                advisories[target] = replace(advisories[target], exploited_day=day)
            today = replace(inp, day=day, advisories=MappingProxyType(dict(advisories)))
            warm = planner.plan(today, memo)
            assert warm == planner.plan(today), f"slots {slots}, day {day}"
            if number % 25 == 0 and slots_of(warm) < slots:
                closed_to_the_end(today, warm, memo.rules, left_over=0)
    assert planner.STATS["short"] == stopped, "the search budget ran out"
    assert planner.STATS["free"] > free, "the short way of the fill was never taken"
