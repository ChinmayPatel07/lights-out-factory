"""Stage 4 reads against a direct reading of the specification.

A random quarter with late scans, amendments, withdrawals, dated-back flags, acceptances and
criticality changes is played into the service. A small model then replays the accepted events
(from the journal, so positions are the service's order) fact by fact in (day, position) order,
from scratch for every day read, and must agree with every `/exposures` and `/summary` read with
`as_of` and `known`, also after a restart.
"""
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# pylint: disable=wrong-import-position
from exposure.service import Request, Service
from exposure.state import fix_by
from exposure.versions import key
from exposure.via import via_of
from exposure.model import Range, Requirement

TOKENS = {"feed": "feed-tok", "scanner": "scan-tok", "ops": "ops-tok"}
PACKAGES = ["api", "core", "libz", "util"]
VERSIONS = [f"1.{i}.0" for i in range(5)]
DEPLOYMENTS = {"d1": 1, "d2": 3, "d3": 5}


def call(service, caller, method, path, body=None, query=""):
    headers = {"authorization": "Bearer " + TOKENS[caller],
               "idempotency-key": str(random.random())}
    answer = service.handle(Request(method, path, query, headers,
                                    json.dumps(body).encode() if body is not None else b""))
    return answer.status, json.loads(answer.body) if answer.body else None


def a_range(rng):
    low, high = sorted(rng.sample(range(len(VERSIONS) + 1), 2))
    return {"introduced": VERSIONS[low] if low and rng.random() < .7 else None,
            "fixed": VERSIONS[high] if high < len(VERSIONS) and rng.random() < .8 else None}


def play(service, rng, steps):
    """A quarter with every kind of stage-4 request, some of them refused."""
    service.handle(Request("POST", "/_test/reset", "", {}, json.dumps({
        "teams": [{"team_id": "t1", "token": "team-tok"}],
        "deployments": [{"deployment_id": d, "team_id": "t1", "criticality": c,
                         "windows": [0, 1, 2, 3, 4, 5, 6]} for d, c in DEPLOYMENTS.items()],
        "feed_token": "feed-tok", "scanner_token": "scan-tok", "ops_token": "ops-tok"}).encode()))
    day, advisories = 0, []
    for package in PACKAGES:
        for version in VERSIONS:
            others = rng.sample([p for p in PACKAGES if p != package], rng.randrange(2))
            call(service, "feed", "POST", "/releases", {
                "package": package, "version": version, "day": 0,
                "requires": [{"package": p, "range": a_range(rng)} for p in others]})
    for step in range(steps):
        day += rng.choice([0, 0, 1, 2])
        kind = rng.random()
        if kind < .15 or not advisories:
            advisories.append(f"A{step}")
            call(service, "feed", "POST", "/advisories", {
                "advisory_id": advisories[-1], "package": rng.choice(PACKAGES),
                "ranges": [a_range(rng) for _ in range(rng.randrange(1, 3))],
                "severity": rng.randrange(101), "likelihood": 5, "day": day})
        elif kind < .55:
            late = rng.choice([0, 0, rng.randrange(16)])
            call(service, "scanner", "POST", f"/deployments/{rng.choice(list(DEPLOYMENTS))}/scans",
                 {"day": max(day - late, 0), "packages": [
                     {"package": p, "version": rng.choice(VERSIONS)}
                     for p in rng.sample(PACKAGES, rng.randrange(len(PACKAGES) + 1))]})
        elif kind < .65:
            body = {"day": day}
            if rng.random() < .7:
                body["ranges"] = [a_range(rng)]
            if rng.random() < .6 or len(body) == 1:
                body["severity"] = rng.randrange(101)
            call(service, "feed", "POST", f"/advisories/{rng.choice(advisories)}/amendments", body)
        elif kind < .7:
            call(service, "feed", "POST", f"/advisories/{rng.choice(advisories)}/withdrawal",
                 {"day": day})
        elif kind < .78:
            body = {"day": day}
            if rng.random() < .7:
                body["since"] = rng.randrange(day + 1)
            call(service, "feed", "POST", f"/advisories/{rng.choice(advisories)}/exploited", body)
        elif kind < .9:
            exposures = call(service, "ops", "GET", "/exposures", query="limit=500")[1]["exposures"]
            if exposures:
                chosen = rng.choice(exposures)
                call(service, "ops", "POST", "/acceptances", {
                    "deployment_id": chosen["deployment_id"], "advisory_id": chosen["advisory_id"],
                    "until": day + rng.randrange(10), "day": day})
        else:
            call(service, "ops", "POST", f"/deployments/{rng.choice(list(DEPLOYMENTS))}/changes",
                 {"day": day, "criticality": rng.randrange(1, 6)})


class Model:
    """The specification read directly: facts in (day, position) order, from scratch."""

    def __init__(self, events):
        self.events = list(enumerate(events))
        self.requirements = {}
        for _, event in self.events:
            if event["t"] == "release":
                package = ("plain", event["package"])
                self.requirements.setdefault(package, {})[key("plain", event["version"])] = tuple(
                    Requirement(("plain", r["package"]), _range(r["range"]))
                    for r in event["requires"])

    def read(self, day, cut):
        """(exposures, summary) at the end of `day`, from the events before position `cut`."""
        kept = [(e["day"], position, e) for position, e in self.events
                if cut is None or position < cut]
        running = {d: {} for d in DEPLOYMENTS}
        criticality = dict(DEPLOYMENTS)
        advisories, opened, acceptances = {}, {}, {}
        for _, _, event in sorted((f for f in kept if f[0] <= day), key=lambda f: f[:2]):
            kind = event["t"]
            touched = []
            if kind == "scan":
                running[event["deployment_id"]] = {p: v for p, v in
                                                   ((entry[-2], entry[-1]) for entry in event["packages"])}
                touched = [(event["deployment_id"], a) for a in advisories]
            elif kind in ("advisory", "amendment", "withdrawal"):
                advisory = advisories.setdefault(event["advisory_id"], {})
                if kind == "advisory":
                    advisory.update(package=event["package"], ranges=event["ranges"],
                                    severity=event["severity"], withdrawn=False)
                elif kind == "amendment":
                    advisory.update({k: event[k] for k in ("ranges", "severity") if k in event})
                else:
                    advisory["withdrawn"] = True
                touched = [(d, event["advisory_id"]) for d in DEPLOYMENTS]
            elif kind == "change" and "criticality" in event:
                criticality[event["deployment_id"]] = event["criticality"]
            elif kind == "acceptance":
                acceptances.setdefault((event["deployment_id"], event["advisory_id"]), []).append(
                    (event["day"], event["until"]))
            for pair in touched:
                if self._holds(running, advisories, pair):
                    opened.setdefault(pair, event["day"])
                else:
                    opened.pop(pair, None)
        flags = {e["advisory_id"]: e.get("since", e["day"]) for _, _, e in kept
                 if e["t"] == "exploited"}
        exposures = []
        summary = {"day": day, "open_exposures": 0, "overdue": 0, "exploited_open": 0, "risk": 0}
        for (deployment_id, advisory_id), opened_day in sorted(opened.items()):
            advisory = advisories[advisory_id]
            versions = running[deployment_id]
            due = fix_by(opened_day, advisory["severity"])
            exploited = flags.get(advisory_id, day + 1) <= day
            untils = [u for f, u in acceptances.get((deployment_id, advisory_id), ())
                      if f <= day <= u]
            accepted = max(untils) if untils else None
            overdue = accepted is None and day > due
            via = via_of({("plain", p): key("plain", v) for p, v in versions.items()},
                         self.requirements)[("plain", advisory["package"])]
            exposures.append({
                "deployment_id": deployment_id, "advisory_id": advisory_id, "ecosystem": "plain",
                "package": advisory["package"], "version": versions[advisory["package"]],
                "via": list(via), "opened_day": opened_day, "fix_by": due, "exploited": exploited,
                "overdue": overdue, "accepted_until": accepted})
            summary["open_exposures"] += 1
            summary["overdue"] += overdue
            summary["exploited_open"] += exploited
            if accepted is None:
                summary["risk"] += (criticality[deployment_id] * advisory["severity"]
                                    * (10 if exploited else 1) * (5 if overdue else 1))
        return exposures, summary

    @staticmethod
    def _holds(running, advisories, pair):
        deployment_id, advisory_id = pair
        advisory = advisories[advisory_id]
        version = running[deployment_id].get(advisory["package"])
        if advisory["withdrawn"] or version is None:
            return False
        return any(_range(r).contains(key("plain", version)) for r in advisory["ranges"])


def _range(published):
    return Range(*(None if published[end] is None else key("plain", published[end])
                   for end in ("introduced", "fixed")))


def cut_of(events, known):
    """The position of the first accepted event dated after `known`, as D-31 defines it."""
    highest = 0
    for position, event in enumerate(events):
        if event["day"] > highest:
            if event["day"] > known:
                return position
            highest = event["day"]
    return None


def service_read(service, day, known):
    query = f"as_of={day}" + ("" if known is None else f"&known={known}")
    exposures, after = [], None
    while True:
        status, page = call(service, "ops", "GET", "/exposures", query=query + "&limit=7" + (
            f"&after={after}" if after else ""))
        assert status == 200, page
        exposures += page["exposures"]
        if not page["has_more"]:
            break
        after = f"{exposures[-1]['deployment_id']}/{exposures[-1]['advisory_id']}"
    status, summary = call(service, "ops", "GET", "/summary", query=query)
    assert status == 200, summary
    return exposures, summary


@pytest.mark.parametrize("seed", range(10))
def test_reads_agree_with_the_specification_read_directly(tmp_path, seed):
    rng = random.Random(seed)
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    play(service, rng, 150)
    events = [json.loads(line)["e"] for line in path.read_text().splitlines()[1:]]
    events = [event for event in events if event is not None]
    assert any(e["t"] == "scan" and e["day"] < max(x["day"] for x in events[:i] or [e])
               for i, e in enumerate(events)), "the quarter has no late scan"
    model = Model(events)
    highest = service._state.highest_day  # pylint: disable=protected-access
    restarted = Service(str(path))
    for day in sorted(rng.sample(range(highest + 1), min(highest + 1, 10))):
        for known in sorted({day, highest, rng.randrange(day, highest + 1)}):
            want = model.read(day, cut_of(events, known))
            assert service_read(service, day, known) == want, (day, known)
            assert service_read(restarted, day, known) == want, (day, known)
        assert service_read(service, day, None) == model.read(day, None), day


@pytest.mark.parametrize("seed", range(3))
def test_known_reads_survive_export_and_import(tmp_path, seed):
    rng = random.Random(100 + seed)
    service = Service(str(tmp_path / "a.jsonl"))
    play(service, rng, 150)
    document = service.handle(Request("GET", "/_test/export", "", {}, b"")).body
    imported = Service(str(tmp_path / "b.jsonl"))
    assert imported.handle(Request("POST", "/_test/import", "", {}, document)).status == 204
    highest = service._state.highest_day  # pylint: disable=protected-access
    for day in sorted(rng.sample(range(highest + 1), min(highest + 1, 8))):
        known = rng.randrange(day, highest + 1)
        assert service_read(imported, day, known) == service_read(service, day, known)
