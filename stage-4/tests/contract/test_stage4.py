"""Stage 4: amendments, withdrawals, late flags, late scans, `known` and acceptances."""
import pytest

from contract_api import (ADVISORY, FEED, OPS, SCANNER, T1, T2, accept, amend, exposures, get,
                          invalid, ok, post, refused, release, scan, reset, summary, withdraw)

RANGE = {"introduced": "1.0.0", "fixed": "1.2.0"}
WIDE = [{"introduced": "1.0.0", "fixed": "1.4.0"}]
BAD_DAYS = [-1, 1.5, "1", True, None]


def world(severity=75):
    """libz 1.0.0 to 1.4.0 released, A1 covers [1.0.0, 1.2.0), d1 runs 1.0.0, d2 runs 1.3.0."""
    for version in ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"):
        ok(release(version), 201)
    ok(post("/advisories", FEED, {**ADVISORY, "severity": severity}), 201)
    ok(scan("d1", {"libz": "1.0.0"}), 200)
    ok(scan("d2", {"libz": "1.3.0"}), 200)


def fleet(query=""):
    return {e["deployment_id"]: e for e in exposures(query)}


# ---- the advisory record ------------------------------------------------------------------

def test_advisory_record_has_amended_and_withdrawn_days():
    ok(post("/advisories", FEED, ADVISORY), 201)
    record = ok(get("/advisories/A1", OPS), 200).json()["advisory"]
    assert record["amended_day"] is None and record["withdrawn_day"] is None
    assert record["severity"] == 75 and record["ranges"] == [RANGE]


def test_amendment_answers_with_the_new_record():
    ok(post("/advisories", FEED, ADVISORY), 201)
    got = ok(amend(day=3, ranges=WIDE), 200).json()["advisory"]
    assert (got["ranges"], got["severity"], got["amended_day"], got["withdrawn_day"]) \
        == (WIDE, 75, 3, None)
    got = ok(amend(day=5, severity=10), 200).json()["advisory"]
    assert (got["ranges"], got["severity"], got["amended_day"]) == (WIDE, 10, 5)
    assert ok(get("/advisories/A1", OPS), 200).json()["advisory"] == got
    unchanged = ok(amend(day=5, severity=10), 200).json()["advisory"]   # D-26
    assert unchanged["amended_day"] == 5


@pytest.mark.parametrize("body", [
    {"day": 1}, {"day": 1, "ranges": None}, {"day": 1, "severity": None},
    {"day": 1, "ranges": []}, {"day": 1, "ranges": [RANGE] * 11},
    {"day": 1, "ranges": [{"introduced": "1.2.0", "fixed": "1.0.0"}]},
    {"day": 1, "ranges": [{"introduced": "1.0"}]}, {"day": 1, "ranges": "x"},
    *({"day": 1, "severity": s} for s in (-1, 101, 5.5, "5", True)),
    {"day": 1, "severity": 5, "likelihood": 5}, {"day": 1, "severity": 5, "advisory_id": "A1"},
    {"day": 1, "severity": 5, "withdrawn_day": 1},
    *({"day": d, "severity": 5} for d in BAD_DAYS), {"severity": 5},
])
def test_amendment_validation(body):
    ok(post("/advisories", FEED, ADVISORY), 201)
    invalid(post("/advisories/A1/amendments", FEED, body))


def test_amendment_order_of_checks():
    ok(post("/advisories", FEED, ADVISORY), 201)
    path = "/advisories/A1/amendments"
    refused(post(path, None, {"day": 1, "severity": 5}), 401, "unauthenticated")
    for token in (OPS, SCANNER, T1):
        refused(post(path, token, {"day": 1, "severity": 5}), 403, "forbidden")
    refused(post("/advisories/zz/amendments", OPS, {}), 403, "forbidden")
    refused(post("/advisories/zz/amendments", FEED, raw=b"{", key=None), 404, "not_found")
    invalid(post(path, FEED, {"day": 1, "severity": 5}, key=None))
    ok(post(path, FEED, {"day": 5, "severity": 5}, key="k"), 200)
    invalid(post(path, FEED, {"day": 5}, key="k"))                       # body before key
    refused(post(path, FEED, {"day": 5, "severity": 6}, key="k"), 409, "idempotency_key_reuse")
    assert ok(post(path, FEED, {"day": 5, "severity": 5}, key="k"), 200).json()["advisory"][
        "amended_day"] == 5
    refused(amend(day=4, severity=1), 409, "stale_time")                 # no late window here


def test_withdrawal_and_the_withdrawn_refusals():
    ok(post("/advisories", FEED, ADVISORY), 201)
    ok(post("/advisories/A1/exploited", FEED, {"day": 1}), 200)
    invalid(post("/advisories/A1/withdrawal", FEED, {"day": 2, "extra": 1}))
    invalid(post("/advisories/A1/withdrawal", FEED, {}))
    refused(withdraw(day=1, token=OPS), 403, "forbidden")
    refused(withdraw("zz"), 404, "not_found")
    got = ok(withdraw(day=2), 200).json()["advisory"]
    assert got["withdrawn_day"] == 2 and got["amended_day"] is None and got["exploited_day"] == 1
    refused(withdraw(day=3), 409, "withdrawn")
    refused(amend(day=3, severity=1), 409, "withdrawn")
    refused(post("/advisories/A1/exploited", FEED, {"day": 3}), 409, "withdrawn")  # not already_exploited
    assert ok(get("/advisories/A1", OPS), 200).json()["advisory"]["withdrawn_day"] == 2


# ---- exploits found late ------------------------------------------------------------------

@pytest.mark.parametrize("since", [-1, 11, 1.5, "3", True, None, []])
def test_bad_since(since):
    ok(post("/advisories", FEED, ADVISORY), 201)
    invalid(post("/advisories/A1/exploited", FEED, {"day": 10, "since": since}))


def test_since():
    ok(post("/advisories", FEED, {**ADVISORY, "day": 5}), 201)
    refused(post("/advisories/A1/exploited", FEED, {"day": 10, "since": 4}), 409,
            "before_publication")
    got = ok(post("/advisories/A1/exploited", FEED, {"day": 10, "since": 6}), 200).json()
    assert got["advisory"]["exploited_day"] == 6 and got["advisory"]["published_day"] == 5
    refused(post("/advisories/A1/exploited", FEED, {"day": 11, "since": 1}), 409,
            "already_exploited")                           # already_exploited wins over before_publication
    ok(post("/advisories", FEED, {**ADVISORY, "advisory_id": "A2", "day": 12}), 201)
    got = ok(post("/advisories/A2/exploited", FEED, {"day": 12, "since": 12}), 200).json()
    assert got["advisory"]["exploited_day"] == 12


def test_since_changes_the_exposure_and_the_weight():
    world()
    ok(post("/advisories/A1/exploited", FEED, {"day": 8, "since": 3}), 200)
    assert fleet("?as_of=2")["d1"]["exploited"] is False
    assert fleet("?as_of=3")["d1"]["exploited"] is True
    assert summary("?as_of=2")["risk"] == 3 * 75
    assert summary("?as_of=3")["risk"] == 3 * 75 * 10


# ---- exposures over time ------------------------------------------------------------------

def test_amendment_moves_exposures_and_deadlines():
    world(severity=75)
    ok(release("9.9.9", day=2), 201)
    ok(amend(day=5, severity=95), 200)
    assert fleet()["d1"]["fix_by"] == 7                      # severity of the day read
    assert fleet("?as_of=4")["d1"]["fix_by"] == 30           # reads before the amendment: old
    assert fleet("?as_of=5")["d1"]["fix_by"] == 7
    assert fleet()["d1"]["opened_day"] == 0
    ok(amend(day=6, ranges=WIDE), 200)
    assert sorted(fleet()) == ["d1", "d2"]
    assert fleet()["d2"]["opened_day"] == 6 and fleet()["d2"]["fix_by"] == 13
    assert sorted(fleet("?as_of=5")) == ["d1"]
    ok(amend(day=8, ranges=[{"introduced": "1.0.0", "fixed": "1.1.0"}]), 200)
    assert sorted(fleet()) == ["d1"]
    ok(amend(day=9, ranges=WIDE), 200)
    assert fleet()["d2"]["opened_day"] == 9                  # closed and holding again: new
    assert fleet()["d1"]["opened_day"] == 0                  # d1 stayed inside throughout
    assert [e for e in exposures("?as_of=8")] == [fleet("?as_of=8")["d1"]]


def test_withdrawal_closes_everything_from_its_day():
    world()
    ok(withdraw(day=4), 200)
    assert exposures() == []
    assert len(exposures("?as_of=3")) == 1 and exposures("?as_of=4") == []
    assert summary()["open_exposures"] == 0 and summary("?as_of=3")["open_exposures"] == 1


def test_late_scan_changes_the_days_it_covers():
    ok(release("1.0.0"), 201)
    ok(release("1.2.0"), 201)
    ok(post("/advisories", FEED, ADVISORY), 201)
    ok(release("2.0.0", day=20), 201)
    ok(scan("d1", {"libz": "1.0.0"}, day=6), 200)             # received on day 20
    assert fleet()["d1"]["opened_day"] == 6
    assert fleet("?as_of=5") == {} and "d1" in fleet("?as_of=6")
    assert summary()["day"] == 20                             # a late scan raises nothing
    assert ok(get("/deployments/d1", OPS), 200).json()["deployment"]["last_scan_day"] == 6
    ok(scan("d1", {"libz": "1.2.0"}, day=10), 200)            # later scan, also late
    assert exposures() == [] and len(exposures("?as_of=9")) == 1


def test_late_scan_window_is_fourteen_days():
    ok(release("1.0.0", day=30), 201)
    refused(scan("d1", {"libz": "1.0.0"}, day=15), 409, "stale_time")
    assert ok(get("/deployments/d1", OPS), 200).json()["deployment"]["last_scan_day"] is None
    ok(scan("d1", {"libz": "1.0.0"}, day=16), 200)
    refused(post("/deployments/d1/changes", OPS, {"day": 29, "criticality": 2}), 409, "stale_time")
    refused(withdraw(day=29), 404, "not_found")
    assert summary()["day"] == 30


def test_a_late_scan_after_a_later_one_leaves_the_present_alone():
    ok(release("1.0.0"), 201)
    ok(release("1.2.0"), 201)
    ok(post("/advisories", FEED, ADVISORY), 201)
    ok(scan("d1", {"libz": "1.2.0"}, day=10), 200)
    ok(scan("d1", {"libz": "1.0.0"}, day=4), 200)
    now = ok(get("/deployments/d1", OPS), 200).json()["deployment"]
    assert now["packages"][0]["version"] == "1.2.0" and now["last_scan_day"] == 10
    past = ok(get("/deployments/d1?as_of=5", OPS), 200).json()["deployment"]
    assert past["packages"][0]["version"] == "1.0.0" and past["last_scan_day"] == 4
    assert exposures() == [] and fleet("?as_of=7")["d1"]["opened_day"] == 4


# ---- reading what was known ---------------------------------------------------------------

@pytest.mark.parametrize("path", ["/exposures", "/summary"])
@pytest.mark.parametrize("query", ["known=3", "as_of=2&known=1", "as_of=2&known=21",
                                   "as_of=2&known=x", "as_of=2&known=-1", "as_of=2&known=",
                                   "as_of=2&known=%D9%A3", "as_of=2&known=" + "9" * 5000])
def test_bad_known(path, query):
    ok(release("1.0.0", day=20), 201)
    invalid(get(f"{path}?{query}", OPS))


def test_known_bounds():
    ok(release("1.0.0", day=20), 201)
    for path in ("/exposures", "/summary"):
        ok(get(f"{path}?as_of=2&known=2", OPS), 200)
        ok(get(f"{path}?as_of=2&known=20", OPS), 200)
        ok(get(f"{path}?as_of=20&known=20", OPS), 200)
    refused(get("/summary?as_of=2&known=20"), 401, "unauthenticated")
    refused(get("/summary?known=x", T1), 403, "forbidden")


def test_known_hides_what_arrived_after_the_cut():
    ok(release("1.0.0"), 201)
    ok(release("1.2.0"), 201)
    ok(post("/advisories", FEED, ADVISORY), 201)
    ok(release("2.0.0", day=10), 201)                         # the first request with day > 5
    ok(scan("d1", {"libz": "1.0.0"}, day=5), 200)             # accepted after it, dated day 5
    assert fleet("?as_of=7")["d1"]["opened_day"] == 5
    assert exposures("?as_of=7&known=7") == []
    assert len(exposures("?as_of=7&known=10")) == 1
    assert exposures("?as_of=5&known=9") == []
    assert len(exposures("?as_of=5&known=10")) == 1
    assert summary("?as_of=7&known=7") == {"day": 7, "open_exposures": 0, "overdue": 0,
                                           "exploited_open": 0, "risk": 0}
    assert summary("?as_of=7&known=10")["risk"] == 3 * 75
    assert exposures("?as_of=7&known=10&deployment_id=d1&limit=1&ecosystem=plain")[0][
        "deployment_id"] == "d1"
    assert exposures("?as_of=7&known=10", token=T1)[0]["deployment_id"] == "d1"
    assert exposures("?as_of=7&known=10", token=T2) == []


def test_known_sees_amendments_only_up_to_the_cut():
    world()
    ok(amend(day=2, severity=95), 200)                        # accepted before the cut
    ok(release("5.0.0", day=3), 201)
    ok(amend(day=9, severity=40), 200)
    assert fleet("?as_of=2&known=2")["d1"]["fix_by"] == 7
    assert fleet("?as_of=3&known=3")["d1"]["fix_by"] == 7
    assert fleet("?as_of=9&known=9")["d1"]["fix_by"] == 90
    assert fleet("?as_of=3&known=9")["d1"]["fix_by"] == 7


# ---- accepted risk ------------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    {"deployment_id": "d1", "advisory_id": "A1", "until": 4, "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 9},
    {"deployment_id": "d1", "advisory_id": "A1", "day": 5},
    {"deployment_id": "d1", "until": 9, "day": 5},
    {"advisory_id": "A1", "until": 9, "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 9, "day": 5, "from": 5},
    {"deployment_id": "d 1", "advisory_id": "A1", "until": 9, "day": 5},
    {"deployment_id": "d1", "advisory_id": 1, "until": 9, "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 9.5, "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": "9", "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": True, "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": None, "day": 5},
    {"deployment_id": "d1", "advisory_id": "A1", "until": 9, "day": -1},
])
def test_acceptance_validation(body):
    world()
    invalid(post("/acceptances", OPS, body))


def test_acceptance_callers_and_scope():
    world()
    refused(accept(token=None), 401, "unauthenticated")
    for token in (FEED, SCANNER):
        refused(accept(token=token), 403, "forbidden")
    assert ok(accept(token=T1, until=9, day=1), 201).json() == {
        "acceptance": {"deployment_id": "d1", "advisory_id": "A1", "from": 1, "until": 9}}
    refused(accept(deployment="d1", token=T2, day=1), 404, "not_found")
    refused(accept(deployment="zz", day=1), 404, "not_found")
    refused(accept(deployment="d2", day=1), 409, "not_exposed")      # d2 is outside the range
    refused(accept(advisory="nope", day=1), 409, "not_exposed")
    ok(accept(until=9, day=1), 201)                                   # D-26: another is fine


def test_acceptance_check_order():
    world()
    ok(release("9.9.9", day=10), 201)
    invalid(accept(day=12, until=3))
    refused(accept(deployment="zz", day=2), 409, "stale_time")        # stale before 404
    refused(accept(advisory="nope", day=2), 409, "stale_time")
    invalid(post("/acceptances", T1, {"deployment_id": "d1"}))
    ok(accept(until=30, day=10, key="k"), 201)
    refused(accept(until=31, day=10, key="k"), 409, "idempotency_key_reuse")
    assert ok(accept(until=30, day=10, key="k"), 201).json()["acceptance"]["until"] == 30
    refused(accept(deployment="zz", day=10, key="z"), 404, "not_found")
    refused(accept(deployment="zz", day=10, key="z"), 404, "not_found")  # stored refusal


def test_an_accepted_exposure_is_not_overdue_and_weighs_nothing():
    world(severity=95)                                         # fix_by 7
    ok(post("/advisories/A1/exploited", FEED, {"day": 0}), 200)
    ok(release("9.9.9", day=10), 201)
    before = fleet()["d1"]
    assert before["accepted_until"] is None and before["overdue"] is True
    assert summary() == {"day": 10, "open_exposures": 1, "overdue": 1, "exploited_open": 1,
                         "risk": 3 * 95 * 10 * 5}
    ok(accept(until=15, day=10), 201)
    ok(accept(until=40, day=10), 201)
    got = fleet()["d1"]
    assert (got["accepted_until"], got["overdue"], got["exploited"]) == (40, False, True)
    assert summary() == {"day": 10, "open_exposures": 1, "overdue": 0, "exploited_open": 1,
                         "risk": 0}
    assert fleet("?as_of=9")["d1"]["accepted_until"] is None
    assert fleet("?as_of=9")["d1"]["overdue"] is True
    assert summary("?as_of=9")["risk"] == 3 * 95 * 10 * 5
    ok(release("9.9.8", day=41), 201)
    after = fleet()["d1"]
    assert after["accepted_until"] is None and after["overdue"] is True
    assert fleet("?as_of=40")["d1"]["accepted_until"] == 40
    assert summary("?as_of=40")["risk"] == 0
    assert fleet("?as_of=12&known=12")["d1"]["accepted_until"] == 40


def test_acceptance_is_for_one_deployment_and_advisory():
    world()
    ok(scan("d2", {"libz": "1.0.0"}, day=1), 200)
    ok(accept(deployment="d1", until=20, day=1), 201)
    assert fleet()["d1"]["accepted_until"] == 20 and fleet()["d2"]["accepted_until"] is None


# ---- the dashboard and robustness ---------------------------------------------------------

@pytest.mark.parametrize("path,body", [
    ("/advisories/A1/amendments", b'{"day":'), ("/advisories/A1/withdrawal", b"[]"),
    ("/acceptances", b"null"), ("/acceptances", b"\xff"),
])
def test_odd_bodies(path, body):
    ok(post("/advisories", FEED, ADVISORY), 201)
    invalid(post(path, OPS if path == "/acceptances" else FEED, raw=body))


# ---- days read, with the severity, flags and late facts of that day --------------------------

def test_weights_use_the_severity_of_the_day_read():
    world(severity=75)                                       # fix_by 30, weight 3 * 75
    ok(amend(day=5, severity=95), 200)                       # fix_by 7
    ok(release("9.9.9", day=10), 201)
    assert summary("?as_of=4")["risk"] == 3 * 75
    assert summary("?as_of=5") == {"day": 5, "open_exposures": 1, "overdue": 0,
                                   "exploited_open": 0, "risk": 3 * 95}
    assert summary("?as_of=7")["overdue"] == 0 and summary("?as_of=8")["overdue"] == 1
    assert summary("?as_of=8")["risk"] == 3 * 95 * 5
    assert summary()["risk"] == 3 * 95 * 5
    ok(amend(day=11, severity=10), 200)                      # fix_by 180: no longer overdue
    assert summary() == {"day": 11, "open_exposures": 1, "overdue": 0, "exploited_open": 0,
                         "risk": 3 * 10}
    assert summary("?as_of=10")["risk"] == 3 * 95 * 5


def test_criticality_of_the_day_read():
    world(severity=75)
    ok(post("/deployments/d1/changes", OPS, {"day": 4, "criticality": 5}), 200)
    assert summary("?as_of=3")["risk"] == 3 * 75 and summary("?as_of=4")["risk"] == 5 * 75
    ok(scan("d1", {"libz": "1.0.0"}, day=2), 200)             # late scan changes nothing here
    assert summary("?as_of=3")["risk"] == 3 * 75 and summary()["risk"] == 5 * 75


def test_a_flag_dated_back_is_inside_or_outside_the_cut():
    world()
    ok(release("5.0.0", day=10), 201)
    ok(post("/advisories/A1/exploited", FEED, {"day": 12, "since": 3}), 200)
    assert fleet("?as_of=2")["d1"]["exploited"] is False
    assert fleet("?as_of=5&known=12")["d1"]["exploited"] is True
    assert fleet("?as_of=5&known=11")["d1"]["exploited"] is False   # flag (day 12) not yet known
    assert summary("?as_of=5&known=12")["risk"] == 3 * 75 * 10
    assert summary("?as_of=5&known=5")["risk"] == 3 * 75          # known 5 cuts before day 10
    assert summary("?as_of=10&known=10")["risk"] == 3 * 75        # flag (day 12) not yet known
    assert summary("?as_of=10&known=12")["exploited_open"] == 1


def test_two_scans_one_day_later_accepted_counts():
    world()
    ok(release("9.9.9", day=4), 201)
    ok(scan("d2", {"libz": "1.0.0"}, day=4), 200)
    ok(scan("d2", {"libz": "1.2.0"}, day=4), 200)
    got = ok(get("/deployments/d2?as_of=4", OPS), 200).json()["deployment"]
    assert got["packages"][0]["version"] == "1.2.0"
    assert sorted(fleet("?as_of=4")) == ["d1"]


def test_late_scan_behind_an_accepted_later_scan_keeps_every_read_consistent():
    """The reads of one day must agree whichever way they are made."""
    world()
    ok(release("9.9.9", day=12), 201)
    ok(scan("d1", {"libz": "1.2.0"}, day=9), 200)             # d1 fixed on day 9
    ok(scan("d1", {"libz": "1.0.0"}, day=5), 200)             # late, behind it: exposed 5 to 9
    ok(scan("d2", {"libz": "1.0.0"}, day=7), 200)             # d2 exposed from day 7
    for day in range(0, 13):
        listed = exposures(f"?as_of={day}")
        assert summary(f"?as_of={day}")["open_exposures"] == len(listed), day
        assert summary(f"?as_of={day}")["risk"] == sum(
            e["accepted_until"] is None and
            (3 if e["deployment_id"] == "d1" else 1) * 75 * (5 if day > e["fix_by"] else 1)
            for e in listed), day
    assert sorted(fleet("?as_of=8")) == ["d1", "d2"] and sorted(fleet("?as_of=9")) == ["d2"]
    assert sorted(fleet("?as_of=4")) == ["d1"] and fleet("?as_of=4")["d1"]["opened_day"] == 0


def test_random_late_scans_agree_with_a_hand_model():
    """Scans dated 16..30 arrive in a shuffled order after day 30; every day's reads must match
    a model that replays the scans by (day, arrival)."""
    import random
    for seed in range(25):
        rng = random.Random(seed)
        reset()
        world(severity=95)                                   # fix_by = opened_day + 7
        ok(release("9.9.9", day=30), 201)
        arrivals = [(rng.randint(16, 30), rng.choice(("1.0.0", "1.2.0")), rng.choice(("d1", "d2")))
                    for _ in range(rng.randint(2, 9))]
        for day, version, deployment in arrivals:
            ok(scan(deployment, {"libz": version}, day=day), 200)
        for deployment, crit, start in (("d1", 3, "1.0.0"), ("d2", 1, "1.3.0")):
            scans = sorted(((0, -1, start),) + tuple((d, i, v) for i, (d, v, dep)
                           in enumerate(arrivals) if dep == deployment))
            states = [(d, v == "1.0.0") for d, _, v in scans]
            for day in range(0, 31):
                known = [s for s in states if s[0] <= day]
                exposed = known[-1][1]
                listed = [e for e in exposures(f"?as_of={day}&deployment_id={deployment}")]
                assert bool(listed) == exposed, (seed, deployment, day)
                if exposed:
                    index = len(known) - 1
                    while index > 0 and known[index - 1][1]:
                        index -= 1
                    assert listed[0]["opened_day"] == known[index][0], (seed, deployment, day)
        for day in range(0, 31):
            listed = exposures(f"?as_of={day}")
            want = sum({"d1": 3, "d2": 1}[e["deployment_id"]] * 95 * (5 if day > e["fix_by"] else 1)
                       for e in listed)
            got = summary(f"?as_of={day}")
            assert (got["open_exposures"], got["risk"]) == (len(listed), want), (seed, day)


def test_a_late_scan_behind_one_that_closes_the_exposure():
    """d2 runs 1.3.0 (outside A1). A scan dated 25 reports 1.2.0, then a scan dated 21 reports
    1.0.0: exposed from day 21 until the day-25 scan, so /summary must agree with /exposures."""
    world(severity=95)
    ok(release("9.9.9", day=30), 201)
    ok(scan("d2", {"libz": "1.2.0"}, day=25), 200)
    ok(scan("d2", {"libz": "1.0.0"}, day=21), 200)
    for day in range(0, 31):
        listed = [e for e in exposures(f"?as_of={day}") if e["deployment_id"] == "d2"]
        assert bool(listed) == (21 <= day <= 24), day
    for day in range(0, 31):
        assert summary(f"?as_of={day}")["open_exposures"] == len(exposures(f"?as_of={day}")), day
