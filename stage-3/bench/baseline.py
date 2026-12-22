"""The stage-3 starting policy (§14 as stage 3 words it), frozen: the number every planner change
is measured against.

Open exposures on deployments that may be upgraded today and that some released newer version
would close, heaviest first (ties: lower deployment id, then advisory id). A walk takes them in
order: an exposure whose deployment and package the plan has not upgraded gets the oldest release
that closes it, that leaves the plan's upgrades within `slots` slots (upgrades of one non-plain
package to one version share a slot) and that rule 3 allows to be added to the plan; one that no
such release closes is passed over. After a walk that added an upgrade, walk again. After one
that added nothing, take the first exposure that some set of upgrades of its deployment, which
rule 3 allows to be added to the plan together, would close within `slots`; add the set with the
fewest upgrades (ties: the oldest versions, found first) and walk again. Stop when there is none.

The search for a set is exact up to `NODES` explored sets and `SIZE` upgrades; `STATS` counts the
times it gave up (the walk then passes the exposure over).
"""

from bisect import bisect_right

from exposure.model import PlanInput, Upgrade, shares_slots

NODES = 20000
SIZE = 8
STATS = {"sets": 0, "capped": 0}


def violates(running, moved, requirements):
    """Whether a requirement of or on a package in `moved` fails once `moved` is carried out."""
    for package, was in running.items():
        version = moved.get(package, was)
        for need in requirements[package].get(version, ()) if package in requirements else ():
            if package in moved or need.package in moved:
                there = moved.get(need.package, running.get(need.package))
                if there is None or not need.range.contains(there):
                    return True
    return False


def broken(running, moved, requirements):
    """The first requirement `violates` finds, as (package, required package, range), or None."""
    for package, was in sorted(running.items()):
        version = moved.get(package, was)
        for need in requirements[package].get(version, ()) if package in requirements else ():
            if package in moved or need.package in moved:
                there = moved.get(need.package, running.get(need.package))
                if there is None or not need.range.contains(there):
                    return package, need
    return None


def plan(inp: PlanInput) -> list[Upgrade]:
    weekday, day = inp.day % 7, inp.day
    found = []
    for held in inp.exposures.values():
        for exposure in held:
            deployment = inp.deployments[exposure.deployment_id]
            if weekday not in deployment.windows or exposure.deployment_id in inp.frozen:
                continue
            advisory = inp.advisories[exposure.advisory_id]
            package = advisory.package
            releases = inp.releases.get(package, ())
            running = deployment.packages[package]
            closers = [v for v in releases[bisect_right(releases, running):]
                       if not advisory.affects(v)]
            if not closers:
                continue
            exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
            weight = (deployment.criticality * advisory.severity
                      * (10 if exploited else 1) * (5 if day > exposure.fix_by else 1))
            found.append((-weight, exposure.deployment_id, exposure.advisory_id, package,
                          closers))
    found.sort(key=lambda row: row[:3])
    state = _Plan(inp)
    failed: dict = {}
    while True:
        added = False
        for _, deployment_id, advisory_id, package, closers in found:
            if package in state.moves.get(deployment_id, ()):
                continue
            before = failed.get((deployment_id, advisory_id))
            if before and before[0] == state.stamp.get(deployment_id, 0) and (
                    before[1] == "rule 3" or before[2] == len(state.bought)):
                continue
            reason = state.single(deployment_id, package, closers)
            if reason is None:
                added = True
            else:
                failed[deployment_id, advisory_id] = (
                    state.stamp.get(deployment_id, 0), reason, len(state.bought))
        if added:
            continue
        for _, deployment_id, advisory_id, package, closers in found:
            if package in state.moves.get(deployment_id, ()):
                continue
            key = (deployment_id, advisory_id, "set")
            before = failed.get(key)
            if before and before[0] == state.stamp.get(deployment_id, 0) and \
                    before[1] == len(state.bought):
                continue
            if state.bundle(deployment_id, package, closers):
                added = True
                break
            failed[key] = (state.stamp.get(deployment_id, 0), len(state.bought))
        if not added:
            return state.upgrades


class _Plan:
    def __init__(self, inp):
        self.inp = inp
        self.moves: dict[str, dict] = {}        # deployment -> {package: version}
        self.stamp: dict[str, int] = {}         # deployment -> number of its upgrades planned
        self.bought: set = set()                # (shared package, version) taken
        self.used = 0
        self.upgrades: list[Upgrade] = []

    def price(self, package, version):
        return 0 if shares_slots(package) and (package, version) in self.bought else 1

    def add(self, deployment_id, package, version):
        self.used += self.price(package, version)
        if shares_slots(package):
            self.bought.add((package, version))
        self.moves.setdefault(deployment_id, {})[package] = version
        self.stamp[deployment_id] = self.stamp.get(deployment_id, 0) + 1
        self.upgrades.append(Upgrade(deployment_id, package, version))

    def single(self, deployment_id, package, closers):
        """Add the oldest release that closes and is allowed; else the reason it was not."""
        running = self.inp.deployments[deployment_id].packages
        moved = self.moves.get(deployment_id, {})
        reason = "rule 3"
        for version in closers:
            if violates(running, {**moved, package: version}, self.inp.requirements):
                continue
            if self.used + self.price(package, version) > self.inp.slots:
                reason = "slots"
                continue
            self.add(deployment_id, package, version)
            return None
        return reason

    def bundle(self, deployment_id, package, closers):
        """Add the smallest set of upgrades of the deployment, within the slots left, that moves
        `package` to one of `closers` and that rule 3 allows with the plan's; False if none."""
        inp = self.inp
        running = inp.deployments[deployment_id].packages
        moved = self.moves.get(deployment_id, {})
        free = inp.slots - self.used
        budget = [NODES]

        def newer(name):
            releases = inp.releases.get(name, ())
            return releases[bisect_right(releases, running[name]):]

        def cost(chosen):
            return sum(self.price(name, version) for name, version in chosen.items())

        def search(chosen, limit):
            if budget[0] <= 0:
                return None
            budget[0] -= 1
            if cost(chosen) > free:
                return None
            problem = broken(running, {**moved, **chosen}, inp.requirements)
            if problem is None:
                return chosen
            if len(chosen) >= limit:
                return None
            holder, need = problem
            options = [] if need.package not in running or need.package in chosen \
                or need.package in moved else [
                    (need.package, v) for v in newer(need.package) if need.range.contains(v)]
            options += [(holder, v) for v in newer(holder)
                        if holder not in chosen and holder not in moved]
            for name, version in options:
                found = search({**chosen, name: version}, limit)
                if found:
                    return found
            return None

        STATS["sets"] += 1
        for limit in range(2, SIZE + 1):
            for version in closers:
                found = search({package: version}, limit)
                if found:
                    for name in sorted(found):
                        self.add(deployment_id, name, found[name])
                    return True
            if budget[0] <= 0:
                STATS["capped"] += 1
                return False
        return False
