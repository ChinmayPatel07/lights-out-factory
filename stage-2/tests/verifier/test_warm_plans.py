"""A service that has planned before must plan exactly as one freshly restored from its export."""
import random

import pytest

from v_client import Container
from v_oracle import Oracle
from test_fuzz import request

PACKAGES = [f"p{i}" for i in range(6)]
VERSIONS = [f"1.{i}.0" for i in range(12)]


@pytest.fixture(scope="module")
def pair(image):
    boxes = Container(image), Container(image)
    yield boxes[0].api, boxes[1].api
    for box in boxes:
        box.remove()


def rand_op(rng, o):
    day = o.day + rng.choice([0, 0, 0, 1, 1, 1, 2, 4, 7, 29, 85])
    kind = rng.choices(["release", "advisory", "exploited", "scan", "change", "plan"],
                       [10, 16, 7, 30, 10, 27])[0]
    deployment = f"d{rng.randrange(10)}"
    if kind == "release":
        return kind, (rng.choice(PACKAGES), rng.choice(VERSIONS), day)
    if kind == "advisory":
        low, high = sorted(rng.sample(range(12), 2))
        return kind, (f"A{rng.randrange(60)}", rng.choice(PACKAGES),
                      [(VERSIONS[low], None if rng.random() < .2 else VERSIONS[high])],
                      rng.choice([0, 40, 70, 90, 90]), rng.randrange(1001), day)
    if kind == "exploited":
        return kind, (f"A{rng.randrange(60)}", day)
    if kind == "scan":
        known = [p for p in PACKAGES if o.releases.get(p)]
        chosen = rng.sample(known, rng.randrange(len(known) + 1))
        return kind, (deployment, {p: rng.choice(sorted(o.releases[p])) for p in chosen}, day)
    if kind == "change":
        return kind, (deployment, day, rng.randrange(1, 6), rng.sample(range(7), rng.randrange(1, 5)))
    return kind, (day, rng.choice([1, 2, 4, 9, 100]))


@pytest.mark.parametrize("seed", range(4))
def test_warm_plan_equals_restored_plan(pair, seed):
    warm, cold = pair
    rng = random.Random(seed)
    fleet = [(f"d{i}", f"t{i % 2 + 1}", rng.randrange(1, 6), rng.sample(range(7), 4))
             for i in range(10)]
    warm.reset(deployments=fleet)
    o = Oracle(fleet)
    for p in PACKAGES:
        for v in VERSIONS[:4]:
            assert warm.release(p, v).status == 201
            o.release(p, v, 0)
    plans = 0
    for step in range(450):
        kind, args = rand_op(rng, o)
        path, token, body = request(kind, args)
        if kind == "plan":
            document = warm.export()
            assert cold.importing(document).status == 204
            expected = cold.post(path, body, token=token, key=f"m{step}")
        got = warm.post(path, body, token=token, key=f"m{step}")
        want = o.plan_status(args[0]) if kind == "plan" else getattr(o, kind)(*args)
        assert (got.status, got.code) == want, (seed, step, kind, args, got)
        if kind == "plan":
            assert got.body == expected.body, (seed, step, args, got, expected)
            if got.status == 201:
                plans += 1
                o.check_plan(args[0], args[1], got.body["plan"]["upgrades"])
        assert warm.summary() == o.summary(), (seed, step)
    assert plans > 50
