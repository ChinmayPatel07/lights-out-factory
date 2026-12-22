"""Stage 4: random request sequences (amendments, withdrawals, flags with `since`, late scans,
acceptances, plans) compared after every step with the reference model, which recomputes every
read from the log of accepted requests; reads by `as_of` and `known` included.

STAGE3_COMPAT=1 runs only stage 3's requests and ignores the new fields, which checks the
model itself against the stage-3 service."""
import json
import os
import random

import pytest

from test_fuzz import (ADVISORIES, DEPLOYMENTS, PACKAGES, TEAM_OF, check_answer, fleet_of,
                       rand_op, rand_ranges, request, versions)
from v_client import FEED, OPS
from v_oracle import key_of
from v_oracle4 import Oracle4

COMPAT = bool(os.environ.get("STAGE3_COMPAT"))
NEW = ["amend", "withdraw", "late", "accept", "since"]


def new_op(rng, o):
    kind = rng.choice(NEW)
    day = o.day + rng.choice([0, 0, 0, 1, 1, 2, 5])
    if kind == "amend":
        package = rng.choice(PACKAGES)
        both = rng.random() < .3
        ranges = rand_ranges(rng, package) if rng.random() < .5 or both else None
        severity = rng.choice([0, 1, 39, 40, 69, 70, 89, 90, 100]) if ranges is None or both \
            else None
        aid = rng.choice(ADVISORIES + ["nope"])
        # the package of the advisory decides the version texts: keep to its own
        adv = o.advisories.get(aid)
        if ranges is not None and adv is not None:
            ranges = rand_ranges(rng, "/".join(adv["key"]))
        return kind, (aid, day, ranges, severity)
    if kind == "withdraw":
        return kind, (rng.choice(ADVISORIES + ["nope"]), day)
    if kind == "since":
        aid = rng.choice(ADVISORIES + ["nope"])
        day = o.day + rng.choice([0, 0, 1, 3])
        return "exploited", (aid, day, rng.choice([0, max(0, day - 1), day, max(0, day - 9),
                                                   day // 2]))
    if kind == "late":
        # 14 and 15 days behind are the edge
        behind = rng.choice([1, 2, 5, 13, 14, 14, 15, 16, 30])
        d, packages, _ = rand_op_scan(rng, o)
        return "scan", (d, packages, max(0, o.day - behind))
    # accept: pick an open exposure most of the time
    rows = sorted(o._view["open"])
    d, a = rng.choice(rows) if rows and rng.random() < .8 else (
        rng.choice(DEPLOYMENTS + ["ghost"]), rng.choice(ADVISORIES + ["nope"]))
    team = rng.choice([None, None, TEAM_OF.get(d), "t1", "t2"])
    return "accept", (d, a, day + rng.choice([0, 0, 1, 7, 30]), day, team)


def rand_op_scan(rng, o):
    """A scan as test_fuzz makes them, with the day left to the caller."""
    while True:
        kind, args = rand_op(rng, o)
        if kind == "scan":
            return args


def requests4(kind, args):
    if kind == "amend":
        aid, day, ranges, severity = args
        body = {"day": day}
        if ranges is not None:
            body["ranges"] = [{"introduced": a, "fixed": b} for a, b in ranges]
        if severity is not None:
            body["severity"] = severity
        return f"/advisories/{aid}/amendments", FEED, body
    if kind == "withdraw":
        return f"/advisories/{args[0]}/withdrawal", FEED, {"day": args[1]}
    if kind == "exploited" and len(args) == 3:
        return f"/advisories/{args[0]}/exploited", FEED, {"day": args[1], "since": args[2]}
    if kind == "accept":
        d, a, until, day, team = args
        return "/acceptances", f"tok-{team}" if team else OPS, {
            "deployment_id": d, "advisory_id": a, "until": until, "day": day}
    return request(kind, args)


def strip(rows):
    return [{k: v for k, v in r.items() if k != "accepted_until"} for r in rows] if COMPAT else rows


def record(o, aid):
    rec = o.advisory_record(aid)
    if COMPAT:
        rec = {k: v for k, v in rec.items() if k not in ("amended_day", "withdrawn_day")}
    return rec


def reads(api, o, rng):
    """Current and past reads, with `known`, against the model."""
    assert strip(api.exposures(limit=rng.choice([1, 3, 500]))) == strip(o.exposure_list())
    assert api.summary() == o.summary()
    for team in ("t1", "t2"):
        assert strip(api.exposures(token=f"tok-{team}")) == strip(o.exposure_list(team))
    ecosystem = rng.choice(["plain", "wren", "heron", "crane"])
    assert strip(api.exposures(ecosystem=ecosystem, limit=rng.choice([1, 500]))) \
        == strip(o.exposure_list(ecosystem=ecosystem))
    d = rng.choice(DEPLOYMENTS)
    r = api.get(f"/deployments/{d}")
    assert r.status == 200 and r.body == {"deployment": o.deployment(d)}, (r, o.deployment(d))
    days = sorted({f["day"] for f in o.log} | {0, o.day})
    as_of = rng.choice([0, o.day, rng.randrange(o.day + 1), rng.choice(days),
                        max(0, rng.choice(days) - 1)])
    assert strip(api.exposures(as_of=as_of, limit=rng.choice([1, 3, 500]))) \
        == strip(o.exposure_list(as_of=as_of)), as_of
    r = api.get(f"/summary?as_of={as_of}")
    assert r.status == 200 and r.body == o.summary(as_of), (as_of, r, o.summary(as_of))
    r = api.get(f"/deployments/{d}?as_of={as_of}")
    assert r.status == 200 and r.body == {"deployment": o.deployment(d, as_of)}, (as_of, d, r)
    if COMPAT:
        return
    for known in sorted({as_of, o.day, rng.randrange(as_of, o.day + 1), rng.choice(days)}):
        if known < as_of:
            continue
        assert strip(api.exposures(as_of=as_of, known=known, limit=rng.choice([2, 500]))) \
            == strip(o.exposure_list(as_of=as_of, known=known)), (as_of, known)
        assert strip(api.exposures(token="tok-t1", as_of=as_of, known=known)) \
            == strip(o.exposure_list("t1", as_of=as_of, known=known)), (as_of, known)
        r = api.get(f"/summary?as_of={as_of}&known={known}")
        assert r.status == 200 and r.body == o.summary(as_of, known), \
            (as_of, known, r, o.summary(as_of, known))
    for query in (f"known={o.day}", f"as_of={as_of}&known={o.day + 1}", f"as_of={o.day}&known=-1",
                  f"as_of={as_of}&known=x"):
        for path in ("/summary", "/exposures"):
            r = api.get(f"{path}?{query}")
            assert (r.status, r.code) == (422, "validation_failed"), (path, query, r)
    aid = rng.choice(sorted(o.advisories) or ["x"])
    if aid in o.advisories:
        r = api.get(f"/advisories/{aid}")
        assert r.status == 200 and r.body == {"advisory": o.advisory_record(aid)}, \
            (aid, r, o.advisory_record(aid))


def play(api, seed, steps, between=None):
    rng = random.Random(seed)
    fleet = fleet_of(rng)
    api.reset(deployments=fleet)
    o = Oracle4(fleet, late=0 if COMPAT else 14)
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
            if path == "/acceptances":
                other["until"] = max(other["until"], other["day"])
            r = api.post(path, other, token=token, key=key)
            assert (r.status, r.code) == (409, "idempotency_key_reuse"), (note, other, r)
        else:
            if not COMPAT and rng.random() < .35:
                kind, args = new_op(rng, o)
            else:
                kind, args = rand_op(rng, o)
                if COMPAT is False and kind == "exploited" and rng.random() < .3:
                    kind, args = "exploited", (args[0], args[1], rng.randrange(args[1] + 1))
            path, token, body = requests4(kind, args)
            key = f"k{seed}-{step}"
            r = api.post(path, body, token=token, key=key)
            if kind == "plan":
                want = o.plan_status(args[0])
            elif kind == "accept":
                # a team's token reaches only its own deployments
                want = o.accept(*args)
            else:
                want = getattr(o, kind)(*args)
            assert (r.status, r.code) == want, (note, kind, args, r, want)
            if kind not in ("amend", "withdraw", "accept") and not (
                    kind == "exploited" and len(args) == 3):
                check_answer(o, kind, args[:4] if kind == "release" else args, r, note)
            if r.status == 200 and kind in ("amend", "withdraw", "exploited"):
                assert r.body == {"advisory": record(o, args[0])}, (note, r)
            if kind == "accept" and r.status == 201:
                assert r.body == {"acceptance": {"deployment_id": args[0], "advisory_id": args[1],
                                                 "from": args[3], "until": args[2]}}, (note, r)
            if kind == "plan" and r.status == 201:
                plan = r.body["plan"]
                assert (plan["day"], plan["slots"]) == args, (note, plan)
                o.check_plan(args[0], args[1], plan["upgrades"])
            if r.status != 404 or kind == "freeze":
                history.append((path, token, body, key, r.status, r.body))
        reads(api, o, rng)
        if between:
            between(step, api)
    return o


@pytest.mark.parametrize("seed", range(16))
def test_random_history_with_revisions(api, seed):
    play(api, seed, 260)


def test_history_survives_export_import_and_restart(box):
    """Every few steps the state is exported, replaced and imported, and sometimes the
    container is killed; every read keeps agreeing with the model."""
    def roundtrip(step, api):
        if step % 15 == 14:
            document = api.export()
            api.reset()
            r = api.call("POST", "/_test/import", raw=json.dumps(document, indent=1).encode())
            assert r.status == 204, r
        if step % 40 == 39:
            box.restart_hard()
    play(box.api, 101, 200, roundtrip)
