"""The starting policy of spec §14, frozen: the number every planner change is measured against."""

from bisect import bisect_right

from exposure.model import PlanInput, Upgrade


def plan(inp: PlanInput) -> list[Upgrade]:
    weekday = inp.day % 7
    candidates = []
    for exposure in (e for held in inp.exposures.values() for e in held):
        deployment = inp.deployments[exposure.deployment_id]
        if weekday not in deployment.windows:
            continue
        advisory = inp.advisories[exposure.advisory_id]
        releases = inp.releases.get(advisory.package, ())
        running = deployment.packages[advisory.package]
        newer = releases[bisect_right(releases, running):]
        target = next((v for v in newer if not advisory.affects(v)), None)
        if target is None:
            continue
        exploited = advisory.exploited_day is not None and advisory.exploited_day <= inp.day
        weight = (deployment.criticality * advisory.severity
                  * (10 if exploited else 1) * (5 if inp.day > exposure.fix_by else 1))
        candidates.append((-weight, exposure.deployment_id, exposure.advisory_id,
                           advisory.package, target))
    upgrades, planned = [], set()
    for _, deployment_id, _, package, target in sorted(candidates):
        if len(upgrades) >= inp.slots:
            break
        if (deployment_id, package) not in planned:
            planned.add((deployment_id, package))
            upgrades.append(Upgrade(deployment_id, package, target))
    return upgrades
