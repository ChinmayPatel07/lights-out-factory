"""The service's state and the events that change it.

Every accepted change is an event: a JSON-ready dict applied by `State.apply`. Applying the same
events in the same order to the same reset always yields the same state, which is how the journal
restores the service after a restart and how an export is imported.
"""

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from . import validate as v
from .errors import invalid
from .history import History
from .jsontext import encode
from .model import (Advisory, Deployment, Exposure, Package, PlanInput, Range, Requirement,
                    Upgrade)
from .planner import Memo
from .risk import RiskLedger
from .versions import VersionKey, key
from .via import via_of

FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))  # severity floor, days to fix (§9)


def fix_by(opened_day: int, severity: int) -> int:
    for floor, days in FIX_DAYS:
        if severity >= floor:
            return opened_day + days
    raise ValueError(f"severity {severity} is below every floor")


def team_caller(team_id: str) -> str:
    return "team:" + team_id


@dataclass
class DeploymentRecord:
    team_id: str
    criticality: int
    windows: list[int]
    packages: dict[Package, tuple[str, VersionKey]] = field(default_factory=dict)  # text, key
    last_scan_day: int | None = None


@dataclass
class StoredResponse:
    """A completed response kept for retries under one caller's Idempotency-Key (§12)."""
    path: str
    body: str  # canonical JSON of the request body
    status: int
    response: str  # response body exactly as sent


def event_package(event: dict) -> Package:
    """An event's package; stage-1 events carry no ecosystem and are all plain."""
    return (event.get("ecosystem", "plain"), event["package"])


def range_of(ecosystem: str, published: dict) -> Range:
    """The Range of keys of a range as published (already validated)."""
    return Range(*(None if published[end] is None else key(ecosystem, published[end])
                   for end in ("introduced", "fixed")))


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
        self.releases: dict[Package, dict[VersionKey, str]] = {}  # version -> text as released
        self.yanked: set[tuple[Package, VersionKey]] = set()
        self._installable: dict[Package, tuple[VersionKey, ...]] = {}  # not yanked, ascending
        # package -> version -> its release's requirements; each package's mapping is replaced
        # on a release, so plans can recognise what has not changed.
        self.requirements: dict[Package, MappingProxyType] = {}
        self.advisories: dict[str, Advisory] = {}
        self.advisory_ranges: dict[str, list[dict]] = {}  # ranges as published
        self.advisories_by_package: dict[Package, list[str]] = {}
        self.running: dict[Package, set[str]] = {}  # package -> deployments running it
        self.freezes: dict[str, list[tuple[int, int]]] = {}
        self.exposures: dict[tuple[str, str], Exposure] = {}
        self._open_by_deployment: dict[str, set[str]] = {}
        self._open_by_advisory: dict[str, set[str]] = {}
        self._sorted_by_deployment: dict[tuple[str, str | None], list[tuple[str, str]]] = {}
        self._risk = RiskLedger()
        self.plans: dict[int, str] = {}  # day -> the plan's JSON text
        self._upgrade_views: dict[Upgrade, dict] = {}
        self._view_texts: dict[int, str] = {}  # id of a view in _upgrade_views -> its JSON text
        # The planner answers from its cache with the very list it returned before: the last
        # such list, its views and their joined text, so a repeated plan costs no lookups.
        self._last_plan: tuple[list, list, str] = ([], [], "")
        # The planner hands back the same Upgrade objects plan after plan; looking them up by
        # identity spares hashing each one. An entry holds its upgrade, so its id stays its own.
        self._views_by_id: dict[int, tuple[Upgrade, dict, str]] = {}
        self.responses: dict[tuple[str, str], StoredResponse] = {}
        # What plans read, kept as immutable objects replaced only when their content changes,
        # so the planner's memo can recognise what it has already evaluated.
        self._plan_deployments: dict[str, Deployment] = {}
        for deployment_id in self.deployments:
            self._refresh_plan_deployment(deployment_id)
        self._plan_exposures: dict[str, tuple[Exposure, ...]] = {}
        self._stale_plan_exposures: set[str] = set()
        self.plan_memo = Memo()
        self._via: dict[str, dict[Package, tuple[str, ...]]] = {}  # deployment -> package -> via
        self._open_counts: dict[tuple[str, str | None], int] = {}  # (deployment, ecosystem|None)
        # What the event being applied changed, recorded in the history once it is applied.
        self._touched_exposures: set[tuple[str, str]] = set()
        self._touched_counts: set[tuple[str, str | None]] = set()
        self.history = History()
        self.history_floor = 0  # the lowest `as_of`: an imported old document's highest day
        self._day = 0  # the day of the event being applied
        for deployment_id in self.deployments:
            self._record_deployment(deployment_id)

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
        if event["day"] > self.highest_day:  # the highest day so far has ended
            self.history.close_day(self.highest_day, self._risk)
        self._day = event["day"]
        getattr(self, "_apply_" + event["t"])(event)
        self.highest_day = max(self.highest_day, event["day"])
        self._record_touched()

    def _apply_release(self, event: dict) -> None:
        package = event_package(event)
        version = key(package[0], event["version"])
        self.releases.setdefault(package, {})[version] = event["version"]
        self._refresh_installable(package)
        requires = tuple(Requirement((package[0], r["package"]), range_of(package[0], r["range"]))
                         for r in event.get("requires", ()))  # stage-2 releases require nothing
        self.requirements[package] = MappingProxyType(
            {**self.requirements.get(package, {}), version: requires})
        if requires:  # deployments running this version may gain requirement edges
            for deployment_id in self.running.get(package, ()):
                if self.deployments[deployment_id].packages[package][1] == version:
                    self._touch_open_exposures(deployment_id, self._refresh_via(deployment_id))

    def _apply_yank(self, event: dict) -> None:
        package = event_package(event)
        self.yanked.add((package, key(package[0], event["version"])))
        self._refresh_installable(package)

    def _refresh_installable(self, package: Package) -> None:
        self._installable[package] = tuple(sorted(
            version for version in self.releases[package]
            if (package, version) not in self.yanked))

    def release_text(self, package: Package, version: VersionKey) -> str | None:
        """The text a release was released as, or None when that version is not released."""
        return self.releases.get(package, {}).get(version)

    def upgrade_view(self, upgrade: Upgrade) -> dict:
        """An upgrade as plans show it, naming the release as released (D-16).

        Plans repeat the same upgrades day after day, so each view is built once and shared;
        nobody changes a view.
        """
        view = self._upgrade_views.get(upgrade)
        if view is None:
            view = {"deployment_id": upgrade.deployment_id, "ecosystem": upgrade.package[0],
                    "package": upgrade.package[1],
                    "version": self.release_text(upgrade.package, upgrade.version)}
            self._upgrade_views[upgrade] = view
            self._view_texts[id(view)] = encode(view)  # views are never freed, so ids stay theirs
        return view

    def plan_views(self, upgrades: list[Upgrade]) -> list[dict]:
        """The views of the upgrades a plan chose, in order."""
        if upgrades is not self._last_plan[0]:
            by_id = self._views_by_id
            if len(by_id) > 4 * len(self._upgrade_views) + 1024:  # equal upgrades made anew
                by_id.clear()
            views, texts = [], []
            for upgrade in upgrades:
                known = by_id.get(id(upgrade))
                if known is None or known[0] is not upgrade:
                    view = self.upgrade_view(upgrade)
                    known = by_id[id(upgrade)] = (upgrade, view, self._view_texts[id(view)])
                views.append(known[1])
                texts.append(known[2])
            self._last_plan = (upgrades, views, ",".join(texts))
        return self._last_plan[1]

    def _apply_freeze(self, event: dict) -> None:
        self.freezes.setdefault(event["deployment_id"], []).append((event["from"], event["until"]))

    def _apply_advisory(self, event: dict) -> None:
        package = event_package(event)
        ranges = tuple(range_of(package[0], r) for r in event["ranges"])
        advisory = Advisory(event["advisory_id"], package, ranges, event["severity"],
                            event["likelihood"], event["day"], None)
        self.advisories[advisory.advisory_id] = advisory
        self.advisory_ranges[advisory.advisory_id] = [
            {"introduced": r["introduced"], "fixed": r["fixed"]} for r in event["ranges"]]
        self.advisories_by_package.setdefault(package, []).append(advisory.advisory_id)
        for deployment_id in self.running.get(package, ()):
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
        record.packages = {}
        for entry in event["packages"]:
            package = ("plain", entry[0]) if len(entry) == 2 else (entry[0], entry[1])
            record.packages[package] = (entry[-1], key(package[0], entry[-1]))
        record.last_scan_day = event["day"]
        for package in before.keys() - record.packages.keys():
            self.running[package].discard(deployment_id)
        for package in record.packages.keys() - before.keys():
            self.running.setdefault(package, set()).add(deployment_id)
        via_changed = self._refresh_via(deployment_id)
        after = record.packages
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        open_ids = self._open_by_deployment.setdefault(deployment_id, set())
        for advisory_id in list(open_ids):  # close what a changed package no longer holds
            advisory = self.advisories[advisory_id]
            if advisory.package in changed:
                running = after.get(advisory.package)
                if running is None or not advisory.affects(running[1]):
                    self._close(deployment_id, advisory)
                    self._touched_exposures.add((deployment_id, advisory_id))
        for package in changed & after.keys():  # open what a changed package now holds
            version = after[package][1]
            for advisory_id in self.advisories_by_package.get(package, ()):
                if advisory_id not in open_ids:
                    advisory = self.advisories[advisory_id]
                    if advisory.affects(version):
                        self._open(deployment_id, advisory, event["day"])
        self._touch_open_exposures(deployment_id, changed | via_changed)
        self._exposures_changed(deployment_id, {package[0] for package in changed})
        self._refresh_plan_deployment(deployment_id)
        self._record_deployment(deployment_id)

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
        self._record_deployment(deployment_id)

    def _apply_token(self, event: dict) -> None:
        self._grant(event["caller"], event["token"])

    def _apply_plan(self, event: dict) -> None:
        """Keeps the plan as JSON text; a plan repeats known upgrades, whose texts are reused."""
        if event["upgrades"] is self._last_plan[1]:
            joined = self._last_plan[2]
            text = f'{{"day":{event["day"]},"slots":{event["slots"]},"upgrades":[{joined}]}}'
        else:  # replayed from the journal: not views of this state
            text = encode({"day": event["day"], "slots": event["slots"],
                           "upgrades": event["upgrades"]})
        self.plans[event["day"]] = text

    def _reconsider(self, deployment_id: str, advisory: Advisory, day: int) -> None:
        """Open or close the exposure of one deployment to one advisory (§1 rule 2, §9)."""
        key = (deployment_id, advisory.advisory_id)
        running = self.deployments[deployment_id].packages.get(advisory.package)
        holds = running is not None and advisory.affects(running[1])
        if holds and key not in self.exposures:
            self._open(deployment_id, advisory, day)
        elif not holds and key in self.exposures:
            self._close(deployment_id, advisory)
        else:
            return
        self._touched_exposures.add(key)
        self._exposures_changed(deployment_id, (advisory.package[0],))

    def _open(self, deployment_id: str, advisory: Advisory, day: int) -> None:
        key = (deployment_id, advisory.advisory_id)
        exposure = Exposure(deployment_id, advisory.advisory_id, day,
                            fix_by(day, advisory.severity))
        self.exposures[key] = exposure
        self._open_by_deployment.setdefault(deployment_id, set()).add(advisory.advisory_id)
        self._open_by_advisory.setdefault(advisory.advisory_id, set()).add(deployment_id)
        self._count_one(exposure, 1)
        self.history.note_exposure(deployment_id, advisory.advisory_id, advisory.package[0])
        self._add_open_count(deployment_id, advisory.package[0], 1)

    def _close(self, deployment_id: str, advisory: Advisory) -> None:
        self._count_one(self.exposures.pop((deployment_id, advisory.advisory_id)), -1)
        self._open_by_deployment[deployment_id].discard(advisory.advisory_id)
        self._open_by_advisory[advisory.advisory_id].discard(deployment_id)
        self._add_open_count(deployment_id, advisory.package[0], -1)

    def _add_open_count(self, deployment_id: str, ecosystem: str, change: int) -> None:
        counts = self._open_counts
        counts[(deployment_id, None)] = counts.get((deployment_id, None), 0) + change
        counts[(deployment_id, ecosystem)] = counts.get((deployment_id, ecosystem), 0) + change

    def _exposures_changed(self, deployment_id: str, ecosystems: Iterable[str]) -> None:
        """After exposures of these ecosystems opened or closed on a deployment: drop what was
        worked out from them and record their counts once the event is applied."""
        for ecosystem in (None, *ecosystems):
            self._sorted_by_deployment.pop((deployment_id, ecosystem), None)
            if (deployment_id, ecosystem) in self._open_counts:
                self._touched_counts.add((deployment_id, ecosystem))
        self._stale_plan_exposures.add(deployment_id)

    def _count(self, exposures: list[Exposure], sign: int) -> None:
        """Move exposures into (1) or out of (-1) the risk totals at their current weights."""
        for exposure in exposures:
            self._count_one(exposure, sign)

    def _count_one(self, exposure: Exposure, sign: int) -> None:
        advisory = self.advisories[exposure.advisory_id]
        exploited = advisory.exploited_day is not None
        base = (self.deployments[exposure.deployment_id].criticality * advisory.severity
                * (10 if exploited else 1))
        self._risk.add(exposure.fix_by, base, exploited, sign)

    # ---- history and via -----------------------------------------------------------------

    def _refresh_via(self, deployment_id: str) -> set[Package]:
        """Work out the deployment's via again; the packages whose via changed."""
        packages = self.deployments[deployment_id].packages
        before = self._via.get(deployment_id, {})
        after = via_of({p: running[1] for p, running in packages.items()}, self.requirements)
        self._via[deployment_id] = after
        return {package for package, via in after.items() if before.get(package) != via}

    def _exposure_state(self, key: tuple[str, str]) -> tuple:
        """What an open exposure shows that can change while it stays open, with its days."""
        exposure = self.exposures[key]
        package = self.advisories[exposure.advisory_id].package
        return (self.deployments[exposure.deployment_id].packages[package][0],
                self._via[exposure.deployment_id][package], exposure.opened_day, exposure.fix_by)

    def _touch_open_exposures(self, deployment_id: str, packages: set[Package]) -> None:
        """Mark for the history the open exposures of these packages (version or via changed)."""
        self._touched_exposures.update(
            (deployment_id, advisory_id)
            for advisory_id in self._open_by_deployment.get(deployment_id, ())
            if self.advisories[advisory_id].package in packages)

    def _record_touched(self) -> None:
        """Record in the history what the event just applied changed, once per item."""
        record, day, exposures = self.history.record, self._day, self.exposures
        for key in self._touched_exposures:
            record(key, day, self._exposure_state(key) if key in exposures else None)
        for scope in self._touched_counts:
            self.history.record(("open",) + scope, self._day, self._open_counts[scope])
        self._touched_exposures.clear()
        self._touched_counts.clear()

    def _record_deployment(self, deployment_id: str) -> None:
        record = self.deployments[deployment_id]
        self.history.record(("deployment", deployment_id), self._day,
                            (record.criticality, tuple(record.windows), record.packages,
                             record.last_scan_day))

    def _refresh_plan_deployment(self, deployment_id: str) -> None:
        record = self.deployments[deployment_id]
        self._plan_deployments[deployment_id] = Deployment(
            deployment_id, record.criticality, frozenset(record.windows),
            MappingProxyType({p: running[1] for p, running in record.packages.items()}))

    # ---- retries --------------------------------------------------------------------------

    def remember(self, caller: str, key: str, stored: StoredResponse) -> None:
        self.responses[(caller, key)] = stored

    # ---- reads ----------------------------------------------------------------------------

    def exposure_page(self, deployment_ids: list[str], ecosystem: str | None,
                      after: tuple[str, str] | None, limit: int,
                      as_of: int | None = None) -> tuple[list[dict], bool]:
        """Up to `limit` open exposures of these deployments (sorted ids), only of packages in
        `ecosystem` when given, that sort after `after`, and whether more follow; as they stood
        at the end of day `as_of` when given."""
        if as_of is not None and as_of < self.highest_day:
            return self._past_exposure_page(deployment_ids, ecosystem, after, limit, as_of)
        keys, more = self._exposure_keys_page(deployment_ids, ecosystem, after, limit)
        return [self.exposure_view(key) for key in keys], more

    def _exposure_keys_page(self, deployment_ids: list[str], ecosystem: str | None,
                            after: tuple[str, str] | None,
                            limit: int) -> tuple[list[tuple[str, str]], bool]:
        start = 0 if after is None else bisect.bisect_left(deployment_ids, after[0])
        page: list[tuple[str, str]] = []
        for deployment_id in deployment_ids[start:]:
            keys = self._deployment_exposure_keys(deployment_id, ecosystem)
            if after is not None and deployment_id == after[0]:
                keys = keys[bisect.bisect_right(keys, after):]
            page.extend(keys[:limit + 1 - len(page)])
            if len(page) > limit:
                return page[:limit], True
        return page, False

    def _past_exposure_page(self, deployment_ids: list[str], ecosystem: str | None,
                            after: tuple[str, str] | None, limit: int,
                            day: int) -> tuple[list[dict], bool]:
        """As `exposure_page`, from the history: only deployments with an exposure open at the
        end of `day` are looked into, and only at advisories they were ever exposed to."""
        start = 0 if after is None else bisect.bisect_left(deployment_ids, after[0])
        page: list[dict] = []
        for deployment_id in deployment_ids[start:]:
            if not self.history.at(("open", deployment_id, ecosystem), day, 0):
                continue
            advisory_ids = self.history.ever_exposed(deployment_id, ecosystem)
            if after is not None and deployment_id == after[0]:
                advisory_ids = advisory_ids[bisect.bisect_right(advisory_ids, after[1]):]
            for advisory_id in advisory_ids:
                then = self.history.at((deployment_id, advisory_id), day)
                if then is None:
                    continue
                if len(page) == limit:
                    return page, True
                page.append(self._past_exposure_view(deployment_id, advisory_id, then, day))
        return page, False

    def _past_exposure_view(self, deployment_id: str, advisory_id: str, then: tuple,
                            day: int) -> dict:
        version_text, via, opened_day, fix_by_day = then
        advisory = self.advisories[advisory_id]
        return {"deployment_id": deployment_id, "advisory_id": advisory_id,
                "ecosystem": advisory.package[0], "package": advisory.package[1],
                "version": version_text, "via": list(via),
                "opened_day": opened_day, "fix_by": fix_by_day,
                "exploited": advisory.exploited_day is not None and advisory.exploited_day <= day,
                "overdue": day > fix_by_day}

    def _deployment_exposure_keys(self, deployment_id: str,
                                  ecosystem: str | None) -> list[tuple[str, str]]:
        keys = self._sorted_by_deployment.get((deployment_id, ecosystem))
        if keys is None:
            advisory_ids = sorted(
                a for a in self._open_by_deployment.get(deployment_id, ())
                if ecosystem is None or self.advisories[a].package[0] == ecosystem)
            keys = [(deployment_id, advisory_id) for advisory_id in advisory_ids]
            self._sorted_by_deployment[(deployment_id, ecosystem)] = keys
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
        frozen = frozenset(deployment_id for deployment_id, spans in self.freezes.items()
                           if any(start <= day <= end for start, end in spans))
        return PlanInput(day, slots, MappingProxyType(self._plan_deployments),
                         MappingProxyType(self._installable), MappingProxyType(self.advisories),
                         MappingProxyType(self._plan_exposures), frozen,
                         MappingProxyType(self.requirements))

    def deployment_view(self, deployment_id: str, as_of: int | None = None) -> dict:
        """A deployment now, or as it stood at the end of day `as_of`."""
        record = self.deployments[deployment_id]
        criticality, windows, packages, last_scan_day = (
            (record.criticality, record.windows, record.packages, record.last_scan_day)
            if as_of is None else self.history.at(("deployment", deployment_id), as_of))
        return {"deployment_id": deployment_id, "team_id": record.team_id,
                "criticality": criticality, "windows": list(windows),
                "packages": [{"ecosystem": p[0], "package": p[1], "version": packages[p][0]}
                             for p in sorted(packages)],
                "last_scan_day": last_scan_day}

    def advisory_view(self, advisory_id: str) -> dict:
        advisory = self.advisories[advisory_id]
        return {"advisory_id": advisory.advisory_id, "ecosystem": advisory.package[0],
                "package": advisory.package[1],
                "ranges": [dict(r) for r in self.advisory_ranges[advisory_id]],
                "severity": advisory.severity, "likelihood": advisory.likelihood,
                "published_day": advisory.published_day, "exploited_day": advisory.exploited_day}

    def exposure_view(self, key: tuple[str, str]) -> dict:
        exposure = self.exposures[key]
        advisory = self.advisories[exposure.advisory_id]
        version_text = self.deployments[exposure.deployment_id].packages[advisory.package][0]
        return {"deployment_id": exposure.deployment_id, "advisory_id": exposure.advisory_id,
                "ecosystem": advisory.package[0], "package": advisory.package[1],
                "version": version_text,
                "via": list(self._via[exposure.deployment_id][advisory.package]),
                "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
                "exploited": advisory.exploited_day is not None,
                "overdue": self.highest_day > exposure.fix_by}

    def summary_view(self, as_of: int | None = None) -> dict:
        """The summary now, or as it stood at the end of day `as_of`."""
        if as_of is None or as_of >= self.highest_day:
            return self._risk.summary(self.highest_day)
        return self.history.ledger_at(as_of).summary(as_of)

