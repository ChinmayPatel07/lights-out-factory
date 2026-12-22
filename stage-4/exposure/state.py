"""The service's state and the events that change it.

Every accepted change is an event: a JSON-ready dict applied by `State.apply`. Applying the same
events in the same order to the same reset always yields the same state, which is how the journal
restores the service after a restart and how an export is imported. An event's position is its
place in that order.

Exposures are kept as episodes per deployment and advisory: (first moment, moment it stopped or
None). A scan dated in the past (stage 4) rebuilds the episodes of the packages it changed from
its moment on, and moves the risk totals of the days it covers; nothing else reaches back.
"""

import bisect
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from types import MappingProxyType

from . import validate as v
from .errors import invalid
from .fleet import AdvisoryLog, DeploymentRecord, Moment, Scan, covers, end_of
from .history import Ledgers, Timeline
from .jsontext import encode
from .model import (Advisory, Deployment, Exposure, Package, PlanInput, Range, Requirement,
                    Upgrade)
from .planner import Memo
from .risk import Weight
from .versions import VersionKey, key
from .via import via_of

FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))  # severity floor, days to fix (§9)
LATE_SCAN_DAYS = 14  # how far before the highest accepted day a scan may be dated (stage 4)

Pair = tuple[str, str]  # (deployment_id, advisory_id)
Episode = tuple[Moment, Moment | None]  # first moment, the moment it stopped (None: open now)


def fix_by(opened_day: int, severity: int) -> int:
    for floor, days in FIX_DAYS:
        if severity >= floor:
            return opened_day + days
    raise ValueError(f"severity {severity} is below every floor")


def alive_at(episodes: tuple[Episode, ...], day: int) -> Episode | None:
    """The episode open at the end of `day`, if any."""
    for episode in reversed(episodes):
        if episode[0][0] <= day:
            end = episode[1]
            return episode if end is None or end[0] > day else None
    return None


def team_caller(team_id: str) -> str:
    return "team:" + team_id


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


class State:  # pylint: disable=too-many-instance-attributes,too-many-public-methods
    def __init__(self, reset: dict):
        """Build the state a validated reset body describes."""
        self.highest_day = 0
        self.position = 0  # of the next event
        self._moment: Moment = (0, 0)  # of the event being applied
        # The days on which the highest accepted day rose, and the positions of those events:
        # the cut of `known` (D-31).
        self._raised_days: list[int] = []
        self._raised_at: list[int] = []
        self.history_floor = 0  # the lowest `as_of`: an imported old document's highest day
        self.late_floor = 0  # the lowest scan day and `known` after an import (D-27)
        self.teams = {t["team_id"] for t in reset["teams"]}
        self.deployments = {
            d["deployment_id"]: DeploymentRecord(d["team_id"], d["criticality"], list(d["windows"]))
            for d in reset["deployments"]}
        self.deployment_order = sorted(self.deployments)
        self.team_deployments = {team_id: [d for d in self.deployment_order
                                           if self.deployments[d].team_id == team_id]
                                 for team_id in self.teams}
        self._settings: dict[str, Timeline] = {}  # deployment -> (criticality, windows) by day
        for deployment_id, record in self.deployments.items():
            self._settings[deployment_id] = Timeline()
            self._settings[deployment_id].record(0, (record.criticality, tuple(record.windows)))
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
        self.advisories: dict[str, Advisory] = {}  # as they stand now (withdrawn: no ranges)
        self.advisory_logs: dict[str, AdvisoryLog] = {}
        self.advisories_by_package: dict[Package, list[str]] = {}
        self.running: dict[Package, set[str]] = {}  # package -> deployments running it now
        self.freezes: dict[str, list[tuple[int, int]]] = {}
        self.acceptances: dict[Pair, list[tuple[int, int]]] = {}  # (from, until)
        self.episodes: dict[Pair, tuple[Episode, ...]] = {}
        # A pair's episodes before each late scan that changed them: (its position, episodes).
        self._revisions: dict[Pair, list[tuple[int, tuple[Episode, ...]]]] = {}
        self.exposures: dict[Pair, Exposure] = {}  # open now
        self._open_by_deployment: dict[str, set[str]] = {}
        self._open_by_advisory: dict[str, set[str]] = {}
        self._sorted_by_deployment: dict[tuple[str, str | None], list[Pair]] = {}
        self._ever: dict[str, dict[str, str]] = {}  # deployment -> advisory -> its ecosystem
        self._ever_sorted: dict[tuple[str, str | None], list[str]] = {}
        self._ever_by_advisory: dict[str, set[str]] = {}
        self.ledgers = Ledgers()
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
        self._plan_advisories: dict[str, Advisory] = {}  # withdrawn ones left out
        # Open exposures per deployment, but those accepted on `_plan_day` (stage 4). A
        # deployment with acceptances is refreshed whenever a plan's day differs.
        self._plan_exposures: dict[str, tuple[Exposure, ...]] = {}
        self._stale_plan_exposures: set[str] = set()
        self._accepting: set[str] = set()
        self._plan_day: int | None = None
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
        day = event["day"]
        if day > self.highest_day:  # the highest day so far has ended
            self.ledgers.close_day(self.highest_day)
            self._raised_days.append(day)
            self._raised_at.append(self.position)
            self.highest_day = day
        self._moment = (day, self.position)
        getattr(self, "_apply_" + event["t"])(event)
        self.position += 1

    def earliest_day(self, late: bool) -> int:
        """The lowest `day` a request may carry (§3); a scan may be late (stage 4, D-28), but
        not dated before the floor an import left (D-27)."""
        if not late:
            return self.highest_day
        return max(self.highest_day - LATE_SCAN_DAYS, self.late_floor)

    def known_cut(self, known: int) -> int | None:
        """The position of the first accepted request dated after `known` (D-31), if any."""
        index = bisect.bisect_right(self._raised_days, known)
        return self._raised_at[index] if index < len(self._raised_at) else None

    def _apply_release(self, event: dict) -> None:
        package = event_package(event)
        version = key(package[0], event["version"])
        self.releases.setdefault(package, {})[version] = event["version"]
        self._refresh_installable(package)
        requires = tuple(Requirement((package[0], r["package"]), range_of(package[0], r["range"]))
                         for r in event.get("requires", ()))  # stage-2 releases require nothing
        self.requirements[package] = MappingProxyType(
            {**self.requirements.get(package, {}), version: requires})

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
        advisory_id = event["advisory_id"]
        self.advisory_logs[advisory_id] = AdvisoryLog(
            self._moment, [self._moment], [ranges], [event["severity"]],
            [{"introduced": r["introduced"], "fixed": r["fixed"]} for r in event["ranges"]])
        self._set_advisory(Advisory(advisory_id, package, ranges, event["severity"],
                                    event["likelihood"], event["day"], None))
        self.advisories_by_package.setdefault(package, []).append(advisory_id)
        self._reweigh(self._running_pairs(advisory_id), self._moment)

    def _apply_amendment(self, event: dict) -> None:
        advisory_id = event["advisory_id"]
        advisory, log = self.advisories[advisory_id], self.advisory_logs[advisory_id]
        ranges = tuple(range_of(advisory.package[0], r) for r in event["ranges"]) \
            if "ranges" in event else advisory.ranges
        severity = event.get("severity", advisory.severity)

        def amend() -> None:
            log.change(self._moment, ranges, severity)
            log.amended_day = event["day"]
            if "ranges" in event:
                log.texts = [{"introduced": r["introduced"], "fixed": r["fixed"]}
                             for r in event["ranges"]]
            self._set_advisory(replace(advisory, ranges=ranges, severity=severity))

        self._reweigh(self._running_pairs(advisory_id), self._moment, amend)

    def _apply_withdrawal(self, event: dict) -> None:
        advisory_id = event["advisory_id"]
        advisory, log = self.advisories[advisory_id], self.advisory_logs[advisory_id]

        def withdraw() -> None:
            log.change(self._moment, None, advisory.severity)
            log.withdrawn_day = event["day"]
            self._set_advisory(replace(advisory, ranges=()))

        self._reweigh(self._running_pairs(advisory_id), self._moment, withdraw)

    def _set_advisory(self, advisory: Advisory) -> None:
        """An advisory as it stands now; plans read only those not withdrawn."""
        advisory_id = advisory.advisory_id
        self.advisories[advisory_id] = advisory
        if self.advisory_logs[advisory_id].withdrawn_day is None:
            self._plan_advisories[advisory_id] = advisory
        else:
            self._plan_advisories.pop(advisory_id, None)

    def _running_pairs(self, advisory_id: str) -> list[Pair]:
        package = self.advisories[advisory_id].package
        return [(d, advisory_id) for d in sorted(self.running.get(package, ()))]

    def _apply_exploited(self, event: dict) -> None:
        """A flag, possibly dated back (`since`): the days from then on weigh it, earlier days'
        totals included."""
        advisory_id = event["advisory_id"]
        exploited_day = event.get("since", event["day"])
        log = self.advisory_logs[advisory_id]
        snapshots = self.ledgers.snapshots_from(exploited_day) \
            if exploited_day < self.highest_day else []
        pairs = [(d, advisory_id) for d in sorted(self._ever_by_advisory.get(advisory_id, ()))]
        before = [[self._weight(pair, snapshot.day) for pair in pairs] for snapshot in snapshots]
        live = [self._weight(pair, self.highest_day) for pair in pairs]
        log.exploited_day, log.flagged_at = exploited_day, self.position
        self._set_advisory(replace(self.advisories[advisory_id], exploited_day=exploited_day))
        for snapshot, weights in zip(snapshots, before):
            for pair, old in zip(pairs, weights):
                new = self._weight(pair, snapshot.day)
                if new != old:
                    snapshot.move(self.position, old, new)
        for pair, old in zip(pairs, live):
            self._move_live(old, self._weight(pair, self.highest_day))

    def _apply_scan(self, event: dict) -> None:
        deployment_id = event["deployment_id"]
        record = self.deployments[deployment_id]
        packages = {}
        for entry in event["packages"]:
            package = ("plain", entry[0]) if len(entry) == 2 else (entry[0], entry[1])
            packages[package] = (entry[-1], key(package[0], entry[-1]))
        scan = Scan(self._moment, packages,
                    via_of({p: running[1] for p, running in packages.items()}, self.requirements))
        index = record.insert(scan)
        before = record.scans[index - 1].packages if index else {}
        if index == len(record.scans) - 1:  # the deployment's latest scan: what it runs now
            for package in before.keys() - packages.keys():
                self.running[package].discard(deployment_id)
            for package in packages.keys() - before.keys():
                self.running.setdefault(package, set()).add(deployment_id)
            self._refresh_plan_deployment(deployment_id)
            self._stale_plan_exposures.add(deployment_id)
        changed = {p for p in before.keys() | packages.keys() if before.get(p) != packages.get(p)}
        pairs = [(deployment_id, advisory_id) for package in sorted(changed)
                 for advisory_id in self.advisories_by_package.get(package, ())]
        if self._moment[0] < self.highest_day:
            self._rescan_past(pairs)
        else:
            self._reweigh(pairs, self._moment)

    def _apply_change(self, event: dict) -> None:
        deployment_id = event["deployment_id"]
        record = self.deployments[deployment_id]

        def change() -> None:
            if "criticality" in event:
                record.criticality = event["criticality"]
            if "windows" in event:
                record.windows = list(event["windows"])
            self._settings[deployment_id].record(
                event["day"], (record.criticality, tuple(record.windows)))
            self._refresh_plan_deployment(deployment_id)

        open_pairs = [(deployment_id, a)
                      for a in sorted(self._open_by_deployment.get(deployment_id, ()))]
        self._reweigh(open_pairs, None, change)

    def _apply_acceptance(self, event: dict) -> None:
        pair = (event["deployment_id"], event["advisory_id"])
        self._reweigh([pair], None, lambda: self.acceptances.setdefault(pair, []).append(
            (event["day"], event["until"])))
        self._accepting.add(pair[0])
        self._stale_plan_exposures.add(pair[0])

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

    # ---- episodes and weights -------------------------------------------------------------

    def _reweigh(self, pairs: list[Pair], moment: Moment | None,
                 change: Callable[[], None] | None = None) -> None:
        """Apply a change dated on the highest accepted day to these pairs: rebuild their
        episodes from `moment` when given, and move their weight in the live totals."""
        day = self.highest_day
        if change is None and moment is not None:
            self._flip_now(pairs, moment)
            return
        old = [self._weight(pair, day) for pair in pairs]
        if change is not None:
            change()
        for pair, weight in zip(pairs, old):
            if moment is not None:
                self._rebuild(pair, moment)
            self._move_live(weight, self._weight(pair, day))
            self._sync_open(pair)

    def _flip_now(self, pairs: list[Pair], moment: Moment) -> None:
        """Only what runs or what an advisory covers changed, at the latest moment: open or
        close the pairs for which rule 2 now holds or stops holding; the others keep their
        episodes and their weight. This is `_rebuild`, `_weight` and `_sync_open` in short for
        the common case, where everything stands as it is now: it runs for every scan."""
        live, touched = self.ledgers.live, {}
        for pair in pairs:
            deployment_id, advisory_id = pair
            advisory = self.advisories[advisory_id]
            record = self.deployments[deployment_id]
            running = record.packages.get(advisory.package)
            holds = running is not None and advisory.affects(running[1])
            episodes = self.episodes.get(pair, ())
            if holds == (bool(episodes) and episodes[-1][1] is None):
                continue
            opened = moment[0] if holds else episodes[-1][0][0]
            due = fix_by(opened, advisory.severity)
            accepted = self._accepted_through(pair, moment[0]) if pair in self.acceptances \
                else None
            weight = ((due, advisory.exploited_day, accepted),
                      record.criticality * advisory.severity)
            if holds:
                self.episodes[pair] = episodes + ((moment, None),)
                self._note_ever(deployment_id, advisory_id, advisory.package[0])
                live.add(weight, 1)
                self.exposures[pair] = Exposure(deployment_id, advisory_id, opened, due)
                self._open_by_deployment.setdefault(deployment_id, set()).add(advisory_id)
                self._open_by_advisory.setdefault(advisory_id, set()).add(deployment_id)
            else:
                live.add(weight, -1)
                self.episodes[pair] = episodes[:-1] + ((episodes[-1][0], moment),)
                del self.exposures[pair]
                self._open_by_deployment[deployment_id].discard(advisory_id)
                self._open_by_advisory[advisory_id].discard(deployment_id)
            touched.setdefault(deployment_id, set()).add(advisory.package[0])
        for deployment_id, ecosystems in touched.items():
            self._exposures_changed(deployment_id, ecosystems)

    def _rescan_past(self, pairs: list[Pair]) -> None:
        """A scan dated before the highest accepted day: rebuild the pairs' episodes from its
        moment and move their weights in the totals of every day from its day on."""
        day = self._moment[0]
        changes = []
        for pair in pairs:
            old, new = self._rebuild(pair, self._moment)
            if old != new:
                self._revisions.setdefault(pair, []).append((self.position, old))
                changes.append((pair, old, new))
        if not changes:
            return
        # A snapshot answers for its day up to the next one: every day on which an exposure
        # now starts or stops (or used to) needs a snapshot of its own.
        for bound in sorted({moment[0] for _, old, new in changes for episode in old + new
                             for moment in episode
                             if moment is not None and day <= moment[0] < self.highest_day}
                            | {day}):
            self.ledgers.split(bound)
        for snapshot in self.ledgers.snapshots_from(day):
            for pair, old, new in changes:
                before = self._weight(pair, snapshot.day, old)
                after = self._weight(pair, snapshot.day, new)
                if before != after:
                    snapshot.move(self.position, before, after)
        for pair, old, new in changes:
            self._move_live(self._weight(pair, self.highest_day, old),
                            self._weight(pair, self.highest_day, new))
            self._sync_open(pair)

    def _rebuild(self, pair: Pair, moment: Moment) -> tuple[tuple, tuple]:
        """Work out a pair's episodes again from `moment` on; (before, after)."""
        deployment_id, advisory_id = pair
        before = self.episodes.get(pair, ())
        kept = [episode for episode in before if episode[0] < moment]
        if kept and kept[-1][1] is not None and kept[-1][1] >= moment:
            kept[-1] = (kept[-1][0], None)  # open just before `moment`
        is_open = bool(kept) and kept[-1][1] is None
        record = self.deployments[deployment_id]
        log = self.advisory_logs[advisory_id]
        package = self.advisories[advisory_id].package
        times = set(record.moments[bisect.bisect_left(record.moments, moment):])
        times.update(log.moments[bisect.bisect_left(log.moments, moment):])
        for time in sorted(times):
            scan = record.scan_at(time)
            running = scan.packages.get(package) if scan is not None else None
            holds = running is not None and covers(log.ranges_at(time), running[1])
            if holds and not is_open:
                kept.append((time, None))
            elif is_open and not holds:
                kept[-1] = (kept[-1][0], time)
            is_open = holds
        after = tuple(kept)
        if after:
            self.episodes[pair] = after
            self._note_ever(deployment_id, advisory_id, package[0])
        else:
            self.episodes.pop(pair, None)
        return before, after

    def _weight(self, pair: Pair, day: int, episodes: tuple | None = None) -> Weight | None:
        """What a pair weighs in the totals of `day` (and the days after it up to the next
        change), or None when no exposure of it is open at the end of that day."""
        episode = alive_at(self.episodes.get(pair, ()) if episodes is None else episodes, day)
        if episode is None:
            return None
        deployment_id, advisory_id = pair
        log = self.advisory_logs[advisory_id]
        severity = log.severity_on(day)
        criticality = self._settings[deployment_id].at(day)[0]
        return ((fix_by(episode[0][0], severity), log.exploited_day,
                 self._accepted_through(pair, day)), criticality * severity)

    def _move_live(self, old: Weight | None, new: Weight | None) -> None:
        if old != new:
            if old is not None:
                self.ledgers.live.add(old, -1)
            if new is not None:
                self.ledgers.live.add(new, 1)

    def _accepted_through(self, pair: Pair, day: int) -> int | None:
        """The highest `until` of the pair's acceptances from `day` or earlier."""
        untils = [until for start, until in self.acceptances.get(pair, ()) if start <= day]
        return max(untils) if untils else None

    def accepted_until(self, pair: Pair, day: int) -> int | None:
        """The highest `until` among the acceptances covering `day`, or None (stage 4)."""
        through = self._accepted_through(pair, day)
        return through if through is not None and through >= day else None

    def _sync_open(self, pair: Pair) -> None:
        """Bring the open exposures of now in line with the pair's episodes."""
        deployment_id, advisory_id = pair
        episodes = self.episodes.get(pair, ())
        current = self.exposures.get(pair)
        if episodes and episodes[-1][1] is None:
            opened = episodes[-1][0][0]
            exposure = Exposure(deployment_id, advisory_id, opened,
                                fix_by(opened, self.advisories[advisory_id].severity))
            if exposure == current:
                return
            self.exposures[pair] = exposure
            if current is None:
                self._open_by_deployment.setdefault(deployment_id, set()).add(advisory_id)
                self._open_by_advisory.setdefault(advisory_id, set()).add(deployment_id)
        elif current is None:
            return
        else:
            del self.exposures[pair]
            self._open_by_deployment[deployment_id].discard(advisory_id)
            self._open_by_advisory[advisory_id].discard(deployment_id)
        self._exposures_changed(deployment_id, (self.advisories[advisory_id].package[0],))

    def _exposures_changed(self, deployment_id: str, ecosystems: Iterable[str]) -> None:
        for ecosystem in (None, *ecosystems):
            self._sorted_by_deployment.pop((deployment_id, ecosystem), None)
        self._stale_plan_exposures.add(deployment_id)

    def _note_ever(self, deployment_id: str, advisory_id: str, ecosystem: str) -> None:
        ever = self._ever.setdefault(deployment_id, {})
        if advisory_id not in ever:
            ever[advisory_id] = ecosystem
            self._ever_by_advisory.setdefault(advisory_id, set()).add(deployment_id)
            self._ever_sorted.pop((deployment_id, None), None)
            self._ever_sorted.pop((deployment_id, ecosystem), None)

    def _ever_exposed(self, deployment_id: str, ecosystem: str | None) -> list[str]:
        """The advisories this deployment was ever exposed to, sorted."""
        scope = (deployment_id, ecosystem)
        ever = self._ever_sorted.get(scope)
        if ever is None:
            ever = self._ever_sorted[scope] = sorted(
                advisory_id for advisory_id, eco in self._ever.get(deployment_id, {}).items()
                if ecosystem is None or eco == ecosystem)
        return ever

    def _episodes_known(self, pair: Pair, known_before: int | None) -> tuple[Episode, ...]:
        """A pair's episodes as known before a position: without the late scans from then on."""
        if known_before is not None:
            for position, before in self._revisions.get(pair, ()):
                if position >= known_before:
                    return before
        return self.episodes.get(pair, ())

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
                      after: Pair | None, limit: int, as_of: int | None = None,
                      known: int | None = None) -> tuple[list[dict], bool]:
        """Up to `limit` open exposures of these deployments (sorted ids), only of packages in
        `ecosystem` when given, that sort after `after`, and whether more follow; as they stood
        at the end of day `as_of` when given, as known at the end of day `known` when given."""
        cut = None if known is None else self.known_cut(known)
        day = self.highest_day if as_of is None else as_of
        if day >= self.highest_day and cut is None:
            keys, more = self._exposure_keys_page(deployment_ids, ecosystem, after, limit)
            return [self.exposure_view(deployment_id, advisory_id, self.episodes[(
                deployment_id, advisory_id)][-1], day, None)
                    for deployment_id, advisory_id in keys], more
        return self._past_exposure_page(deployment_ids, ecosystem, after, limit, day, cut)

    def _exposure_keys_page(self, deployment_ids: list[str], ecosystem: str | None,
                            after: Pair | None, limit: int) -> tuple[list[Pair], bool]:
        start = 0 if after is None else bisect.bisect_left(deployment_ids, after[0])
        page: list[Pair] = []
        for deployment_id in deployment_ids[start:]:
            keys = self._deployment_exposure_keys(deployment_id, ecosystem)
            if after is not None and deployment_id == after[0]:
                keys = keys[bisect.bisect_right(keys, after):]
            page.extend(keys[:limit + 1 - len(page)])
            if len(page) > limit:
                return page[:limit], True
        return page, False

    def _past_exposure_page(self, deployment_ids: list[str], ecosystem: str | None,
                            after: Pair | None, limit: int, day: int,
                            cut: int | None) -> tuple[list[dict], bool]:
        """As `exposure_page`, for an earlier day: only at advisories a deployment was ever
        exposed to."""
        start = 0 if after is None else bisect.bisect_left(deployment_ids, after[0])
        page: list[dict] = []
        for deployment_id in deployment_ids[start:]:
            advisory_ids = self._ever_exposed(deployment_id, ecosystem)
            if after is not None and deployment_id == after[0]:
                advisory_ids = advisory_ids[bisect.bisect_right(advisory_ids, after[1]):]
            for advisory_id in advisory_ids:
                episode = alive_at(self._episodes_known((deployment_id, advisory_id), cut), day)
                if episode is None:
                    continue
                if len(page) == limit:
                    return page, True
                page.append(self.exposure_view(deployment_id, advisory_id, episode, day, cut))
        return page, False

    def _deployment_exposure_keys(self, deployment_id: str,
                                  ecosystem: str | None) -> list[Pair]:
        keys = self._sorted_by_deployment.get((deployment_id, ecosystem))
        if keys is None:
            advisory_ids = sorted(
                a for a in self._open_by_deployment.get(deployment_id, ())
                if ecosystem is None or self.advisories[a].package[0] == ecosystem)
            keys = [(deployment_id, advisory_id) for advisory_id in advisory_ids]
            self._sorted_by_deployment[(deployment_id, ecosystem)] = keys
        return keys

    def exposure_view(self, deployment_id: str, advisory_id: str, episode: Episode, day: int,
                      cut: int | None) -> dict:
        """An exposure as it stood at the end of `day`, as known before position `cut`."""
        advisory = self.advisories[advisory_id]
        log = self.advisory_logs[advisory_id]
        package = advisory.package
        scan = self.deployments[deployment_id].scan_at(end_of(day), cut)
        opened = episode[0][0]
        due = fix_by(opened, log.severity_on(day))
        exploited_day = log.exploited_known(cut)
        accepted = self.accepted_until((deployment_id, advisory_id), day)
        return {"deployment_id": deployment_id, "advisory_id": advisory_id,
                "ecosystem": package[0], "package": package[1],
                "version": scan.packages[package][0], "via": list(scan.via[package]),
                "opened_day": opened, "fix_by": due,
                "exploited": exploited_day is not None and exploited_day <= day,
                "overdue": accepted is None and day > due, "accepted_until": accepted}

    def plan_input(self, day: int, slots: int) -> PlanInput:
        """What a plan reads. The mappings are live read-only views, valid during the call."""
        if day != self._plan_day:
            self._plan_day = day
            self._stale_plan_exposures |= self._accepting
        for deployment_id in self._stale_plan_exposures:
            exposures = tuple(self.exposures[(deployment_id, a)]
                              for a in sorted(self._open_by_deployment.get(deployment_id, ()))
                              if self.accepted_until((deployment_id, a), day) is None)
            if exposures:
                self._plan_exposures[deployment_id] = exposures
            else:
                self._plan_exposures.pop(deployment_id, None)
        self._stale_plan_exposures.clear()
        frozen = frozenset(deployment_id for deployment_id, spans in self.freezes.items()
                           if any(start <= day <= end for start, end in spans))
        return PlanInput(day, slots, MappingProxyType(self._plan_deployments),
                         MappingProxyType(self._installable),
                         MappingProxyType(self._plan_advisories),
                         MappingProxyType(self._plan_exposures), frozen,
                         MappingProxyType(self.requirements))

    def deployment_view(self, deployment_id: str, as_of: int | None = None) -> dict:
        """A deployment now, or as it stood at the end of day `as_of`."""
        record = self.deployments[deployment_id]
        if as_of is None:
            criticality, windows = record.criticality, record.windows
            packages, last_scan_day = record.packages, record.last_scan_day
        else:
            criticality, windows = self._settings[deployment_id].at(as_of)
            scan = record.scan_at(end_of(as_of))
            packages, last_scan_day = ({}, None) if scan is None else (scan.packages,
                                                                       scan.moment[0])
        return {"deployment_id": deployment_id, "team_id": record.team_id,
                "criticality": criticality, "windows": list(windows),
                "packages": [{"ecosystem": p[0], "package": p[1], "version": packages[p][0]}
                             for p in sorted(packages)],
                "last_scan_day": last_scan_day}

    def advisory_view(self, advisory_id: str, revisions: bool = True) -> dict:
        """An advisory as it stands; without `revisions`, in the shape of stages 1-3 (whose
        answers a retry repeats)."""
        advisory = self.advisories[advisory_id]
        log = self.advisory_logs[advisory_id]
        view = {"advisory_id": advisory.advisory_id, "ecosystem": advisory.package[0],
                "package": advisory.package[1], "ranges": [dict(r) for r in log.texts],
                "severity": advisory.severity, "likelihood": advisory.likelihood,
                "published_day": advisory.published_day,
                "exploited_day": advisory.exploited_day}
        if revisions:
            view["amended_day"] = log.amended_day
            view["withdrawn_day"] = log.withdrawn_day
        return view

    def summary_view(self, as_of: int | None = None, known: int | None = None) -> dict:
        """The summary now, or as it stood at the end of day `as_of`, as known at the end of day
        `known` when given."""
        day = self.highest_day if as_of is None else as_of
        if day >= self.highest_day:
            return self.ledgers.live.summary(day)
        cut = None if known is None else self.known_cut(known)
        return self.ledgers.at(day, cut).summary(day)
