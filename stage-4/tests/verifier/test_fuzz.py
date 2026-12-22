"""Random operation sequences compared with the reference model after every step."""
import json
import random

import pytest

from v_client import FEED, OPS, SCANNER, named, required
from v_oracle import Oracle, key_of

# Small pools rich in equal versions written differently.
VERSIONS = {
    "plain": ["0.0.0", "1.0.0", "1.9.0", "1.10.0", "2.0.0", "999999999.999999999.999999999"],
    "wren": ["1.0.0", "1.0.0+b.1", "1.0.0-rc.1", "1.0.0-rc.1+x", "1.0.0-7", "1.0.0-alpha",
             "1.1.0", "2.0.0-0"],
    "heron": ["2.0", "2.0.0", "0!2", "2.0rc1", "2.0.post1", "2.0.dev1", "1!0.1", "10.0",
              "2.0.1a2"],
    "crane": ["1.0", "1.0-0", "0:1.0", "1.00", "1.0~rc1", "1.0-1", "1.0a", "1.0.1", "1.0+1",
              "2:0.1"],
}
PACKAGES = ["libz", "plain/libz", "wren/libz", "heron/libz", "crane/libz", "wren/q", "crane/0a",
            "heron/q-1"]
DEPLOYMENTS = ["D1", "d1", "d10", "d2", "d_2", "d.3", "d:4"]
ADVISORIES = ["A1", "A10", "A2", "a1", "CVE-1", "z.9", "Z:9", "_x", "B", "C", "D", "E"]
TEAM_OF = {d: ("t1" if i % 2 else "t2") for i, d in enumerate(DEPLOYMENTS)}


def versions(package):
    return VERSIONS[key_of(package)[0]]


def rand_ranges(rng, package):
    import v_versions as vv
    ecosystem, out = key_of(package)[0], []
    for _ in range(rng.choice([1, 1, 1, 2, 3])):
        a, b = rng.sample(versions(package), 2)
        while vv.compare(ecosystem, a, b) == 0:
            a, b = rng.sample(versions(package), 2)
        if vv.compare(ecosystem, a, b) > 0:
            a, b = b, a
        out.append((None if rng.random() < .25 else a, None if rng.random() < .25 else b))
    return out


def rand_requires(rng, package):
    """Up to three requirements on other packages of the same ecosystem: [(name, a, b)]."""
    ecosystem, name = key_of(package)
    peers = sorted({key_of(p)[1] for p in PACKAGES if key_of(p)[0] == ecosystem} - {name})
    out = []
    if peers and rng.random() < .5:
        for dep in rng.sample(peers, rng.randrange(1, len(peers) + 1)):
            (a, b), = rand_ranges(rng, f"{ecosystem}/{dep}")[:1]
            out.append((dep, a, b))
    return out


def rand_op(rng, o):
    """Return (kind, args) for one state changing request."""
    day = o.day + rng.choice([0, 0, 0, 0, 1, 1, 2, 3, 5, 8, 31, 95])
    if o.day and rng.random() < .07:
        day = rng.randrange(o.day)
    kind = rng.choices(
        ["release", "advisory", "exploited", "scan", "change", "plan", "yank", "freeze"],
        [22, 14, 6, 30, 7, 22, 7, 8])[0]
    if kind == "release":
        package = rng.choice(PACKAGES)
        return kind, (package, rng.choice(versions(package)), day, rand_requires(rng, package))
    if kind == "yank":
        package = rng.choice(PACKAGES)
        return kind, (package, rng.choice(versions(package)), day)
    if kind == "freeze":
        start = day + rng.choice([0, 0, 1, 3, 10])
        deployment = rng.choice(DEPLOYMENTS + ["ghost"])
        team = rng.choice([None, "t1", "t2", TEAM_OF.get(deployment)])
        return kind, (deployment, start, start + rng.choice([0, 0, 1, 6, 40]), day, team)
    if kind == "advisory":
        package = rng.choice(PACKAGES)
        return kind, (rng.choice(ADVISORIES), package, rand_ranges(rng, package),
                      rng.choice([0, 1, 39, 40, 69, 70, 89, 90, 100]),
                      rng.choice([0, 500, 1000]), day)
    if kind == "exploited":
        return kind, (rng.choice(ADVISORIES + ["nope"]), day)
    if kind == "scan":
        packages, keys = {}, set()
        for package in rng.sample(PACKAGES, rng.randrange(len(PACKAGES) + 1)):
            if key_of(package) in keys:
                continue
            known = o.releases.get(key_of(package), [])
            if known and rng.random() < .95:
                chosen = rng.choice(known)
                import v_versions as vv
                spellings = [v for v in versions(package)
                             if vv.compare(key_of(package)[0], v, chosen) == 0]
                packages[package] = rng.choice(spellings or [chosen])
            elif rng.random() < .3:
                packages[package] = rng.choice(versions(package))
            else:
                continue
            keys.add(key_of(package))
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
        package, version, day, requires = args
        body = {**named(package), "version": version, "day": day}
        if requires:
            body["requires"] = required(requires)
        return "/releases", FEED, body
    if kind == "yank":
        package, version, day = args
        return "/yanks", FEED, {**named(package), "version": version, "day": day}
    if kind == "freeze":
        deployment, start, until, day, team = args
        return "/freezes", f"tok-{team}" if team else OPS, {
            "deployment_id": deployment, "from": start, "until": until, "day": day}
    if kind == "advisory":
        aid, package, ranges, sev, like, day = args
        return "/advisories", FEED, {
            "advisory_id": aid, **named(package), "severity": sev, "likelihood": like,
            "day": day, "ranges": [{"introduced": a, "fixed": b} for a, b in ranges]}
    if kind == "exploited":
        return f"/advisories/{args[0]}/exploited", FEED, {"day": args[1]}
    if kind == "scan":
        d, packages, day = args
        return f"/deployments/{d}/scans", SCANNER, {
            "day": day, "packages": [{**named(p), "version": v} for p, v in packages.items()]}
    if kind == "change":
        d, day, crit, windows = args
        body = {"day": day}
        if crit is not None:
            body["criticality"] = crit
        if windows is not None:
            body["windows"] = windows
        return f"/deployments/{d}/changes", OPS, body
    return "/plans", OPS, {"day": args[0], "slots": args[1]}


def check_answer(o, kind, args, r, note):
    if kind == "release" and r.status == 201:
        ecosystem, name = key_of(args[0])
        assert r.body == {"release": {"ecosystem": ecosystem, "package": name,
                                      "version": args[1], "day": args[2],
                                      "requires": required(args[3])}}, (note, r)
    if kind == "yank" and r.status == 200:
        ecosystem, name = key_of(args[0])
        released = o.same_release((ecosystem, name), args[1])
        assert r.body == {"yank": {"ecosystem": ecosystem, "package": name,
                                   "version": released, "day": args[2]}}, (note, r)
    if kind == "freeze" and r.status == 201:
        assert r.body == {"freeze": {"deployment_id": args[0], "from": args[1],
                                     "until": args[2], "day": args[3]}}, (note, r)
    if kind == "advisory" and r.status == 201:
        got = r.body["advisory"]
        assert (got["ecosystem"], got["package"]) == key_of(args[1]), (note, r)
        assert got["ranges"] == [{"introduced": a, "fixed": b} for a, b in args[2]], (note, r)


def check_state(api, o, rng):
    assert api.exposures(limit=rng.choice([1, 3, 500])) == o.exposure_list()
    assert api.summary() == o.summary()
    for team in ("t1", "t2"):
        assert api.exposures(token=f"tok-{team}") == o.exposure_list(team)
    ecosystem = rng.choice(list(VERSIONS))
    assert api.exposures(ecosystem=ecosystem, limit=rng.choice([1, 500])) \
        == o.exposure_list(ecosystem=ecosystem)
    assert api.exposures(token="tok-t1", ecosystem=ecosystem, limit=1) \
        == o.exposure_list("t1", ecosystem)
    d = rng.choice(DEPLOYMENTS)
    r = api.get(f"/deployments/{d}")
    assert r.status == 200 and r.body == {"deployment": o.deployment(d)}, (r, o.deployment(d))
    one = api.exposures(deployment_id=d, ecosystem=ecosystem)
    assert one == [e for e in o.exposure_list(ecosystem=ecosystem) if e["deployment_id"] == d]
    check_past(api, o, rng, d, ecosystem)


def check_past(api, o, rng, d, ecosystem):
    """The fleet as it stood at the end of an earlier day."""
    day = rng.choice([0, o.day, rng.randrange(o.day + 1), rng.choice(sorted(o.past)),
                      max(0, rng.choice(sorted(o.past)) - 1)])
    assert api.exposures(as_of=day, limit=rng.choice([1, 3, 500])) == o.exposure_list(as_of=day), day
    assert api.exposures(token="tok-t1", as_of=day, ecosystem=ecosystem) \
        == o.exposure_list("t1", ecosystem, day), day
    r = api.get(f"/summary?as_of={day}")
    assert r.status == 200 and r.body == o.summary(day), (day, r, o.summary(day))
    r = api.get(f"/deployments/{d}?as_of={day}")
    assert r.status == 200 and r.body == {"deployment": o.deployment(d, day)}, \
        (day, r, o.deployment(d, day))
    for bad in (o.day + 1, -1):
        r = api.get(f"/summary?as_of={bad}")
        assert (r.status, r.code) == (422, "validation_failed"), (bad, o.day, r)


def fleet_of(rng):
    return [(d, TEAM_OF[d], rng.randrange(1, 6), rng.sample(range(7), rng.randrange(1, 8)))
            for d in DEPLOYMENTS]


def play(api, seed, steps, between=None):
    rng = random.Random(seed)
    fleet = fleet_of(rng)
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
            if path == "/freezes":
                other["until"] = body["until"] + 1
                other["from"] = max(other["from"], other["day"])
                other["until"] = max(other["until"], other["from"])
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
            assert (r.status, r.code) == want, (note, kind, args, r, want)
            check_answer(o, kind, args, r, note)
            if kind == "plan" and r.status == 201:
                plan = r.body["plan"]
                assert (plan["day"], plan["slots"]) == args, (note, plan)
                o.check_plan(args[0], args[1], plan["upgrades"])
            if r.status != 404 or kind == "freeze":
                history.append((path, token, body, key, r.status, r.body))
        check_state(api, o, rng)
        if between:
            between(step, api)


@pytest.mark.parametrize("seed", range(16))
def test_random_history(api, seed):
    play(api, seed, 260)


def test_history_survives_export_import(api):
    """Every few steps the state is exported, replaced and imported again."""
    def roundtrip(step, api):
        if step % 15 == 14:
            document = api.export()
            api.reset()
            r = api.call("POST", "/_test/import", raw=json.dumps(document, indent=1).encode())
            assert r.status == 204, r
    play(api, 101, 240, roundtrip)


def test_history_survives_sigkill(box):
    def crash(step, _):
        if step % 25 == 24:
            box.restart_hard()
    play(box.api, 202, 200, crash)
