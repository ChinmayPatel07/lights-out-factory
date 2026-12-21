"""Which upgrades go on a day's patch plan.

Pure: no I/O, no change to the input, and the result depends only on the content of the input,
never on the order its mappings or sequences iterate in.

This is the stage-2 starting policy: open exposures heaviest first, each given the oldest release
that closes it and keeps the plan within `slots` slots. It meets rules 3 and 4; the policy that
beats it replaces it.
"""

from bisect import bisect_right

from .model import PlanInput, Upgrade, shares_slots


class Memo:
    """What one state's plans can share. The starting policy keeps nothing."""


def plan(inp: PlanInput, memo: Memo | None = None) -> list[Upgrade]:
    """The upgrades for `inp.day`, taking at most `inp.slots` slots, one per deployment and
    package; fewer slots only when no further allowed upgrade would close an exposure."""
    del memo
    weekday = inp.day % 7
    candidates = []
    for deployment_id, exposures in inp.exposures.items():
        deployment = inp.deployments[deployment_id]
        if weekday not in deployment.windows or deployment_id in inp.frozen:
            continue
        for exposure in exposures:
            advisory = inp.advisories[exposure.advisory_id]
            exploited = advisory.exploited_day is not None and advisory.exploited_day <= inp.day
            weight = (deployment.criticality * advisory.severity
                      * (10 if exploited else 1) * (5 if inp.day > exposure.fix_by else 1))
            candidates.append((-weight, deployment_id, exposure.advisory_id))
    upgrades, planned, shared, used = [], set(), set(), 0
    for _, deployment_id, advisory_id in sorted(candidates):
        advisory = inp.advisories[advisory_id]
        package = advisory.package
        if (deployment_id, package) in planned:
            continue
        releases = inp.releases.get(package, ())
        running = inp.deployments[deployment_id].packages[package]
        for version in releases[bisect_right(releases, running):]:
            if advisory.affects(version):
                continue
            if not (shares_slots(package) and (package, version) in shared):
                if used >= inp.slots:
                    continue        # a newer closing release may share a slot already taken
                used += 1
                if shares_slots(package):
                    shared.add((package, version))
            planned.add((deployment_id, package))
            upgrades.append(Upgrade(deployment_id, package, version))
            break
    return upgrades
