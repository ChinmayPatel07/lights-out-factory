"""Stage 4 requests: validation, check order (§4, D-24, D-25), idempotency (§12, D-26) and the
window of late scans (D-28)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# pylint: disable=wrong-import-position
from exposure.service import Request, Service

TOKENS = {"feed": "feed-tok", "scanner": "scan-tok", "ops": "ops-tok", "t1": "t1-tok",
          "t2": "t2-tok"}


def post(service, caller, path, body, key="k"):
    headers = {"authorization": "Bearer " + TOKENS[caller]}
    if key is not None:
        headers["idempotency-key"] = key
    answer = service.handle(Request("POST", path, "", headers, json.dumps(body).encode()))
    return answer.status, json.loads(answer.body) if answer.body else None


def get(service, path, query=""):
    answer = service.handle(Request("GET", path, query, {"authorization": "Bearer ops-tok"}, b""))
    return answer.status, json.loads(answer.body)


def code(answer):
    status, body = answer
    return status, body["error"]["code"] if status >= 400 else None


@pytest.fixture(name="service")
def fixture_service(tmp_path):
    """d1 (team t1) runs libz 1.0.0 from day 0, exposed to A1; d2 belongs to team t2."""
    service = Service(str(tmp_path / "journal.jsonl"))
    service.handle(Request("POST", "/_test/reset", "", {}, json.dumps({
        "teams": [{"team_id": "t1", "token": "t1-tok"}, {"team_id": "t2", "token": "t2-tok"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 2,
                         "windows": [0]},
                        {"deployment_id": "d2", "team_id": "t2", "criticality": 2,
                         "windows": [0]}],
        "feed_token": "feed-tok", "scanner_token": "scan-tok", "ops_token": "ops-tok"}).encode()))
    for version in ("1.0.0", "1.1.0"):
        post(service, "feed", "/releases", {"package": "libz", "version": version, "day": 0},
             "r" + version)
    post(service, "feed", "/advisories", {
        "advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}],
        "severity": 50, "likelihood": 1, "day": 2}, "a1")
    post(service, "scanner", "/deployments/d1/scans",
         {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}, "s1")
    return service


@pytest.mark.parametrize("body", [
    {"day": 3}, {"day": 3, "severity": None}, {"day": 3, "ranges": None},
    {"day": 3, "ranges": []}, {"day": 3, "ranges": [{"introduced": "x", "fixed": None}]},
    {"day": 3, "ranges": [{"introduced": "1.1.0", "fixed": "1.0.0"}]},
    {"day": 3, "severity": 101}, {"day": 3, "severity": True}, {"day": 3, "severity": 5, "x": 1},
    {"severity": 5}, {"day": -1, "severity": 5}])
def test_amendment_bodies_that_are_refused(service, body):
    assert code(post(service, "feed", "/advisories/A1/amendments", body)) == \
        (422, "validation_failed")


def test_amendment_check_order_and_answer(service):
    assert code(post(service, "feed", "/advisories/NOPE/amendments", {"day": 3})) == \
        (404, "not_found")
    assert code(post(service, "scanner", "/advisories/A1/amendments", {"day": 3,
                                                                       "severity": 5})) == \
        (403, "forbidden")
    assert code(post(service, "feed", "/advisories/A1/amendments", {"day": 3, "severity": 5},
                     None)) == (422, "validation_failed")
    assert code(post(service, "feed", "/advisories/A1/amendments", {"day": 1, "severity": 5})) \
        == (409, "stale_time")
    status, body = post(service, "feed", "/advisories/A1/amendments", {"day": 3, "severity": 90},
                        "m1")
    assert status == 200
    assert body["advisory"] == {
        "advisory_id": "A1", "ecosystem": "plain", "package": "libz",
        "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 90, "likelihood": 1,
        "published_day": 2, "exploited_day": None, "amended_day": 3, "withdrawn_day": None}
    assert post(Service(service._journal.path), "feed", "/advisories/A1/amendments",  # pylint: disable=protected-access
                {"day": 3, "severity": 90}, "m1") == (status, body)
    unchanged = post(service, "feed", "/advisories/A1/amendments", {"day": 4, "severity": 90},
                     "m2")
    assert unchanged[1]["advisory"]["amended_day"] == 4  # D-26
    assert get(service, "/exposures")[1]["exposures"][0]["fix_by"] == 9  # opened on day 2


def test_withdrawal_refuses_later_changes_in_state_order(service):
    assert code(post(service, "feed", "/advisories/A1/withdrawal", {"day": 3, "x": 1})) == \
        (422, "validation_failed")
    assert code(post(service, "feed", "/advisories/A1/exploited", {"day": 3}, "x1")) == \
        (200, None)
    status, body = post(service, "feed", "/advisories/A1/withdrawal", {"day": 4}, "w1")
    assert (status, body["advisory"]["withdrawn_day"]) == (200, 4)
    assert get(service, "/exposures")[1]["exposures"] == []
    assert len(get(service, "/exposures", "as_of=3")[1]["exposures"]) == 1
    for path, body in [("withdrawal", {"day": 5}), ("amendments", {"day": 5, "severity": 1}),
                       ("exploited", {"day": 5, "since": 0})]:  # withdrawn comes first (D-25)
        assert code(post(service, "feed", f"/advisories/A1/{path}", body, path)) == \
            (409, "withdrawn")


def test_a_flag_since_a_day(service):
    for body in [{"day": 3, "since": 4}, {"day": 3, "since": -1}, {"day": 3, "since": "1"},
                 {"day": 3, "since": None}]:
        assert code(post(service, "feed", "/advisories/A1/exploited", body)) == \
            (422, "validation_failed")
    assert code(post(service, "feed", "/advisories/A1/exploited", {"day": 3, "since": 1})) == \
        (409, "before_publication")
    status, body = post(service, "feed", "/advisories/A1/exploited", {"day": 5, "since": 2}, "x")
    assert (status, body["advisory"]["exploited_day"]) == (200, 2)
    # already_exploited comes before before_publication (D-25)
    assert code(post(service, "feed", "/advisories/A1/exploited", {"day": 5, "since": 1},
                     "y")) == (409, "already_exploited")
    assert [get(service, "/summary", f"as_of={d}")[1]["exploited_open"] for d in (1, 2, 4)] \
        == [0, 1, 1]
    assert get(service, "/summary", "as_of=4&known=4")[1]["exploited_open"] == 0


def test_late_scans_reach_back_fourteen_days(service):
    post(service, "feed", "/releases", {"package": "q", "version": "1.0.0", "day": 20}, "q")
    scan = {"packages": [{"package": "libz", "version": "1.0.0"}]}
    assert code(post(service, "scanner", "/deployments/d2/scans", {"day": 5, **scan},
                     "late15")) == (409, "stale_time")
    assert code(post(service, "scanner", "/deployments/d2/scans", {"day": 6, **scan},
                     "late14")) == (200, None)
    assert get(service, "/summary")[1]["day"] == 20  # a late scan does not raise the day
    assert code(post(service, "feed", "/releases", {"package": "q", "version": "1.1.0",
                                                    "day": 19}, "q2")) == (409, "stale_time")
    exposure = get(service, "/exposures", "deployment_id=d2")[1]["exposures"][0]
    assert (exposure["opened_day"], exposure["fix_by"]) == (6, 96)
    # A scan before the later one runs only until it.
    post(service, "scanner", "/deployments/d2/scans", {"day": 10, "packages": []}, "s10")
    post(service, "scanner", "/deployments/d2/scans", {"day": 8, **scan}, "s8")
    assert get(service, "/deployments/d2")[1]["deployment"]["packages"] == []
    assert get(service, "/deployments/d2")[1]["deployment"]["last_scan_day"] == 10
    assert [len(get(service, "/exposures", f"as_of={d}&deployment_id=d2")[1]["exposures"])
            for d in (5, 7, 9, 10)] == [0, 1, 1, 0]


def test_acceptances(service):
    body = {"deployment_id": "d1", "advisory_id": "A1", "until": 9, "day": 3}
    post(service, "feed", "/advisories/A1/amendments", {"day": 3, "severity": 95}, "m")  # fix 9
    for wrong in [{**body, "until": 2}, {**body, "until": None}, {**body, "extra": 1},
                  {k: body[k] for k in ("deployment_id", "advisory_id", "day")}]:
        assert code(post(service, "ops", "/acceptances", wrong)) == (422, "validation_failed")
    assert code(post(service, "scanner", "/acceptances", body)) == (403, "forbidden")
    assert code(post(service, "t2", "/acceptances", body, "t2")) == (404, "not_found")
    assert code(post(service, "t2", "/acceptances", body, "t2")) == (404, "not_found")  # stored
    assert code(post(service, "ops", "/acceptances", {**body, "deployment_id": "zz"}, "u")) \
        == (404, "not_found")
    assert code(post(service, "ops", "/acceptances", {**body, "day": 1}, "st")) == \
        (409, "stale_time")
    assert code(post(service, "ops", "/acceptances", {**body, "advisory_id": "B9"}, "b9")) == \
        (409, "not_exposed")
    status, accepted = post(service, "t1", "/acceptances", body, "ok")
    assert (status, accepted) == (201, {"acceptance": {
        "deployment_id": "d1", "advisory_id": "A1", "from": 3, "until": 9}})
    assert post(service, "t1", "/acceptances", {**body, "until": 5}, "ok2")[0] == 201  # D-26
    exposure = get(service, "/exposures")[1]["exposures"][0]
    assert (exposure["accepted_until"], exposure["overdue"]) == (9, False)
    post(service, "feed", "/releases", {"package": "q", "version": "1.0.0", "day": 12}, "q")
    summaries = {d: get(service, "/summary", f"as_of={d}")[1] for d in (2, 3, 9, 10, 12)}
    assert [summaries[d]["risk"] for d in (2, 3, 9, 10)] == [100, 0, 0, 2 * 95 * 5]
    assert [summaries[d]["overdue"] for d in (3, 9, 10)] == [0, 0, 1]
    assert all(summaries[d]["open_exposures"] == 1 for d in summaries)
    assert get(service, "/exposures", "as_of=10")[1]["exposures"][0]["accepted_until"] is None


@pytest.mark.parametrize("query", ["known=3", "as_of=3&known=2", "as_of=3&known=9",
                                   "as_of=3&known=x", "as_of=3&known=-1", "as_of=3&known="])
def test_known_outside_its_days_is_refused(service, query):
    post(service, "feed", "/releases", {"package": "q", "version": "1.0.0", "day": 5}, "q")
    for path in ("/exposures", "/summary"):
        assert code(get(service, path, query)) == (422, "validation_failed"), path


def test_a_late_scan_behind_a_later_closing_scan_reopens_the_days_between(service):
    """A scan dated 21 opens d2's exposure; a scan dated 25, arrived first, closes it. The
    totals for days 21-24 count it, those for 25-29 do not (verifier's and designer's repro)."""
    post(service, "scanner", "/deployments/d2/scans",
         {"day": 3, "packages": [{"package": "libz", "version": "1.1.0"}]}, "d2-3")
    post(service, "feed", "/releases", {"package": "q", "version": "1.0.0", "day": 30}, "q")
    for day, version in ((25, "1.1.0"), (21, "1.0.0")):
        assert post(service, "scanner", "/deployments/d2/scans",
                    {"day": day, "packages": [{"package": "libz", "version": version}]},
                    f"late-{day}")[0] == 200
    risk = {}
    for day in range(18, 31):
        listed = get(service, "/exposures", f"as_of={day}")[1]["exposures"]
        summary = get(service, "/summary", f"as_of={day}")[1]
        assert summary["open_exposures"] == len(listed) == (2 if 21 <= day <= 24 else 1), day
        risk[day] = summary["risk"]
    assert risk[20] == risk[25] == risk[29] < risk[21] == risk[24]


def test_plans_leave_out_accepted_exposures_and_withdrawn_advisories(service):
    """Rule 4 skips an exposure on the days it is accepted (§ Accepted risk); a withdrawn
    advisory exposes nothing, so a plan does not read it."""
    post(service, "feed", "/advisories", {
        "advisory_id": "A2", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}],
        "severity": 10, "likelihood": 1, "day": 3}, "a2")
    post(service, "t1", "/acceptances",
         {"deployment_id": "d1", "advisory_id": "A1", "until": 6, "day": 3}, "acc")
    read = service._state.plan_input  # pylint: disable=protected-access
    assert [e.advisory_id for e in read(4, 1).exposures["d1"]] == ["A2"]
    assert [e.advisory_id for e in read(7, 1).exposures["d1"]] == ["A1", "A2"]  # expired
    assert [e.advisory_id for e in read(6, 1).exposures["d1"]] == ["A2"]
    post(service, "feed", "/advisories/A2/withdrawal", {"day": 6}, "w2")
    planned = read(6, 1)
    assert "d1" not in planned.exposures and sorted(planned.advisories) == ["A1"]
    status, body = post(service, "ops", "/plans", {"day": 6, "slots": 1}, "p6")
    assert (status, body["plan"]["upgrades"]) == (201, [])
    assert len(post(service, "ops", "/plans", {"day": 7, "slots": 1}, "p7")[1]["plan"]
               ["upgrades"]) == 1
