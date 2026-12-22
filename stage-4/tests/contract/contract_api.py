"""Minimal client for the stage 1 contract tests (standard library only)."""
import http.client
import itertools
import json
import os
from urllib.parse import urlsplit

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8080")

FEED, SCANNER, OPS, T1, T2 = "tok-feed", "tok-scan", "tok-ops", "tok-t1", "tok-t2"
RESET = {
    "teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 1, "windows": [1]},
    ],
    "feed_token": FEED,
    "scanner_token": SCANNER,
    "ops_token": OPS,
}
ADVISORY = {
    "advisory_id": "A1", "package": "libz",
    "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
    "severity": 75, "likelihood": 100, "day": 0,
}

_keys = itertools.count()
_AUTO = object()


class Response:
    def __init__(self, status, raw):
        self.status = status
        self.raw = raw

    def json(self):
        return json.loads(self.raw)

    def __repr__(self):
        return f"<{self.status} {self.raw[:300]!r}>"


def call(method, path, token=None, body=None, key=_AUTO, raw=None, headers=None):
    """Send one request. POSTs get a fresh Idempotency-Key unless key is given (None omits it)."""
    url = urlsplit(BASE_URL)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
    sent = dict(headers or {})
    if token is not None:
        sent.setdefault("Authorization", f"Bearer {token}")
    if key is _AUTO:
        key = f"contract-{os.getpid()}-{next(_keys)}" if method == "POST" else None
    if key is not None:
        sent["Idempotency-Key"] = key
    if raw is None and body is not None:
        raw = json.dumps(body).encode()
    try:
        conn.request(method, path, body=raw, headers=sent)
        reply = conn.getresponse()
        return Response(reply.status, reply.read())
    finally:
        conn.close()


def get(path, token=None):
    return call("GET", path, token)


def post(path, token, body=None, **kwargs):
    return call("POST", path, token, body, **kwargs)


def ok(response, status):
    assert response.status == status, f"wanted {status}, got {response!r}"
    return response


def refused(response, status, code):
    ok(response, status)
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}, body
    assert body["error"]["code"] == code, body
    assert isinstance(body["error"]["message"], str), body


def invalid(response):
    refused(response, 422, "validation_failed")


def reset(body=RESET):
    ok(call("POST", "/_test/reset", body=body, key=None), 204)


def release(version, package="libz", day=0, **kwargs):
    return post("/releases", FEED, {"package": package, "version": version, "day": day}, **kwargs)


def scan(deployment, packages, day=0, **kwargs):
    listed = [{"package": p, "version": v} for p, v in packages.items()]
    return post(f"/deployments/{deployment}/scans", SCANNER,
                {"day": day, "packages": listed}, **kwargs)


def seed():
    """libz 1.0.0 and 1.2.0, advisory A1, both deployments running 1.0.0."""
    for version in ("1.0.0", "1.2.0"):
        ok(release(version), 201)
    ok(post("/advisories", FEED, ADVISORY), 201)
    for deployment in ("d1", "d2"):
        ok(scan(deployment, {"libz": "1.0.0"}), 200)


def amend(advisory_id="A1", token=FEED, **body):
    return post(f"/advisories/{advisory_id}/amendments", token, body)


def withdraw(advisory_id="A1", day=0, token=FEED, **kwargs):
    return post(f"/advisories/{advisory_id}/withdrawal", token, {"day": day}, **kwargs)


def accept(deployment="d1", advisory="A1", until=10, day=0, token=OPS, **kwargs):
    return post("/acceptances", token, {"deployment_id": deployment, "advisory_id": advisory,
                                        "until": until, "day": day}, **kwargs)


def exposures(query="", token=OPS):
    return ok(get(f"/exposures{query}", token), 200).json()["exposures"]


def summary(query="", token=OPS):
    return ok(get(f"/summary{query}", token), 200).json()
