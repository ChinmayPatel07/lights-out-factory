"""Idempotency keys, sequential and concurrent, and other races."""
import json
from concurrent.futures import ThreadPoolExecutor

from v_client import FEED, OPS, SCANNER

RELEASE = {"package": "p", "version": "1.0.0", "day": 0}


def together(n, fn):
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(fn, range(n)))


def test_stored_refusal_is_repeated_after_the_state_allows_it(api):
    api.reset()
    first = api.scan("d1", {"p": "1.0.0"}, key="s")
    assert first.code == "unknown_release"
    api.release("p", "1.0.0")
    again = api.scan("d1", {"p": "1.0.0"}, key="s")
    assert (again.status, again.body) == (first.status, first.body)
    assert api.get("/deployments/d1").body["deployment"]["last_scan_day"] is None


def test_retry_beats_stale_time(api):
    api.reset()
    first = api.release("p", "1.0.0", 0, key="r")
    api.release("p", "1.0.1", 9)
    again = api.release("p", "1.0.0", 0, key="r")
    assert (again.status, again.body) == (first.status, first.body) and first.status == 201


def test_body_equality_ignores_layout(api):
    api.reset()
    first = api.post("/releases", RELEASE, token=FEED, key="k")
    raw = b'{ "day" : 0 , "version" : "1.0.0" , "package" : "p" }'
    again = api.call("POST", "/releases", raw=raw, token=FEED, key="k")
    assert (again.status, again.body) == (first.status, first.body), again


def test_invalid_body_is_refused_before_the_key_is_looked_at(api):
    api.reset()
    api.post("/releases", RELEASE, token=FEED, key="k")
    r = api.post("/releases", dict(RELEASE, day=False), token=FEED, key="k")
    assert (r.status, r.code) == (422, "validation_failed"), r


def test_validation_failure_does_not_take_the_key(api):
    api.reset()
    assert api.post("/releases", dict(RELEASE, day=-1), token=FEED, key="k").status == 422
    assert api.post("/releases", RELEASE, token=FEED, key="k").status == 201


def test_same_key_on_another_path_and_other_callers(api):
    api.reset()
    api.scan("d1", {}, key="k")
    body = {"day": 0, "packages": []}
    assert api.post("/deployments/d2/scans", body, token=SCANNER,
                    key="k").code == "idempotency_key_reuse"
    assert api.post("/deployments/zz/scans", body, token=SCANNER, key="k").status == 404
    assert api.post("/releases", RELEASE, token=FEED, key="k").status == 201
    assert api.plan(0, 0, key="k").status == 201


def test_key_length(api):
    api.reset()
    assert api.post("/releases", RELEASE, token=FEED, key="x" * 201).status == 422
    r = api.call("POST", "/releases", RELEASE, token=FEED)
    assert r.status == 422, r
    assert api.call("POST", "/releases", RELEASE, token=FEED, key="").status == 422
    assert api.post("/releases", RELEASE, token=FEED, key="x" * 200).status == 201


def test_keys_follow_the_caller_across_new_tokens(api):
    api.reset()
    first = api.post("/releases", RELEASE, token=FEED, key="k")
    change = {"role": "feed", "token": "feed-2", "day": 3}
    given = api.post("/tokens", change, token=OPS, key="t")
    assert given.status == 200, given
    assert api.post("/releases", RELEASE, token=FEED, key="k").status == 401
    again = api.post("/releases", RELEASE, token="feed-2", key="k")
    assert (again.status, again.body) == (201, first.body)
    repeat = api.post("/tokens", change, token=OPS, key="t")
    assert (repeat.status, repeat.body) == (200, given.body)
    for held in (FEED, "feed-2", OPS, SCANNER, "tok-t1"):
        r = api.post("/tokens", {"team_id": "t2", "token": held, "day": 3})
        assert r.code == "token_taken", (held, r)
    api.reset()
    assert api.post("/tokens", {"role": "feed", "token": "feed-2", "day": 0}).status == 200


def test_reset_forgets_keys(api):
    api.reset()
    api.post("/releases", RELEASE, token=FEED, key="k")
    api.reset()
    assert api.post("/releases", dict(RELEASE, version="2.0.0"), token=FEED,
                    key="k").status == 201


def test_fifty_identical_requests_make_one_effect(api):
    api.reset()
    api.release("p", "1.0.0")
    api.release("p", "2.0.0")
    api.advisory("A1", "p", [(None, "2.0.0")])
    api.scan("d1", {"p": "1.0.0"})
    for path, token, body, status in [
            ("/releases", FEED, {"package": "p", "version": "3.0.0", "day": 1}, 201),
            ("/plans", OPS, {"day": 1, "slots": 4}, 201),
            ("/advisories/A1/exploited", FEED, {"day": 1}, 200)]:
        replies = together(50, lambda _: api.post(path, body, token=token, key="same" + path))
        assert {r.status for r in replies} == {status}, (path, {r.status for r in replies})
        assert len({json.dumps(r.body, sort_keys=True) for r in replies}) == 1


def test_fifty_different_keys_one_winner(api):
    api.reset()
    for make, status, code in [
            (lambda i: api.release("p", "1.0.0"), 201, "already_released"),
            (lambda i: api.advisory("A1", "p", [(None, None)]), 201, "already_exists"),
            (lambda i: api.exploited("A1", 0), 200, "already_exploited"),
            (lambda i: api.plan(0, 3), 201, "already_planned"),
            (lambda i: api.post("/tokens", {"team_id": "t1", "token": "new-t1", "day": 0}),
             200, "token_taken")]:
        replies = together(50, make)
        assert sorted(r.status for r in replies) == [status] + [409] * 49, code
        assert {r.code for r in replies if r.status == 409} == {code}


def test_day_never_goes_back_under_concurrency(api):
    api.reset()
    replies = together(50, lambda i: api.release("p", f"1.0.{i}", i))
    accepted = [i for i, r in enumerate(replies) if r.status == 201]
    assert all(r.status == 201 or r.code == "stale_time" for r in replies)
    assert api.summary()["day"] == max(accepted)
    for i, r in enumerate(replies):  # exactly the accepted releases exist
        probe = api.scan("d1", {"p": f"1.0.{i}"}, 100)
        assert probe.status == (200 if i in accepted else 409), (i, probe)


def test_concurrent_scans_leave_a_consistent_state(api):
    api.reset()
    for i in range(10):
        api.release("p", f"1.0.{i}")
    api.advisory("A1", "p", [(None, "1.0.5")])
    together(50, lambda i: api.scan("d1", {"p": f"1.0.{i % 10}"}))
    running = api.get("/deployments/d1").body["deployment"]["packages"][0]["version"]
    rows = api.exposures()
    assert bool(rows) == (int(running.split(".")[2]) < 5), (running, rows)
    assert not rows or rows[0]["version"] == running
