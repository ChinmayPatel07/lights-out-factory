"""Which upgrades go on a day's patch plan (spec §10 and stage 2, "Plans").

Pure: no I/O, no change to the input, and the upgrades depend only on the content of the input,
never on the order its mappings or sequences iterate in (all arithmetic is on integers).

A slot buys either one upgrade of a `plain` package on one deployment, or one version of a
package of another ecosystem for every deployment that takes it. So slots are bought one at a
time, each the one that closes the most weight:

* a (deployment, package) pair of a plain package, moved to the release that closes the most
  weight less the weight of any exposure it would newly open (the newest among equals);
* or one release of a shared package, worth what every deployment that may be upgraded today
  gains by it beyond the releases already bought. That worth only shrinks as releases are
  bought, so buying the best each time is within 37% of the best choice and in practice near it.

A pair's weight is spec §11's, with the overdue factor averaged over the coming week, raised when
the deployment's next window is far off, and doubled for a release that leaves no exposure. A
release once bought that no advisory covers also takes along every other deployment running an
older version of the package: it costs no slot, and a later advisory is less likely to find them.

docs/OPTIMIZATION.md records what each rule is worth.

Speed: all requests share one lock, so a plan must not redo the whole fleet's work. A Memo keeps
what was worked out before, beside what it was worked out from, and uses it again only while that
still holds: scores while the deployment, its exposures and the package are unchanged and the day
has not changed their weights; upgrade records while the deployment moves to the same version; and
the whole plan while every input to it is unchanged, as on a new day on which nothing happened,
or when the day is like the same weekday a week before (who may be upgraded goes by weekday).
"""

import gc
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping, Sequence
from heapq import heapify, heappop, heapreplace, merge
from operator import mul

from .model import (Advisory, Deployment, Exposure, Package, PlanInput, Upgrade, shares_slots)
from .versions import VersionKey

EXPLOITED = 10      # spec §11
OVERDUE = 5         # spec §11
AHEAD = 7           # days of overdue weight looked at beyond today
WAIT_BONUS = 10     # each further day until the next window adds 1/WAIT_BONUS to a pair's rank
CLEARS_ALL = 2      # rank factor of an upgrade that leaves the pair with no exposure
NEVER = 1 << 62     # a day that does not come

Exposed = tuple[tuple[str, int], ...]       # a pair's open (advisory id, fix-by day), sorted


class Scores:
    """What moving a pair to each mark is worth, for criticality 1: every pair with the same
    exposures and first newer mark shares it."""
    __slots__ = ("since", "until", "unit", "best", "mark", "closable", "scaled")

    def __init__(self, since: int, until: int, unit: list[int], closable: bool):
        self.since, self.until = since, until       # the days it holds
        self.unit = unit                            # per mark, never below 0
        self.best = max(unit, default=0)
        self.mark = -1                              # the newest mark worth `best`
        if self.best:
            self.mark = len(unit) - 1
            while unit[self.mark] != self.best:
                self.mark -= 1
        self.closable = closable                    # some upgrade closes an exposure
        self.scaled = {1: unit}

    def times(self, factor: int) -> list[int]:
        """The scores at this weight: one list per factor, shared, never changed."""
        found = self.scaled.get(factor)
        if found is None:
            found = self.scaled[factor] = [factor * s for s in self.unit]
        return found


class Catalog:
    """A package's installable releases and advisories, as read on one day.

    Releases fall into stretches that the same advisories cover. A mark is the newest release of
    a stretch, so no other release of the stretch is worth moving to; scores are lists by mark.
    """
    __slots__ = ("releases", "advisories", "shared", "since", "until", "index", "urgency",
                 "marks", "covered", "clear", "scored")

    def __init__(self, package: Package, releases: tuple[VersionKey, ...],
                 advisories: list[Advisory], day: int):
        self.releases, self.advisories = releases, advisories
        self.shared = shares_slots(package)
        self.since, self.until = day, NEVER         # the days its urgencies hold
        self.index: dict[str, int] = {}             # advisory id -> position in the lists
        self.urgency: list[int] = []                # severity, with the exploited factor
        spans, bounds = [], {len(releases)}
        for number, advisory in enumerate(advisories):
            exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
            if advisory.exploited_day is not None and not exploited:
                self.until = min(self.until, advisory.exploited_day)
            self.index[advisory.advisory_id] = number
            self.urgency.append(advisory.severity * (EXPLOITED if exploited else 1))
            spans.append(_spans(advisory, releases))
            bounds.update(edge for span in spans[-1] for edge in span)
        bounds.discard(0)
        self.marks = [bound - 1 for bound in sorted(bounds)]    # release indices, ascending
        self.covered = [[mark for start, stop in found      # per advisory, the marks it covers
                         for mark in range(bisect_left(self.marks, start),
                                           bisect_left(self.marks, stop))]
                        for found in spans]
        hit = {mark for marks in self.covered for mark in marks}
        self.clear = [mark for mark in range(len(self.marks)) if mark not in hit]
        self.scored: dict[tuple[Exposed, int], Scores] = {}

    def version(self, mark: int) -> VersionKey:
        return self.releases[self.marks[mark]]

    def first(self, running: VersionKey) -> int:
        """The first mark newer than the running version."""
        return bisect_left(self.marks, bisect_right(self.releases, running))

    def gains(self, exposed: Exposed, day: int) -> tuple[list[int], int]:
        """For each mark, the weight a move there closes less the weight it newly opens (at
        criticality 1), and the first day after `day` on which that changes."""
        values, until = {}, NEVER
        for advisory_id, fix_by in exposed:
            days_in_time = fix_by - day + 1     # of today and the AHEAD - 1 days after it
            if days_in_time >= AHEAD:
                lateness = AHEAD
                if fix_by - AHEAD + 2 < until:
                    until = fix_by - AHEAD + 2
            elif days_in_time > 0:
                lateness = OVERDUE * AHEAD - (OVERDUE - 1) * days_in_time
                until = day + 1
            else:
                lateness = OVERDUE * AHEAD
            number = self.index[advisory_id]
            values[number] = self.urgency[number] * lateness
        gains = [sum(values.values())] * len(self.marks)
        for number, marks in enumerate(self.covered):
            value = values.get(number)
            if value is None:       # not open yet: moving into its range would open it
                value = self.urgency[number] * AHEAD
            for mark in marks:
                gains[mark] -= value
        return gains, until

    def closes(self, exposed: Exposed, first: int, mark: int) -> bool:
        """Whether a move to this mark is an upgrade that closes at least one exposure."""
        return mark >= first and any(mark not in self.covered[self.index[a]] for a, _ in exposed)

    def scores(self, exposed: Exposed, first: int, day: int) -> Scores:
        found = self.scored.get((exposed, first))
        if found is None or not found.since <= day < found.until:
            gains, until = self.gains(exposed, day)
            for mark in self.clear:
                gains[mark] *= CLEARS_ALL
            unit = [0] * first + [g if g > 0 else 0 for g in gains[first:]]
            count = len(self.marks) - first
            closable = any(
                len(covered) - bisect_left(covered, first) < count
                for covered in (self.covered[self.index[a]] for a, _ in exposed))
            found = self.scored[exposed, first] = Scores(day, until, unit, closable)
        return found


class Pair:
    """One (deployment, package) with open exposures: what it is scored from, and the scores."""
    __slots__ = ("exposed", "running", "criticality", "catalog", "first", "scores")

    def __init__(self, exposed: Exposed, running: VersionKey, criticality: int):
        self.exposed, self.running, self.criticality = exposed, running, criticality
        self.catalog: Catalog | None = None     # not scored yet
        self.first = 0
        self.scores: Scores | None = None

    def evaluate(self, catalog: Catalog, day: int) -> None:
        if catalog is not self.catalog:
            self.catalog, self.first = catalog, catalog.first(self.running)
        self.scores = catalog.scores(self.exposed, self.first, day)


class Fleet:
    """One deployment's pairs, ranked."""
    __slots__ = ("deployment", "exposures", "criticality", "factor", "pairs", "catalogs",
                 "since", "until", "stamp", "plain", "shared", "closable", "weighted", "ranking")

    def __init__(self, deployment: Deployment, exposures: Sequence[Exposure],
                 advisories: Mapping[str, Advisory], before: "Fleet | None"):
        self.deployment, self.exposures = deployment, exposures
        self.criticality = deployment.criticality
        # The rank factor on each weekday the deployment has a window.
        self.factor = {day: WAIT_BONUS - 1 + _wait(deployment, day) for day in deployment.windows}
        grouped: dict[Package, list[tuple[str, int]]] = {}
        for exposure in exposures:
            package = advisories[exposure.advisory_id].package
            grouped.setdefault(package, []).append((exposure.advisory_id, exposure.fix_by))
        self.pairs: dict[Package, Pair] = {}
        for package, found in sorted(grouped.items()):
            exposed = tuple(sorted(found))
            running = deployment.packages[package]
            pair = before.pairs.get(package) if before else None
            if (pair is None or pair.exposed != exposed or pair.running != running
                    or pair.criticality != deployment.criticality):
                pair = Pair(exposed, running, deployment.criticality)
            self.pairs[package] = pair
        self.catalogs: list[Catalog | None] | None = None     # what the ranking was made from
        self.since = self.until = self.stamp = 0
        self.plain: list[tuple[int, Package, int]] = []       # (-score, package, mark), sorted
        self.shared: list[tuple[Package, Scores]] = []
        self.closable: list[Package] = []
        self.weighted: dict[int, list] = {}                   # weekday -> (package, scores)
        self.ranking = None         # a new object whenever the ranking changes

    def made_from(self, deployment: Deployment, exposures: Sequence[Exposure]) -> bool:
        if deployment is not self.deployment:
            before = self.deployment
            if (deployment.criticality != before.criticality
                    or deployment.windows != before.windows
                    or deployment.packages != before.packages):
                return False
            self.deployment = deployment
        if exposures is not self.exposures:
            if exposures != self.exposures:
                return False
            self.exposures = exposures
        return True

    def refresh(self, catalogs: dict[Package, Catalog], day: int, stamp: int) -> None:
        """Score the pairs whose package has changed, or whose weights have by `day`."""
        found = [catalogs.get(package) for package in self.pairs]
        changed = found != self.catalogs
        since, until = 0, NEVER
        for pair, catalog in zip(self.pairs.values(), found):
            if catalog is None:     # nothing of the package is installable
                continue
            if pair.catalog is not catalog or not pair.scores.since <= day < pair.scores.until:
                pair.evaluate(catalog, day)
                changed = True
            since = max(since, pair.scores.since)
            until = min(until, pair.scores.until)
        self.since, self.until, self.stamp = since, until, stamp
        if changed:
            self.catalogs, self.ranking = found, object()
            self.plain, self.shared, self.closable, self.weighted = [], [], [], {}
            for (package, pair), catalog in zip(self.pairs.items(), found):
                if catalog is None:
                    continue
                if pair.scores.closable:
                    self.closable.append(package)
                if not pair.scores.best:
                    continue
                if catalog.shared:
                    self.shared.append((package, pair.scores))
                else:
                    self.plain.append(
                        (-self.criticality * pair.scores.best, package, pair.scores.mark))
            self.plain.sort()

    def on(self, weekday: int) -> list[tuple[Package, list[int]]]:
        """The shared pairs' scores as they rank on this weekday."""
        found = self.weighted.get(weekday)
        if found is None:
            factor = self.criticality * self.factor[weekday]
            found = self.weighted[weekday] = [
                (package, scores.times(factor)) for package, scores in self.shared]
        return found


class Memo:
    """What one state's plans can share; make a new one for a new state (reset, import), where an
    advisory id may name another package. Plans are the same with or without it."""

    def __init__(self) -> None:
        self.catalogs: dict[Package, Catalog] = {}
        self.fleet: dict[str, Fleet] = {}
        self.stamp = 0      # grows whenever a package is read afresh or drops out
        self.upgrades: dict[tuple[str, Package], Upgrade] = {}     # the latest of each pair
        self.groups: dict[tuple[Package, VersionKey], dict[str, Upgrade]] = {}   # by deployment
        self.seen: dict[str, Deployment] = {}                      # as indexed in `runs`
        self.runs: dict[Package, dict[str, VersionKey]] = {}       # package -> who runs what
        # (inputs, plan) of the latest plan, and of the latest made for each weekday.
        self.latest: tuple[list, list[Upgrade]] | None = None
        self.plans: dict[int, tuple[list, list[Upgrade]]] = {}


class Offer:
    """A shared package on the plan's day: the pairs that gain by some release of it, and the
    releases bought so far. Pairs with the same scores are one row."""
    __slots__ = ("rows", "vectors", "members", "counts", "columns", "current", "total", "owner",
                 "bought", "changes")

    def __init__(self) -> None:
        self.rows: dict[int, list[str]] = {}    # id of a score list -> its deployments
        self.vectors: list[list[int]] = []      # per row, its weighted score by mark
        self.members: list[list[str]] = []      # per row, its deployments
        self.counts: list[int] = []
        self.columns: list[tuple[int, ...]] = []    # per mark, every row's score
        self.current: list[int] = []            # per row, its score at the release it takes
        self.total = 0                          # of all pairs
        self.owner: list[int] = []              # per row, the mark it takes; -1 none
        self.bought: list[int] = []             # marks, each taken by some row
        self.changes = 0

    def open(self) -> None:
        self.columns = list(zip(*self.vectors))
        self.counts = [len(members) for members in self.members]
        self.current = [0] * len(self.vectors)
        self.owner = [-1] * len(self.vectors)

    def worth(self, mark: int) -> int:
        """What buying this release would add."""
        return sum(map(mul, map(max, self.columns[mark], self.current), self.counts)) - self.total

    def buy(self, mark: int) -> int:
        """Buy a release; each pair takes it if it beats the one it had (the newer of equals).
        Returns the change in slots: a release that no pair takes any more costs nothing."""
        column = self.columns[mark]
        self.owner = [mark if new > old or (new == old and new and mark > had) else had
                      for new, old, had in zip(column, self.current, self.owner)]
        self.current = list(map(max, self.current, column))
        self.total = sum(map(mul, self.current, self.counts))
        self.changes += 1
        before = len(self.bought)
        self.bought.append(mark)
        if before:
            taken = set(self.owner)
            self.bought = [m for m in self.bought if m in taken]
        return len(self.bought) - before

    def takers(self) -> dict[int, list[str]]:
        """Mark -> the deployments that move there, in id order."""
        found: dict[int, list[str]] = {}
        for members, mark in zip(self.members, self.owner):
            if mark >= 0:
                found.setdefault(mark, []).extend(members)
        for deployments in found.values():
            deployments.sort()
        return found


class Draft:
    """The plan as it is put together."""

    def __init__(self, catalogs: dict[Package, Catalog], memo: Memo):
        self.catalogs, self.memo = catalogs, memo
        self.upgrades: list[Upgrade] = []
        self.taken: dict[Package, set[str]] = {}    # shared package -> deployments upgraded

    def record(self, deployment_id: str, package: Package, version: VersionKey) -> Upgrade:
        found = self.memo.upgrades.get((deployment_id, package))
        if found is None or found.version != version:
            found = self.memo.upgrades[deployment_id, package] = Upgrade(deployment_id, package,
                                                                         version)
        return found

    def add(self, deployment_id: str, package: Package, mark: int) -> None:
        catalog = self.catalogs[package]
        self.upgrades.append(self.record(deployment_id, package, catalog.version(mark)))
        if catalog.shared:
            self.taken.setdefault(package, set()).add(deployment_id)

    def add_group(self, package: Package, mark: int, deployments: list[str]) -> None:
        """All the deployments that take one release of a shared package."""
        version = self.catalogs[package].version(mark)
        made = self.memo.groups.get((package, version))
        if made is None:
            made = self.memo.groups[package, version] = {}
        try:
            found = list(map(made.__getitem__, deployments))
        except KeyError:        # some have not been planned to take this release before
            for deployment_id in deployments:
                if deployment_id not in made:
                    made[deployment_id] = Upgrade(deployment_id, package, version)
            found = list(map(made.__getitem__, deployments))
        self.upgrades += found
        self.taken.setdefault(package, set()).update(deployments)


def plan(inp: PlanInput, memo: Memo | None = None) -> list[Upgrade]:
    """The upgrades for `inp.day`: they take at most `inp.slots` slots, one per deployment and
    package, and fewer slots only when no further allowed upgrade would close an open exposure
    (spec §1, rules 3 and 4)."""
    # The plan makes thousands of short-lived containers and no reference cycle, so the collector
    # has nothing to find in them; running meanwhile, it promotes them and then scans the whole
    # state for garbage.
    collecting = gc.isenabled()
    gc.disable()
    try:
        return _plan(inp, memo or Memo())
    finally:
        if collecting:
            gc.enable()


def _plan(inp: PlanInput, memo: Memo) -> list[Upgrade]:
    day, weekday = inp.day, inp.day % 7
    if not inp.slots:
        return []
    catalogs = _catalogs(inp, memo)
    fleets: dict[str, Fleet] = {}
    # Everything the plan is made from. Packages and their weights: the stamp and each ranking.
    # Deployments: those that may be upgraded today, with their weekday factor or, unexposed, as
    # they are.
    inputs: list = [inp.slots, memo.stamp]
    for deployment_id, deployment in inp.deployments.items():
        if weekday not in deployment.windows or deployment_id in inp.frozen:
            continue
        exposures = inp.exposures.get(deployment_id)
        if not exposures:
            inputs.append(deployment)
            continue
        fleet = memo.fleet.get(deployment_id)
        if fleet is None or not fleet.made_from(deployment, exposures):
            fleet = memo.fleet[deployment_id] = Fleet(deployment, exposures, inp.advisories, fleet)
        if fleet.stamp != memo.stamp or not fleet.since <= day < fleet.until:
            fleet.refresh(catalogs, day, memo.stamp)
        fleets[deployment_id] = fleet
        inputs.append(fleet.ranking)
        inputs.append(fleet.factor[weekday])
    for made in (memo.latest, memo.plans.get(weekday)):
        if made is not None and made[0] == inputs:
            break
    else:
        made = inputs, _draft(inp, memo, catalogs, fleets).upgrades
    memo.latest = memo.plans[weekday] = made
    return list(made[1])


def _draft(inp: PlanInput, memo: Memo, catalogs: dict[Package, Catalog],
           fleets: dict[str, Fleet]) -> Draft:
    """Choose the day's upgrades from the fleets that may be upgraded."""
    weekday = inp.day % 7
    offers: dict[Package, Offer] = {}
    queues = []
    for deployment_id, fleet in fleets.items():
        for package, vector in fleet.on(weekday):
            offer = offers.get(package)
            if offer is None:
                offer = offers[package] = Offer()
            members = offer.rows.get(id(vector))
            if members is None:
                members = offer.rows[id(vector)] = []
                offer.vectors.append(vector)
                offer.members.append(members)
            members.append(deployment_id)
        if fleet.plain:
            queues.append(_queue(fleet.plain, deployment_id, fleet.factor[weekday]))
    picks, used = _choose(inp.slots, offers, merge(*queues))
    draft = Draft(catalogs, memo)
    takers = {package: offer.takers() for package, offer in offers.items() if offer.bought}
    for package, deployment_id, mark in picks:
        if deployment_id is not None:
            draft.add(deployment_id, package, mark)
        elif mark in takers.get(package, ()):   # a release still taken by some deployment
            draft.add_group(package, mark, takers[package].pop(mark))
    bought = {package: list(offer.bought) for package, offer in offers.items() if offer.bought}
    if used < inp.slots:
        _fill(inp, fleets, bought, draft, used)
    _bring_along(inp, bought, draft)
    return draft


def _catalogs(inp: PlanInput, memo: Memo) -> dict[Package, Catalog]:
    """Every package with advisories and an installable release, read afresh only if changed."""
    advisories: dict[Package, list[Advisory]] = {}
    for advisory in inp.advisories.values():
        advisories.setdefault(advisory.package, []).append(advisory)
    catalogs = {}
    for package, found in advisories.items():
        releases = inp.releases.get(package)
        if not releases:
            if memo.catalogs.pop(package, None) is not None:    # every release was yanked
                memo.stamp += 1
            continue
        catalog = memo.catalogs.get(package)
        if (catalog is None or not catalog.since <= inp.day < catalog.until
                or catalog.advisories != found
                or (catalog.releases is not releases and catalog.releases != tuple(releases))):
            catalog = memo.catalogs[package] = Catalog(package, tuple(releases), found, inp.day)
            memo.stamp += 1
        catalogs[package] = catalog
    return catalogs


def _queue(ranked: list, deployment_id: str, factor: int) -> Iterator[tuple]:
    """A deployment's plain pairs in plan order, comparable with every other deployment's."""
    for score, package, mark in ranked:
        yield score * factor, deployment_id, package, mark


def _choose(slots: int, offers: dict[Package, Offer],
            plain: Iterator[tuple]) -> tuple[list[tuple], int]:
    """Buy the most valuable thing next, a release of a shared package or one plain pair, until
    the slots are spent or nothing gains. Returns the picks, (package, deployment id or None for
    a shared release, mark), and the slots they take."""
    heap = []
    for package, offer in offers.items():
        offer.open()
        for mark, column in enumerate(offer.columns):
            total = sum(map(mul, column, offer.counts))
            if total:
                heap.append((-total, package, -mark, 0))
    heapify(heap)
    picks: list[tuple] = []
    used = 0
    head = next(plain, None)
    while used < slots:
        if heap:
            value, package, mark, changes = heap[0]
            offer, mark = offers[package], -mark
            if changes != offer.changes:    # bought from since it was priced: price it again
                worth = offer.worth(mark)
                if worth:
                    heapreplace(heap, (-worth, package, -mark, offer.changes))
                else:
                    heappop(heap)
                continue
            if head is None or value <= head[0]:
                heappop(heap)
                used += offer.buy(mark)
                picks.append((package, None, mark))
                continue
        if head is None:
            break
        _, deployment_id, package, mark = head
        picks.append((package, deployment_id, mark))
        used += 1
        head = next(plain, None)
    return picks, used


def _fill(inp: PlanInput, fleets: dict[str, Fleet], bought: dict[Package, list[int]],
          draft: Draft, used: int) -> None:
    """Rule 4: a slot may stay free only if no closing upgrade is left out. Those left gain
    nothing (the greedy took all that did: they open as much as they close), so the least harmful
    get the free slots first, and those that could ride a release already bought are added only
    if slots are still free after that."""
    done = {(u.deployment_id, u.package) for u in draft.upgrades}
    waiting = []
    for deployment_id, fleet in fleets.items():
        for package in fleet.closable:
            if (deployment_id, package) not in done:
                pair = fleet.pairs[package]
                catalog = pair.catalog
                unit = catalog.gains(pair.exposed, inp.day)[0]
                gains = [pair.criticality * g for g in unit]
                gain, mark = max((gains[m], m) for m in range(pair.first, len(gains))
                                 if catalog.closes(pair.exposed, pair.first, m))
                waiting.append((-gain, deployment_id, package, mark, pair, gains))
    riders = []
    for _, deployment_id, package, mark, pair, gains in sorted(waiting):
        catalog = pair.catalog
        free = [(gains[m], m) for m in bought.get(package, ())
                if catalog.closes(pair.exposed, pair.first, m)]
        if free:
            riders.append((deployment_id, package, max(free)[1]))
        elif used < inp.slots:
            draft.add(deployment_id, package, mark)
            if catalog.shared:
                bought.setdefault(package, []).append(mark)
            used += 1
    if used < inp.slots:
        for rider in riders:
            draft.add(*rider)


def _bring_along(inp: PlanInput, bought: dict[Package, list[int]], draft: Draft) -> None:
    """Upgrades that cost no slot: a deployment that runs an older version of a shared package
    whose clear release is bought moves to it too."""
    clear = {}
    for package, marks in bought.items():
        catalog = draft.catalogs[package]
        found = [mark for mark in marks if mark in catalog.clear]
        if found:
            clear[package] = max(found)
    if not clear:
        return
    runs, weekday = _index(inp, draft.memo), inp.day % 7
    for package in sorted(clear):
        behind = runs.get(package)
        if not behind:
            continue
        mark = clear[package]
        version = draft.catalogs[package].version(mark)
        for deployment_id in sorted(behind.keys() - draft.taken.get(package, set())):
            if (behind[deployment_id] < version and deployment_id not in inp.frozen
                    and weekday in inp.deployments[deployment_id].windows):
                draft.add(deployment_id, package, mark)


def _index(inp: PlanInput, memo: Memo) -> dict[Package, dict[str, VersionKey]]:
    """Which deployments run each package, brought up to date with the ones that changed."""
    for deployment_id, deployment in inp.deployments.items():
        before = memo.seen.get(deployment_id)
        if before is deployment:
            continue
        if before is not None:
            for package in before.packages:
                del memo.runs[package][deployment_id]
        for package, version in deployment.packages.items():
            memo.runs.setdefault(package, {})[deployment_id] = version
        memo.seen[deployment_id] = deployment
    if len(memo.seen) != len(inp.deployments):     # some are gone: start over
        memo.seen, memo.runs = {}, {}
        return _index(inp, memo)
    return memo.runs


def _spans(advisory: Advisory, releases: Sequence[VersionKey]) -> list[tuple[int, int]]:
    """The releases inside any of the advisory's ranges, as disjoint ascending index spans."""
    found = []
    for one in advisory.ranges:
        start = 0 if one.introduced is None else bisect_left(releases, one.introduced)
        stop = len(releases) if one.fixed is None else bisect_left(releases, one.fixed)
        if start < stop:
            found.append((start, stop))
    found.sort()
    merged: list[tuple[int, int]] = []
    for start, stop in found:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(stop, merged[-1][1]))
        else:
            merged.append((start, stop))
    return merged


def _wait(deployment: Deployment, day: int) -> int:
    """Days from `day` to the deployment's next window."""
    return next(k for k in range(1, 8) if (day + k) % 7 in deployment.windows)
