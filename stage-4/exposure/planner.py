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
other; the later ones are dropped.

Sets (stage 3): the best release of a pair is often one that no upgrade allowed alone reaches,
because what requires the package, or what it requires, must move with it. Such a pair is closed
by a set of upgrades of its deployment (`_cheapest`: the fewest, found by `requires.Rules.closing`
and kept for every deployment that runs the same versions of what is tied to the package). In a
shared ecosystem the set's releases are bought once for every deployment that takes the same
set, a bundle. When the picks above use every slot, sets are weighed against them: each set
whose worth exceeds that of the last picks it would displace is bought first (`_sets`), and the
picks are made again with what is left.

Rule 4 is met exactly: while slots are free, every pair that some set of upgrades of its
deployment (which rule 3 lets join the plan) would close gets such a set, found by
`requires.Rules.closing` (`_fill`). The search has a budget of nodes (NODES) for the whole plan;
a set found before is kept with the nodes it took, so a plan made from a warm Memo spends what a
cold one does. The budget is not meant to run out (the verifier's densest shapes, 300
deployments of 30 packages in bundles, spend up to 11,000 of the 30,000); if it does, the fill
stops, rule 4 is no longer guaranteed, and `STATS["short"]` counts it. With every slot taken rule 4
asks nothing, yet the same pass still adds what costs no slot: a deployment that runs a package
whose release a bundle buys already takes it too, where that closes weight. That search has a
budget of its own (RIDE_NODES), spent on the pairs with the most to gain first.

The fill has a short way (`_fill_free`) for when the slots are no object, as on a plan whose picks
leave most of them: each deployment's pairs get their sets with no thought of the slots, each
deployment on its own, and what a deployment got is kept while its pairs, the upgrades planned for
it and the rules are as they were. It makes the very plan `_fill` makes (the pairs of tied
packages in the same order, the same releases), and gives way to `_fill` where that is not so.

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
from heapq import heapify, heappop, heappush, heapreplace, merge
from itertools import repeat
from operator import attrgetter, itemgetter, mul

from .model import Advisory, Deployment, Exposure, Package, PlanInput, Upgrade, shares_slots
from .requires import Rules, span
from .versions import VersionKey

EXPLOITED = 10      # spec §11
OVERDUE = 5         # spec §11
AHEAD = 7           # days of overdue weight looked at beyond today
WAIT_BONUS = 10     # each further day until the next window adds 1/WAIT_BONUS to a pair's rank
CLEARS_ALL = 2      # rank factor of an upgrade that leaves the pair with no exposure
NEVER = 1 << 62     # a day that does not come
NODES = 30000       # search nodes one plan may spend on sets of upgrades (rule 4)
RIDE_NODES = 1000   # and, once every slot is taken, on sets that cost no slot
NO_LIMIT = 1 << 30  # slots, for a search that does not look at them
FREE_SAMPLE = 8     # deployments the free fill looks at before it judges the slots
SCALE = 720720      # value per slot of a set is value * SCALE // slots
BLOCKED = 8         # a deployment's pairs that only a set can close, looked at each plan
LOOKS = 48          # plain pairs whose sets one plan looks for, beyond the picks
MEMBERS = 400       # deployments' sets of one shared package it looks for
SET_NODES = 6000    # search nodes they may spend
MOVES = 5           # most upgrades in a set looked at

Exposed = tuple[tuple[str, int], ...]       # a pair's open (advisory id, fix-by day), sorted

STATS = {"searches": 0, "short": 0, "binding": 0, "sets": 0, "bought": 0, "bundled": 0,
         "settled": 0, "settled_kept": 0, "along": 0, "along_kept": 0, "free": 0,
         "instead": 0}
# for benchmarks: searches begun, plans that ran out, plans whose picks used every slot, those
# among them that bought sets, the sets bought, and those that serve more than one deployment;
# deployments whose moves were settled or brought along, and how many of them as the plan before;
# the fills made by the short way, and those it gave up for a release the plan buys already


class Scores:
    """What moving a pair to each mark is worth, for criticality 1: every pair with the same
    exposures and first newer mark shares it."""
    __slots__ = ("since", "until", "unit", "best", "mark", "closable", "scaled", "releases",
                 "raw", "order", "source", "shape")

    def __init__(self, since: int, until: int, unit: list[int], shape: tuple[bool, list[int]],
                 releases: list[int], raw: list[int], source: tuple):
        self.since, self.until = since, until       # the days it holds
        self.unit = unit                            # per mark, never below 0
        self.releases = releases                    # per mark, the release it stands for
        self.raw = raw                              # per mark, what a move there gains, signed
        self.source = source                        # (catalog, exposed, first)
        self.order: tuple[int, list[int], tuple[int, ...]] | None = None
        self.best = max(unit, default=0)
        self.mark = -1                              # the newest mark worth `best`
        if self.best:
            self.mark = len(unit) - 1
            while unit[self.mark] != self.best:
                self.mark -= 1
        self.shape = shape                          # see `Catalog.shape`
        self.closable = shape[0]                    # some upgrade closes an exposure
        self.scaled: dict[int, dict[int, int]] = {}

    def closing(self) -> tuple[int, list[int], tuple[int, ...]]:
        """The gain (at criticality 1) of the best mark that closes an exposure, and the marks
        that do, best first (the newest of equals), also as a tuple."""
        found = self.order
        if found is None:
            raw = self.raw
            marks = sorted(self.shape[1], key=lambda m: (-raw[m], -m))
            found = self.order = (raw[marks[0]] if marks else 0, marks, tuple(marks))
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
                 "marks", "covered", "clear", "scored", "masks", "clears", "unopened", "layout",
                 "reach")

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
        self.unopened = [0] * len(self.marks)       # per mark, what the advisories over it are
        for number, found in enumerate(self.covered):   # worth to a deployment they are not open in
            value = self.urgency[number] * AHEAD
            for mark in found:
                self.unopened[mark] += value
        hit = {mark for marks in self.covered for mark in marks}
        self.clear = [mark for mark in range(len(self.marks)) if mark not in hit]
        self.clears = frozenset(self.clear)
        self.scored: dict[tuple[Exposed, int], Scores] = {}
        self.layout: int | None = None      # which releases and marks, as `Memo.layouts` numbers it
        self.reach: dict[tuple[int, int], tuple[tuple[int, int], ...]] = {}   # see `Pair.evaluate`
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
        total = sum(values.values())
        # Moving into the range of an advisory that is not open yet would open it (at AHEAD).
        gains = [total - value for value in self.unopened]
        for number, value in values.items():
            more = value - self.urgency[number] * AHEAD
            if more:
                for mark in self.covered[number]:
                    gains[mark] -= more
        return gains, until

    def shape(self, exposed: Exposed, first: int) -> tuple[bool, list[int]]:
        """Whether some upgrade closes an exposure of the pair, and the marks of the upgrades that
        close at least one (a move to a mark newer than the running one that not every exposure's
        advisory covers). What the advisories cover, not what they weigh: the same on every day."""
        covered = [self.covered[self.index[a]] for a, _ in exposed]
        count = len(self.marks) - first
        closable = any(len(found) - bisect_left(found, first) < count for found in covered)
        return closable, [mark for mark in range(first, len(self.marks))
                          if any(mark not in found for found in covered)]

    def scores(self, exposed: Exposed, first: int, day: int) -> Scores:
        found = self.scored.get((exposed, first))
        if found is None or not found.since <= day < found.until:
            gains, until = self.gains(exposed, day)
            raw = list(gains)
            for mark in self.clear:
                gains[mark] *= CLEARS_ALL
            unit = [0] * first + [g if g > 0 else 0 for g in gains[first:]]
            shape = self.shape(exposed, first) if found is None else found.shape
            found = self.scored[exposed, first] = Scores(day, until, unit, shape, self.marks,
                                                         raw, (self, exposed, first))
        return found


class Pair:
    """One (deployment, package) with open exposures: what it is scored from, and the scores. A
    pair is a function of its package, exposures, running version and the running versions of what
    is tied to the package, so deployments that agree on them share one (`Memo.pair`).

    `allowed` is the mask of releases rule 3 lets the package move to with nothing else moving.
    `picks` lists, for each mark's stretch with such a release, the newest one (None when every
    mark is itself allowed, so the scores are the shared ones): `release` is the best of them.
    `changed` is the plan (`Memo.tick`) in which what is derived from its scores last changed;
    `token` stands for everything the fill reads of it (its package, catalog, the marks that close
    in order, and `allowed`), None when no upgrade closes an exposure."""
    __slots__ = ("package", "exposed", "running", "near", "epoch", "catalog", "first", "scores",
                 "allowed", "picks", "best", "release", "vectors", "free", "blocked", "changed",
                 "token", "negtop")

    def __init__(self, package: Package, exposed: Exposed, running: VersionKey, near: tuple):
        self.package = package
        self.exposed, self.running = exposed, running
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
        self.blocked: tuple[int, int] | None = None     # (mark, score) a set could reach
        self.changed = -1
        self.token: int | None = None
        self.negtop = 0             # minus the gain of the best mark that closes an exposure

    def evaluate(self, catalog: Catalog, day: int, memo: "Memo", package: Package,
                 packages: Mapping[Package, VersionKey], tick: int) -> None:
        """Score the pair; `changed` is set to `tick` if its scores or the releases it may move
        to changed."""
        rules = memo.rules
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
            return
        self.scores, self.vectors, self.changed = scores, {}, tick
        if scores.closable:
            top, _, order = scores.closing()
            layout = catalog.layout
            if layout is None:
                layout = catalog.layout = memo.layouts.setdefault(
                    (catalog.releases, tuple(catalog.marks)), len(memo.layouts))
            key = package, layout, order, self.allowed
            token = memo.tokens.get(key)
            if token is None:
                if len(memo.tokens) > 100000:
                    memo.tokens.clear()
                memo.made += 1
                token = memo.tokens[key] = memo.made
            self.token, self.negtop = token, -top
        else:
            self.token = None
        if self.free:
            self.picks = None
            self.blocked = None
            self.best, self.release = scores.best, (scores.releases[scores.mark] if scores.best
                                                    else -1)
            return
        masks = catalog.stretches()
        reach = catalog.reach.get((self.first, self.allowed))
        if reach is None:       # the marks with a release that is allowed, and the newest of them
            found = []
            for mark in range(self.first, len(masks)):
                there = self.allowed & masks[mark]
                if there:
                    found.append((mark, there.bit_length() - 1))
            reach = catalog.reach[self.first, self.allowed] = tuple(found)
        unit = scores.unit
        picks, best, release = [], 0, -1
        for mark, at in reach:
            value = unit[mark]
            picks.append((at, value))
            if value >= best and value:
                best, release = value, at
        self.picks, self.best, self.release = picks, best, release
        # The most valuable mark that closes something and that no release allowed alone reaches.
        blocked = None
        for mark in scores.closing()[1]:
            unit = scores.unit[mark]
            if unit > best and not self.allowed & masks[mark] and (
                    blocked is None or (unit, mark) > (blocked[1], blocked[0])):
                blocked = mark, unit
        self.blocked = blocked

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
                 "since", "until", "stamp", "plain", "shared", "closing", "grouped", "weighted",
                 "ranking", "sets", "sets_stamp", "rows", "comps", "blocked", "built", "filled",
                 "rules_stamp")

    def __init__(self, deployment: Deployment, exposures: Sequence[Exposure],
                 advisories: Mapping[str, Advisory], before: "Fleet | None", memo: "Memo"):
        rules = memo.rules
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
                    or pair.near != near):
                pair = memo.pair(package, exposed, running, near)
            self.pairs[package] = pair
        self.catalogs: list[Catalog | None] | None = None     # what the ranking was made from
        self.since = self.until = self.stamp = 0
        self.built = -1             # the plan (`Memo.tick`) that made the lists below
        self.rules_stamp = -1       # the rules' stamp it was scored under
        self.plain: list[tuple[int, Package, int]] = []       # (-score, package, release), sorted
        self.shared: list[tuple[Package, Pair]] = []
        # The pairs some upgrade closes an exposure of, by package; and, once the short way of the
        # fill asks (`group`), those pairs and what the fill reads of them in the order it takes.
        self.closing: list[Pair] = []
        self.grouped: tuple[list[Pair], tuple[int, ...]] | None = None
        self.filled: "Filled | None" = None     # what the fill found for the deployment
        self.weighted: dict[int, list] = {}                   # weekday -> (package, vector)
        self.ranking = None         # a new object whenever the ranking changes
        # (package, stretch mask, the deployment's moves) -> (set of moves or None, nodes it took):
        # what the search found when no slot limit and no release taken applied.
        self.sets: dict[tuple, tuple[dict | None, int]] = {}
        self.sets_stamp = -1        # the rules' stamp the sets were found under
        # package -> those tied to it here, as a set and in order
        self.comps: dict[Package, tuple[frozenset[Package], tuple[Package, ...]]] = {}
        self.rows: tuple | None = None      # (ranking, rows of the fill)
        self.blocked: list[tuple[Package, Pair]] = []   # pairs only a set can close best

    def fill_rows(self, deployment_id: str, shared: bool = False) -> list[tuple]:
        """The pairs a set of upgrades might close, as ((-gain, deployment, package), pair), the
        most to gain first; with `shared`, those of shared packages."""
        found = self.rows
        if found is None or found[0] is not self.ranking:
            weight = self.criticality
            rows = [((weight * pair.negtop, deployment_id, pair.package), pair)
                    for pair in self.closing]
            rows.sort(key=itemgetter(0))
            found = self.rows = (self.ranking, rows, [row for row in rows if row[1].catalog.shared])
        return found[2] if shared else found[1]

    def tie(self, rules: Rules, package: Package
            ) -> tuple[frozenset[Package], tuple[Package, ...]]:
        """The packages of the deployment tied to `package`, through any release's requirements:
        as a set, and in order."""
        if self.sets_stamp != rules.stamp or len(self.sets) > 256:
            self.sets.clear()
            self.comps.clear()
            self.sets_stamp = rules.stamp
        found = self.comps.get(package)
        if found is None:
            members = rules.component(self.deployment.packages, package)
            found = members, tuple(sorted(members))
            if package in self.deployment.packages:     # then each member has the same component
                for one in members:
                    self.comps[one] = found
            else:
                self.comps[package] = found
        return found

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

    def refresh(self, catalogs: dict[Package, Catalog], day: int, stamp: int, memo: "Memo",
                tick: int) -> None:
        """Score the pairs whose package has changed, or whose weights have by `day`, and make
        the lists again if any pair's scores (shared with other deployments') changed."""
        pairs, rules = self.pairs, memo.rules
        found = list(map(catalogs.get, pairs))
        if found == self.catalogs and self.rules_stamp == rules.stamp \
                and self.since <= day < self.until:
            # Some other package was read afresh: none of the catalogs and rules of this fleet's
            # pairs changed, and the weights of none have by `day`. (Nor can another deployment's
            # have changed a pair it shares: that happens only when the weights run out, for all.)
            self.stamp = stamp
            return
        epochs = list(map(rules.epoch.get, pairs, repeat(0)))
        changed = found != self.catalogs
        since, until = 0, NEVER
        packages = self.deployment.packages
        built = self.built
        for package, catalog, epoch in zip(pairs, found, epochs):
            if catalog is None:     # nothing of the package is installable
                continue
            pair = pairs[package]
            scores = pair.scores
            if (pair.catalog is not catalog or epoch != pair.epoch
                    or not scores.since <= day < scores.until):
                if epoch != pair.epoch:     # the rules changed: what it is tied to may have too
                    near = tuple(map(packages.get, rules.near(package)))
                    if near != pair.near:
                        pair = pairs[package] = memo.pair(package, pair.exposed, pair.running,
                                                          near)
                pair.evaluate(catalog, day, memo, package, packages, tick)
                scores = pair.scores
            if pair.changed > built:
                changed = True
            if scores.since > since:
                since = scores.since
            if scores.until < until:
                until = scores.until
        self.since, self.until, self.stamp, self.built = since, until, stamp, tick
        if self.rules_stamp != rules.stamp:
            self.grouped = None         # what is tied may be other
        self.rules_stamp = rules.stamp
        if changed:
            self.catalogs, self.ranking = found, object()
            plain, shared, closing, blocked = [], [], [], []
            weight = self.criticality
            for (package, pair), catalog in zip(pairs.items(), found):
                if catalog is None:
                    continue
                if pair.token is not None:
                    closing.append(pair)
                if pair.blocked:
                    blocked.append((-pair.blocked[1], package, pair))
                if not pair.best:
                    continue
                if catalog.shared:
                    shared.append((package, pair))
                else:
                    plain.append((-weight * pair.best, package, pair.release))
            plain.sort()
            blocked.sort(key=lambda row: row[:2])
            self.plain, self.shared, self.weighted = plain, shared, {}
            self.blocked = [(package, pair) for _, package, pair in blocked[:BLOCKED]]
            self.closing, self.grouped = closing, None

    def group(self, rules: Rules) -> tuple[list[Pair], tuple[int, ...]]:
        """The pairs some upgrade closes an exposure of in the order the short way of the fill
        takes them, and what it reads of them in that order: the pairs of one deployment that are
        tied (see `tie`) the most to gain first, as the fill of the slots does; the groups of tied
        pairs do not read each other's, so they come one after the other (in the order of their
        first package). Made when asked, as only that path needs it."""
        found = self.grouped
        if found is None:
            closing = self.closing
            if len(closing) > 1:
                tie, weight = self.tie, self.criticality
                closing = sorted(closing, key=lambda pair: (tie(rules, pair.package)[1][0],
                                                            weight * pair.negtop, pair.package))
            found = self.grouped = closing, tuple(map(attrgetter("token"), closing))
        return found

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
        self.cheap: dict[tuple, tuple[int, dict | None, int]] = {}  # see `_cheapest`
        self.stamp = 0      # grows whenever a package is read afresh or drops out
        self.upgrades: dict[tuple[str, Package], Upgrade] = {}     # the latest of each pair
        self.groups: dict[tuple[Package, VersionKey], dict[str, Upgrade]] = {}   # by deployment
        self.seen: dict[str, Deployment] = {}                      # as indexed in `runs`
        self.runs: dict[Package, dict[str, VersionKey]] = {}       # package -> who runs what
        # (inputs, plan) of the latest plan, and of the latest made for each weekday.
        self.latest: tuple[list, list[Upgrade]] | None = None
        self.plans: dict[int, tuple[list, list[Upgrade]]] = {}
        # Per deployment, what `_settle` and `_bring_along` made of its moves the last time (see
        # there): each is read only for the same deployment, rules and moves.
        self.settled: dict[str, tuple] = {}
        self.along: dict[str, tuple] = {}
        self.tick = 0       # the plans made, to tell which a pair last changed in
        self.layouts: dict[tuple, int] = {}     # (releases, marks) -> a number, for `Pair.token`
        # Pairs by (package, exposures, running, running of those tied to it), shared by every
        # deployment that agrees on them; and what the fill reads of a pair, by number.
        self.pairs: dict[tuple, Pair] = {}
        self.tokens: dict[tuple, int] = {}
        self.made = 0       # tokens made

    def pair(self, package: Package, exposed: Exposed, running: VersionKey, near: tuple) -> Pair:
        key = package, exposed, running, near
        found = self.pairs.get(key)
        if found is None:
            if len(self.pairs) > 200000:        # (deployments keep the pairs they hold)
                self.pairs.clear()
            found = self.pairs[key] = Pair(package, exposed, running, near)
        return found


class Filled:
    """What the fill found for one deployment: the upgrades it added to those already planned
    (`start`), the nodes of search that took, and what they cost in slots. Used again while the
    pairs the fill reads (`key`) and the rules (`stamp`) are as they were."""
    __slots__ = ("key", "stamp", "start", "added", "spent", "plain", "shared", "ups", "probes")

    def __init__(self, key: tuple, stamp: int, start: dict, added: dict[Package, VersionKey],
                 spent: int, ups: dict[tuple[str, Package], Upgrade],
                 probes: list[tuple[Package, int, int]]):
        self.key, self.stamp, self.start, self.added, self.spent = key, stamp, start, added, spent
        self.ups, self.probes = ups, probes
        self.plain = sum(not shares_slots(package) for package in added)
        self.shared = frozenset((package, version) for package, version in added.items()
                                if shares_slots(package))


class Offer:
    """A shared package on the plan's day: the pairs that gain by some release of it, and the
    releases bought so far. Pairs with the same scores are one row."""
    __slots__ = ("rows", "vectors", "members", "counts", "columns", "current", "total", "owner",
                 "bought", "changes", "pinned")

    def __init__(self) -> None:
        self.rows: dict[int, list[str]] = {}    # id of a score dict -> its deployments
        self.vectors: list[dict[int, int]] = []     # per row, its weighted score by release
        self.members: list[list[str]] = []      # per row, its deployments
        self.counts: list[int] = []
        self.columns: dict[int, tuple[int, ...]] = {}   # per release, every row's score
        self.current: list[int] = []            # per row, its score at the release it takes
        self.total = 0                          # of all pairs
        self.owner: list[int] = []              # per row, the release it takes; -1 none
        self.bought: list[int] = []             # releases, each taken by some row, or pinned
        self.changes = 0
        self.pinned: frozenset[int] = frozenset()   # releases a set has paid for already

    def open(self) -> None:
        releases = sorted({release for vector in self.vectors for release in vector})
        self.columns = {release: tuple(vector.get(release, 0) for vector in self.vectors)
                        for release in releases}
        self.counts = [len(members) for members in self.members]
        self.current = [0] * len(self.vectors)
        self.owner = [-1] * len(self.vectors)
        self.bought = sorted(self.pinned)
        for release in self.bought:
            if release in self.columns:
                self.assign(release)

    def worth(self, release: int) -> int:
        """What buying this release would add."""
        return sum(map(mul, map(max, self.columns[release], self.current), self.counts)) \
            - self.total

    def assign(self, release: int) -> None:
        """Each pair takes this release if it beats the one it had (the newer of equals)."""
        column = self.columns[release]
        self.owner = [release if new > old or (new == old and new and release > had) else had
                      for new, old, had in zip(column, self.current, self.owner)]
        self.current = list(map(max, self.current, column))
        self.total = sum(map(mul, self.current, self.counts))
        self.changes += 1

    def buy(self, release: int) -> int:
        """Buy a release. Returns the change in slots: a release that no pair takes any more
        costs nothing, and one a set has paid for costs nothing."""
        self.assign(release)
        before = len(self.bought)
        if release not in self.bought:
            self.bought.append(release)
        if before:
            taken = set(self.owner)
            self.bought = [m for m in self.bought if m in taken or m in self.pinned]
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
        key = deployment_id, package
        found = self.memo.upgrades.get(key)
        if found is None or found.version != version:
            found = self.memo.upgrades[key] = Upgrade(deployment_id, package, version)
        self.upgrades[key] = found
        moves = self.moves.get(deployment_id)
        if moves is None:
            self.moves[deployment_id] = {package: version}
        else:
            moves[package] = version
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
    memo.tick = tick = memo.tick + 1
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
                                                      memo)
        if fleet.stamp != memo.stamp or not fleet.since <= day < fleet.until:
            fleet.refresh(catalogs, day, memo.stamp, memo, tick)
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
    offers, queues = _market(fleets, weekday, {})
    picks, used, worth = _choose(inp.slots, offers, merge(*queues))
    draft = Draft(catalogs, memo)
    pinned: dict[Package, set[int]] = {}
    if used >= inp.slots and any(fleet.blocked for fleet in fleets.values()):
        # The slots are all spent on single upgrades: sets of upgrades that are worth more than
        # the picks they would displace go first.
        STATS["binding"] += 1
        found = _sets(inp, memo, fleets, catalogs, worth, used)
        if found:
            sets, claimed, pinned, cost = found
            STATS["sets"] += 1
            STATS["bought"] += len(sets)
            STATS["bundled"] += sum(len(c.takers) > 1 for c in sets)
            offers, queues = _market(fleets, weekday, claimed)
            for package, releases in pinned.items():
                if package in offers:
                    offers[package].pinned = frozenset(releases)
            picks, used, worth = _choose(inp.slots - cost, offers, merge(*queues))
            for cand in sets:
                bundle: dict[tuple[Package, VersionKey], list[str]] = {}
                for deployment_id, moves, _ in cand.takers:
                    for package, version in moves.items():
                        if shares_slots(package):
                            bundle.setdefault((package, version), []).append(deployment_id)
                        else:
                            draft.add(deployment_id, package, version)
                for (package, version), deployments in sorted(bundle.items()):
                    draft.add_group(package, version, sorted(deployments))
    takers = {package: offer.takers() for package, offer in offers.items() if offer.bought}
    for package in sorted(pinned):      # rows that take what a set paid for ride along
        for release in sorted(pinned[package]):
            group = takers.get(package, {}).pop(release, None)
            if group:
                group = [d for d in group if (d, package) not in draft.upgrades]
                if group:
                    draft.add_group(package, catalogs[package].version(release), group)
    for package, deployment_id, release in picks:
        version = catalogs[package].version(release)
        if deployment_id is not None:
            if (deployment_id, package) not in draft.upgrades:
                draft.add(deployment_id, package, version)
        elif release in takers.get(package, ()):   # a release still taken by some deployment
            group = [d for d in takers[package].pop(release) if (d, package) not in draft.upgrades]
            if group:
                draft.add_group(package, version, group)
    _settle(inp, memo, draft)
    _bring_along(inp, memo, draft)
    _fill(inp, memo, fleets, draft)
    return list(draft.upgrades.values())


def _market(fleets: dict[str, Fleet], weekday: int, claimed: Mapping[str, Mapping]
            ) -> tuple[dict[Package, Offer], list[Iterator[tuple]]]:
    """What the day's pairs offer: shared releases by package, and each deployment's plain
    pairs in order, but for the pairs a set has taken."""
    offers: dict[Package, Offer] = {}
    queues = []
    for deployment_id, fleet in fleets.items():
        taken = claimed.get(deployment_id)
        for package, vector in fleet.on(weekday):
            if taken and package in taken:
                continue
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
            queues.append(_queue(fleet.plain, deployment_id, fleet.factor[weekday], taken))
    return offers, queues


class Cand:
    """A set of upgrades to buy together: one deployment's, of a plain ecosystem, or the same
    releases of a shared one for every deployment that can take them (`pins`)."""
    __slots__ = ("takers", "pins", "cost", "value")

    def __init__(self, takers: list[tuple[str, dict, int]], pins: tuple | None, cost: int):
        self.takers, self.pins, self.cost = takers, pins, cost
        self.value = sum(value for _, _, value in takers)


def _floor(worth: list[tuple[int, int]], end: int) -> int:
    """What the last pick that takes a slot is worth."""
    while end:
        end -= 1
        if worth[end][1]:
            return worth[end][0]
    return 0


def _displace(worth: list[tuple[int, int]], end: int, free: int, cost: int
              ) -> tuple[int, int, int] | None:
    """What the picks lose, and where they now end, if `cost` slots go to a set; the slots then
    free. None if they cannot make room."""
    if cost <= free:
        return 0, end, free - cost
    need, lost = cost - free, 0
    while need > 0:
        if not end:
            return None
        end -= 1
        value, took = worth[end]
        if took:
            lost += value
            need -= took
    return lost, end, -need


def _sets(inp: PlanInput, memo: Memo, fleets: dict[str, Fleet], catalogs: dict[Package, Catalog],
          worth: list[tuple[int, int]], used: int):
    """Sets of upgrades that the picks (one upgrade or release at a time) cannot reach, each
    worth more than the picks it displaces: (sets, what they move by deployment, the releases of
    shared packages they pay for, the slots they take), or None. A pair that no release allowed
    alone reaches is closed by moving others of the deployment too; a shared release, once
    bought, serves every deployment that moves to it, so those are bought for all of them."""
    rules, day, weekday = memo.rules, inp.day, inp.day % 7
    end, free = len(worth), inp.slots - used
    heap: list = []
    order = 0
    groups: dict[tuple[Package, int], list] = {}
    for deployment_id in sorted(fleets):        # ties go by who comes first, not by input order
        fleet = fleets[deployment_id]
        weight = fleet.criticality * fleet.factor[weekday]
        for package, pair in fleet.blocked:
            mark, unit = pair.blocked
            if pair.catalog.shared:
                groups.setdefault((package, mark), []).append(
                    (deployment_id, fleet, pair, weight * unit))
            else:       # needs at least one more upgrade, so at best half a pick's worth a slot
                heap.append((-(weight * unit * SCALE // 2), order, 1,
                             (deployment_id, fleet, package, pair, weight)))
                order += 1
    for found, members in sorted(groups.items()):
        heap.append((-(sum(member[3] for member in members) * SCALE), order, 2, (found, members)))
        order += 1
    heapify(heap)
    nodes = [SET_NODES]
    claimed: dict[str, dict[Package, VersionKey]] = {}
    pinned: dict[Package, set[int]] = {}
    accepted: list[Cand] = []
    spent = 0
    looked = [0, 0]
    while heap:
        floor = 0 if free else _floor(worth, end)
        negative, _, kind, item = heappop(heap)
        key = -negative
        if key <= floor * SCALE:
            break
        if kind:
            if nodes[0] < 0 or (kind == 1 and looked[0] >= LOOKS):
                continue
            for cand in _resolve(memo, catalogs, day, nodes, kind, item, looked):
                price = cand.cost if cand.pins is None else _price(cand, pinned)
                heappush(heap, (-_key(cand.value, price), order, 0, cand))
                order += 1
            continue
        cand = item
        takers = []
        for deployment_id, moves, value in cand.takers:
            have = claimed.get(deployment_id)
            if have and (any(q in have for q in moves) or rules.violates(
                    fleets[deployment_id].deployment.packages, {**have, **moves})):
                continue
            takers.append((deployment_id, moves, value))
        if not takers:
            continue
        if len(takers) != len(cand.takers):
            cand = Cand(takers, cand.pins, cand.cost)
        price = cand.cost if cand.pins is None else _price(cand, pinned)
        if _key(cand.value, price) < key:       # worth less than it was priced at: price it again
            heappush(heap, (-_key(cand.value, price), order, 0, cand))
            order += 1
            continue
        room = _displace(worth, end, free, price)
        if room is None or cand.value <= room[0]:
            continue
        _, end, free = room
        spent += price
        accepted.append(cand)
        for deployment_id, moves, _ in cand.takers:
            claimed.setdefault(deployment_id, {}).update(moves)
        for package, release in cand.pins or ():
            pinned.setdefault(package, set()).add(release)
    if not accepted:
        return None
    return accepted, claimed, pinned, spent


def _key(value: int, price: int) -> int:
    """Worth a slot, scaled; a set that takes none goes first."""
    return value * SCALE // price if price else value * SCALE * 1024


def _price(cand: Cand, pinned: Mapping[Package, set[int]]) -> int:
    """The slots a set of shared releases takes, those a set bought already being free."""
    return sum(1 for package, release in cand.pins if release not in pinned.get(package, ()))


def _resolve(memo: Memo, catalogs: dict[Package, Catalog], day: int, nodes: list[int], kind: int,
             item: tuple, looked: list[int]) -> list[Cand]:
    """The sets a pair that is closed only by one stands for: for a plain pair, its own; for a
    shared package's mark, those of every deployment, grouped by the releases they move to."""
    rules = memo.rules
    if kind == 1:
        looked[0] += 1
        deployment_id, fleet, package, pair, weight = item
        moves = _cheapest(memo, fleet.deployment.packages, package,
                          pair.catalog.stretches()[pair.blocked[0]], nodes)
        if moves is None:
            return []
        value = _worth(rules, catalogs, fleet, moves, day, weight)
        return [Cand([(deployment_id, moves, value)], None, len(moves))] if value > 0 else []
    (package, mark), members = item
    found: dict[tuple, list] = {}
    for deployment_id, fleet, pair, _ in members:
        if looked[1] >= MEMBERS:
            break
        looked[1] += 1
        moves = _cheapest(memo, fleet.deployment.packages, package,
                          pair.catalog.stretches()[mark], nodes)
        if moves is None:
            if nodes[0] < 0:
                break
            continue
        weight = fleet.criticality * fleet.factor[day % 7]
        value = _worth(rules, catalogs, fleet, moves, day, weight)
        if value > 0:
            found.setdefault(tuple(sorted(moves.items())), []).append((deployment_id, moves, value))
    cands = []
    for moves, takers in sorted(found.items()):
        pins = tuple((q, rules.info(q).index[v]) for q, v in moves)
        cands.append(Cand(takers, pins, len(pins)))
    return cands


def _worth(rules: Rules, catalogs: dict[Package, Catalog], fleet: Fleet,
           moves: Mapping[Package, VersionKey], day: int, weight: int) -> int:
    """What a deployment gains by `moves`, as its single upgrades are valued: the weight of
    what each closes less what it opens."""
    total = 0
    running = fleet.deployment.packages
    for package, version in moves.items():
        catalog = catalogs.get(package)
        if catalog is None:
            continue
        mark = catalog.stretch_of(rules.info(package).index[version])
        pair = fleet.pairs.get(package)
        if pair is not None and pair.catalog is catalog and pair.scores is not None:
            scores = pair.scores
        else:
            scores = catalog.scores((), catalog.first(running[package]), day)
        gain = scores.unit[mark]
        total += gain if gain else min(0, scores.raw[mark])
    return weight * total


def _cheapest(memo: Memo, running: Mapping, package: Package, mask: int,
              nodes: list[int]) -> dict[Package, VersionKey] | None:
    """The fewest upgrades (at most MOVES) that rule 3 allows and that move `package` to a
    release in `mask`, with nothing of the deployment moving yet: kept for every deployment that
    runs the same versions of what is tied to the package, until the releases or requirements of
    any of them change. A kept search takes the nodes it took the first time, so a plan is the
    same with or without what was kept."""
    rules = memo.rules
    near = rules.component(running, package)
    state = tuple((q, running[q]) for q in sorted(near))
    stamp = max(rules.epoch.get(q, 0) for q in near)
    key = package, mask, state
    found = memo.cheap.get(key)
    if found is not None and found[0] == stamp:
        nodes[0] -= found[2]
        return found[1] if nodes[0] >= 0 else None
    before, solution = nodes[0], None
    for limit in range(2, MOVES + 1):
        solution = rules.closing(running, {}, package, mask, {}, limit, nodes)
        if solution is not None or nodes[0] < 0:
            break
    if nodes[0] < 0:
        return None
    if len(memo.cheap) > 8192:
        memo.cheap.clear()
    memo.cheap[key] = (stamp, solution, before - nodes[0])
    return solution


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


def _queue(ranked: list, deployment_id: str, factor: int,
           taken: Mapping | None = None) -> Iterator[tuple]:
    """A deployment's plain pairs in plan order, comparable with every other deployment's, but
    for those a set has taken."""
    for score, package, release in ranked:
        if not taken or package not in taken:
            yield score * factor, deployment_id, package, release


def _choose(slots: int, offers: dict[Package, Offer],
            plain: Iterator[tuple]) -> tuple[list[tuple], int, list[tuple[int, int]]]:
    """Buy the most valuable thing next, a release of a shared package or one plain pair, until
    the slots are spent or nothing gains. Returns the picks, (package, deployment id or None for
    a shared release, release), the slots they take, and each pick's (worth, slots)."""
    heap = []
    for package, offer in offers.items():
        offer.open()
        for release, column in offer.columns.items():
            total = sum(map(mul, column, offer.counts))
            if total:
                heap.append((-total, package, -release, 0))
    heapify(heap)
    picks: list[tuple] = []
    tally: list[tuple[int, int]] = []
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
                cost = offer.buy(release)
                used += cost
                picks.append((package, None, release))
                tally.append((-value, cost))
                continue
        if head is None:
            break
        value, deployment_id, package, release = head
        picks.append((package, deployment_id, release))
        tally.append((-value, 1))
        used += 1
        head = next(plain, None)
    return picks, used, tally


def _settle(inp: PlanInput, memo: Memo, draft: Draft) -> None:
    """Rule 3 holds for each upgrade alone, not for those of one deployment together: drop, last
    chosen first, upgrades of a deployment until what is left of them is allowed."""
    rules = memo.rules
    for deployment_id, moved in sorted(draft.moves.items()):
        if len(moved) < 2:
            continue
        running = inp.deployments[deployment_id].packages
        key = tuple(moved.items())
        found = memo.settled.get(deployment_id)
        STATS["settled"] += 1
        if found is not None and (found[0] is running or found[0] == running) \
                and found[1] == rules.stamp and found[2] == key:
            drops = found[3]
            STATS["settled_kept"] += 1
        else:
            # Which upgrades go depends on the deployment, the rules and its moves, so another
            # plan with the same moves drops the same ones.
            drops, left = [], dict(moved)
            if any(q in moved for p in moved for q in rules.near(p)) and rules.violates(
                    running, left):
                # Its upgrades in the plan are in the order of its moves.
                for package, _ in reversed(key):
                    del left[package]
                    drops.append(package)
                    if not rules.violates(running, left):
                        break
            drops = tuple(drops)
            memo.settled[deployment_id] = running, rules.stamp, key, drops
        for package in drops:
            draft.drop(deployment_id, package)


def _bring_along(inp: PlanInput, memo: Memo, draft: Draft) -> None:
    """Upgrades that cost no slot: a deployment that runs an older version of a shared package
    whose clear release is bought moves to it too, where rule 3 allows. Each deployment is looked
    at on its own: what it takes depends on the releases that are clear for it, what the plan
    already moves of it, and the rules, so a plan like the one before it takes the same."""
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
    behind: dict[str, list[tuple[Package, VersionKey]]] = {}   # deployment -> what is clear for it
    for package in sorted(clear):
        running = runs.get(package)
        if not running:
            continue
        version = draft.catalogs[package].version(clear[package])
        for deployment_id, at in running.items():
            if at < version:
                behind.setdefault(deployment_id, []).append((package, version))
    along: list[tuple[Package, str, VersionKey]] = []
    for deployment_id, wanted in behind.items():
        if deployment_id in inp.frozen:
            continue
        deployment = inp.deployments[deployment_id]
        if weekday not in deployment.windows:
            continue
        moved = draft.moves.get(deployment_id)
        if moved:
            wanted = [(p, v) for p, v in wanted if p not in moved]
            items = tuple(moved.items())
        else:
            items = ()
        if not wanted:
            continue
        key = tuple(wanted), items
        found = memo.along.get(deployment_id)
        running = deployment.packages
        same = found is not None and (found[0] is running or found[0] == running) \
            and found[1] == rules.stamp
        STATS["along"] += 1
        if same and found[2] == key:
            made = found[3]
            STATS["along_kept"] += 1
        else:
            there = dict(moved or ())
            # What the moves are, as one set rule 3 allows (`_settle` leaves them so, and
            # `violates_with` is for those that are), is the same while they are.
            start = found[4] if same and found[2][1] == items else not rules.violates(running, there)
            sound, made = start, []
            for package, version in wanted:
                if rules.near(package):
                    if sound:
                        if rules.violates_with(running, there, package, version):
                            continue
                    elif rules.violates(running, {**there, package: version}):
                        continue
                    else:
                        sound = True
                there[package] = version
                made.append((package, version))
            made = tuple(made)
            memo.along[deployment_id] = running, rules.stamp, key, made, start
        along.extend((package, deployment_id, version) for package, version in made)
    along.sort()        # by package, then deployment: the order they are added in
    for package, deployment_id, version in along:
        draft.add(deployment_id, package, version)


def _fill(inp: PlanInput, memo: Memo, fleets: dict[str, Fleet], draft: Draft) -> None:
    """Rule 4: a slot may stay free only if no closing set of upgrades is left out. Each pair a
    set would close gets the one that closes the most weight, the pairs with the most to gain
    first (the greedy took all that gained, so the sets are the least harmful ones). A pair that
    has none is looked at again only when something moved that its set could depend on: another
    package of its deployment tied to it, or, if it was left for what it would take, a release
    bought.

    With every slot taken rule 4 asks nothing more, but a set whose releases the plan buys already
    costs no slot: a deployment that runs the same package as a bundle's takers rides along with
    them, if that closes weight (`_worth`), within a search budget of its own (RIDE_NODES)."""
    full = draft.used >= inp.slots
    if not full and _fill_free(inp, memo, fleets, draft):
        return
    waiting = []
    for deployment_id, fleet in fleets.items():
        moved = draft.moves.get(deployment_id)
        rows = fleet.fill_rows(deployment_id, full)
        if full:
            rows = [row for row in rows if row[0][2] in draft.releases]
        waiting += [row for row in rows if row[0][2] not in moved] if moved else rows
    waiting.sort(key=itemgetter(0))
    nodes, ride = [NODES], [RIDE_NODES]     # the search budgets: for rule 4, and for riders
    rules = memo.rules
    failed: dict[tuple[str, Package], tuple] = {}   # (moves of the deployment, of the tied, shared)
    weekday = inp.day % 7
    while waiting:
        later, progress = [], False
        for row in waiting:
            (_, deployment_id, package), pair = row
            moved = draft.moves.get(deployment_id)
            if moved and package in moved:
                continue
            if draft.used >= inp.slots and not (pair.catalog.shared and package in draft.releases):
                continue        # no slot left, and no release bought that this could move to
            key = deployment_id, package
            tried = failed.get(key)
            count = len(moved) if moved else 0
            if tried is not None and (tried[2] < 0 or tried[2] == draft.shared):
                if tried[0] == count:
                    later.append(row)
                    continue
                tied = len(moved.keys() & fleets[deployment_id].tie(rules, package)[0])
                if tried[1] == tied:       # what moved is not tied to this pair
                    failed[key] = count, tied, tried[2]
                    later.append(row)
                    continue
            fleet = fleets[deployment_id]
            riding = draft.used >= inp.slots
            budget = ride if riding else nodes
            found, costly = _close(inp, memo, draft, fleet, deployment_id, package, pair, budget)
            if found is not None and riding:
                # No slot left: only what costs none (the search allows nothing else), and only
                # if it gains.
                weight = fleet.criticality * fleet.factor[weekday]
                if _worth(rules, draft.catalogs, fleet, found, inp.day, weight) <= 0:
                    found, costly = None, False
            if found is None:
                tied = len(moved.keys() & fleet.tie(rules, package)[0]) if moved else 0
                failed[key] = count, tied, draft.shared if costly else -1
                if budget[0] < 0:
                    if not riding:
                        STATS["short"] += 1
                    return
                later.append(row)
                continue
            for q in sorted(found):
                draft.add(deployment_id, q, found[q])
            progress = True
        if not progress:
            return
        waiting = later


def _fill_free(inp: PlanInput, memo: Memo, fleets: dict[str, Fleet], draft: Draft) -> bool:
    """The fill when the slots are no object: every pair that some set closes gets one, each
    deployment's on its own (what it takes of other deployments' releases bought makes no
    difference while every slot is paid for). So what one deployment gets is kept, and used again
    while its pairs, the upgrades already planned for it and the rules are as they were. False,
    with the plan untouched, if the slots would not do or the search ran out of nodes: `_fill`
    then weighs the sets against the slots left."""
    rules = memo.rules
    room = inp.slots - draft.used
    nodes = [NODES]
    found, plain, fresh, probes = [], 0, set(), False
    bought = draft.releases
    ordered = [deployment_id for deployment_id in sorted(fleets) if fleets[deployment_id].closing]
    # Where the slots are the limit the fill is not free: not worth going on once the first
    # deployments say that what all want is more than twice what is left.
    sample = max(FREE_SAMPLE, len(ordered) // 16)
    for seen, deployment_id in enumerate(ordered, 1):
        fleet = fleets[deployment_id]
        moved = draft.moves.get(deployment_id)
        entry = fleet.filled
        key = fleet.group(rules)[1]
        if (entry is None or entry.stamp != rules.stamp or entry.key != key
                or entry.start != (moved or {})):
            before = nodes[0]
            looked = []
            added = _fill_fleet(memo, fleet, moved, nodes, looked)
            if added is None:
                return False
            ups = {(deployment_id, package): draft.record(deployment_id, package, version)
                   for package, version in added.items()}
            entry = fleet.filled = Filled(key, rules.stamp, dict(moved) if moved else {},
                                          added, before - nodes[0], ups, looked)
        else:
            nodes[0] -= entry.spent
            if nodes[0] < 0:
                return False
        if not entry.added:
            continue
        found.append((deployment_id, entry))
        plain += entry.plain
        for package, version in entry.shared:
            if version not in bought.get(package, ()):
                fresh.add((package, version))
        probes = probes or bool(entry.probes)
        # (Strictly fewer than are left: with none left, `_fill` would let only what costs no slot
        # and gains ride along.)
        if plain + len(fresh) >= room or (
                seen >= sample and (plain + len(fresh)) * len(ordered) > 2 * room * seen):
            return False
    if probes and _bought_instead(rules, bought, fresh, found):
        STATS["instead"] += 1
        return False
    for deployment_id, entry in found:
        moves = draft.moves.get(deployment_id)
        if moves is None:
            draft.moves[deployment_id] = dict(entry.added)
        else:
            moves.update(entry.added)
        draft.upgrades.update(entry.ups)
        draft.used += entry.plain
        for package, version in entry.shared:
            versions = bought.setdefault(package, {})
            if version not in versions:
                draft.used += 1
                draft.shared += 1
                versions[version] = 0
            versions[version] += 1
    STATS["free"] += 1
    return True


def _bought_instead(rules: Rules, bought: Mapping, fresh: set, found: list) -> bool:
    """Whether `_fill` would take, for a deployment that moves a shared package alone, a release
    the plan buys that is not the newest one allowed: `_close` prefers a release bought already,
    one of those the fill buys by the time it comes to the pair, so the plan can differ from the
    one that takes the newest. True if any release other than the one taken, in the stretch that
    closes, is bought by the plan: the fill of the slots then makes it."""
    have: dict[Package, int] = {}
    for _, entry in found:
        for package, _, _ in entry.probes:
            if package not in have:
                index = rules.info(package).index
                mask = 0
                for version in bought.get(package, ()):
                    mask |= 1 << index[version]
                have[package] = mask
    for package, version in fresh:
        if package in have:
            have[package] |= 1 << rules.info(package).index[version]
    for _, entry in found:
        for package, mask, at in entry.probes:
            if mask & have[package] & ~(1 << at):
                return True
    return False


def _fill_fleet(memo: Memo, fleet: Fleet, moved: Mapping | None, nodes: list[int],
                looked: list) -> dict[Package, VersionKey] | None:
    """The upgrades a deployment gets in the fill when the slots are no object: its pairs that
    some set closes, the most to gain first, each by the set found with what the deployment moves
    so far; a pair that has none is looked at again only when something moved that its set could
    depend on (see `_fill`). None if the search ran out of nodes."""
    rules = memo.rules
    running = fleet.deployment.packages
    moves = dict(moved) if moved else {}
    added: dict[Package, VersionKey] = {}
    failed: dict[Package, tuple[int, int]] = {}     # package -> (moves, of them tied to it)
    waiting = [pair for pair in fleet.group(rules)[0] if pair.package not in moves]
    while waiting:
        later, progress = [], False
        for pair in waiting:
            package = pair.package
            if package in moves:
                continue
            tried = failed.get(package)
            count = len(moves)
            if tried is not None:
                if tried[0] == count:
                    later.append(pair)
                    continue
                tied = len(moves.keys() & fleet.tie(rules, package)[0])
                if tried[1] == tied:       # what moved is not tied to this pair
                    failed[package] = count, tied
                    later.append(pair)
                    continue
            found = _close_free(memo, fleet, running, moves, package, pair, nodes, looked)
            if found is None:
                if nodes[0] < 0:
                    return None
                failed[package] = count, (len(moves.keys() & fleet.tie(rules, package)[0])
                                          if moves else 0)
                later.append(pair)
                continue
            for q in sorted(found):
                moves[q] = added[q] = found[q]
            progress = True
        if not progress:
            break
        waiting = later
    return added


def _close_free(memo: Memo, fleet: Fleet, running: Mapping, moved: Mapping, package: Package,
                pair: Pair, nodes: list[int], looked: list
                ) -> dict[Package, VersionKey] | None:
    """The set of upgrades of the deployment, that rule 3 lets join its moves and that closes an
    exposure of `package`, by the most valuable stretch of releases that has one. `looked` gets
    (package, releases allowed in the stretch, the newest) when a shared package is moved alone."""
    rules, catalog = memo.rules, pair.catalog
    masks = catalog.stretches()
    alone = not moved or not any(q in moved for q in rules.near(package))
    for mark in pair.scores.closing()[1]:
        if alone:
            found = pair.allowed & masks[mark]
            if found:
                at = found.bit_length() - 1
                if catalog.shared:
                    looked.append((package, found, at))
                return {package: catalog.releases[at]}
        solved = _solve(memo, fleet, running, moved, package, masks[mark], nodes)
        if solved is None:
            if nodes[0] < 0:
                return None
            continue
        return solved
    return None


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
        if len(solved) <= limit or sum(draft.price(q, v) for q, v in solved.items()) <= limit:
            return solved, costly       # (an upgrade takes one slot at most)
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
    order = fleet.tie(rules, package)[1]       # (also drops what an older set of rules found)
    tied = tuple([(q, moved[q]) for q in order if q in moved]) if moved else ()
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
