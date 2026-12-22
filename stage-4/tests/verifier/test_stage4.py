"""Stage 4, one rule at a time with numbers worked out by hand from the specification
(not from my model): amendments, withdrawals, flags with `since`, late scans, `known`,
acceptances, the check order, retries and restarts."""
import json
import os

import pytest

from v_client import FEED, OPS, SCANNER, Container


def start(api, deployments=None):
    api.reset(deployments=deployments or [("d1", "t1", 3, list(range(7))),
                                          ("d2", "t2", 2, list(range(7)))])
    for v in ("1.0.0", "2.0.0", "3.0.0"):
        assert api.release("p", v, 0).status == 201


def ok(reply, status=200):
    assert reply.status == status, reply
    return reply.body


def refused(reply, status, code):
    assert (reply.status, reply.code) == (status, code), reply


def exposure(api, deployment="d1", advisory="A1", **q):
    rows = [e for e in api.exposures(**q) if e["deployment_id"] == deployment
            and e["advisory_id"] == advisory]
    assert len(rows) <= 1
    return rows[0] if rows else None


# -- amendments and withdrawals ----------------------------------------------------------

def test_an_amendment_changes_what_is_exposed_and_when_it_is_due(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 5))
    assert exposure(api)["opened_day"] == 5 and exposure(api)["fix_by"] == 35
    # a severity of 95 makes it due 7 days after it opened, from the day of the amendment
    body = ok(api.amend("A1", 10, severity=95))
    assert body["advisory"]["severity"] == 95 and body["advisory"]["amended_day"] == 10
    assert body["advisory"]["ranges"] == [{"introduced": None, "fixed": "2.0.0"}]
    assert body["advisory"]["withdrawn_day"] is None
    assert exposure(api)["fix_by"] == 12 and exposure(api)["overdue"] is False
    assert exposure(api, as_of=9)["fix_by"] == 35                  # before it: the old value
    assert exposure(api, as_of=10)["fix_by"] == 12
    ok(api.scan("d2", {"p": "1.0.0"}, 13))
    assert exposure(api)["overdue"] is True and exposure(api, as_of=12)["overdue"] is False
    assert api.summary()["risk"] == 3 * 95 * 5 + 2 * 95
    assert ok(api.get("/advisories/A1"))["advisory"]["severity"] == 95


def test_a_widening_opens_on_the_day_of_the_amendment_and_narrowing_closes(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 50, 100, 1), 201)
    ok(api.scan("d1", {"p": "2.0.0"}, 2))
    assert exposure(api) is None
    ok(api.amend("A1", 7, ranges=[(None, "3.0.0")]))
    assert exposure(api)["opened_day"] == 7 and exposure(api)["fix_by"] == 97
    ok(api.amend("A1", 8, ranges=[(None, "2.0.0")]))                # narrowed: closes
    assert exposure(api) is None
    ok(api.amend("A1", 9, ranges=[(None, "3.0.0")]))                # holds again: a new exposure
    assert exposure(api)["opened_day"] == 9
    assert exposure(api, as_of=7)["opened_day"] == 7 and exposure(api, as_of=8) is None
    body = ok(api.amend("A1", 9, severity=50))                      # nothing changes: still 200
    assert body["advisory"]["amended_day"] == 9


def test_an_amendment_takes_both_fields_and_keeps_the_other_one(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 50, 100, 1), 201)
    both = ok(api.amend("A1", 2, ranges=[("1.0.0", "3.0.0")], severity=10))["advisory"]
    assert both["ranges"] == [{"introduced": "1.0.0", "fixed": "3.0.0"}] and both["severity"] == 10
    only = ok(api.amend("A1", 3, severity=20))["advisory"]
    assert only["ranges"] == both["ranges"] and only["severity"] == 20
    assert only["amended_day"] == 3 and only["published_day"] == 1


def test_a_withdrawal_removes_exposures_and_nothing_can_follow(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 2))
    assert ok(api.get("/advisories/A1"))["advisory"]["withdrawn_day"] is None
    body = ok(api.withdraw("A1", 6))["advisory"]
    assert body["withdrawn_day"] == 6 and body["amended_day"] is None
    assert api.exposures() == [] and api.summary()["open_exposures"] == 0
    assert exposure(api, as_of=5)["opened_day"] == 2 and api.exposures(as_of=6) == []
    refused(api.withdraw("A1", 7), 409, "withdrawn")
    refused(api.amend("A1", 7, severity=1), 409, "withdrawn")
    refused(api.exploited("A1", 7), 409, "withdrawn")
    refused(api.exploited("A1", 7, since=3), 409, "withdrawn")
    # a scan after it changes nothing about the advisory
    ok(api.scan("d1", {"p": "1.0.0"}, 8))
    assert api.exposures() == []
    assert ok(api.get("/advisories/A1"))["advisory"]["withdrawn_day"] == 6


def test_the_advisory_record_always_has_the_new_fields(api):
    start(api)
    created = ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)["advisory"]
    assert created["amended_day"] is None and created["withdrawn_day"] is None
    assert ok(api.exploited("A1", 2))["advisory"]["amended_day"] is None
    got = ok(api.get("/advisories/A1"))["advisory"]
    assert (got["amended_day"], got["withdrawn_day"]) == (None, None)
    ok(api.advisory("A2", "p", [(None, "3.0.0")], 10, 5, 2), 201)
    ok(api.amend("A2", 3, severity=11))
    ok(api.withdraw("A2", 4))
    got = ok(api.get("/advisories/A2"))["advisory"]
    assert (got["severity"], got["amended_day"], got["withdrawn_day"]) == (11, 3, 4)


BAD_AMENDMENTS = [
    {}, {"day": 3}, {"day": 3, "ranges": None}, {"day": 3, "severity": None},
    {"day": 3, "ranges": []}, {"day": 3, "ranges": [{"introduced": None, "fixed": "2.0.0"}] * 11},
    {"day": 3, "ranges": [{"introduced": "2.0.0", "fixed": "1.0.0"}]},
    {"day": 3, "ranges": [{"introduced": "1.0.0", "fixed": "1.0.0"}]},
    {"day": 3, "ranges": [{"introduced": "x", "fixed": None}]},
    {"day": 3, "ranges": [{"introduced": None}]},
    {"day": 3, "ranges": [{"introduced": None, "fixed": None, "x": 1}]},
    {"day": 3, "ranges": "x"}, {"day": 3, "severity": -1}, {"day": 3, "severity": 101},
    {"day": 3, "severity": 5.5}, {"day": 3, "severity": True}, {"day": 3, "severity": "5"},
    {"day": 3, "severity": 5, "likelihood": 5}, {"day": 3, "severity": 5, "x": 1},
    {"day": -1, "severity": 5}, {"day": "3", "severity": 5}, {"day": True, "severity": 5},
    {"day": None, "severity": 5}, {"day": 3.0, "severity": 5}, {"severity": 5}, [], "x", None,
]


@pytest.mark.parametrize("body", BAD_AMENDMENTS, ids=range(len(BAD_AMENDMENTS)))
def test_bad_amendments_are_refused_and_change_nothing(api, body):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)
    before = api.get("/advisories/A1").raw
    refused(api.post("/advisories/A1/amendments", body, token=FEED), 422, "validation_failed")
    assert api.get("/advisories/A1").raw == before
    ok(api.amend("A1", 1, severity=75))                              # and the day is still open


BAD_WITHDRAWALS = [{}, {"day": 3, "severity": 1}, {"day": 3, "x": 1}, {"day": -1}, {"day": "3"},
                   {"day": None}, {"day": True}, {"day": 3.5}, [], "x", None]


@pytest.mark.parametrize("body", BAD_WITHDRAWALS, ids=range(len(BAD_WITHDRAWALS)))
def test_bad_withdrawals(api, body):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)
    refused(api.post("/advisories/A1/withdrawal", body, token=FEED), 422, "validation_failed")
    assert ok(api.get("/advisories/A1"))["advisory"]["withdrawn_day"] is None


def test_the_check_order_of_the_new_requests(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 5), 201)
    paths = [("/advisories/A1/amendments", {"day": 6, "severity": 1}),
             ("/advisories/A1/withdrawal", {"day": 6}),
             ("/advisories/A1/exploited", {"day": 6, "since": 5})]
    ghosts = ["/advisories/ghost/amendments", "/advisories/ghost/withdrawal",
              "/advisories/ghost/exploited"]
    for (path, body), ghost in zip(paths, ghosts):
        refused(api.post(path, body, token=None, key="k"), 401, "unauthenticated")
        refused(api.post(path, body, token="nope", key="k"), 401, "unauthenticated")
        for wrong in (SCANNER, OPS, "tok-t1"):
            refused(api.post(path, body, token=wrong, key="k"), 403, "forbidden")
            refused(api.post(ghost, {}, token=wrong, key="k"), 403, "forbidden")     # caller first
        refused(api.post(ghost, {}, token=FEED, key="k"), 404, "not_found")           # path, then body
        refused(api.post(ghost, body, token=FEED, key="k"), 404, "not_found")
        refused(api.post(path, {"day": "x"}, token=FEED, key="k"), 422, "validation_failed")
        refused(api.call("POST", path, body, token=FEED), 422, "validation_failed")   # no key
    # key first, then stale: a replayed answer is returned though its day is now behind
    first = api.amend("A1", 6, severity=1, key="same")
    ok(first)
    ok(api.exploited("A1", 20))
    again = api.amend("A1", 6, severity=1, key="same")
    assert (again.status, again.raw) == (first.status, first.raw)
    refused(api.amend("A1", 6, severity=2, key="same"), 409, "idempotency_key_reuse")
    refused(api.withdraw("A1", 6, key="same"), 409, "idempotency_key_reuse")
    # stale before state
    ok(api.withdraw("A1", 21))
    refused(api.amend("A1", 20, severity=2), 409, "stale_time")
    refused(api.withdraw("A1", 20), 409, "stale_time")
    refused(api.exploited("A1", 20), 409, "stale_time")
    refused(api.amend("A1", 21, severity=2), 409, "withdrawn")


def test_the_state_refusals_come_in_the_order_withdrawn_exploited_publication(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 5), 201)
    refused(api.exploited("A1", 6, since=4), 409, "before_publication")
    ok(api.exploited("A1", 6, since=5))
    refused(api.exploited("A1", 7, since=4), 409, "already_exploited")      # before the publication
    refused(api.exploited("A1", 7), 409, "already_exploited")
    ok(api.withdraw("A1", 8))
    refused(api.exploited("A1", 9, since=4), 409, "withdrawn")


def test_replays_survive_a_restart(box):
    api = box.api
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 5), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 6))
    answers = {
        "amend": api.amend("A1", 7, severity=95, key="k1"),
        "since": api.exploited("A1", 8, since=7, key="k2"),
        "accept": api.accept("d1", "A1", 40, 9, key="k3"),
        "ghost": api.accept("d1", "ghost", 40, 9, key="k4"),
        "withdraw": api.withdraw("A1", 10, key="k5"),
    }
    assert [r.status for r in answers.values()] == [200, 200, 201, 409, 200]
    box.restart_hard()
    again = {
        "amend": api.amend("A1", 7, severity=95, key="k1"),
        "since": api.exploited("A1", 8, since=7, key="k2"),
        "accept": api.accept("d1", "A1", 40, 9, key="k3"),
        "ghost": api.accept("d1", "ghost", 40, 9, key="k4"),
        "withdraw": api.withdraw("A1", 10, key="k5"),
    }
    for name, first in answers.items():
        assert (again[name].status, again[name].raw) == (first.status, first.raw), name
    refused(api.accept("d1", "A1", 41, 9, key="k3"), 409, "idempotency_key_reuse")


# -- flags found late ---------------------------------------------------------------------

def test_a_flag_with_since_sets_the_day_exploitation_began(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 50, 100, 3), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 4))
    assert ok(api.exploited("A1", 30, since=24))["advisory"]["exploited_day"] == 24
    assert exposure(api)["exploited"] is True
    assert exposure(api, as_of=23)["exploited"] is False       # exploited_day is 24
    assert exposure(api, as_of=24)["exploited"] is True
    assert ok(api.get("/summary?as_of=23"))["exploited_open"] == 0
    assert ok(api.get("/summary?as_of=24"))["exploited_open"] == 1


@pytest.mark.parametrize("since", [-1, 31, 3.0, "24", True, None, [], {}])
def test_a_bad_since_is_422(api, since):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 50, 100, 3), 201)
    body = {"day": 30, "since": since}
    refused(api.post("/advisories/A1/exploited", body, token=FEED), 422, "validation_failed")
    ok(api.exploited("A1", 30))                                  # still unflagged


def test_since_at_its_bounds(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 50, 100, 3), 201)
    ok(api.advisory("A2", "p", [(None, "2.0.0")], 50, 100, 3), 201)
    assert ok(api.exploited("A1", 9, since=9))["advisory"]["exploited_day"] == 9
    assert ok(api.exploited("A2", 9, since=3))["advisory"]["exploited_day"] == 3
    ok(api.advisory("A3", "p", [(None, "2.0.0")], 50, 100, 9), 201)
    refused(api.exploited("A3", 9, since=8), 409, "before_publication")


# -- late scans ---------------------------------------------------------------------------

def test_the_sample_late_scan_opens_the_exposure_on_its_own_day(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d2", {"p": "2.0.0"}, 20))                     # the highest accepted day is 20
    ok(api.scan("d1", {"p": "1.0.0"}, 6))                      # 14 lower: accepted
    row = exposure(api)
    assert row["opened_day"] == 6 and row["fix_by"] == 36 and row["version"] == "1.0.0"
    assert api.summary()["day"] == 20                         # a late scan does not raise it
    d1 = ok(api.get("/deployments/d1"))["deployment"]
    assert d1["last_scan_day"] == 6 and d1["packages"][0]["version"] == "1.0.0"
    assert exposure(api, as_of=5) is None and exposure(api, as_of=6)["opened_day"] == 6
    assert ok(api.get("/summary?as_of=5"))["open_exposures"] == 0
    assert ok(api.get("/summary?as_of=6"))["open_exposures"] == 1
    assert ok(api.get("/deployments/d1?as_of=5"))["deployment"]["packages"] == []
    assert ok(api.get("/deployments/d1?as_of=6"))["deployment"]["last_scan_day"] == 6
    refused(api.scan("d1", {"p": "1.0.0"}, 5), 409, "stale_time")      # 15 lower
    assert ok(api.get("/deployments/d1"))["deployment"]["last_scan_day"] == 6


def test_the_window_is_counted_from_the_highest_accepted_day_of_any_request(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.exploited("A1", 50))
    ok(api.scan("d1", {"p": "1.0.0"}, 36))
    refused(api.scan("d1", {"p": "2.0.0"}, 35), 409, "stale_time")
    refused(api.scan("d2", {"p": "2.0.0"}, 0), 409, "stale_time")
    refused(api.scan("ghost", {"p": "2.0.0"}, 0), 404, "not_found")
    refused(api.scan("d2", {"p": "9.9.9"}, 40), 409, "unknown_release")   # nothing changes
    assert ok(api.get("/deployments/d2"))["deployment"]["last_scan_day"] is None
    # every other request keeps the rule of §3
    for call in (lambda: api.release("q", "1.0.0", 49), lambda: api.advisory("B", "p", [(None, None)], 1, 1, 49),
                 lambda: api.amend("A1", 49, severity=1), lambda: api.plan(49, 1),
                 lambda: api.change("d1", 49, criticality=2), lambda: api.accept("d1", "A1", 60, 49)):
        refused(call(), 409, "stale_time")


def test_a_late_scan_changes_what_runs_only_until_the_later_scan(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)
    ok(api.scan("d1", {"p": "2.0.0"}, 10))
    ok(api.scan("d1", {"p": "1.0.0"}, 6))                      # earlier than the scan of day 10
    assert ok(api.get("/deployments/d1"))["deployment"]["packages"][0]["version"] == "2.0.0"
    assert ok(api.get("/deployments/d1"))["deployment"]["last_scan_day"] == 10
    # but it changed days 6 to 9: the exposure ran from day 6 and closed on day 10
    assert api.exposures() == []
    assert exposure(api, as_of=6)["opened_day"] == 6 and exposure(api, as_of=9)["opened_day"] == 6
    assert exposure(api, as_of=10) is None
    assert ok(api.get("/deployments/d1?as_of=8"))["deployment"]["packages"][0]["version"] == "1.0.0"
    assert ok(api.get("/deployments/d1?as_of=8"))["deployment"]["last_scan_day"] == 6
    assert ok(api.get("/deployments/d1?as_of=10"))["deployment"]["last_scan_day"] == 10


def test_two_scans_on_one_day_the_later_accepted_counts(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)
    ok(api.scan("d1", {"p": "2.0.0"}, 4))
    ok(api.scan("d1", {"p": "1.0.0"}, 4))
    assert exposure(api)["opened_day"] == 4
    ok(api.scan("d1", {"p": "2.0.0"}, 4))
    assert api.exposures() == []


def test_a_late_scan_after_a_real_one_takes_the_open_day_with_it(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 1), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 10))
    assert exposure(api)["opened_day"] == 10
    ok(api.scan("d1", {"p": "1.0.0"}, 3))        # the same version already on day 3
    assert exposure(api)["opened_day"] == 3 and exposure(api)["fix_by"] == 33
    assert exposure(api, as_of=3)["opened_day"] == 3


# -- known --------------------------------------------------------------------------------

def test_known_leaves_out_what_arrived_after_a_later_day(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d2", {"p": "2.0.0"}, 20))                     # first request of day 20
    ok(api.scan("d1", {"p": "1.0.0"}, 6))                      # received afterwards
    assert exposure(api, as_of=6)["opened_day"] == 6
    assert exposure(api, as_of=6, known=20)["opened_day"] == 6
    assert exposure(api, as_of=6, known=19) is None             # not yet known at the end of 19
    assert exposure(api, as_of=6, known=6) is None
    assert ok(api.get("/summary?as_of=6&known=19"))["open_exposures"] == 0
    assert ok(api.get("/summary?as_of=6&known=20"))["open_exposures"] == 1
    assert ok(api.get("/summary?as_of=6&known=20"))["day"] == 6
    # known may be the highest accepted day, and anything above it is refused
    assert ok(api.get("/summary?as_of=20&known=20"))["day"] == 20
    refused(api.get("/summary?as_of=6&known=21"), 422, "validation_failed")
    refused(api.get("/exposures?as_of=6&known=21"), 422, "validation_failed")


def test_known_stops_at_the_first_request_of_a_later_day_whatever_its_kind(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 5))
    ok(api.plan(12, 1), 201)                                   # a plan is a request too
    ok(api.scan("d2", {"p": "1.0.0"}, 6))                      # late, after the plan of day 12
    assert exposure(api, "d2", as_of=6) is not None
    assert exposure(api, "d2", as_of=6, known=11) is None      # the plan of day 12 came first
    assert exposure(api, "d2", as_of=6, known=12) is not None
    ok(api.exploited("A1", 15, since=14))
    ok(api.scan("d2", {"p": "2.0.0"}, 13))                     # late again
    assert exposure(api, "d2", as_of=13, known=15) is None
    assert exposure(api, "d2", as_of=13, known=14) is not None  # the day-15 flag came after it
    assert exposure(api, "d1", as_of=14, known=14)["exploited"] is False  # flag not yet received
    assert exposure(api, "d1", as_of=14)["exploited"] is True
    assert exposure(api, "d1", as_of=14, known=15)["exploited"] is True


@pytest.mark.parametrize("query", ["known=3", "known=", "as_of=3&known=", "as_of=3&known=x",
                                   "as_of=3&known=-1", "as_of=3&known=2", "as_of=3&known=1.0",
                                   "as_of=3&known=%EF%BC%91", "as_of=3&known=+3",
                                   "as_of=3&known=999999999999999999999"])
def test_bad_known_is_422(api, query):
    start(api)
    ok(api.scan("d1", {"p": "1.0.0"}, 5))
    for path in ("/summary", "/exposures"):
        refused(api.get(f"{path}?{query}"), 422, "validation_failed")


def test_known_is_checked_after_as_of_and_after_the_paths(api):
    start(api)
    ok(api.scan("d1", {"p": "1.0.0"}, 5))
    refused(api.get("/summary?as_of=x&known=y"), 422, "validation_failed")
    refused(api.get("/exposures?deployment_id=ghost&as_of=3&known=999"), 404, "not_found")
    refused(api.get("/exposures?as_of=3&known=4&limit=0"), 422, "validation_failed")


def test_known_survives_restart_export_and_import(box):
    api = box.api
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d2", {"p": "2.0.0"}, 20))
    ok(api.scan("d1", {"p": "1.0.0"}, 6))
    ok(api.amend("A1", 21, severity=95))
    ok(api.scan("d2", {"p": "1.0.0"}, 9))

    def snapshot():
        out = {}
        for as_of, known in ((6, 19), (6, 20), (9, 20), (9, 21), (21, 21), (20, 20)):
            out[(as_of, known)] = (api.get(f"/exposures?as_of={as_of}&known={known}").raw,
                                   api.get(f"/summary?as_of={as_of}&known={known}").raw)
        out["now"] = (api.get("/exposures").raw, api.get("/summary").raw)
        return out

    seen = snapshot()
    assert seen[(6, 19)][1] != seen[(6, 20)][1]
    box.restart_hard()
    assert snapshot() == seen
    document = api.export()
    api.reset()
    assert api.importing(document).status == 204
    assert snapshot() == seen
    box.restart_hard()
    assert snapshot() == seen


def test_known_with_huge_and_sparse_days(api):
    start(api)
    big = 10 ** 15
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, big))
    ok(api.scan("d2", {"p": "1.0.0"}, big - 14))
    refused(api.scan("d2", {"p": "1.0.0"}, big - 15), 409, "stale_time")
    assert exposure(api, "d2", as_of=big - 14)["opened_day"] == big - 14
    assert exposure(api, "d2", as_of=big - 14, known=big - 1) is None
    assert exposure(api, "d2", as_of=big - 14, known=big)["opened_day"] == big - 14
    assert exposure(api)["fix_by"] == big + 30


# -- accepted risk ------------------------------------------------------------------------

def exposed(api):
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 75, 100, 3), 201)
    ok(api.scan("d1", {"p": "1.0.0"}, 5))
    ok(api.scan("d2", {"p": "1.0.0"}, 5))


def test_an_accepted_exposure_is_not_overdue_and_weighs_nothing(api):
    exposed(api)
    body = ok(api.accept("d1", "A1", 40, 12), 201)
    assert body == {"acceptance": {"deployment_id": "d1", "advisory_id": "A1", "from": 12,
                                   "until": 40}}
    assert exposure(api)["accepted_until"] == 40
    assert exposure(api, deployment="d2")["accepted_until"] is None
    ok(api.exploited("A1", 13, since=13))
    assert api.summary()["risk"] == 2 * 75 * 10           # only d2 weighs
    ok(api.scan("d2", {"p": "1.0.0"}, 36))                # day 36: both are past fix_by 35
    assert exposure(api)["overdue"] is False and exposure(api, deployment="d2")["overdue"] is True
    summary = api.summary()
    assert (summary["open_exposures"], summary["overdue"], summary["exploited_open"]) == (2, 1, 2)
    assert summary["risk"] == 2 * 75 * 10 * 5
    ok(api.scan("d2", {"p": "1.0.0"}, 41))                # day 41: acceptance has lapsed
    assert exposure(api)["accepted_until"] is None and exposure(api)["overdue"] is True
    assert api.summary()["overdue"] == 2
    # the days read: accepted from 12 to 40, not before and not after
    assert exposure(api, as_of=11)["accepted_until"] is None
    assert exposure(api, as_of=12)["accepted_until"] == 40
    assert exposure(api, as_of=40)["accepted_until"] == 40 and exposure(api, as_of=40)["overdue"] is False
    assert exposure(api, as_of=41)["accepted_until"] is None
    assert ok(api.get("/summary?as_of=11"))["risk"] == 3 * 75 * 1 + 2 * 75
    assert ok(api.get("/summary?as_of=12"))["risk"] == 2 * 75


def test_acceptances_overlap_and_the_highest_until_counts(api):
    exposed(api)
    ok(api.accept("d1", "A1", 20, 6), 201)
    ok(api.accept("d1", "A1", 30, 7), 201)
    ok(api.accept("d1", "A1", 25, 8), 201)
    assert exposure(api)["accepted_until"] == 30
    ok(api.scan("d2", {"p": "1.0.0"}, 28))
    assert exposure(api)["accepted_until"] == 30
    assert exposure(api, as_of=6)["accepted_until"] == 20
    assert exposure(api, as_of=8)["accepted_until"] == 30
    ok(api.scan("d2", {"p": "1.0.0"}, 31))
    assert exposure(api)["accepted_until"] is None


def test_an_acceptance_is_refused_without_an_open_exposure(api):
    exposed(api)
    refused(api.accept("d1", "ghost", 40, 12), 409, "not_exposed")
    ok(api.advisory("B1", "p", [(None, "1.0.0")], 10, 10, 6), 201)       # nothing is that old
    refused(api.accept("d1", "B1", 40, 12), 409, "not_exposed")
    ok(api.scan("d1", {"p": "2.0.0"}, 13))                                # the exposure closes
    refused(api.accept("d1", "A1", 40, 14), 409, "not_exposed")
    refused(api.accept("ghost", "A1", 40, 14), 404, "not_found")
    refused(api.accept("d1", "A1", 40, 14, token="tok-t2"), 404, "not_found")      # not theirs
    ok(api.accept("d2", "A1", 40, 14, token="tok-t2"), 201)
    refused(api.accept("d2", "A1", 40, 14, token="tok-t1"), 404, "not_found")
    ok(api.accept("d2", "A1", 40, 14, token=OPS), 201)
    ok(api.withdraw("A1", 15))
    refused(api.accept("d2", "A1", 40, 16), 409, "not_exposed")


BAD_ACCEPTANCES = [
    {}, {"deployment_id": "d1", "advisory_id": "A1", "until": 40},
    {"deployment_id": "d1", "advisory_id": "A1", "day": 12},
    {"deployment_id": "d1", "until": 40, "day": 12}, {"advisory_id": "A1", "until": 40, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 11, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": -1, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": "40", "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 40.0, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": True, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": None, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": None},
    {"deployment_id": 1, "advisory_id": "A1", "until": 40, "day": 12},
    {"deployment_id": "d 1", "advisory_id": "A1", "until": 40, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A/1", "until": 40, "day": 12},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12, "x": 1},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12, "from": 12}, [], "x", None]


@pytest.mark.parametrize("body", BAD_ACCEPTANCES, ids=range(len(BAD_ACCEPTANCES)))
def test_bad_acceptances(api, body):
    exposed(api)
    refused(api.post("/acceptances", body), 422, "validation_failed")
    assert exposure(api)["accepted_until"] is None


def test_acceptance_permissions_and_order(api):
    exposed(api)
    body = {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12}
    refused(api.post("/acceptances", body, token=None, key="k"), 401, "unauthenticated")
    for wrong in (FEED, SCANNER):
        refused(api.post("/acceptances", body, token=wrong, key="k"), 403, "forbidden")
    refused(api.post("/acceptances", {}, token=FEED, key="k"), 403, "forbidden")
    refused(api.call("POST", "/acceptances", body, token=OPS), 422, "validation_failed")  # no key
    # stale before the deployment is looked up, which comes before the exposure
    ok(api.exploited("A1", 20))
    refused(api.accept("ghost", "A1", 40, 12), 409, "stale_time")
    refused(api.accept("d1", "A1", 40, 12), 409, "stale_time")
    refused(api.accept("ghost", "A1", 40, 20), 404, "not_found")
    # a refused acceptance is stored for retries, then a replay precedes stale_time
    first = api.accept("d1", "ghost", 40, 20, key="r1")
    ok(api.scan("d1", {"p": "1.0.0"}, 25))
    again = api.accept("d1", "ghost", 40, 20, key="r1")
    assert (first.status, first.raw) == (again.status, again.raw) == (409, first.raw)
    again = api.accept("d1", "A1", 41, 25, key="r1")
    refused(again, 409, "idempotency_key_reuse")


def test_acceptances_are_idempotent_and_repeat_the_first_answer(api):
    exposed(api)
    first = api.accept("d1", "A1", 40, 12, key="a")
    assert api.accept("d1", "A1", 40, 12, key="a").raw == first.raw
    assert api.accept("d1", "A1", 40, 12, key="b").status == 201      # a new key is a new one
    # a team's own key is its own: the ops caller may reuse the text
    assert api.accept("d1", "A1", 40, 12, key="a", token="tok-t1").status == 201


def test_an_acceptance_changes_nothing_that_runs_and_may_be_followed_by_an_upgrade(api):
    exposed(api)
    ok(api.accept("d1", "A1", 40, 12), 201)
    plan = ok(api.plan(12, 5), 201)["plan"]
    # rule 4 does not count the accepted exposure, but d2's is open and closable: it is planned
    assert {u["deployment_id"] for u in plan["upgrades"]} <= {"d1", "d2"}
    assert any(u["deployment_id"] == "d2" for u in plan["upgrades"])
    assert exposure(api)["version"] == "1.0.0"                       # a plan changes nothing


def test_a_plan_with_slots_left_when_only_accepted_exposures_are_open(api):
    exposed(api)
    ok(api.accept("d1", "A1", 40, 12), 201)
    ok(api.accept("d2", "A1", 40, 12), 201)
    plan = ok(api.plan(12, 5), 201)["plan"]
    assert len(plan["upgrades"]) <= 5                                # rule 4 demands nothing
    # a plan day after the acceptances lapse counts them again
    plan = ok(api.plan(41, 5), 201)["plan"]
    assert {u["deployment_id"] for u in plan["upgrades"]} == {"d1", "d2"}


def test_an_acceptance_on_the_day_it_lapses_and_the_day_before_its_start(api):
    exposed(api)
    ok(api.exploited("A1", 10))
    ok(api.accept("d1", "A1", 12, 12), 201)               # until = day: one day
    ok(api.plan(12, 5), 201)
    assert exposure(api)["accepted_until"] == 12
    ok(api.scan("d2", {"p": "1.0.0"}, 13))
    assert exposure(api)["accepted_until"] is None


# -- dashboards, tokens and the rest still answer as they did -------------------------------

def test_the_exposure_record_has_exactly_the_documented_fields(api):
    exposed(api)
    row = exposure(api)
    assert set(row) == {"deployment_id", "advisory_id", "ecosystem", "package", "version", "via",
                        "opened_day", "fix_by", "exploited", "overdue", "accepted_until"}
    adv = ok(api.get("/advisories/A1"))["advisory"]
    assert set(adv) == {"advisory_id", "ecosystem", "package", "ranges", "severity", "likelihood",
                        "published_day", "exploited_day", "amended_day", "withdrawn_day"}


def test_json_stays_json_for_the_new_paths(api):
    exposed(api)
    for path in ("/advisories/A1/amendments", "/advisories/A1/withdrawal", "/acceptances"):
        for raw in (b"{", b"", b"\xff", b"[1]", b'{"day":1}x'):
            r = api.call("POST", path, raw=raw, token=FEED if "advisories" in path else OPS,
                         key="k")
            assert r.status == 422 and r.body["error"]["code"] == "validation_failed", \
                (path, raw, r)
        r = api.call("GET", path, token=OPS)
        assert r.status in (404, 405) and r.body and "error" in r.body, (path, r)


def test_two_late_scans_the_later_one_closing_what_the_earlier_opened(api):
    """Found by the fuzz on 14802e1: both scans are behind the highest day; the one of day 7
    opens an exposure that the one of day 8 closes; /summary?as_of=8 still counted it while
    /exposures?as_of=8 did not."""
    start(api)
    ok(api.advisory("A1", "p", [(None, "2.0.0")], 70, 0, 5), 201)
    ok(api.release("q", "1.0.0", 5), 201)
    ok(api.amend("A1", 6, ranges=[(None, "1.5.0"), (None, None)]))
    ok(api.plan(9, 5), 201)                                  # the highest accepted day is 9
    ok(api.scan("d1", {"q": "1.0.0"}, 8))                    # late: nothing the advisory covers
    ok(api.scan("d1", {"p": "1.0.0"}, 7))                    # later still, dated earlier
    for as_of, rows in ((6, 0), (7, 1), (8, 0), (9, 0)):
        assert len(api.exposures(as_of=as_of)) == rows, as_of
        got = ok(api.get(f"/summary?as_of={as_of}"))
        assert got["open_exposures"] == rows, (as_of, got)
        assert got["risk"] == rows * 3 * 70, (as_of, got)
    assert api.summary()["open_exposures"] == 0
