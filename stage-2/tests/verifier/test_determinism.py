"""An imported service must plan exactly as the exporting one does (spec §13)."""
import random

from v_client import Container


def test_plans_are_identical_after_import(image):
    first_box, second_box = Container(image), Container(image)  # separate processes
    try:
        compare(first_box.api, second_box.api)
    finally:
        first_box.remove()
        second_box.remove()


def compare(api, other):
    rng = random.Random(7)
    deployments = [(f"d{i}", f"t{i % 2 + 1}", 1 + i % 5, rng.sample(range(7), 3))
                   for i in range(12)]
    api.reset(deployments=deployments)
    packages = [f"p{i}" for i in range(8)]
    for p in packages:
        for minor in rng.sample(range(8), 8):  # released out of order
            api.release(p, f"1.{minor}.0")
    for i in rng.sample(range(40), 40):
        low, high = sorted(rng.sample(range(8), 2))
        api.advisory(f"A{i}", packages[i % 8], [(f"1.{low}.0", f"1.{high}.0")],
                     severity=rng.choice([40, 90]))  # many equal weights, so ties matter
    for d, *_ in deployments:
        api.scan(d, {p: f"1.{rng.randrange(4)}.0" for p in rng.sample(packages, 6)})
    document = api.export()
    for day in (0, 3, 9, 200):
        assert api.importing(document).status == 204
        assert other.importing(document).status == 204
        first, second = api.plan(day, 7), other.plan(day, 7)
        assert first.status == second.status == 201, (first, second)
        assert first.body == second.body, day
