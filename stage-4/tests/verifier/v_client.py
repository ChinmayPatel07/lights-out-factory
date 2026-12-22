"""Small HTTP client, container control and fleet helpers for the verifier tests."""
import http.client
import itertools
import json
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid

FEED, SCANNER, OPS = "feed-tok", "scan-tok", "ops-tok"


def named(package):
    ecosystem, _, name = package.rpartition("/")
    return {"ecosystem": ecosystem, "package": name} if ecosystem else {"package": name}


def required(requires):
    return [{"package": name, "range": {"introduced": a, "fixed": b}} for name, a, b in requires]


class Reply:
    def __init__(self, status, raw, elapsed):
        self.status, self.raw, self.elapsed = status, raw, elapsed
        try:
            self.body = json.loads(raw) if raw else None
        except ValueError:
            self.body = None

    @property
    def code(self):
        return (self.body or {}).get("error", {}).get("code")

    def __repr__(self):
        return f"Reply({self.status}, {self.raw[:300]!r})"


class Api:
    def __init__(self, base):
        parts = urllib.parse.urlsplit(base)
        self.base, self.host, self.port = base, parts.hostname, parts.port
        self.local = threading.local()
        self.generation = 0

    def forget_connections(self):
        """Drop kept-alive connections, for example after the container restarted."""
        self.generation += 1

    def _connection(self, timeout):
        """One kept-alive connection per thread, so a run does not exhaust host ports."""
        held = getattr(self.local, "held", None)
        if held is None or held[0] != (self.generation, timeout):
            if held:
                held[1].close()
            held = ((self.generation, timeout),
                    http.client.HTTPConnection(self.host, self.port, timeout=timeout))
            self.local.held = held
        return held[1]

    def call(self, method, path, body=None, token=None, key=None, raw=None, timeout=30):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if key is not None:
            headers["Idempotency-Key"] = key
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn = self._connection(timeout)
        start = time.perf_counter()
        try:
            conn.request(method, path, body=data, headers=headers)
            res = conn.getresponse()
            payload = res.read()
        except (OSError, http.client.HTTPException):
            conn.close()
            raise
        elapsed = time.perf_counter() - start
        return Reply(res.status, payload, elapsed)

    def get(self, path, token=OPS, **kw):
        return self.call("GET", path, token=token, **kw)

    def post(self, path, body, token=OPS, key=None, **kw):
        return self.call("POST", path, body=body, token=token, key=key or uuid.uuid4().hex, **kw)

    # -- fleet helpers ----------------------------------------------------
    def reset(self, teams=("t1", "t2"), deployments=None):
        if deployments is None:
            deployments = [("d1", "t1", 3, [0, 1, 2, 3, 4, 5, 6]),
                           ("d2", "t2", 2, [0, 1, 2, 3, 4, 5, 6])]
        body = {
            "teams": [{"team_id": t, "token": f"tok-{t}"} for t in teams],
            "deployments": [{"deployment_id": d, "team_id": t, "criticality": c, "windows": w}
                            for d, t, c, w in deployments],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
        }
        r = self.call("POST", "/_test/reset", body)
        assert r.status == 204, r
        return body

    def release(self, package, version, day=0, requires=None, **kw):
        """`package` is "name" (ecosystem omitted) or "ecosystem/name", here and below.
        `requires` is [(package name, introduced, fixed)]."""
        body = {**named(package), "version": version, "day": day}
        if requires is not None:
            body["requires"] = required(requires)
        return self.post("/releases", body, **{"token": FEED, **kw})

    def advisory(self, advisory_id, package, ranges, severity=75, likelihood=100, day=0, **kw):
        body = {"advisory_id": advisory_id, **named(package),
                "ranges": [{"introduced": a, "fixed": b} for a, b in ranges],
                "severity": severity, "likelihood": likelihood, "day": day}
        return self.post("/advisories", body, **{"token": FEED, **kw})

    def exploited(self, advisory_id, day, since=None, **kw):
        body = {"day": day} if since is None else {"day": day, "since": since}
        return self.post(f"/advisories/{advisory_id}/exploited", body, **{"token": FEED, **kw})

    def scan(self, deployment_id, packages, day=0, **kw):
        body = {"day": day, "packages": [{**named(p), "version": v} for p, v in packages.items()]}
        return self.post(f"/deployments/{deployment_id}/scans", body, **{"token": SCANNER, **kw})

    def yank(self, package, version, day=0, **kw):
        return self.post("/yanks", {**named(package), "version": version, "day": day},
                         **{"token": FEED, **kw})

    def freeze(self, deployment_id, start, until, day=0, token=OPS, **kw):
        body = {"deployment_id": deployment_id, "from": start, "until": until, "day": day}
        return self.post("/freezes", body, token=token, **kw)

    def change(self, deployment_id, day, **fields):
        return self.post(f"/deployments/{deployment_id}/changes", {"day": day, **fields})

    def amend(self, advisory_id, day, ranges=None, severity=None, **kw):
        body = {"day": day}
        if ranges is not None:
            body["ranges"] = [{"introduced": a, "fixed": b} for a, b in ranges]
        if severity is not None:
            body["severity"] = severity
        return self.post(f"/advisories/{advisory_id}/amendments", body, **{"token": FEED, **kw})

    def withdraw(self, advisory_id, day, **kw):
        return self.post(f"/advisories/{advisory_id}/withdrawal", {"day": day},
                         **{"token": FEED, **kw})

    def accept(self, deployment_id, advisory_id, until, day, **kw):
        body = {"deployment_id": deployment_id, "advisory_id": advisory_id, "until": until,
                "day": day}
        return self.post("/acceptances", body, **{"token": OPS, **kw})

    def plan(self, day, slots, **kw):
        return self.post("/plans", {"day": day, "slots": slots}, **kw)

    def exposures(self, token=OPS, **params):
        out, after = [], None
        params.setdefault("limit", 500)
        while True:
            q = dict(params)
            if after:
                q["after"] = after
            r = self.get("/exposures?" + urllib.parse.urlencode(q), token=token)
            assert r.status == 200, r
            page = r.body["exposures"]
            out += page
            if not r.body["has_more"]:
                return out
            after = f"{page[-1]['deployment_id']}/{page[-1]['advisory_id']}"

    def summary(self):
        r = self.get("/summary")
        assert r.status == 200, r
        return r.body

    def export(self):
        r = self.get("/_test/export", token=None)
        assert r.status == 200, r
        return r.body

    def importing(self, document):
        return self.call("POST", "/_test/import", document)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def docker(*args, check=True):
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True).stdout


class Container:
    """One container of the built image, limited as the specification says."""
    _ids = itertools.count()

    def __init__(self, image):
        self.port = free_port()
        self.name = f"verifier-{uuid.uuid4().hex[:8]}-{next(self._ids)}"
        docker("run", "-d", "--name", self.name, "--cpus", "2", "--memory", "3g",
               "-e", "PORT=8123", "-p", f"127.0.0.1:{self.port}:8123", image)
        self.api = Api(f"http://127.0.0.1:{self.port}")
        self.wait()

    def wait(self, limit=60):
        start = time.time()
        while time.time() - start < limit:
            try:
                if self.api.call("GET", "/health", timeout=2).status == 200:
                    return time.time() - start
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.05)
        raise AssertionError(f"not healthy in {limit}s:\n{self.logs()}")

    def kill(self):
        docker("kill", "-s", "KILL", self.name)

    def start(self):
        docker("start", self.name)
        self.api.forget_connections()
        return self.wait()

    def restart_hard(self):
        self.kill()
        return self.start()

    def logs(self):
        r = subprocess.run(["docker", "logs", "--tail", "40", self.name],
                           capture_output=True, text=True)
        return r.stdout + r.stderr

    def remove(self):
        docker("rm", "-f", "-v", self.name, check=False)
