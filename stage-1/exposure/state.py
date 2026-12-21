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
        self.token_callers: dict[str, str] = {}
        self.caller_tokens: dict[str, str] = {}
        self.used_tokens: set[str] = set()
        self._grant("feed", reset["feed_token"])
        self._grant("scanner", reset["scanner_token"])
        self._grant("ops", reset["ops_token"])
        for t in reset["teams"]:
            self._grant(team_caller(t["team_id"]), t["token"])
        self.releases: dict[str, list[Version]] = {}
        self.release_set: set[tuple[str, Version]] = set()
        self.advisories: dict[str, Advisory] = {}
        self.advisories_by_package: dict[str, list[str]] = {}
        self.running: dict[str, set[str]] = {}  # package -> deployments running it
        self.exposures: dict[tuple[str, str], Exposure] = {}
        self._open_by_deployment: dict[str, set[str]] = {}
        self._sorted_exposures: list[tuple[str, str]] | None = None
        self._sorted_by_deployment: dict[str, list[tuple[str, str]]] = {}
        self._summary: dict | None = None
        self._planning: tuple | None = None  # what plans read; plans and tokens leave it intact
        self.plans: dict[int, dict] = {}
        self.responses: dict[tuple[str, str], StoredResponse] = {}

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
        self._summary = None
        if event["t"] not in ("plan", "token"):
            self._planning = None

    def _apply_release(self, event: dict) -> None:
        version = parse(event["version"])
        bisect.insort(self.releases.setdefault(event["package"], []), version)
        self.release_set.add((event["package"], version))

    def _apply_advisory(self, event: dict) -> None:
        ranges = tuple(Range(parse(r["introduced"]), parse(r["fixed"])) for r in event["ranges"])
        advisory = Advisory(event["advisory_id"], event["package"], ranges, event["severity"],
                            event["likelihood"], event["day"], None)
        self.advisories[advisory.advisory_id] = advisory
        self.advisories_by_package.setdefault(advisory.package, []).append(advisory.advisory_id)
        for deployment_id in self.running.get(advisory.package, ()):
            self._reconsider(deployment_id, advisory, event["day"])

    def _apply_exploited(self, event: dict) -> None:
        advisory = self.advisories[event["advisory_id"]]
        self.advisories[advisory.advisory_id] = replace(advisory, exploited_day=event["day"])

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

    def _apply_change(self, event: dict) -> None:
        record = self.deployments[event["deployment_id"]]
        if "criticality" in event:
            record.criticality = event["criticality"]
        if "windows" in event:
            record.windows = list(event["windows"])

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
            self.exposures[key] = Exposure(deployment_id, advisory.advisory_id, day,
                                           fix_by(day, advisory.severity))
            self._open_by_deployment.setdefault(deployment_id, set()).add(advisory.advisory_id)
            self._exposures_changed(deployment_id)
        elif not holds and key in self.exposures:
            del self.exposures[key]
            self._open_by_deployment[deployment_id].discard(advisory.advisory_id)
            self._exposures_changed(deployment_id)

    def _exposures_changed(self, deployment_id: str) -> None:
        self._sorted_exposures = None
        self._sorted_by_deployment.pop(deployment_id, None)

    # ---- retries --------------------------------------------------------------------------

    def remember(self, caller: str, key: str, stored: StoredResponse) -> None:
        self.responses[(caller, key)] = stored

    # ---- reads ----------------------------------------------------------------------------

    def exposure_keys(self) -> list[tuple[str, str]]:
        """Every open exposure's (deployment_id, advisory_id), in that order."""
        if self._sorted_exposures is None:
            self._sorted_exposures = sorted(self.exposures)
        return self._sorted_exposures

    def deployment_exposure_keys(self, deployment_id: str) -> list[tuple[str, str]]:
        """One deployment's open exposures, in advisory_id order."""
        keys = self._sorted_by_deployment.get(deployment_id)
        if keys is None:
            advisory_ids = sorted(self._open_by_deployment.get(deployment_id, ()))
            keys = [(deployment_id, advisory_id) for advisory_id in advisory_ids]
            self._sorted_by_deployment[deployment_id] = keys
        return keys

    def weight(self, exposure: Exposure, day: int) -> int:
        """An open exposure's weight on `day` (§11)."""
        advisory = self.advisories[exposure.advisory_id]
        exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
        return (self.deployments[exposure.deployment_id].criticality * advisory.severity
                * (10 if exploited else 1) * (5 if day > exposure.fix_by else 1))

    def plan_input(self, day: int, slots: int) -> PlanInput:
        if self._planning is None:
            self._planning = self._planning_view()
        return PlanInput(day, slots, *self._planning)

    def _planning_view(self) -> tuple:
        """Immutable copies of what a plan reads: deployments, releases, advisories, exposures."""
        deployments = {
            deployment_id: Deployment(deployment_id, record.criticality,
                                      frozenset(record.windows),
                                      MappingProxyType(dict(record.packages)))
            for deployment_id, record in self.deployments.items()}
        releases = {package: tuple(found) for package, found in self.releases.items()}
        exposures = tuple(self.exposures[key] for key in self.exposure_keys())
        return (MappingProxyType(deployments), MappingProxyType(releases),
                MappingProxyType(dict(self.advisories)), exposures)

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
        """The summary at the highest accepted day, computed once per change of state."""
        if self._summary is None:
            self._summary = self._summarise()
        return self._summary

    def _summarise(self) -> dict:
        day = self.highest_day
        exposures = list(self.exposures.values())
        return {"day": day, "open_exposures": len(exposures),
                "overdue": sum(1 for e in exposures if day > e.fix_by),
                "exploited_open": sum(1 for e in exposures
                                      if self.advisories[e.advisory_id].exploited_day is not None),
                "risk": sum(self.weight(e, day) for e in exposures)}


def _optional(version: Version | None) -> str | None:
    return None if version is None else format_version(version)
