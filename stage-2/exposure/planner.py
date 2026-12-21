"""Which upgrades go on a day's patch plan (spec §10).

Pure: no I/O, no change to the input, and the result depends only on the content of the input,
never on the order its mappings or sequences iterate in (all arithmetic is on integers).

A slot buys one upgrade of one package on one deployment, and that upgrade closes every open
exposure its target version is clear of. So the unit ranked is the (deployment, package) pair:

* target: the release that closes the most weight, less the weight of any exposure it would
  newly open; among equals, the newest, which later advisories are least likely to cover;
* weight: spec §11's, counting the overdue factor for the days of the coming week on which the
  exposure would be past its fix-by day;
* a pair whose deployment has a long wait for its next window goes a little earlier;
* a pair that one upgrade cannot yet clear (a fix is not released) goes later, so that one slot
  may do the work of two.

docs/OPTIMIZATION.md records what each rule is worth.

Speed: all requests share one lock, so a plan must not redo the whole fleet's work. A Memo keeps
each pair's evaluation beside everything it was worked out from, and it is used again only while
all of that compares equal to the input and the day has not changed its weights.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping, Sequence
from heapq import merge
from itertools import islice
from typing import NamedTuple

from .model import Advisory, Deployment, Exposure, PlanInput, Upgrade
from .versions import Version

EXPLOITED = 10      # spec §11
OVERDUE = 5         # spec §11
AHEAD = 7           # days of overdue weight looked at beyond today
WAIT_BONUS = 10     # each further day until the next window adds 1/WAIT_BONUS to a pair's rank
CLEARS_ALL = 2      # rank factor of an upgrade that leaves the pair with no exposure
NEVER = 1 << 62     # a day that does not come

Span = tuple[int, int]      # half-open range of indices into a package's ascending releases
Exposed = tuple[tuple[str, int], ...]       # a pair's open (advisory id, fix-by day), sorted


class Known(NamedTuple):
    """What every exposure to one advisory shares."""
    advisory_id: str
    urgency: int            # severity, with the exploited factor
    spans: list[Span]       # the releases the advisory covers


class Package:
    """A package's releases and advisories, as read on one day."""

    def __init__(self, releases: Sequence[Version], advisories: list[Advisory], day: int):
        self.releases = tuple(releases)
        self.advisories = advisories
        self.since, self.until = day, NEVER     # the days its urgencies hold
        self.known: dict[str, Known] = {}
        for advisory in advisories:
            exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
            if advisory.exploited_day is not None and not exploited:
                self.until = min(self.until, advisory.exploited_day)
            self.known[advisory.advisory_id] = Known(
                advisory.advisory_id, advisory.severity * (EXPLOITED if exploited else 1),
                _spans(advisory, self.releases))
        self.newest_covered = any(
            k.spans and k.spans[-1][1] == len(self.releases) for k in self.known.values())


class Pair:
    """One (deployment, package): what it is evaluated from and the latest result."""
    __slots__ = ("exposed", "running", "criticality", "package", "since", "until", "score",
                 "upgrade")

    def __init__(self, exposed: Exposed, running: Version, criticality: int):
        self.exposed, self.running, self.criticality = exposed, running, criticality
        self.package: Package | None = None     # not evaluated yet
        self.since = self.until = 0             # the days the result holds
        self.score = 0
        self.upgrade: Upgrade | None = None     # None: no release closes any of the exposures

    def evaluate(self, deployment_id: str, name: str, package: Package, day: int) -> None:
        """Find the best upgrade on `day` and how it ranks."""
        values = {}
        until = NEVER
        for advisory_id, fix_by in self.exposed:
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
            values[advisory_id] = self.criticality * package.known[advisory_id].urgency * lateness
        self.package, self.since, self.until = package, day, until
        releases = package.releases
        first = bisect_right(releases, self.running)
        best = None
        if first < len(releases):
            if package.newest_covered:
                best = _search(package.known.values(), values, self.criticality, first,
                               len(releases))
            else:       # the newest release closes everything and opens nothing
                best = sum(values.values()), len(releases) - 1, True
        if best is None:
            self.score, self.upgrade = 0, None
            return
        gain, index, clears = best
        self.score = gain * (CLEARS_ALL if clears else 1)
        if self.upgrade is None or self.upgrade.version != releases[index]:
            self.upgrade = Upgrade(deployment_id, name, releases[index])


class Fleet:
    """One deployment's pairs, best first."""

    def __init__(self, deployment: Deployment, exposures: tuple[Exposure, ...],
                 advisories: Mapping[str, Advisory], before: "Fleet | None"):
        self.criticality = deployment.criticality
        self.windows = deployment.windows
        self.packages = dict(deployment.packages)
        self.exposures = exposures
        # The rank factor on each weekday the deployment has a window.
        self.factor = {day: WAIT_BONUS - 1 + _wait(deployment, day) for day in deployment.windows}
        grouped: dict[str, list[tuple[str, int]]] = {}
        for exposure in exposures:
            name = advisories[exposure.advisory_id].package
            grouped.setdefault(name, []).append((exposure.advisory_id, exposure.fix_by))
        self.pairs: dict[str, Pair] = {}
        for name, found in grouped.items():
            exposed = tuple(sorted(found))
            running = deployment.packages[name]
            pair = before.pairs.get(name) if before else None
            if (pair is None or pair.exposed != exposed or pair.running != running
                    or pair.criticality != deployment.criticality):
                pair = Pair(exposed, running, deployment.criticality)
            self.pairs[name] = pair
        self.since = self.until = self.stamp = 0
        self.ranked: list[tuple[int, str, Upgrade]] = []

    def made_from(self, deployment: Deployment, exposures: Sequence[Exposure]) -> bool:
        return (self.exposures == exposures and self.criticality == deployment.criticality
                and self.windows == deployment.windows and self.packages == deployment.packages)

    def refresh(self, deployment_id: str, packages: dict[str, Package], day: int,
                stamp: int) -> None:
        """Re-evaluate the pairs whose package has changed or whose weights have by `day`."""
        since, until = 0, NEVER
        for name, pair in self.pairs.items():
            if pair.package is not packages[name] or not pair.since <= day < pair.until:
                pair.evaluate(deployment_id, name, packages[name], day)
            since = max(since, pair.since)
            until = min(until, pair.until)
        self.since, self.until, self.stamp = since, until, stamp
        self.ranked = sorted((-pair.score, name, pair.upgrade)
                             for name, pair in self.pairs.items() if pair.upgrade)


class Memo:
    """What one state's plans can share; make a new one for a new state (reset, import), where an
    advisory id may name another package. Plans are the same with or without it."""

    def __init__(self) -> None:
        self.packages: dict[str, Package] = {}
        self.fleet: dict[str, Fleet] = {}
        self.stamp = 0      # grows whenever a package is read afresh


def plan(inp: PlanInput, memo: Memo | None = None) -> list[Upgrade]:
    """The upgrades for `inp.day`, at most `inp.slots`, one per deployment and package.

    Every pair with an exposure that some upgrade can close today is a candidate, so fewer than
    `slots` upgrades means there is no other such pair (spec §1, rule 4).
    """
    memo = memo or Memo()
    day, weekday = inp.day, inp.day % 7
    packages = _packages(inp, memo)
    queues = []
    for deployment_id, deployment in inp.deployments.items():
        exposures = inp.exposures.get(deployment_id)
        if weekday not in deployment.windows or not exposures:
            continue
        fleet = memo.fleet.get(deployment_id)
        if fleet is None or not fleet.made_from(deployment, exposures):
            fleet = memo.fleet[deployment_id] = Fleet(deployment, tuple(exposures),
                                                      inp.advisories, fleet)
        if fleet.stamp != memo.stamp or not fleet.since <= day < fleet.until:
            fleet.refresh(deployment_id, packages, day, memo.stamp)
        queues.append(_queue(fleet.ranked, deployment_id, fleet.factor[weekday]))
    return [entry[-1] for entry in islice(merge(*queues), inp.slots)]


def _queue(ranked: list, deployment_id: str, factor: int) -> Iterator[tuple]:
    """A deployment's upgrades in plan order, comparable with every other deployment's."""
    for score, package, upgrade in ranked:
        yield score * factor, deployment_id, package, upgrade


def _packages(inp: PlanInput, memo: Memo) -> dict[str, Package]:
    """Every released package that has advisories, read afresh only if it changed."""
    advisories: dict[str, list[Advisory]] = {}
    for advisory in inp.advisories.values():
        advisories.setdefault(advisory.package, []).append(advisory)
    packages = {}
    for name, found in advisories.items():
        releases = inp.releases.get(name)
        if not releases:
            continue
        package = memo.packages.get(name)
        if (package is None or not package.since <= inp.day < package.until
                or package.advisories != found or package.releases != tuple(releases)):
            package = memo.packages[name] = Package(releases, found, inp.day)
            memo.stamp += 1
        packages[name] = package
    return packages


def _spans(advisory: Advisory, releases: Sequence[Version]) -> list[Span]:
    """The releases inside any of the advisory's ranges, as disjoint ascending index spans."""
    found = []
    for one in advisory.ranges:
        start = 0 if one.introduced is None else bisect_left(releases, one.introduced)
        stop = len(releases) if one.fixed is None else bisect_left(releases, one.fixed)
        if start < stop:
            found.append((start, stop))
    found.sort()
    merged: list[Span] = []
    for start, stop in found:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(stop, merged[-1][1]))
        else:
            merged.append((start, stop))
    return merged


def _search(advisories, exposed: dict[str, int], criticality: int, first: int,
            count: int) -> tuple[int, int, bool] | None:
    """The best release to move a pair to, among indices `first` to `count - 1`, as (weight it
    closes less weight it opens, index, whether it leaves no exposure); None if none closes any.

    Sweeps the releases: what an upgrade leaves exposed changes only where some advisory's span
    starts or stops.
    """
    edges = []      # (index, weight, open exposures left, new exposures)
    for advisory in advisories:
        value = exposed.get(advisory.advisory_id)
        kept, new = 1, 0
        if value is None:
            value, kept, new = criticality * advisory.urgency * AHEAD, 0, 1
        for start, stop in advisory.spans:
            if stop > first:
                edges.append((max(start, first), value, kept, new))
                edges.append((stop, -value, -kept, -new))
    edges.sort()
    edges.append((count, 0, 0, 0))
    total = sum(exposed.values())
    best = None
    covered = left = opened = 0
    here = first
    for at, value, kept, new in edges:
        if at > here:       # releases here..at-1 are all covered alike
            if left < len(exposed):
                found = (total - covered, len(exposed) - left, -opened, at - 1)
                if best is None or found > best:
                    best = found
            here = at
        covered += value
        left += kept
        opened += new
    if best is None:
        return None
    gain, closed, opened, index = best
    return gain, index, closed == len(exposed) and not opened


def _wait(deployment: Deployment, day: int) -> int:
    """Days from `day` to the deployment's next window."""
    return next(k for k in range(1, 8) if (day + k) % 7 in deployment.windows)
