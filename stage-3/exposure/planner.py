"""Which upgrades go on a day's patch plan (spec §10, stage 2 "Plans", stage 3 "Requirements").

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

Requirements (stage 3): a release a pair may move to is one that rule 3 allows with nothing else
moving (`requires.Rules.allowed`): the newest such release of each stretch that the same
advisories cover. Upgrades the greedy picks for one deployment may still conflict with each
other; the later ones are dropped. Rule 4 is then met exactly: while slots are free, every pair
that some set of upgrades of its deployment (which rule 3 lets join the plan) would close gets
the cheapest such set, found by `requires.Rules.closing` within a budget of search nodes.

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
from .requires import Rules, span
from .versions import VersionKey

EXPLOITED = 10      # spec §11
OVERDUE = 5         # spec §11
AHEAD = 7           # days of overdue weight looked at beyond today
WAIT_BONUS = 10     # each further day until the next window adds 1/WAIT_BONUS to a pair's rank
CLEARS_ALL = 2      # rank factor of an upgrade that leaves the pair with no exposure
NEVER = 1 << 62     # a day that does not come
NODES = 30000       # search nodes one plan may spend on sets of upgrades (rule 4)
NO_LIMIT = 1 << 30  # slots, for a search that does not look at them

Exposed = tuple[tuple[str, int], ...]       # a pair's open (advisory id, fix-by day), sorted

STATS = {"searches": 0, "short": 0}     # for benchmarks: searches begun, plans that ran out


class Scores:
    """What moving a pair to each mark is worth, for criticality 1: every pair with the same
    exposures and first newer mark shares it."""
    __slots__ = ("since", "until", "unit", "best", "mark", "closable", "scaled", "releases",
                 "raw", "order", "source")

    def __init__(self, since: int, until: int, unit: list[int], closable: bool,
                 releases: list[int], raw: list[int], source: tuple):
        self.since, self.until = since, until       # the days it holds
        self.unit = unit                            # per mark, never below 0
        self.releases = releases                    # per mark, the release it stands for
        self.raw = raw                              # per mark, what a move there gains, signed
        self.source = source                        # (catalog, exposed, first)
        self.order: tuple[int, list[int]] | None = None
        self.best = max(unit, default=0)
        self.mark = -1                              # the newest mark worth `best`
        if self.best:
            self.mark = len(unit) - 1
            while unit[self.mark] != self.best:
                self.mark -= 1
        self.closable = closable                    # some upgrade closes an exposure
        self.scaled: dict[int, dict[int, int]] = {}

    def closing(self) -> tuple[int, list[int]]:
        """The gain (at criticality 1) of the best mark that closes an exposure, and the marks
        that do, best first (the newest of equals)."""
        found = self.order
        if found is None:
            catalog, exposed, first = self.source
            marks = sorted((m for m in range(first, len(self.raw))
                            if catalog.closes(exposed, first, m)),
                           key=lambda m: (-self.raw[m], -m))
            found = self.order = (self.raw[marks[0]] if marks else 0, marks)
        return found

    def times(self, factor: int) -> dict[int, int]:
        """The scores at this weight: release -> score, one dict per factor, shared, never
        changed."""
        found = self.scaled.get(factor)
        if found is None:
            found = self.scaled[factor] = {
                release: factor * score
                for release, score in zip(self.releases, self.unit) if score}
        return found


class Catalog:
    """A package's installable releases and advisories, as read on one day.

    Releases fall into stretches that the same advisories cover. A mark is the newest release of
    a stretch, so no other release of the stretch is worth moving to (unless rule 3 forbids it);
    scores are lists by mark.
    """
    __slots__ = ("releases", "advisories", "shared", "since", "until", "index", "urgency",
                 "marks", "covered", "clear", "scored", "masks", "clears")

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
            bounds.update(edge for span_ in spans[-1] for edge in span_)
        bounds.discard(0)
        self.marks = [bound - 1 for bound in sorted(bounds)]    # release indices, ascending
        self.covered = [[mark for start, stop in found      # per advisory, the marks it covers
                         for mark in range(bisect_left(self.marks, start),
                                           bisect_left(self.marks, stop))]
                        for found in spans]
        hit = {mark for marks in self.covered for mark in marks}
        self.clear = [mark for mark in range(len(self.marks)) if mark not in hit]
        self.clears = frozenset(self.clear)
        self.scored: dict[tuple[Exposed, int], Scores] = {}
        self.masks: list[int] | None = None         # per mark, the mask of its stretch

    def version(self, release: int) -> VersionKey:
        return self.releases[release]

    def stretches(self) -> list[int]:
        """Per mark, the mask of the releases of its stretch."""
        found = self.masks
        if found is None:
            found, start = [], 0
            for mark in self.marks:
                found.append(span(start, mark + 1))
                start = mark + 1
            self.masks = found
        return found

    def first(self, running: VersionKey) -> int:
        """The first mark newer than the running version."""
        return bisect_left(self.marks, bisect_right(self.releases, running))

    def stretch_of(self, release: int) -> int:
        """The mark of the stretch the release is in."""
        return bisect_left(self.marks, release)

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
            raw = list(gains)
            for mark in self.clear:
                gains[mark] *= CLEARS_ALL
            unit = [0] * first + [g if g > 0 else 0 for g in gains[first:]]
            count = len(self.marks) - first
            closable = any(
                len(covered) - bisect_left(covered, first) < count
                for covered in (self.covered[self.index[a]] for a, _ in exposed))
            found = self.scored[exposed, first] = Scores(day, until, unit, closable, self.marks,
                                                         raw, (self, exposed, first))
        return found


class Pair:
    """One (deployment, package) with open exposures: what it is scored from, and the scores.

    `allowed` is the mask of releases rule 3 lets the package move to with nothing else moving.
    `picks` lists, for each mark's stretch with such a release, the newest one (None when every
    mark is itself allowed, so the scores are the shared ones): `release` is the best of them."""
    __slots__ = ("exposed", "running", "criticality", "near", "epoch", "catalog", "first",
                 "scores", "allowed", "picks", "best", "release", "vectors", "free")

    def __init__(self, exposed: Exposed, running: VersionKey, criticality: int, near: tuple):
        self.exposed, self.running, self.criticality = exposed, running, criticality
        self.near = near            # the running versions of the packages it is tied to
        self.epoch = -1
        self.catalog: Catalog | None = None     # not scored yet
        self.first = 0
        self.scores: Scores | None = None
        self.allowed = 0
        self.picks: list[tuple[int, int]] | None = None
        self.best, self.release = 0, -1
        self.vectors: dict[int, dict[int, int]] = {}
        self.free = True            # every mark is allowed

    def evaluate(self, catalog: Catalog, day: int, rules: Rules, package: Package,
                 packages: Mapping[Package, VersionKey]) -> bool:
        """Score the pair; whether its scores or the releases it may move to changed."""
        epoch = rules.epoch.get(package, 0)
        if catalog is not self.catalog or epoch != self.epoch:
            self.catalog, self.first, self.epoch, self.scores = (
                catalog, catalog.first(self.running), epoch, None)
            self.allowed = rules.allowed(packages, package)
            newer = rules.info(package).full
            at = bisect_right(catalog.releases, self.running)
            self.free = self.allowed == newer >> at << at
        scores = catalog.scores(self.exposed, self.first, day)
        if scores is self.scores:
            return False
        self.scores, self.vectors = scores, {}
        if self.free:
            self.picks = None
            self.best, self.release = scores.best, (scores.releases[scores.mark] if scores.best
                                                    else -1)
            return True
        picks, best, release = [], 0, -1
        masks = catalog.stretches()
        for mark in range(self.first, len(masks)):
            found = self.allowed & masks[mark]
            if found:
                at = found.bit_length() - 1
                picks.append((at, scores.unit[mark]))
                if scores.unit[mark] >= best and scores.unit[mark]:
                    best, release = scores.unit[mark], at
        self.picks, self.best, self.release = picks, best, release
        return True

    def vector(self, factor: int) -> dict[int, int]:
        """Release -> weighted score for this pair."""
        if self.free:
            return self.scores.times(factor)
        found = self.vectors.get(factor)
        if found is None:
            found = self.vectors[factor] = {at: factor * score for at, score in self.picks if score}
        return found


class Fleet:
    """One deployment's pairs, ranked."""
    __slots__ = ("deployment", "exposures", "criticality", "factor", "pairs", "catalogs",
                 "since", "until", "stamp", "plain", "shared", "closable", "weighted", "ranking",
                 "sets", "sets_stamp", "rows", "comps")

    def __init__(self, deployment: Deployment, exposures: Sequence[Exposure],
                 advisories: Mapping[str, Advisory], before: "Fleet | None", rules: Rules):
        self.deployment, self.exposures = deployment, exposures
        self.criticality = deployment.criticality
        # The rank factor on each weekday the deployment has a window.
        self.factor = {day: WAIT_BONUS - 1 + _wait(deployment, day) for day in deployment.windows}
        grouped: dict[Package, list[tuple[str, int]]] = {}
        for exposure in exposures:
            package = advisories[exposure.advisory_id].package
            grouped.setdefault(package, []).append((exposure.advisory_id, exposure.fix_by))
        self.pairs: dict[Package, Pair] = {}
        packages = deployment.packages
        for package, found in sorted(grouped.items()):
            exposed = tuple(sorted(found))
            running = packages[package]
            near = tuple(packages.get(q) for q in rules.near(package))
            pair = before.pairs.get(package) if before else None
            if (pair is None or pair.exposed != exposed or pair.running != running
                    or pair.criticality != deployment.criticality or pair.near != near):
                pair = Pair(exposed, running, deployment.criticality, near)
            self.pairs[package] = pair
        self.catalogs: list[Catalog | None] | None = None     # what the ranking was made from
        self.since = self.until = self.stamp = 0
        self.plain: list[tuple[int, Package, int]] = []       # (-score, package, release), sorted
        self.shared: list[tuple[Package, Pair]] = []
        self.closable: list[Package] = []
        self.weighted: dict[int, list] = {}                   # weekday -> (package, vector)
        self.ranking = None         # a new object whenever the ranking changes
        # (package, stretch mask, the deployment's moves) -> (set of moves or None, nodes it took):
        # what the search found when no slot limit and no release taken applied.
        self.sets: dict[tuple, tuple[dict | None, int]] = {}
        self.sets_stamp = -1        # the rules' stamp the sets were found under
        self.comps: dict[Package, frozenset[Package]] = {}  # package -> those tied to it here
        self.rows: tuple | None = None      # (ranking, rows of the fill)

    def fill_rows(self, deployment_id: str) -> list[tuple]:
        """The pairs a set of upgrades might close, as ((-gain, deployment, package), pair), the
        most to gain first."""
        found = self.rows
        if found is None or found[0] is not self.ranking:
            rows = []
            for package in self.closable:
                pair = self.pairs[package]
                top = pair.scores.closing()[0]
                rows.append(((-pair.criticality * top, deployment_id, package), pair))
            rows.sort(key=lambda row: row[0])
            found = self.rows = (self.ranking, rows)
        return found[1]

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

    def refresh(self, catalogs: dict[Package, Catalog], day: int, stamp: int,
                rules: Rules) -> None:
        """Score the pairs whose package has changed, or whose weights have by `day`."""
        found = [catalogs.get(package) for package in self.pairs]
        epochs = [rules.epoch.get(package, 0) for package in self.pairs]
        changed = found != self.catalogs
        since, until = 0, NEVER
        packages = self.deployment.packages
        for (package, pair), catalog, epoch in zip(self.pairs.items(), found, epochs):
            if catalog is None:     # nothing of the package is installable
                continue
            if (pair.catalog is not catalog or epoch != pair.epoch
                    or not pair.scores.since <= day < pair.scores.until):
                changed = pair.evaluate(catalog, day, rules, package, packages) or changed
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
                if not pair.best:
                    continue
                if catalog.shared:
                    self.shared.append((package, pair))
                else:
                    self.plain.append((-self.criticality * pair.best, package, pair.release))
            self.plain.sort()

    def on(self, weekday: int) -> list[tuple[Package, dict[int, int]]]:
        """The shared pairs' scores as they rank on this weekday."""
        found = self.weighted.get(weekday)
        if found is None:
            factor = self.criticality * self.factor[weekday]
            found = self.weighted[weekday] = [
                (package, pair.vector(factor)) for package, pair in self.shared]
        return found


class Memo:
    """What one state's plans can share; make a new one for a new state (reset, import), where an
    advisory id may name another package. Plans are the same with or without it."""

    def __init__(self) -> None:
        self.catalogs: dict[Package, Catalog] = {}
        self.fleet: dict[str, Fleet] = {}
        self.rules = Rules()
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
        self.rows: dict[int, list[str]] = {}    # id of a score dict -> its deployments
        self.vectors: list[dict[int, int]] = []     # per row, its weighted score by release
        self.members: list[list[str]] = []      # per row, its deployments
        self.counts: list[int] = []
        self.columns: dict[int, tuple[int, ...]] = {}   # per release, every row's score
        self.current: list[int] = []            # per row, its score at the release it takes
        self.total = 0                          # of all pairs
        self.owner: list[int] = []              # per row, the release it takes; -1 none
        self.bought: list[int] = []             # releases, each taken by some row
        self.changes = 0

    def open(self) -> None:
        releases = sorted({release for vector in self.vectors for release in vector})
        self.columns = {release: tuple(vector.get(release, 0) for vector in self.vectors)
                        for release in releases}
        self.counts = [len(members) for members in self.members]
        self.current = [0] * len(self.vectors)
        self.owner = [-1] * len(self.vectors)

    def worth(self, release: int) -> int:
        """What buying this release would add."""
        return sum(map(mul, map(max, self.columns[release], self.current), self.counts)) \
            - self.total

    def buy(self, release: int) -> int:
        """Buy a release; each pair takes it if it beats the one it had (the newer of equals).
        Returns the change in slots: a release that no pair takes any more costs nothing."""
        column = self.columns[release]
        self.owner = [release if new > old or (new == old and new and release > had) else had
                      for new, old, had in zip(column, self.current, self.owner)]
        self.current = list(map(max, self.current, column))
        self.total = sum(map(mul, self.current, self.counts))
        self.changes += 1
        before = len(self.bought)
        self.bought.append(release)
        if before:
            taken = set(self.owner)
            self.bought = [m for m in self.bought if m in taken]
        return len(self.bought) - before

    def takers(self) -> dict[int, list[str]]:
        """Release -> the deployments that move there, in id order."""
        found: dict[int, list[str]] = {}
        for members, release in zip(self.members, self.owner):
            if release >= 0:
                found.setdefault(release, []).extend(members)
        for deployments in found.values():
            deployments.sort()
        return found


class Draft:
    """The plan as it is put together: upgrades in plan order, and what each deployment moves."""

    def __init__(self, catalogs: dict[Package, Catalog], memo: Memo):
        self.catalogs, self.memo = catalogs, memo
        self.upgrades: dict[tuple[str, Package], Upgrade] = {}
        self.moves: dict[str, dict[Package, VersionKey]] = {}   # deployment -> package -> version
        self.releases: dict[Package, dict[VersionKey, int]] = {}    # shared: version -> takers
        self.used = 0                                               # slots the upgrades take
        self.shared = 0                                             # of them, for shared releases

    def record(self, deployment_id: str, package: Package, version: VersionKey) -> Upgrade:
        found = self.memo.upgrades.get((deployment_id, package))
        if found is None or found.version != version:
            found = self.memo.upgrades[deployment_id, package] = Upgrade(deployment_id, package,
                                                                         version)
        return found

    def add(self, deployment_id: str, package: Package, version: VersionKey) -> None:
        self.upgrades[deployment_id, package] = self.record(deployment_id, package, version)
        self.moves.setdefault(deployment_id, {})[package] = version
        if shares_slots(package):
            versions = self.releases.setdefault(package, {})
            if version not in versions:
                self.used += 1
                self.shared += 1
                versions[version] = 0
            versions[version] += 1
        else:
            self.used += 1

    def add_group(self, package: Package, version: VersionKey, deployments: list[str]) -> None:
        """All the deployments that take one release of a shared package."""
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
        self.upgrades.update(zip(((d, package) for d in deployments), found))
        for deployment_id in deployments:
            self.moves.setdefault(deployment_id, {})[package] = version
        versions = self.releases.setdefault(package, {})
        if version not in versions:
            self.used += 1
            self.shared += 1
            versions[version] = 0
        versions[version] += len(deployments)

    def drop(self, deployment_id: str, package: Package) -> None:
        version = self.moves[deployment_id].pop(package)
        del self.upgrades[deployment_id, package]
        if shares_slots(package):
            versions = self.releases[package]
            versions[version] -= 1
            if not versions[version]:
                del versions[version]
                self.used -= 1
                self.shared -= 1
        else:
            self.used -= 1

    def price(self, package: Package, version: VersionKey) -> int:
        """The slots one more upgrade to this release would take."""
        if shares_slots(package) and version in self.releases.get(package, ()):
            return 0
        return 1


def plan(inp: PlanInput, memo: Memo | None = None) -> list[Upgrade]:
    """The upgrades for `inp.day`: they take at most `inp.slots` slots, one per deployment and
    package, leave every requirement of or on an upgraded package holding, and take fewer slots
    only when no set of upgrades of one deployment that rule 3 allows to be added to the plan would
    close an open exposure (spec §1, rules 3 and 4)."""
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
    rules = memo.rules
    if rules.sync(inp.releases, inp.requirements):
        memo.stamp += 1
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
            fleet = memo.fleet[deployment_id] = Fleet(deployment, exposures, inp.advisories, fleet,
                                                      rules)
        if fleet.stamp != memo.stamp or not fleet.since <= day < fleet.until:
            fleet.refresh(catalogs, day, memo.stamp, rules)
        fleets[deployment_id] = fleet
        inputs.append(fleet.ranking)
        inputs.append(fleet.factor[weekday])
    for made in (memo.latest, memo.plans.get(weekday)):
        if made is not None and made[0] == inputs:
            break
    else:
        made = inputs, _draft(inp, memo, catalogs, fleets)
    memo.latest = memo.plans[weekday] = made
    return list(made[1])


def _draft(inp: PlanInput, memo: Memo, catalogs: dict[Package, Catalog],
           fleets: dict[str, Fleet]) -> list[Upgrade]:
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
    for package, deployment_id, release in picks:
        version = catalogs[package].version(release)
        if deployment_id is not None:
            draft.add(deployment_id, package, version)
        elif release in takers.get(package, ()):   # a release still taken by some deployment
            draft.add_group(package, version, takers[package].pop(release))
    _settle(inp, memo, draft)
    _bring_along(inp, memo, draft)
    if draft.used < inp.slots:
        _fill(inp, memo, fleets, draft)
    return list(draft.upgrades.values())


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
    for score, package, release in ranked:
        yield score * factor, deployment_id, package, release


def _choose(slots: int, offers: dict[Package, Offer],
            plain: Iterator[tuple]) -> tuple[list[tuple], int]:
    """Buy the most valuable thing next, a release of a shared package or one plain pair, until
    the slots are spent or nothing gains. Returns the picks, (package, deployment id or None for
    a shared release, release), and the slots they take."""
    heap = []
    for package, offer in offers.items():
        offer.open()
        for release, column in offer.columns.items():
            total = sum(map(mul, column, offer.counts))
            if total:
                heap.append((-total, package, -release, 0))
    heapify(heap)
    picks: list[tuple] = []
    used = 0
    head = next(plain, None)
    while used < slots:
        if heap:
            value, package, release, changes = heap[0]
            offer, release = offers[package], -release
            if changes != offer.changes:    # bought from since it was priced: price it again
                worth = offer.worth(release)
                if worth:
                    heapreplace(heap, (-worth, package, -release, offer.changes))
                else:
                    heappop(heap)
                continue
            if head is None or value <= head[0]:
                heappop(heap)
                used += offer.buy(release)
                picks.append((package, None, release))
                continue
        if head is None:
            break
        _, deployment_id, package, release = head
        picks.append((package, deployment_id, release))
        used += 1
        head = next(plain, None)
    return picks, used


def _settle(inp: PlanInput, memo: Memo, draft: Draft) -> None:
    """Rule 3 holds for each upgrade alone, not for those of one deployment together: drop, last
    chosen first, upgrades of a deployment until what is left of them is allowed."""
    rules = memo.rules
    for deployment_id, moved in sorted(draft.moves.items()):
        if len(moved) < 2 or not any(q in moved for p in moved for q in rules.near(p)):
            continue
        running = inp.deployments[deployment_id].packages
        if not rules.violates(running, moved):
            continue
        for package in [p for (d, p) in reversed(draft.upgrades) if d == deployment_id]:
            draft.drop(deployment_id, package)
            if not rules.violates(running, moved):
                break


def _bring_along(inp: PlanInput, memo: Memo, draft: Draft) -> None:
    """Upgrades that cost no slot: a deployment that runs an older version of a shared package
    whose clear release is bought moves to it too, where rule 3 allows."""
    rules = memo.rules
    clear = {}
    for package, versions in draft.releases.items():
        catalog = draft.catalogs.get(package)
        if catalog is None:
            continue
        index = rules.info(package).index
        found = [index[v] for v in versions if catalog.stretch_of(index[v]) in catalog.clears]
        if found:
            clear[package] = max(found)
    if not clear:
        return
    runs, weekday = _index(inp, memo), inp.day % 7
    for package in sorted(clear):
        behind = runs.get(package)
        if not behind:
            continue
        version = draft.catalogs[package].version(clear[package])
        tied = bool(rules.near(package))
        for deployment_id in sorted(behind):
            if behind[deployment_id] < version and deployment_id not in inp.frozen:
                deployment = inp.deployments[deployment_id]
                moved = draft.moves.get(deployment_id)
                if weekday not in deployment.windows or (moved and package in moved):
                    continue
                if tied and rules.violates(deployment.packages, {**(moved or {}), package: version}):
                    continue
                draft.add(deployment_id, package, version)


def _fill(inp: PlanInput, memo: Memo, fleets: dict[str, Fleet], draft: Draft) -> None:
    """Rule 4: a slot may stay free only if no closing set of upgrades is left out. Each pair a
    set would close gets the one that closes the most weight; sets that take slots first, in the
    order of their worth (the greedy took all that gained, so the least harmful go first), and
    those that take none only if slots are still free after that."""
    waiting = []
    for deployment_id, fleet in fleets.items():
        moved = draft.moves.get(deployment_id)
        rows = fleet.fill_rows(deployment_id)
        waiting += [row for row in rows if row[0][2] not in moved] if moved else rows
    waiting.sort()
    nodes = [NODES]
    failed: dict[tuple[str, Package], tuple] = {}
    for free in (False, True):
        progress = True
        while progress and draft.used < inp.slots:
            progress = False
            for (_, deployment_id, package), pair in waiting:
                if draft.used >= inp.slots:
                    break
                moved = draft.moves.get(deployment_id)
                if moved and package in moved:
                    continue
                key = deployment_id, package
                tried = failed.get(key)
                if tried is not None and tried[0] == (len(moved) if moved else 0) and (
                        tried[1] == free) and (tried[2] < 0 or tried[2] == draft.shared):
                    continue
                found, costly = _close(inp, memo, draft, fleets[deployment_id], deployment_id,
                                       package, pair, nodes)
                stamp = (len(moved) if moved else 0, free, draft.shared if costly else -1)
                if found is None:
                    failed[key] = stamp
                    if nodes[0] < 0:
                        STATS["short"] += 1
                        return
                    continue
                if not free and not any(draft.price(q, v) for q, v in found.items()):
                    failed[key] = stamp     # takes no slot: left for when slots are still free
                    continue
                for q in sorted(found):
                    draft.add(deployment_id, q, found[q])
                progress = True


def _close(inp: PlanInput, memo: Memo, draft: Draft, fleet: Fleet, deployment_id: str,
           package: Package, pair: Pair, nodes: list[int]
           ) -> tuple[dict[Package, VersionKey] | None, bool]:
    """The set of upgrades of the deployment, that rule 3 lets join the plan and that closes an
    exposure of `package` within the slots left, by the most valuable stretch of releases that
    has one, and whether a set was left out only for what it would take."""
    rules, catalog = memo.rules, pair.catalog
    running = fleet.deployment.packages
    moved = draft.moves.get(deployment_id)
    limit = inp.slots - draft.used
    masks = catalog.stretches()
    alone = not moved or not any(q in moved for q in rules.near(package))
    bought = draft.releases.get(package, ()) if catalog.shared else ()
    index = rules.info(package).index
    costly = False
    for mark in pair.scores.closing()[1]:
        if alone:
            found = pair.allowed & masks[mark]
            if found:
                for version in bought:
                    if found >> index[version] & 1:
                        return {package: version}, costly      # a release the plan takes already
                if limit:
                    return {package: catalog.releases[found.bit_length() - 1]}, costly
                costly = True
                continue
        solved = _solve(memo, fleet, running, moved, package, masks[mark], nodes)
        if solved is None:
            if nodes[0] < 0:
                return None, costly
            continue
        if sum(draft.price(q, v) for q, v in solved.items()) <= limit:
            return solved, costly
        costly = True
        better = rules.closing(running, moved or {}, package, masks[mark], draft.releases, limit,
                               nodes)
        if better is not None:
            return better, costly
        if nodes[0] < 0:
            return None, costly
    return None, costly


def _solve(memo: Memo, fleet: Fleet, running: Mapping, moved: Mapping | None, package: Package,
           mask: int, nodes: list[int]) -> dict[Package, VersionKey] | None:
    """A set of upgrades of the deployment, that rule 3 lets join its planned ones, moving
    `package` to a release in `mask`: found with no limit of slots and none taken, so it can be
    used again by any plan that finds the deployment as it is. A search that ran out of nodes is
    not kept; a kept one takes the nodes it took the first time."""
    rules = memo.rules
    if fleet.sets_stamp != rules.stamp or len(fleet.sets) > 256:
        fleet.sets.clear()
        fleet.comps.clear()
        fleet.sets_stamp = rules.stamp
    tied = ()
    if moved:
        near = fleet.comps.get(package)
        if near is None:
            near = fleet.comps[package] = rules.component(running, package)
        tied = tuple(sorted((q, v) for q, v in moved.items() if q in near))
    key = package, mask, tied
    found = fleet.sets.get(key)
    if found is None:
        before = nodes[0]
        STATS["searches"] += 1
        solution = rules.closing(running, moved or {}, package, mask, {}, NO_LIMIT, nodes)
        if nodes[0] < 0:
            return None
        found = fleet.sets[key] = (solution, before - nodes[0])
    else:
        nodes[0] -= found[1]
    return found[0] if nodes[0] >= 0 else None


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
