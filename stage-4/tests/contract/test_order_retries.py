"""Spec §3, §4 (check order) and §12 (retries)."""
import pytest

from contract_api import (ADVISORY, FEED, OPS, SCANNER, T1, invalid, ok, post, refused, release,
                          reset, scan)

RELEASE = {"package": "libz", "version": "1.0.0", "day": 0}


def test_token_before_everything():
    refused(post("/deployments/zz/scans", None, raw=b"{", key=None), 401, "unauthenticated")


def test_permission_before_path_and_body():
    refused(post("/deployments/zz/scans", FEED, raw=b"{", key=None), 403, "forbidden")
    refused(post("/advisories/zz/exploited", T1, raw=b"{", key=None), 403, "forbidden")


def test_path_before_body_and_key_header():
    refused(post("/deployments/zz/scans", SCANNER, raw=b"{", key=None), 404, "not_found")
    refused(post("/advisories/zz/exploited", FEED, {}, key=None), 404, "not_found")


@pytest.mark.parametrize("key", [None, "", "k" * 201])
def test_bad_idempotency_key(key):
    invalid(post("/releases", FEED, RELEASE, key=key))


def test_longest_key_is_accepted():
    ok(post("/releases", FEED, RELEASE, key="k" * 200), 201)


def test_body_before_repeated_key():
    ok(post("/releases", FEED, RELEASE, key="k"), 201)
    invalid(post("/releases", FEED, {**RELEASE, "version": "1"}, key="k"))


def test_repeated_key_before_stale_and_state():
    ok(post("/releases", FEED, RELEASE, key="k"), 201)
    refused(post("/releases", FEED, {**RELEASE, "version": "2.0.0"}, key="k"),
            409, "idempotency_key_reuse")
    ok(release("3.0.0", day=9), 201)
    refused(post("/releases", FEED, {**RELEASE, "version": "4.0.0"}, key="k"),
            409, "idempotency_key_reuse")


def test_stale_before_state():
    ok(release("1.0.0", day=20), 201)
    refused(release("1.0.0", day=19), 409, "stale_time")
    refused(scan("d1", {"ghost": "1.0.0"}, day=5), 409, "stale_time")   # beyond the 14-day window
    refused(scan("d1", {"ghost": "1.0.0"}, day=6), 409, "unknown_release")
    refused(post("/tokens", OPS, {"team_id": "t9", "token": "x", "day": 19}), 409, "stale_time")
    refused(post("/tokens", OPS, {"role": "feed", "token": OPS, "day": 19}), 409, "stale_time")


def test_refusals_do_not_raise_the_day():
    ok(release("1.0.0"), 201)
    refused(release("1.0.0", day=50), 409, "already_released")
    refused(scan("d1", {"ghost": "1.0.0"}, day=50), 409, "unknown_release")
    invalid(post("/releases", FEED, {**RELEASE, "day": 50, "version": "x"}))
    ok(release("2.0.0"), 201)


def test_replay_returns_the_first_response_without_effect():
    first = ok(post("/releases", FEED, RELEASE, key="k"), 201)
    ok(release("2.0.0", day=9), 201)
    reordered = b'{ "day": 0, "version": "1.0.0", "package": "libz" }'
    for again in (post("/releases", FEED, RELEASE, key="k"),
                  post("/releases", FEED, raw=reordered, key="k")):
        assert (again.status, again.json()) == (first.status, first.json())


def test_replay_of_a_stored_refusal():
    body = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
    refused(post("/deployments/d1/scans", SCANNER, body, key="k"), 409, "unknown_release")
    ok(release("1.0.0"), 201)
    refused(post("/deployments/d1/scans", SCANNER, body, key="k"), 409, "unknown_release")


def test_invalid_request_does_not_take_the_key():
    invalid(post("/releases", FEED, {**RELEASE, "version": "x"}, key="k"))
    ok(post("/releases", FEED, RELEASE, key="k"), 201)


def test_same_key_on_another_path_is_reuse():
    ok(post("/deployments/d1/changes", OPS, {"day": 0, "criticality": 2}, key="k"), 200)
    refused(post("/deployments/d2/changes", OPS, {"day": 0, "criticality": 2}, key="k"),
            409, "idempotency_key_reuse")


def test_keys_belong_to_the_caller_not_the_token():
    ok(post("/releases", FEED, RELEASE, key="k"), 201)
    ok(post("/plans", OPS, {"day": 0, "slots": 0}, key="k"), 201)
    ok(post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 0}), 200)
    ok(post("/releases", "feed-2", RELEASE, key="k"), 201)
    refused(post("/releases", FEED, RELEASE, key="k"), 401, "unauthenticated")


def test_advisory_replay_keeps_the_original_body():
    first = ok(post("/advisories", FEED, ADVISORY, key="a"), 201).json()
    ok(post("/advisories/A1/exploited", FEED, {"day": 1}), 200)
    assert ok(post("/advisories", FEED, ADVISORY, key="a"), 201).json() == first


def test_reset_forgets_keys():
    ok(post("/releases", FEED, RELEASE, key="k"), 201)
    reset()
    ok(post("/releases", FEED, {**RELEASE, "version": "2.0.0"}, key="k"), 201)
