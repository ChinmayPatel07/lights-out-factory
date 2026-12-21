"""The service's state and the events that change it.

Every accepted change is an event: a JSON-ready dict applied by `State.apply`. Applying the same
events in the same order to the same reset always yields the same state, which is how the journal
restores the service after a restart and how an export is imported.
"""

import bisect
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from . import validate as v
from .errors import invalid
from .model import Advisory, Deployment, Exposure, PlanInput, Range
from .planner import Memo
from .risk import RiskLedger
from .versions import Version, format_version, parse

FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))  # severity floor, days to fix (§9)


def fix_by(opened_day: int, severity: int) -> int:
    return opened_day + next(days for floor, days in FIX_DAYS if severity >= floor)


def team_caller(team_id: str) -> str:
    return "team:" + team_id


@dataclass
class DeploymentRecord:
    team_id: str
    criticality: int
    windows: list[int]
    packages: dict[str, Version] = field(default_factory=dict)
    last_scan_day: int | None = None


@dataclass
class StoredResponse:
    """A completed response kept for retries under one caller's Idempotency-Key (§12)."""
    path: str
    body: str  # canonical JSON of the request body
    status: int
    response: str  # response body exactly as sent


def parse_reset(raw: object) -> dict:
    """Validate a `/_test/reset` body (§4)."""
    team = lambda value, where: v.obj(value, where, {"team_id": v.identifier, "token": v.text})
    deployment = lambda value, where: v.obj(value, where, {
        "deployment_id": v.identifier, "team_id": v.identifier,
        "criticality": v.integer(1, 5), "windows": v.windows})
    body = v.obj(raw, "body", {
        "teams": v.items(team, 0), "deployments": v.items(deployment, 0),
        "feed_token": v.text, "scanner_token": v.text, "ops_token": v.text})
    team_ids = [t["team_id"] for t in body["teams"]]
    if len(set(team_ids)) != len(team_ids):
        raise invalid("team ids must be unique")
    deployment_ids = [d["deployment_id"] for d in body["deployments"]]
    if len(set(deployment_ids)) != len(deployment_ids):
        raise invalid("deployment ids must be unique")
    if any(d["team_id"] not in team_ids for d in body["deployments"]):
        raise invalid("every deployment's team must be listed")
    tokens = [t["token"] for t in body["teams"]] + [
        body["feed_token"], body["scanner_token"], body["ops_token"]]
    if len(set(tokens)) != len(tokens):
        raise invalid("tokens must be unique")
    return body


class State:  # pylint: disable=too-many-instance-attributes
    def __init__(self, reset: dict):
        """Build the state a validated reset body describes."""
        self.highest_day = 0
        self.teams = {t["team_id"] for t in reset["teams"]}
        self.deployments = {
            d["deployment_id"]: DeploymentRecord(d["team_id"], d["criticality"], list(d["windows"]))
            for d in reset["deployments"]}
        self.deployment_order = sorted(self.deployments)
        self.team_deployments = {team_id: [d for d in self.deployment_order
                                           if self.deployments[d].team_id == team_id]
                                 for team_id in self.teams}
        self.token_callers: dict[str, str] = {}
        self.caller_tokens: dict[str, str] = {}
        self.used_tokens: set[str] = set()
        self._grant("feed", reset["feed_token"])
        self._grant("scanner", reset["scanner_token"])
        self._grant("ops", reset["ops_token"])
        for t in reset["teams"]:
            self._grant(team_caller(t["team_id"]), t["token"])
        self.releases: dict[str, tuple[Version, ...]] = {}  # per package, ascending
        self.release_set: set[tuple[str, Version]] = set()
        self.advisories: dict[str, Advisory] = {}
        self.advisories_by_package: dict[str, list[str]] = {}
        self.running: dict[str, set[str]] = {}  # package -> deployments running it
        self.exposures: dict[tuple[str, str], Exposure] = {}
        self._open_by_deployment: dict[str, set[str]] = {}
        self._open_by_advisory: dict[str, set[str]] = {}
        self._sorted_by_deployment: dict[str, list[tuple[str, str]]] = {}
        self._risk = RiskLedger()
        self.plans: dict[int, dict] = {}
        self.responses: dict[tuple[str, str], StoredResponse] = {}
        # What plans read, kept as immutable objects replaced only when their content changes,
        # so the planner's memo can recognise what it has already evaluated.
        self._plan_deployments: dict[str, Deployment] = {}
        for deployment_id in self.deployments:
            self._refresh_plan_deployment(deployment_id)
        self._plan_exposures: dict[str, tuple[Exposure, ...]] = {}
        self._stale_plan_exposures: set[str] = set()
        self.plan_memo = Memo()

    # ---- tokens ---------------------------------------------------------------------------

    def _grant(self, caller: str, token: str) -> None:
        old = self.caller_tokens.get(caller)
        if old is not None:
            del self.token_callers[old]
        self.token_callers[token] = caller
        self.caller_tokens[caller] = token
        self.used_tokens.add(token)

    # ---- events ---------------------------------------------------------------------------

    def apply(self, event: dict) -> None:
        getattr(self, "_apply_" + event["t"])(event)
        self.highest_day = max(self.highest_day, event["day"])

    def _apply_release(self, event: dict) -> None:
        package, version = event["package"], parse(event["version"])
        found = list(self.releases.get(package, ()))
        bisect.insort(found, version)
        self.releases[package] = tuple(found)
        self.release_set.add((package, version))

    def _apply_advisory(self, event: dict) -> None:
        ranges = tuple(Range(parse(r["introduced"]), parse(r["fixed"])) for r in event["ranges"])
        advisory = Advisory(event["advisory_id"], event["package"], ranges, event["severity"],
                            event["likelihood"], event["day"], None)
        self.advisories[advisory.advisory_id] = advisory
        self.advisories_by_package.setdefault(advisory.package, []).append(advisory.advisory_id)
        for deployment_id in self.running.get(advisory.package, ()):
            self._reconsider(deployment_id, advisory, event["day"])

    def _apply_exploited(self, event: dict) -> None:
        advisory_id = event["advisory_id"]
        exposures = [self.exposures[(d, advisory_id)]
                     for d in self._open_by_advisory.get(advisory_id, ())]
        self._count(exposures, -1)
        self.advisories[advisory_id] = replace(self.advisories[advisory_id],
                                               exploited_day=event["day"])
        self._count(exposures, 1)

    def _apply_scan(self, event: dict) -> None:
        deployment_id = event["deployment_id"]
        record = self.deployments[deployment_id]
        before = record.packages
        record.packages = {p: parse(version) for p, version in event["packages"]}
        record.last_scan_day = event["day"]
        for package in before.keys() - record.packages.keys():
            self.running[package].discard(deployment_id)
        for package in record.packages.keys() - before.keys():
            self.running.setdefault(package, set()).add(deployment_id)
        for package in before.keys() | record.packages.keys():
            for advisory_id in self.advisories_by_package.get(package, ()):
                self._reconsider(deployment_id, self.advisories[advisory_id], event["day"])
        self._refresh_plan_deployment(deployment_id)

    def _apply_change(self, event: dict) -> None:
        deployment_id = event["deployment_id"]
        record = self.deployments[deployment_id]
        exposures = [self.exposures[(deployment_id, a)]
                     for a in self._open_by_deployment.get(deployment_id, ())]
        self._count(exposures, -1)
        if "criticality" in event:
            record.criticality = event["criticality"]
        if "windows" in event:
            record.windows = list(event["windows"])
        self._count(exposures, 1)
        self._refresh_plan_deployment(deployment_id)

    def _apply_token(self, event: dict) -> None:
        self._grant(event["caller"], event["token"])

    def _apply_plan(self, event: dict) -> None:
        self.plans[event["day"]] = {"day": event["day"], "slots": event["slots"],
                                    "upgrades": event["upgrades"]}

    def _reconsider(self, deployment_id: str, advisory: Advisory, day: int) -> None:
        """Open or close the exposure of one deployment to one advisory (§1 rule 2, §9)."""
        key = (deployment_id, advisory.advisory_id)
        version = self.deployments[deployment_id].packages.get(advisory.package)
        holds = version is not None and advisory.affects(version)
        if holds and key not in self.exposures:
            exposure = Exposure(deployment_id, advisory.advisory_id, day,
                                fix_by(day, advisory.severity))
            self.exposures[key] = exposure
            self._open_by_deployment.setdefault(deployment_id, set()).add(advisory.advisory_id)
            self._open_by_advisory.setdefault(advisory.advisory_id, set()).add(deployment_id)
            self._count([exposure], 1)
        elif not holds and key in self.exposures:
            self._count([self.exposures.pop(key)], -1)
            self._open_by_deployment[deployment_id].discard(advisory.advisory_id)
            self._open_by_advisory[advisory.advisory_id].discard(deployment_id)
        else:
            return
        self._sorted_by_deployment.pop(deployment_id, None)
        self._stale_plan_exposures.add(deployment_id)

    def _count(self, exposures: list[Exposure], sign: int) -> None:
        """Move exposures into (1) or out of (-1) the risk totals at their current weights."""
        for exposure in exposures:
            advisory = self.advisories[exposure.advisory_id]
            exploited = advisory.exploited_day is not None
            base = (self.deployments[exposure.deployment_id].criticality * advisory.severity
                    * (10 if exploited else 1))
            self._risk.add(exposure.fix_by, base, exploited, sign)

    def _refresh_plan_deployment(self, deployment_id: str) -> None:
        record = self.deployments[deployment_id]
        self._plan_deployments[deployment_id] = Deployment(
            deployment_id, record.criticality, frozenset(record.windows),
            MappingProxyType(dict(record.packages)))

    # ---- retries --------------------------------------------------------------------------

    def remember(self, caller: str, key: str, stored: StoredResponse) -> None:
        self.responses[(caller, key)] = stored

    # ---- reads ----------------------------------------------------------------------------

    def exposure_page(self, deployment_ids: list[str], after: tuple[str, str] | None,
                      limit: int) -> tuple[list[tuple[str, str]], bool]:
        """Up to `limit` open exposure keys of these deployments (sorted ids) that sort after
        `after`, and whether more follow."""
        start = 0 if after is None else bisect.bisect_left(deployment_ids, after[0])
        page: list[tuple[str, str]] = []
        for deployment_id in deployment_ids[start:]:
            keys = self._deployment_exposure_keys(deployment_id)
            if after is not None and deployment_id == after[0]:
                keys = keys[bisect.bisect_right(keys, after):]
            page.extend(keys[:limit + 1 - len(page)])
            if len(page) > limit:
                return page[:limit], True
        return page, False

    def _deployment_exposure_keys(self, deployment_id: str) -> list[tuple[str, str]]:
        keys = self._sorted_by_deployment.get(deployment_id)
        if keys is None:
            advisory_ids = sorted(self._open_by_deployment.get(deployment_id, ()))
            keys = [(deployment_id, advisory_id) for advisory_id in advisory_ids]
            self._sorted_by_deployment[deployment_id] = keys
        return keys

    def plan_input(self, day: int, slots: int) -> PlanInput:
        """What a plan reads. The mappings are live read-only views, valid during the call."""
        for deployment_id in self._stale_plan_exposures:
            open_ids = self._open_by_deployment.get(deployment_id)
            if open_ids:
                self._plan_exposures[deployment_id] = tuple(
                    self.exposures[(deployment_id, a)] for a in sorted(open_ids))
            else:
                self._plan_exposures.pop(deployment_id, None)
        self._stale_plan_exposures.clear()
        return PlanInput(day, slots, MappingProxyType(self._plan_deployments),
                         MappingProxyType(self.releases), MappingProxyType(self.advisories),
                         MappingProxyType(self._plan_exposures))

    def deployment_view(self, deployment_id: str) -> dict:
        record = self.deployments[deployment_id]
        return {"deployment_id": deployment_id, "team_id": record.team_id,
                "criticality": record.criticality, "windows": list(record.windows),
                "packages": [{"package": p, "version": format_version(record.packages[p])}
                             for p in sorted(record.packages)],
                "last_scan_day": record.last_scan_day}

    def advisory_view(self, advisory_id: str) -> dict:
        advisory = self.advisories[advisory_id]
        return {"advisory_id": advisory.advisory_id, "package": advisory.package,
                "ranges": [{"introduced": _optional(r.introduced), "fixed": _optional(r.fixed)}
                           for r in advisory.ranges],
                "severity": advisory.severity, "likelihood": advisory.likelihood,
                "published_day": advisory.published_day, "exploited_day": advisory.exploited_day}

    def exposure_view(self, key: tuple[str, str]) -> dict:
        exposure = self.exposures[key]
        advisory = self.advisories[exposure.advisory_id]
        version = self.deployments[exposure.deployment_id].packages[advisory.package]
        return {"deployment_id": exposure.deployment_id, "advisory_id": exposure.advisory_id,
                "package": advisory.package, "version": format_version(version),
                "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
                "exploited": advisory.exploited_day is not None,
                "overdue": self.highest_day > exposure.fix_by}

    def summary_view(self) -> dict:
        return self._risk.summary(self.highest_day)


def _optional(version: Version | None) -> str | None:
    return None if version is None else format_version(version)
