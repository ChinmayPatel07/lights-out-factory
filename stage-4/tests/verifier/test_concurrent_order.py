"""D-23: requests that are in flight together have no defined order, so any answer set must be
explained by SOME serial order of them. Plans (and other writes) go out together on distinct
days; every accepted one is replayed in day order on my reference model, which must agree with
the service on each plan (rules 3 and 4 by exhaustion), and every 409 must be explained by an
accepted request on a later day. The journal order must equal that serial order: after a
hard restart the whole past and present read the same as the model."""
import random
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_stage3 import Twin
from v_oracle import key_of
from v_oracle4 import Oracle4


class Twin4(Twin):
    """The same, with the stage-4 model."""

    def __init__(self, api, deployments, mode="both"):
        super().__init__(api, deployments, mode)
        self.o = Oracle4(deployments)


def state(box, seed):
    """A small fleet with requirements, advisories not yet exploited, and unspent days."""
    rng = random.Random(seed)
    n = rng.randrange(3, 7)
    t = Twin4(box.api, [(f"d{i}", "t1", rng.randrange(1, 6), rng.sample(range(7), rng.choice((5, 7, 7))))
                       for i in range(1, n + 1)], "both")
    ecos = rng.choice((["plain"], ["wren"], ["plain", "wren"]))
    packages = [f"{rng.choice(ecos)}/{x}" for x in "abcde"[:rng.randrange(3, 6)]]
    released = {p: 0 for p in packages}
    for p in packages:
        for _ in range(rng.randrange(2, 5)):
            released[p] += 1
            peers = [key_of(q)[1] for q in packages if q != p and key_of(q)[0] == key_of(p)[0]]
            requires = []
            for q in rng.sample(peers, rng.randrange(min(len(peers), 2) + 1)):
                low = max(0, released[p] + rng.choice((-1, 0, 0, 1)))
                requires.append((q, f"{low}.0.0" if low else None, f"{low + rng.choice((1, 2))}.0.0"))
            t.release(p, f"{released[p]}.0.0", 0, requires)
    for d in t.o.deployments:
        chosen = rng.sample(packages, rng.randrange(1, len(packages) + 1))
        t.scan(d, {p: f"{rng.randrange(1, min(released[p], 3) + 1)}.0.0" for p in chosen}, 0)
    advisories = []
    for i in range(rng.randrange(3, 8)):
        p = rng.choice(packages)
        t.advisory(f"A{i}", p, [(None, f"{rng.randrange(2, released[p] + 1)}.0.0")], 0,
                   rng.randrange(20, 100))
        advisories.append(f"A{i}")
    return rng, t, advisories


def burst(rng, api, advisories):
    """Requests with all-distinct days: plans of every size, exploit flags, in one burst."""
    days = rng.sample(range(10, 90), 40)
    jobs, flags = [], list(advisories)
    for day in days:
        if flags and rng.random() < .25:
            jobs.append(("flag", day, flags.pop()))
        else:
            jobs.append(("plan", day, rng.choice((0, 1, 2, 3, 5, 8, 40, 1000))))
    rng.shuffle(jobs)

    def send(job):
        kind, day, arg = job
        return api.exploited(arg, day) if kind == "flag" else api.plan(day, arg)

    with ThreadPoolExecutor(40) as pool:
        replies = list(pool.map(send, jobs))
    return list(zip(jobs, replies))


def explain(t, outcomes):
    """Replay the accepted requests in day order on the model; check the refused ones."""
    accepted = sorted((j, r) for j, r in outcomes if r.status in (200, 201))
    assert accepted, "nothing was accepted"
    top = max(day for (_, day, _), _ in accepted)
    for (kind, day, arg), reply in outcomes:
        if reply.status in (200, 201):
            continue
        assert reply.status == 409 and reply.body["error"]["code"] == "stale_time", (kind, day, reply)
        assert day < top, f"{kind} on day {day} refused as stale but nothing later was accepted"
    for (kind, day, arg), reply in sorted(accepted, key=lambda x: x[0][1]):
        if kind == "flag":
            assert t.o.exploited(arg, day)[0] == 200
        else:
            assert t.o.plan_status(day)[0] == 201, (kind, day)
            plan = reply.body["plan"]
            assert plan["day"] == day and plan["slots"] == arg, plan
            t.o.check_plan(day, arg, plan["upgrades"], "both")
    return top


@pytest.mark.parametrize("seed", range(8))
def test_a_burst_of_plans_and_flags_has_a_serial_explanation(box, seed):
    rng, t, advisories = state(box, seed)
    outcomes = burst(rng, box.api, advisories)
    top = explain(t, outcomes)
    t.check()
    for as_of in (0, top // 2, top):
        t.check(as_of)
    assert box.api.plan(top - 1, 3).status == 409      # below the highest accepted day
    box.restart_hard()
    t.check()
    for as_of in (0, top // 2, top):
        t.check(as_of)


def test_stale_days_are_refused_before_any_planning(box):
    """A plan below the highest accepted day answers 409 stale_time at once, however large."""
    rng, t, advisories = state(box, 99)
    assert box.api.plan(50, 1000).status == 201
    for day in (49, 10, 0):
        r = box.api.plan(day, 1000)
        assert r.status == 409 and r.body["error"]["code"] == "stale_time", r
    r = box.api.plan(50, 1000)
    assert r.status == 409
    assert box.api.plan(51, 1000).status == 201
