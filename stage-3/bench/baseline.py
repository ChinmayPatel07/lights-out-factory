"""The stage-2 starting policy (§14 as stage 2 words it), frozen: the number every planner change
is measured against.

Open exposures on deployments that may be upgraded today, heaviest first (ties: lower deployment
id, then advisory id). Each gets the oldest release that closes it and keeps the plan within
`slots` slots; one that no such release closes is passed over, and the walk goes on to the end.
One upgrade per deployment and package. Upgrades of one non-plain package to one version share a
slot.
"""

from bisect import bisect_right

from exposure.model import PlanInput, Upgrade, shares_slots


def plan(inp: PlanInput) -> list[Upgrade]:
    weekday = inp.day % 7
    candidates = []
    for exposure in (e for held in inp.exposures.values() for e in held):
        deployment = inp.deployments[exposure.deployment_id]
        if weekday not in deployment.windows or exposure.deployment_id in inp.frozen:
            continue
        advisory = inp.advisories[exposure.advisory_id]
        exploited = advisory.exploited_day is not None and advisory.exploited_day <= inp.day
        weight = (deployment.criticality * advisory.severity
                  * (10 if exploited else 1) * (5 if inp.day > exposure.fix_by else 1))
        candidates.append((-weight, exposure.deployment_id, exposure.advisory_id))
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
