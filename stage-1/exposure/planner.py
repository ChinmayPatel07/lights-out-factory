"""Which upgrades go on a day's patch plan (spec §10).

Pure: no I/O, no mutation, and the result depends only on the content of the input, never on the
order its mappings or sequences iterate in (all arithmetic is on integers).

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
"""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from heapq import nsmallest
from typing import NamedTuple

from .model import Advisory, Deployment, PlanInput, Upgrade
from .versions import Version

EXPLOITED = 10      # spec §11
OVERDUE = 5         # spec §11
AHEAD = 7           # days of overdue weight looked at beyond today
WAIT_BONUS = 10     # each further day until the next window adds 1/WAIT_BONUS to a pair's rank
CLEARS_ALL = 2      # rank factor of an upgrade that leaves the pair with no exposure

Span = tuple[int, int]      # half-open range of indices into a package's ascending releases


class Known(NamedTuple):
    """What every exposure to one advisory shares."""
    advisory_id: str
    urgency: int            # severity, with the exploited factor
    spans: list[Span]       # the releases the advisory covers


def plan(inp: PlanInput) -> list[Upgrade]:
    """The upgrades for `inp.day`, at most `inp.slots`, one per deployment and package.

    Every pair with an exposure that some upgrade can close today is a candidate, so fewer than
    `slots` upgrades means there is no other such pair (spec §1, rule 4).
    """
    by_package, known = _advisories(inp)
    newest_covered = {
        package for package, found in by_package.items()
        if any(k.spans and k.spans[-1][1] == len(inp.releases[package]) for k in found)}
    ranked = []
    waits: dict[str, int] = {}
    for (deployment_id, package), exposed in _exposed_today(inp, known).items():
        deployment = inp.deployments[deployment_id]
        releases = inp.releases[package]
        first = bisect_right(releases, deployment.packages[package])
        if first == len(releases):
            continue
        if package in newest_covered:
            best = _search(by_package[package], exposed, deployment.criticality, first,
                           len(releases))
            if best is None:
                continue
        else:       # the newest release closes everything and opens nothing
            best = sum(exposed.values()), len(releases) - 1, True
        gain, index, clears = best
        wait = waits.get(deployment_id)
        if wait is None:
            wait = waits[deployment_id] = _wait(deployment, inp.day)
        rank = gain * (WAIT_BONUS - 1 + wait) * (CLEARS_ALL if clears else 1)
        ranked.append((-rank, deployment_id, package, releases[index]))
    return [Upgrade(deployment_id, package, version)
            for _, deployment_id, package, version in nsmallest(inp.slots, ranked)]


def _advisories(inp: PlanInput) -> tuple[dict[str, list[Known]], dict[str, tuple[str, Known]]]:
    """The advisories on released packages, by package and by id."""
    by_package: dict[str, list[Known]] = {}
    known: dict[str, tuple[str, Known]] = {}
    for advisory in inp.advisories.values():
        releases = inp.releases.get(advisory.package)
        if not releases:
            continue
        exploited = advisory.exploited_day is not None and advisory.exploited_day <= inp.day
        found = Known(advisory.advisory_id, advisory.severity * (EXPLOITED if exploited else 1),
                      _spans(advisory, releases))
        by_package.setdefault(advisory.package, []).append(found)
        known[advisory.advisory_id] = advisory.package, found
    return by_package, known


def _exposed_today(inp: PlanInput,
                   known: dict[str, tuple[str, Known]]) -> dict[tuple[str, str], dict[str, int]]:
    """The open exposures on deployments whose windows include the day: for each (deployment,
    package), the value of each by advisory id."""
    weekday = inp.day % 7
    today = {d: row for d, row in inp.deployments.items() if weekday in row.windows}
    pairs: dict[tuple[str, str], dict[str, int]] = {}
    for exposure in inp.exposures:
        deployment = today.get(exposure.deployment_id)
        if deployment is None:
            continue
        package, advisory = known[exposure.advisory_id]
        days_in_time = exposure.fix_by - inp.day + 1        # of today and the AHEAD - 1 after it
        if days_in_time >= AHEAD:
            lateness = AHEAD
        elif days_in_time > 0:
            lateness = OVERDUE * AHEAD - (OVERDUE - 1) * days_in_time
        else:
            lateness = OVERDUE * AHEAD
        value = deployment.criticality * advisory.urgency * lateness
        pair = (exposure.deployment_id, package)
        if pair in pairs:
            pairs[pair][exposure.advisory_id] = value
        else:
            pairs[pair] = {exposure.advisory_id: value}
    return pairs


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


def _search(advisories: list[Known], exposed: dict[str, int], criticality: int, first: int,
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
