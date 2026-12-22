"""Spec §4-§5: health, authentication, the permission matrix, tokens."""
import pytest

from contract_api import (ADVISORY, FEED, OPS, SCANNER, T1, T2, call, get, invalid, ok, post,
                          refused, release, reset, seed)

SCAN = {"day": 0, "packages": []}
CHANGE = {"day": 0, "criticality": 2}
TOKEN = {"team_id": "t1", "token": "new", "day": 0}
RELEASE = {"package": "libz", "version": "9.0.0", "day": 0}

# method, path, body, callers allowed
ENDPOINTS = [
    ("POST", "/releases", RELEASE, {FEED}),
    ("POST", "/advisories", {**ADVISORY, "advisory_id": "A2"}, {FEED}),
    ("POST", "/advisories/A1/exploited", {"day": 0}, {FEED}),
    ("GET", "/advisories/A1", None, {OPS}),
    ("POST", "/deployments/d1/scans", SCAN, {SCANNER}),
    ("GET", "/deployments/d1", None, {T1, OPS}),
    ("POST", "/deployments/d1/changes", CHANGE, {OPS}),
    ("GET", "/exposures", None, {T1, T2, OPS}),
    ("POST", "/plans", {"day": 0, "slots": 1}, {OPS}),
    ("GET", "/summary", None, {OPS}),
    ("POST", "/tokens", TOKEN, {OPS}),
]
IDS = [f"{m} {p}" for m, p, _, _ in ENDPOINTS]


def test_health_needs_no_token():
    ok(get("/health"), 200)


@pytest.mark.parametrize("method,path,body,allowed", ENDPOINTS, ids=IDS)
def test_missing_or_unknown_token_is_401(method, path, body, allowed):
    refused(call(method, path, None, body), 401, "unauthenticated")
    refused(call(method, path, "nobody", body), 401, "unauthenticated")
    refused(call(method, path, None, body, headers={"Authorization": OPS}), 401,
            "unauthenticated")


@pytest.mark.parametrize("method,path,body,allowed", ENDPOINTS, ids=IDS)
def test_permission_matrix(method, path, body, allowed):
    seed()
    for token in (FEED, SCANNER, T1, T2, OPS):  # ops last: it rotates t1's token
        response = call(method, path, token, body)
        if token in allowed:
            assert response.status in (200, 201, 409), (token, response)
        elif path == "/deployments/d1" and token == T2:
            refused(response, 404, "not_found")
        else:
            refused(response, 403, "forbidden")


def test_team_sees_only_its_own_exposures():
    seed()
    mine = ok(get("/exposures", T1), 200).json()["exposures"]
    assert [e["deployment_id"] for e in mine] == ["d1"]
    assert len(ok(get("/exposures", OPS), 200).json()["exposures"]) == 2
    refused(get("/exposures?deployment_id=d2", T1), 404, "not_found")


@pytest.mark.parametrize("path", ["/nope", "/releases/x", "/deployments", "/"])
def test_unknown_route_is_404(path):
    refused(get(path, OPS), 404, "not_found")


@pytest.mark.parametrize("who,old,path,body", [
    ({"role": "feed"}, FEED, "/releases", RELEASE),
    ({"role": "scanner"}, SCANNER, "/deployments/d1/scans", SCAN),
])
def test_new_role_token_replaces_the_old(who, old, path, body):
    echo = ok(post("/tokens", OPS, {**who, "token": "fresh", "day": 4}), 200).json()
    assert echo == {"token": {**who, "day": 4}}
    refused(post(path, old, {**body, "day": 4}), 401, "unauthenticated")
    assert post(path, "fresh", {**body, "day": 4}).status in (200, 201)


def test_new_team_token_and_history():
    echo = ok(post("/tokens", OPS, {"team_id": "t1", "token": "t1-b", "day": 0}), 200).json()
    assert echo == {"token": {"team_id": "t1", "day": 0}}
    refused(get("/deployments/d1", T1), 401, "unauthenticated")
    ok(get("/deployments/d1", "t1-b"), 200)
    for taken in (T1, "t1-b", T2, OPS, FEED, SCANNER):
        refused(post("/tokens", OPS, {"team_id": "t2", "token": taken, "day": 0}),
                409, "token_taken")


@pytest.mark.parametrize("body", [
    {"token": "x", "day": 0},
    {"role": "feed", "team_id": "t1", "token": "x", "day": 0},
    {"role": "ops", "token": "x", "day": 0},
    {"role": "team", "token": "x", "day": 0},
    {"role": None, "token": "x", "day": 0},
    {"team_id": 1, "token": "x", "day": 0},
    {"role": "feed", "token": "", "day": 0},
    {"role": "feed", "token": 5, "day": 0},
    {"role": "feed", "day": 0},
    {"role": "feed", "token": "x"},
    {"role": "feed", "token": "x", "day": 0, "extra": 1},
])
def test_token_body_validation(body):
    invalid(post("/tokens", OPS, body))


def test_token_unknown_team():
    refused(post("/tokens", OPS, {"team_id": "t9", "token": "x", "day": 0}), 404, "not_found")


def test_reset_forgets_new_tokens_and_history():
    ok(post("/tokens", OPS, {"role": "feed", "token": "fresh", "day": 0}), 200)
    reset()
    ok(release("1.0.0"), 201)
    ok(post("/tokens", OPS, {"role": "feed", "token": "fresh", "day": 0}), 200)
