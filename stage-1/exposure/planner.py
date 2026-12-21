"""Which upgrades go on a day's patch plan (spec §10).

Pure: no I/O, no mutation, and the result depends only on the content of the input, never on the
order its mappings or sequences iterate in (all arithmetic is on integers).

A slot buys one upgrade of one package on one deployment, and that upgrade closes every open
exposure its target version is clear of. So the unit ranked is the (deployment, package) pair:

* target: the release that closes the most weight; among equals, the newest, which later
  advisories are least likely to cover;
* weight: spec §11's, counting the overdue factor for the days of the coming week on which the
  exposure would be past its fix-by day;
* a pair whose deployment has a long wait for its next window goes a little earlier;
* a pair that one upgrade cannot yet clear (a fix is not released) goes later, so that one slot
  may do the work of two.

docs/OPTIMIZATION.md records what each rule is worth.
"""

from bisect import bisect_left, bisect_right
from heapq import nsmallest

from .model import Advisory, Deployment, PlanInput, Upgrade
from .versions import Version

EXPLOITED = 10      # spec §11
OVERDUE = 5         # spec §11
AHEAD = 7           # days of overdue weight looked at beyond today
WAIT_BONUS = 10     # each further day until the next window adds 1/WAIT_BONUS to a pair's rank
CLEARS_ALL = 2      # rank factor of an upgrade that leaves none of the pair's exposures open

Span = tuple[int, int]      # half-open range of indices into a package's ascending releases


def plan(inp: PlanInput) -> list[Upgrade]:
    """The upgrades for `inp.day`, at most `inp.slots`, one per deployment and package.

    Every pair with an exposure that some upgrade can close today is a candidate, so fewer than
    `slots` upgrades means there is no other such pair (spec §1, rule 4).
    """
    ranked = []
    waits: dict[str, int] = {}
    for (deployment_id, package), exposed in _exposed_today(inp).items():
        releases = inp.releases[package]
        running = inp.deployments[deployment_id].packages[package]
        best = _target(exposed, bisect_right(releases, running), len(releases))
        if best is None:
            continue
        closed, index, clears = best
        wait = waits.get(deployment_id)
        if wait is None:
            wait = waits[deployment_id] = _wait(inp.deployments[deployment_id], inp.day)
        rank = closed * (WAIT_BONUS - 1 + wait) * (CLEARS_ALL if clears else 1)
        ranked.append((-rank, deployment_id, package, releases[index]))
    return [Upgrade(deployment_id, package, version)
            for _, deployment_id, package, version in nsmallest(inp.slots, ranked)]


def _exposed_today(inp: PlanInput) -> dict[tuple[str, str], list[tuple[int, list[Span]]]]:
    """The open exposures on deployments whose windows include the day, by (deployment, package),
    each as its value and the releases its advisory covers."""
    weekday = inp.day % 7
    today = {d: row for d, row in inp.deployments.items() if weekday in row.windows}
    known: dict[str, tuple[str, int, list[Span]]] = {}      # advisory id -> what every exposure shares
    pairs: dict[tuple[str, str], list[tuple[int, list[Span]]]] = {}
    for exposure in inp.exposures:
        deployment = today.get(exposure.deployment_id)
        if deployment is None:
            continue
        shared = known.get(exposure.advisory_id)
        if shared is None:
            shared = known[exposure.advisory_id] = _shared(inp, inp.advisories[exposure.advisory_id])
        package, urgency, spans = shared
        days_in_time = exposure.fix_by - inp.day + 1        # of today and the AHEAD - 1 after it
        if days_in_time >= AHEAD:
            lateness = AHEAD
        elif days_in_time > 0:
            lateness = OVERDUE * AHEAD - (OVERDUE - 1) * days_in_time
        else:
            lateness = OVERDUE * AHEAD
        item = (deployment.criticality * urgency * lateness, spans)
        pair = (exposure.deployment_id, package)
        if pair in pairs:
            pairs[pair].append(item)
        else:
            pairs[pair] = [item]
    return pairs


def _shared(inp: PlanInput, advisory: Advisory) -> tuple[str, int, list[Span]]:
    """An advisory's package, its severity with the exploited factor, and the releases it covers."""
    exploited = advisory.exploited_day is not None and advisory.exploited_day <= inp.day
    urgency = advisory.severity * (EXPLOITED if exploited else 1)
    return advisory.package, urgency, _spans(advisory, inp.releases[advisory.package])


def _spans(advisory: Advisory, releases: list[Version]) -> list[Span]:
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


def _target(exposed: list[tuple[int, list[Span]]], first: int,
            count: int) -> tuple[int, int, bool] | None:
    """The best release to move a pair to, among indices `first` to `count - 1`, as (value it
    closes, index, whether it closes every exposure); None if no such release closes any."""
    total = 0
    newest_is_clear = True
    for value, spans in exposed:
        total += value
        if spans and spans[-1][1] == count:
            newest_is_clear = False
    if first >= count:
        return None
    if newest_is_clear:
        return total, count - 1, True
    # Sweep the releases: what stays open changes only where some advisory's span starts or stops.
    edges = []
    for value, spans in exposed:
        for start, stop in spans:
            if stop > first:
                edges.append((max(start, first), value, 1))
                edges.append((stop, -value, -1))
    edges.sort()
    best = None
    open_value = open_count = 0
    here = first
    for at, value, step in edges + [(count, 0, 0)]:
        if at > here:       # releases here..at-1 leave the same exposures open
            if open_count < len(exposed):
                found = (total - open_value, len(exposed) - open_count, at - 1)
                if best is None or found > best:
                    best = found
            here = at
        open_value += value
        open_count += step
    if best is None:
        return None
    closed, how_many, index = best
    return closed, index, how_many == len(exposed)


def _wait(deployment: Deployment, day: int) -> int:
    """Days from `day` to the deployment's next window."""
    return next(k for k in range(1, 8) if (day + k) % 7 in deployment.windows)
