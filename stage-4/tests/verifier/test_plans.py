"""Plan rules 3 and 4 in the corners."""


def fleet(api, windows=(0,)):
    api.reset(deployments=[("d1", "t1", 3, list(windows)), ("d2", "t2", 5, list(range(7)))])


def upgrades(r):
    assert r.status == 201, r
    return {(u["deployment_id"], u["package"]): u["version"] for u in r.body["plan"]["upgrades"]}


def test_only_windowed_deployments_and_planning_changes_nothing(api):
    fleet(api)
    api.release("p", "1.0.0")
    api.release("p", "1.1.0")
    api.advisory("A1", "p", [(None, "1.1.0")])
    for d in ("d1", "d2"):
        api.scan(d, {"p": "1.0.0"})
    before = api.exposures()
    assert upgrades(api.plan(1, 10)) == {("d2", "p"): "1.1.0"}
    assert api.exposures() == before
    assert upgrades(api.plan(7, 10)) == {("d1", "p"): "1.1.0", ("d2", "p"): "1.1.0"}


def test_fix_older_than_running_is_not_allowed(api):
    """A release outside the range but older than the running one is a downgrade."""
    fleet(api)
    for v in ("0.9.0", "1.0.0"):
        api.release("p", v)
    api.advisory("A1", "p", [("1.0.0", None)])
    api.scan("d2", {"p": "1.0.0"})
    assert upgrades(api.plan(0, 5)) == {}


def test_slots_go_unused_only_when_nothing_closes(api):
    fleet(api)
    for p in ("p", "q"):
        api.release(p, "1.0.0")
        api.release(p, "2.0.0")
        api.advisory(f"A-{p}", p, [(None, "2.0.0")], severity=0, likelihood=0)
    api.scan("d2", {"p": "1.0.0", "q": "1.0.0"})
    assert upgrades(api.plan(0, 2)) == {("d2", "p"): "2.0.0", ("d2", "q"): "2.0.0"}
    assert upgrades(api.plan(1, 1000)) == {("d2", "p"): "2.0.0", ("d2", "q"): "2.0.0"}


def test_overlapping_advisories_on_one_package(api):
    """No single version closes both, but one closes each: the plan must still use one."""
    fleet(api)
    for v in ("1.0.0", "2.0.0", "3.0.0"):
        api.release("p", v)
    api.advisory("A1", "p", [("1.0.0", "2.0.0"), ("3.0.0", None)])
    api.advisory("A2", "p", [("1.0.0", "3.0.0")])
    api.scan("d2", {"p": "1.0.0"})
    got = upgrades(api.plan(0, 4))
    assert got.get(("d2", "p")) in ("2.0.0", "3.0.0"), got


def test_range_hole_between_versions(api):
    fleet(api)
    for v in ("1.0.0", "1.5.0", "1.6.0"):
        api.release("p", v)
    api.advisory("A1", "p", [("1.0.0", "1.5.0"), ("1.6.0", None)])
    api.scan("d2", {"p": "1.0.0"})
    assert upgrades(api.plan(0, 1)) == {("d2", "p"): "1.5.0"}


def test_change_of_windows_applies_to_later_plans(api):
    fleet(api)
    api.release("p", "1.0.0")
    api.release("p", "1.1.0")
    api.advisory("A1", "p", [(None, "1.1.0")])
    api.scan("d1", {"p": "1.0.0"})
    assert api.change("d1", 0, windows=[3]).status == 200
    assert upgrades(api.plan(0, 5)) == {}
    assert upgrades(api.plan(3, 5)) == {("d1", "p"): "1.1.0"}


def test_one_plan_per_day_even_when_empty(api):
    fleet(api)
    assert upgrades(api.plan(2, 0)) == {}
    assert api.plan(2, 5).code == "already_planned"
    assert api.plan(1, 5).code == "stale_time"


def test_retry_returns_the_first_plan_after_the_fleet_changed(api):
    fleet(api)
    api.release("p", "1.0.0")
    api.release("p", "1.1.0")
    api.advisory("A1", "p", [(None, "1.1.0")])
    api.scan("d2", {"p": "1.0.0"})
    first = api.plan(0, 5, key="the-plan")
    api.scan("d2", {}, 4)
    again = api.plan(0, 5, key="the-plan")
    assert (again.status, again.body) == (first.status, first.body)
