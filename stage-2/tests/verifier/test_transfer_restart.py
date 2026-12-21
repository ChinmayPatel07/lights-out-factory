"""Export, import into another instance, altered documents and SIGKILL."""
import copy
import http.client
import json
import random
import threading

from v_client import FEED, OPS, Container


def populate(api):
    api.reset()
    log = []

    def run(path, body, token, key):
        r = api.post(path, body, token=token, key=key)
        log.append((path, body, token, key, r.status, r.body))
        return r

    for v in ("1.0.0", "1.1.0", "2.0.0"):
        run("/releases", {"package": "p", "version": v, "day": 0}, FEED, "r" + v)
    run("/releases", {"package": "p", "version": "1.0.0", "day": 0}, FEED, "dup")
    api.advisory("A1", "p", [(None, "2.0.0")], severity=95, key="a1")
    api.scan("d1", {"p": "1.0.0"}, 1)
    api.scan("d2", {"p": "1.1.0"}, 2)
    api.exploited("A1", 3)
    api.change("d1", 4, criticality=5, windows=[4, 2])
    run("/plans", {"day": 4, "slots": 2}, OPS, "plan4")
    run("/tokens", {"role": "feed", "token": "feed-2", "day": 12}, OPS, "tok")
    run("/plans", {"day": 1, "slots": 2}, OPS, "stale")
    return log


def view(api):
    return (api.exposures(), api.summary(), api.get("/deployments/d1").body,
            api.get("/deployments/d2").body, api.get("/advisories/A1").body)


def check_same(api, seen, log):
    assert view(api) == seen
    for path, body, token, key, status, answer in log:
        use = "feed-2" if token == FEED else token
        r = api.post(path, body, token=use, key=key)
        assert (r.status, r.body) == (status, answer), (path, body, r, answer)
    assert api.plan(12, 1).status == 201
    assert api.plan(12, 1).code == "already_planned"
    assert api.release("p", "3.0.0", 11).status == 401
    assert api.post("/tokens", {"role": "feed", "token": FEED, "day": 12}).code == "token_taken"
    assert api.post("/releases", {"package": "p", "version": "3.0.0", "day": 11},
                    token="feed-2").code == "stale_time"


def test_import_into_a_fresh_instance(image):
    first, second = Container(image), Container(image)
    try:
        log = populate(first.api)
        seen, document = view(first.api), first.api.export()
        r = second.api.importing(document)
        assert r.status == 204, r
        check_same(second.api, seen, log)
        second.restart_hard()
        assert second.api.exposures() == seen[0]
    finally:
        first.remove()
        second.remove()


def test_state_after_import_survives_sigkill(box):
    log = populate(box.api)
    seen, document = view(box.api), box.api.export()
    box.api.reset()
    assert box.api.importing(document).status == 204
    box.restart_hard()
    check_same(box.api, seen, log)


def test_reset_survives_sigkill(box):
    populate(box.api)
    box.api.reset()
    box.restart_hard()
    assert box.api.exposures() == []
    assert box.api.summary()["day"] == 0
    assert box.api.release("p", "1.0.0", key="r1.0.0").status == 201


def test_everything_acknowledged_survives_sigkill(box):
    log = populate(box.api)
    seen = view(box.api)
    assert box.restart_hard() < 60
    check_same(box.api, seen, log)


def test_sigkill_in_the_middle_of_writes(box):
    """Kill while 16 writers run; every acknowledged write must still be there."""
    for round_ in range(4):
        box.api.reset()
        acknowledged, stop = {}, threading.Event()

        def writer(n):
            i = 0
            while not stop.is_set():
                version = f"{n}.0.{i}"
                try:
                    r = box.api.release("p", version, key=version)
                except (OSError, http.client.HTTPException):
                    return
                if r.status == 201:
                    acknowledged[version] = r.body
                i += 1

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(16)]
        for t in threads:
            t.start()
        threading.Event().wait(0.3 + random.random())
        box.kill()
        stop.set()
        for t in threads:
            t.join()
        box.start()
        assert acknowledged, "no write got through"
        for version, body in acknowledged.items():
            again = box.api.release("p", version, key=version)
            assert (again.status, again.body) == (201, body), (round_, version, again)
            assert box.api.release("p", version).code == "already_released", version


def mutate(node, path=()):
    """Yield the path and replacement of one small change at every node."""
    if isinstance(node, dict):
        yield path, {**node, "zz_extra": 1}
        for k, v in node.items():
            yield path, {a: b for a, b in node.items() if a != k}
            yield from mutate(v, path + (k,))
    elif isinstance(node, list):
        yield path, node + [None]
        for i, v in enumerate(node):
            yield path, node[:i] + node[i + 1:]
            yield from mutate(v, path + (i,))
    elif isinstance(node, bool):
        yield path, not node
    elif isinstance(node, (int, float)):
        yield path, node + 1
    elif isinstance(node, str):
        yield path, node[:-1] + ("A" if node[-1:] != "A" else "B")
    else:
        yield path, 0


def replaced(document, path, value):
    if not path:
        return value
    out = copy.deepcopy(document)
    node = out
    for step in path[:-1]:
        node = node[step]
    node[path[-1]] = value
    return out


def test_altered_and_foreign_documents_change_nothing(api):
    populate(api)
    seen, document = view(api), api.export()
    changes = list(mutate(document))
    random.Random(5).shuffle(changes)
    foreign = [{}, [], None, 1, "x", {"teams": []}, {"format": "x", "digest": "y"}]
    altered = [replaced(document, p, v) for p, v in changes[:300]]
    for bad in foreign + altered:
        if bad == document:
            continue
        r = api.call("POST", "/_test/import", raw=json.dumps(bad).encode())
        assert (r.status, r.code) == (422, "validation_failed"), (str(bad)[:400], r)
    r = api.call("POST", "/_test/import", raw=b"{not json")
    assert r.status == 422, r
    assert view(api) == seen


def test_reserialised_document_is_still_accepted(api):
    populate(api)
    seen, document = view(api), api.export()
    for raw in (json.dumps(document, sort_keys=True), json.dumps(document, indent=4),
                json.dumps(document, separators=(",", ":"), ensure_ascii=False)):
        api.reset()
        r = api.call("POST", "/_test/import", raw=raw.encode())
        assert r.status == 204, r
        assert view(api) == seen


def test_export_of_a_never_reset_service_imports(image):
    """§13: only a document the service did not produce is refused."""
    box = Container(image)
    try:
        r = box.api.importing(box.api.export())
        assert r.status == 204, r
    finally:
        box.remove()


def test_every_kind_of_answer_replays_byte_for_byte(box):
    """§12, §13: retries answer the same bytes after a kill and after an export and import."""
    api = box.api
    api.reset()
    sent = []

    def post(path, body, token, key, status):
        r = api.post(path, body, token=token, key=key)
        assert r.status == status, (path, body, r)
        sent.append((path, body, token, key, status, r.raw))

    for n, (eco, version) in enumerate((("plain", "1.0.0"), ("plain", "1.1.0"),
                                        ("wren", "1.0.0-rc.1"), ("wren", "1.0.0"))):
        post("/releases", {"ecosystem": eco, "package": "p", "version": version, "day": 0},
             FEED, f"r{n}", 201)
    post("/advisories", {"ecosystem": "wren", "advisory_id": "A1", "package": "p",
                         "ranges": [{"introduced": None, "fixed": "1.0.0"}],
                         "severity": 95, "likelihood": 10, "day": 0}, FEED, "a1", 201)
    post("/deployments/d1/scans",
         {"day": 1, "packages": [{"ecosystem": "wren", "package": "p", "version": "1.0.0-rc.1"},
                                 {"package": "p", "version": "1.0.0"}]}, "scan-tok", "s1", 200)
    post("/advisories/A1/exploited", {"day": 2}, FEED, "e1", 200)
    post("/deployments/d1/changes", {"day": 2, "windows": [6, 3, 2], "criticality": 4},
         OPS, "c1", 200)
    post("/freezes", {"deployment_id": "d2", "from": 3, "until": 9, "day": 3}, "tok-t1", "f1",
         404 if api.get("/deployments/d2", token="tok-t1").status == 404 else 201)
    post("/freezes", {"deployment_id": "d1", "from": 9, "until": 9, "day": 3}, OPS, "f2", 201)
    post("/plans", {"day": 3, "slots": 5}, OPS, "p1", 201)
    post("/yanks", {"ecosystem": "plain", "package": "p", "version": "1.1.0", "day": 4},
         FEED, "y1", 200)
    post("/yanks", {"package": "p", "version": "9.0.0", "day": 4}, FEED, "y2", 409)
    post("/tokens", {"role": "feed", "token": "feed-2", "day": 5}, OPS, "k1", 200)

    def check(when):
        for path, body, token, key, status, raw in sent:
            r = api.post(path, body, token="feed-2" if token == FEED else token, key=key)
            assert (r.status, r.raw) == (status, raw), (when, path, r.raw, raw)

    check("live")
    box.restart_hard()
    check("after a kill")
    document = api.export()
    api.reset()
    assert api.importing(document).status == 204
    check("after import")
    box.restart_hard()
    check("after import and a kill")
