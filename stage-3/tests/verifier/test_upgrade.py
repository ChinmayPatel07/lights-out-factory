"""An export made by the stage 1 service is imported and the quarter goes on (needs STAGE1_IMAGE)."""
import json
import os

import pytest

from v_client import FEED, OPS, SCANNER, Container


@pytest.fixture
def old(image):
    name = os.environ.get("STAGE1_IMAGE")
    if not name:
        pytest.skip("needs STAGE1_IMAGE")
    box = Container(name)
    yield box.api
    box.remove()


def quarter(api):
    """Stage 1 requests (no ecosystem anywhere), returning every one with its exact answer."""
    api.reset()
    log = []

    def run(path, token, body, key):
        r = api.post(path, body, token=token, key=key)
        log.append((path, token, body, key, r.status, r.raw))

    for v in ("1.0.0", "1.1.0", "2.0.0"):
        run("/releases", FEED, {"package": "p", "version": v, "day": 0}, "r" + v)
    run("/releases", FEED, {"package": "p", "version": "1.0.0", "day": 0}, "dup")
    run("/deployments/d1/scans", SCANNER,
        {"day": 0, "packages": [{"package": "q", "version": "1.0.0"}]}, "unknown")
    run("/advisories", FEED, {"advisory_id": "A1", "package": "p", "severity": 95,
                              "likelihood": 10, "day": 0,
                              "ranges": [{"introduced": None, "fixed": "2.0.0"}]}, "a1")
    run("/deployments/d1/scans", SCANNER,
        {"day": 1, "packages": [{"package": "p", "version": "1.0.0"}]}, "s1")
    run("/deployments/d2/scans", SCANNER,
        {"day": 2, "packages": [{"package": "p", "version": "1.1.0"}]}, "s2")
    run("/advisories/A1/exploited", FEED, {"day": 3}, "x")
    run("/deployments/d1/changes", OPS, {"day": 4, "criticality": 5}, "c")
    run("/plans", OPS, {"day": 4, "slots": 2}, "plan4")
    run("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 12}, "tok")
    run("/plans", OPS, {"day": 1, "slots": 2}, "stale")
    return log


def plain(rows):
    return [{**row, "ecosystem": "plain"} for row in rows]


def with_via(rows):
    return [{**row, "via": [row["package"]]} for row in plain(rows)]


def check_continues(api, log, exposures, summary):
    assert api.exposures() == with_via(exposures)
    assert api.summary() == summary
    deployment = api.get("/deployments/d1").body["deployment"]
    assert deployment["packages"] == [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}]
    assert api.get("/advisories/A1").body["advisory"]["ecosystem"] == "plain"
    for path, token, body, key, status, raw in log:
        r = api.post(path, body, token="feed-2" if token == FEED else token, key=key)
        assert (r.status, r.raw) == (status, raw), (path, body, r, raw)
    assert api.plan(4, 1).code == "stale_time"
    r = api.post("/releases", {"package": "p", "version": "1.0.0", "ecosystem": "plain", "day": 0},
                 token="feed-2", key="r1.0.0")
    assert r.code == "idempotency_key_reuse", r
    assert api.post("/releases", {"package": "p", "version": "3.0.0", "day": 12},
                    token=FEED).status == 401
    assert api.post("/tokens", {"role": "feed", "token": FEED, "day": 12}).code == "token_taken"


def test_stage_one_export_is_accepted(old, box):
    log = quarter(old)
    exposures, summary = old.exposures(), old.summary()
    document = old.export()
    new = box.api
    new.reset()  # the import replaces whatever is there
    r = new.importing(document)
    assert r.status == 204, r
    check_continues(new, log, exposures, summary)
    box.restart_hard()
    check_continues(new, log, exposures, summary)
    # the quarter goes on with stage 2 features, and survives another transfer
    assert new.yank("p", "2.0.0", 12, token="feed-2").status == 200
    assert new.freeze("d2", 13, 14, 12).status == 201
    assert new.release("wren/p", "1.0.0", 12, token="feed-2").status == 201
    again = new.export()
    new.reset()
    assert new.importing(again).status == 204
    assert new.yank("p", "2.0.0", 12, token="feed-2").code == "already_yanked"
    for path, token, body, key, status, raw in log:
        r = new.post(path, body, token="feed-2" if token == FEED else token, key=key)
        assert (r.status, r.raw) == (status, raw), (path, r)


def test_an_altered_stage_one_export_is_refused(old, api):
    quarter(old)
    document = old.export()
    api.reset()
    api.release("kept", "1.0.0")
    text = json.dumps(document)
    for a, b in (("1.1.0", "1.1.9"), ('\\"day\\":4', '\\"day\\":5'), ("feed-tok", "feed-tik")):
        assert a in text, (a, text[:200])
        r = api.call("POST", "/_test/import", raw=text.replace(a, b, 1).encode())
        assert (r.status, r.code) == (422, "validation_failed"), (a, r)
    assert api.release("kept", "1.0.0").code == "already_released"
