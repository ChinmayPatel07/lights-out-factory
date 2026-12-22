"""`as_of` reads (stage 3) agree with a service rebuilt from only the requests up to that day,
and `via` agrees with a direct reading of the definition."""
import json
import random
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# pylint: disable=wrong-import-position
from exposure import handlers
from exposure.service import Request, Service, replay

TOKENS = {"feed": "feed-tok", "scanner": "scan-tok", "ops": "ops-tok"}
PACKAGES = ["api", "core", "libz", "util", "web"]
VERSIONS = [f"1.{i}.0" for i in range(6)]
DEPLOYMENTS = ["d1", "d2", "d3", "d4"]


def call(service, caller, method, path, body=None, query=""):
    headers = {"authorization": "Bearer " + TOKENS.get(caller, caller), "idempotency-key":
               str(random.random())}
    answer = service.handle(Request(method, path, query, headers,
                                    json.dumps(body).encode() if body is not None else b""))
    return answer.status, json.loads(answer.body) if answer.body else None


def reset(service):
    body = {"teams": [{"team_id": "t1", "token": "team-tok"}],
            "deployments": [{"deployment_id": d, "team_id": "t1", "criticality": 1 + i,
                             "windows": [0, 1, 2, 3, 4, 5, 6]} for i, d in enumerate(DEPLOYMENTS)],
            "feed_token": TOKENS["feed"], "scanner_token": TOKENS["scanner"],
            "ops_token": TOKENS["ops"]}
    service.handle(Request("POST", "/_test/reset", "", {}, json.dumps(body).encode()))


def a_range(rng):
    low, high = sorted(rng.sample(range(len(VERSIONS) + 1), 2))
    return {"introduced": VERSIONS[low] if low and rng.random() < .7 else None,
            "fixed": VERSIONS[high] if high < len(VERSIONS) and rng.random() < .8 else None}


def random_quarter(service, rng, steps):
    """Releases with requirements, advisories, scans, changes and exploit flags over days."""
    reset(service)
    day = 0
    for step in range(steps):
        day += rng.choice([0, 0, 1, 3])
        kind = rng.random()
        if kind < .3:
            package = rng.choice(PACKAGES)
            others = rng.sample([p for p in PACKAGES if p != package], rng.randrange(3))
            call(service, "feed", "POST", "/releases", {
                "package": package, "version": rng.choice(VERSIONS), "day": day,
                "requires": [{"package": p, "range": a_range(rng)} for p in others]})
        elif kind < .45:
            call(service, "feed", "POST", "/advisories", {
                "advisory_id": f"A{step}", "package": rng.choice(PACKAGES),
                "ranges": [a_range(rng)], "severity": rng.randrange(101),
                "likelihood": rng.randrange(1001), "day": day})
        elif kind < .8:
            running = [{"package": p, "version": v} for p, v in released_versions(service, rng)]
            call(service, "scanner", "POST", f"/deployments/{rng.choice(DEPLOYMENTS)}/scans",
                 {"day": day, "packages": running})
        elif kind < .9:
            call(service, "ops", "POST", f"/deployments/{rng.choice(DEPLOYMENTS)}/changes",
                 {"day": day, "criticality": rng.randrange(1, 6)})
        else:
            advisories = list(service._state.advisories)  # pylint: disable=protected-access
            if advisories:
                call(service, "feed", "POST", f"/advisories/{rng.choice(advisories)}/exploited",
                     {"day": day})


def released_versions(service, rng):
    releases = service._state.releases  # pylint: disable=protected-access
    names = [p for p in PACKAGES if ("plain", p) in releases]
    for name in rng.sample(names, rng.randrange(len(names) + 1)):
        yield name, rng.choice(sorted(releases[("plain", name)].values()))


def expected_at(lines, day):
    """What a service that saw only the requests of days up to `day` shows, read on `day`."""
    kept = [lines[0]] + [line for line in lines[1:]
                         if json.loads(line)["e"] is None or json.loads(line)["e"]["day"] <= day]
    state = replay(kept)
    exposures = []
    for key in sorted(state.exposures):
        view = state.exposure_view(key)
        exploited_day = state.advisories[key[1]].exploited_day
        view["exploited"] = exploited_day is not None and exploited_day <= day
        view["overdue"] = day > view["fix_by"]
        exposures.append(view)
    deployments = {d: state.deployment_view(d) for d in DEPLOYMENTS}
    return exposures, state.history.ledger_at(day).summary(day) if day < state.highest_day \
        else state._risk.summary(day), deployments  # pylint: disable=protected-access


def all_exposures(service, query):
    found, after = [], None
    while True:
        status, page = call(service, "ops", "GET", "/exposures",
                            query=query + "&limit=3" + (f"&after={after}" if after else ""))
        assert status == 200, page
        found += page["exposures"]
        if not page["has_more"]:
            return found
        after = f"{found[-1]['deployment_id']}/{found[-1]['advisory_id']}"


@pytest.mark.parametrize("seed", range(12))
def test_as_of_equals_a_replay_up_to_that_day(tmp_path, seed):
    rng = random.Random(seed)
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    random_quarter(service, rng, 120)
    lines = path.read_text().splitlines()
    highest = service._state.highest_day  # pylint: disable=protected-access
    for day in sorted({0, highest, *rng.sample(range(highest + 1), min(highest + 1, 8))}):
        exposures, summary, deployments = expected_at(lines, day)
        assert all_exposures(service, f"as_of={day}") == exposures, day
        assert call(service, "ops", "GET", "/summary", query=f"as_of={day}")[1] == summary
        for deployment_id, view in deployments.items():
            assert call(service, "ops", "GET", f"/deployments/{deployment_id}",
                        query=f"as_of={day}")[1] == {"deployment": view}
        restarted = Service(str(path))
        assert all_exposures(restarted, f"as_of={day}") == exposures


def test_via_follows_requirements_between_running_packages(tmp_path):
    service = Service(str(tmp_path / "journal.jsonl"))
    reset(service)
    any_range = {"introduced": None, "fixed": None}
    for name, needs in [("api", ["libz"]), ("worker", ["libz", "util"]), ("libz", []),
                        ("util", ["libz"]), ("loop-a", ["loop-b"]), ("loop-b", ["loop-a"]),
                        ("solo", ["missing"])]:
        call(service, "feed", "POST", "/releases", {
            "package": name, "version": "1.0.0", "day": 0,
            "requires": [{"package": n, "range": any_range} for n in needs]})
    call(service, "feed", "POST", "/advisories", {
        "advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
        "severity": 50, "likelihood": 5, "day": 0})
    for name in ["api", "loop-a", "solo", "util"]:
        call(service, "feed", "POST", "/advisories", {
            "advisory_id": f"A-{name}", "package": name,
            "ranges": [{"introduced": None, "fixed": None}], "severity": 50, "likelihood": 5,
            "day": 0})
    call(service, "scanner", "POST", "/deployments/d1/scans", {"day": 0, "packages": [
        {"package": n, "version": "1.0.0"}
        for n in ["api", "worker", "libz", "util", "loop-a", "loop-b", "solo"]]})
    via = {e["package"]: e["via"] for e in all_exposures(service, "deployment_id=d1")}
    assert via == {"libz": ["api", "worker"], "api": ["api"], "util": ["worker"],
                   "loop-a": [], "solo": ["solo"]}


@pytest.mark.parametrize("raw", ["-1", "1.0", "x", "", " 1", "٣", "99", "1" * 40])
def test_as_of_outside_the_days_is_refused(tmp_path, raw):
    service = Service(str(tmp_path / "journal.jsonl"))
    reset(service)
    call(service, "feed", "POST", "/releases", {"package": "x", "version": "1.0.0", "day": 5})
    for path in ["/exposures", "/summary", "/deployments/d1"]:
        status, body = call(service, "ops", "GET", path, query=f"as_of={raw}")
        assert (status, body["error"]["code"]) == (422, "validation_failed"), path
    assert call(service, "ops", "GET", "/summary", query="as_of=005")[1]["day"] == 5


def test_as_of_reaches_a_huge_highest_day(tmp_path):
    service = Service(str(tmp_path / "journal.jsonl"))
    reset(service)
    huge = 10 ** 30
    call(service, "feed", "POST", "/releases", {"package": "x", "version": "1.0.0", "day": huge})
    assert call(service, "ops", "GET", "/summary", query=f"as_of={huge}")[1]["day"] == huge
    assert call(service, "ops", "GET", "/summary", query=f"as_of={huge - 1}")[1]["day"] == huge - 1
    assert call(service, "ops", "GET", "/summary", query=f"as_of={huge + 1}")[0] == 422


@pytest.mark.parametrize("seed", range(4))
def test_plans_after_a_restart_are_the_same_with_or_without_the_prewarm(tmp_path, monkeypatch,
                                                                        seed):
    path = tmp_path / "journal.jsonl"
    random_quarter(Service(str(path)), random.Random(seed), 120)
    warm = Service(str(path))
    monkeypatch.setattr(handlers, "prewarm_planner", lambda state: None)
    cold = Service(str(path))
    day = warm._state.highest_day + 1  # pylint: disable=protected-access
    for slots in (1000, 2, 0):
        plans = [call(service, "ops", "POST", "/plans", {"day": day, "slots": slots})
                 for service in (warm, cold)]
        assert plans[0] == plans[1]
        day += 1


def test_reads_do_not_wait_for_a_plan_being_worked_out(tmp_path, monkeypatch):
    service = Service(str(tmp_path / "journal.jsonl"))
    random_quarter(service, random.Random(7), 60)
    day = service._state.highest_day  # pylint: disable=protected-access
    planning, release = threading.Event(), threading.Event()
    real_plan = handlers.plan

    def slow_plan(*args):
        planning.set()
        release.wait(10)
        return real_plan(*args)

    monkeypatch.setattr(handlers, "plan", slow_plan)
    planned = []
    worker = threading.Thread(target=lambda: planned.append(
        call(service, "ops", "POST", "/plans", {"day": day + 1, "slots": 3})))
    worker.start()
    try:
        assert planning.wait(10)
        for path, query in [("/summary", f"as_of={day}"), ("/exposures", f"as_of={day}"),
                            ("/summary", ""), ("/deployments/d1", "")]:
            assert call(service, "ops", "GET", path, query=query)[0] == 200, path
        assert worker.is_alive()  # every read above finished while the plan was still waiting
    finally:
        release.set()
        worker.join(10)
    assert planned[0][0] == 201
    assert call(service, "ops", "GET", "/summary")[1]["day"] == day + 1


def test_a_plan_repeated_from_the_planner_cache_reads_as_one_worked_out_afresh(tmp_path):
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    random_quarter(service, random.Random(3), 80)
    day = service._state.highest_day  # pylint: disable=protected-access
    answers = [call(service, "ops", "POST", "/plans", {"day": day + i, "slots": 1000})[1]["plan"]
               for i in (1, 2)]
    assert answers[0]["upgrades"] and answers[0]["upgrades"] == answers[1]["upgrades"]
    restarted = Service(str(path))
    assert restarted._state.plans == service._state.plans  # pylint: disable=protected-access


def test_waiting_plans_run_highest_day_first_and_answer_as_a_serial_order(tmp_path, monkeypatch):
    """D-23: with writes waiting, a plan at the head gives way to a later-day plan waiting next to
    it, never to one behind another write; the answers and the journal are those of that order."""
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    random_quarter(service, random.Random(5), 60)
    base = service._state.highest_day  # pylint: disable=protected-access
    holding, release = threading.Event(), threading.Event()
    real_plan = handlers.plan

    def plan_held_once(*args):
        if not holding.is_set():
            holding.set()
            release.wait(10)
        return real_plan(*args)

    monkeypatch.setattr(handlers, "plan", plan_held_once)

    def plan(day):
        return "ops", "/plans", {"day": base + day, "slots": 4}

    def release_at(day):
        return "feed", "/releases", {"package": "late", "version": f"{day}.0.0", "day": base + day}

    first = plan(1)
    waiting = [plan(5), plan(2), release_at(6), plan(9), plan(7), plan(9)]
    answers = {}

    def send(index, request):
        caller, where, body = request
        answer = service.handle(Request("POST", where, "", {
            "authorization": "Bearer " + TOKENS[caller], "idempotency-key": f"k{index}"},
            json.dumps(body).encode()))
        answers[index] = (answer.status, answer.body)

    threads = [threading.Thread(target=send, args=(0, first))]
    threads[0].start()
    assert holding.wait(10)
    for index, request in enumerate(waiting, 1):
        threads.append(threading.Thread(target=send, args=(index, request)))
        threads[-1].start()
        while service._writes.waiting() < index:  # pylint: disable=protected-access
            pass
    release.set()
    for thread in threads:
        thread.join(10)

    ran = [0, 1, 2, 3, 4, 6, 5]  # plan 5 before plan 2; the release keeps its place; then 9, 9, 7
    assert [answers[i][0] for i in ran] == [201, 201, 409, 201, 201, 409, 409]
    serial = Service(str(tmp_path / "serial.jsonl"))
    random_quarter(serial, random.Random(5), 60)
    monkeypatch.setattr(handlers, "plan", real_plan)
    everything = [first] + waiting
    for index in ran:
        caller, where, body = everything[index]
        answer = serial.handle(Request("POST", where, "", {
            "authorization": "Bearer " + TOKENS[caller], "idempotency-key": f"k{index}"},
            json.dumps(body).encode()))
        assert (answer.status, answer.body) == answers[index], index
    assert path.read_text().splitlines()[-7:] == \
        (tmp_path / "serial.jsonl").read_text().splitlines()[-7:]
    restarted = Service(str(path))
    assert restarted._state.plans == serial._state.plans  # pylint: disable=protected-access
