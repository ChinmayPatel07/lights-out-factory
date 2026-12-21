"""Random operation sequences compared with the reference model after every step."""
import json
import random

import pytest

from v_client import FEED, OPS, SCANNER
from v_oracle import Oracle

VERSIONS = ["0.0.0", "0.9.9", "1.0.0", "1.2.0", "1.9.0", "1.10.0", "2.0.0", "10.0.0",
            "999999999.999999999.999999999"]
PACKAGES = ["a", "a-1", "libz", "0pkg"]
DEPLOYMENTS = ["D1", "d1", "d10", "d2", "d_2", "d.3", "d:4"]
ADVISORIES = ["A1", "A10", "A2", "a1", "CVE-1", "z.9", "Z:9", "_x"]
RANK = sorted(VERSIONS, key=lambda v: tuple(map(int, v.split("."))))


def rand_ranges(rng):
    out = []
    for _ in range(rng.choice([1, 1, 1, 2, 3])):
        lo, hi = sorted(rng.sample(range(len(RANK)), 2))
        out.append((None if rng.random() < .25 else RANK[lo],
                    None if rng.random() < .25 else RANK[hi]))
    return out


def rand_op(rng, o):
    """Return (kind, args) for one state changing request."""
    day = o.day + rng.choice([0, 0, 0, 0, 1, 1, 2, 3, 5, 8, 31, 95])
    if o.day and rng.random() < .07:
        day = rng.randrange(o.day)
    kind = rng.choices(["release", "advisory", "exploited", "scan", "change", "plan"],
                       [22, 14, 6, 30, 8, 20])[0]
    if kind == "release":
        return kind, (rng.choice(PACKAGES), rng.choice(VERSIONS), day)
    if kind == "advisory":
        return kind, (rng.choice(ADVISORIES), rng.choice(PACKAGES), rand_ranges(rng),
                      rng.choice([0, 1, 39, 40, 69, 70, 89, 90, 100]),
                      rng.choice([0, 500, 1000]), day)
    if kind == "exploited":
        return kind, (rng.choice(ADVISORIES + ["nope"]), day)
    if kind == "scan":
        packages = {}
        for p in rng.sample(PACKAGES, rng.randrange(len(PACKAGES) + 1)):
            known = sorted(o.releases.get(p, ()))
            if known and rng.random() < .95:
                packages[p] = rng.choice(known)
            elif rng.random() < .3:
                packages[p] = rng.choice(VERSIONS)
        return kind, (rng.choice(DEPLOYMENTS), packages, day)
    if kind == "change":
        crit = rng.choice([None, 1, 3, 5])
        windows = rng.sample(range(7), rng.randrange(1, 8))
        if crit is not None and rng.random() < .5:
            windows = None
        return kind, (rng.choice(DEPLOYMENTS), day, crit, windows)
    return kind, (day, rng.choice([0, 1, 2, 3, 5, 50, 1000]))


def request(kind, args):
    if kind == "release":
        p, v, day = args
        return "/releases", FEED, {"package": p, "version": v, "day": day}
    if kind == "advisory":
        aid, p, ranges, sev, like, day = args
        return "/advisories", FEED, {
            "advisory_id": aid, "package": p, "severity": sev, "likelihood": like, "day": day,
            "ranges": [{"introduced": a, "fixed": b} for a, b in ranges]}
    if kind == "exploited":
        return f"/advisories/{args[0]}/exploited", FEED, {"day": args[1]}
    if kind == "scan":
        d, packages, day = args
        return f"/deployments/{d}/scans", SCANNER, {
            "day": day, "packages": [{"package": p, "version": v} for p, v in packages.items()]}
    if kind == "change":
        d, day, crit, windows = args
        body = {"day": day}
        if crit is not None:
            body["criticality"] = crit
        if windows is not None:
            body["windows"] = windows
        return f"/deployments/{d}/changes", OPS, body
    return "/plans", OPS, {"day": args[0], "slots": args[1]}


def check_state(api, o, rng):
    assert api.exposures(limit=rng.choice([1, 3, 500])) == o.exposure_list()
    assert api.summary() == o.summary()
    for team in ("t1", "t2"):
        assert api.exposures(token=f"tok-{team}") == o.exposure_list(team)
    d = rng.choice(DEPLOYMENTS)
    r = api.get(f"/deployments/{d}")
    assert r.status == 200 and r.body == {"deployment": o.deployment(d)}, (r, o.deployment(d))
    one = api.exposures(deployment_id=d)
    assert one == [e for e in o.exposure_list() if e["deployment_id"] == d]


def play(api, seed, steps, between=None):
    rng = random.Random(seed)
    fleet = [(d, "t1" if i % 2 else "t2", rng.randrange(1, 6),
              rng.sample(range(7), rng.randrange(1, 8))) for i, d in enumerate(DEPLOYMENTS)]
    api.reset(deployments=fleet)
    o = Oracle(fleet)
    history = []
    for step in range(steps):
        note = f"seed {seed} step {step}"
        if history and rng.random() < .12:  # a retry returns the first answer
            path, token, body, key, status, raw = rng.choice(history)
            r = api.post(path, body, token=token, key=key)
            assert (r.status, r.body) == (status, raw), (note, "retry", path, body, r, raw)
            other = dict(body, day=body["day"] + 1)
            r = api.post(path, other, token=token, key=key)
            assert (r.status, r.code) == (409, "idempotency_key_reuse"), (note, other, r)
        else:
            kind, args = rand_op(rng, o)
            path, token, body = request(kind, args)
            key = f"k{seed}-{step}"
            r = api.post(path, body, token=token, key=key)
            if kind == "plan":
                want = o.plan_status(args[0])
            else:
                want = getattr(o, kind)(*args)
            got = (r.status, r.code)
            assert got == want, (note, kind, args, r, want)
            if kind == "plan" and r.status == 201:
                plan = r.body["plan"]
                assert (plan["day"], plan["slots"]) == args, (note, plan)
                o.check_plan(args[0], args[1], plan["upgrades"])
            if r.status != 404:
                history.append((path, token, body, key, r.status, r.body))
        check_state(api, o, rng)
        if between:
            between(step, api)


@pytest.mark.parametrize("seed", range(12))
def test_random_history(api, seed):
    play(api, seed, 220)


def test_history_survives_export_import(api):
    """Every few steps the state is exported, replaced and imported again."""
    def roundtrip(step, api):
        if step % 15 == 14:
            document = api.export()
            api.reset()
            r = api.call("POST", "/_test/import", raw=json.dumps(document, indent=1).encode())
            assert r.status == 204, r
    play(api, 101, 200, roundtrip)


def test_history_survives_sigkill(box):
    def crash(step, _):
        if step % 25 == 24:
            box.restart_hard()
    play(box.api, 202, 200, crash)
