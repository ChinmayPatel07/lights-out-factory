"""The journal keeps each accepted answer once, and the export stays small and re-importable.

Regression for the stage-2 rejection at 7e428a2: a plan's upgrades were journalled in the event and
again in the stored answer, and the export listed the whole journal as escaped JSON strings.
"""
import base64
import json
import subprocess
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# pylint: disable=wrong-import-position
from exposure import transfer
from exposure.service import Request, Service

TOKENS = {"feed": "feed-tok", "scanner": "scan-tok", "ops": "ops-tok"}


def reset(service: Service) -> None:
    body = {"teams": [{"team_id": "t1", "token": "team-tok"}],
            "deployments": [{"deployment_id": f"d{i}", "team_id": "t1", "criticality": 3,
                             "windows": list(range(7))} for i in range(20)],
            "feed_token": TOKENS["feed"], "scanner_token": TOKENS["scanner"],
            "ops_token": TOKENS["ops"]}
    assert service.handle(Request("POST", "/_test/reset", "", {}, json.dumps(body).encode())) \
        .status == 204


def post(service: Service, caller: str, path: str, body: dict, key: str):
    return service.handle(Request("POST", path, "", {"authorization": "Bearer " + TOKENS[caller],
                                                      "idempotency-key": key},
                                  json.dumps(body).encode()))


def populate(service: Service) -> list:
    """A small quarter: releases, an advisory every deployment is exposed to, scans and plans."""
    reset(service)
    for minor in range(3):
        post(service, "feed", "/releases", {"ecosystem": "wren", "package": "lib",
                                            "version": f"1.{minor}.0", "day": 0}, f"r{minor}")
    post(service, "feed", "/advisories", {"advisory_id": "A1", "ecosystem": "wren",
                                          "package": "lib",
                                          "ranges": [{"introduced": None, "fixed": "1.2.0"}],
                                          "severity": 90, "likelihood": 500, "day": 0}, "a1")
    for i in range(20):
        post(service, "scanner", f"/deployments/d{i}/scans",
             {"day": 0, "packages": [{"ecosystem": "wren", "package": "lib",
                                      "version": "1.0.0"}]}, f"s{i}")
    return [post(service, "ops", "/plans", {"day": day, "slots": 1000}, f"p{day}")
            for day in range(1, 4)]


def test_an_accepted_answer_is_journalled_once_and_repeated_after_restart(tmp_path):
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    plans = populate(service)
    assert [p.status for p in plans] == [201, 201, 201]
    assert json.loads(plans[0].body)["plan"]["upgrades"]
    refused = post(service, "ops", "/plans", {"day": 1, "slots": 5}, "again")
    assert refused.status == 409
    for line in path.read_text().splitlines()[1:]:
        record = json.loads(line)
        if record["e"] is not None:
            assert record["i"][5] is None  # rebuilt on replay, not stored twice
        else:
            assert record["i"][5] is not None
    restarted = Service(str(path))
    for day, answer in zip(range(1, 4), plans):
        repeat = post(restarted, "ops", "/plans", {"day": day, "slots": 1000}, f"p{day}")
        assert (repeat.status, repeat.body) == (answer.status, answer.body)
    repeat = post(restarted, "ops", "/plans", {"day": 1, "slots": 5}, "again")
    assert (repeat.status, repeat.body) == (refused.status, refused.body)


def test_export_imports_into_another_service_and_repeats_answers(tmp_path):
    source = Service(str(tmp_path / "a.jsonl"))
    plans = populate(source)
    document = source.handle(Request("GET", "/_test/export", "", {}, b"")).body
    target = Service(str(tmp_path / "b.jsonl"))
    assert target.handle(Request("POST", "/_test/import", "", {}, document)).status == 204
    repeat = post(target, "ops", "/plans", {"day": 2, "slots": 1000}, "p2")
    assert (repeat.status, repeat.body) == (plans[1].status, plans[1].body)
    assert target.handle(Request("GET", "/_test/export", "", {}, b"")).body == document


def test_export_of_a_never_reset_service_imports(tmp_path):
    service = Service(str(tmp_path / "journal.jsonl"))
    document = service.handle(Request("GET", "/_test/export", "", {}, b"")).body
    assert service.handle(Request("POST", "/_test/import", "", {}, document)).status == 204
    assert service.handle(Request("GET", "/_test/export", "", {}, b"")).body == document


def test_export_is_compressed_journal(tmp_path):
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    populate(service)
    document = json.loads(service.handle(Request("GET", "/_test/export", "", {}, b"")).body)
    assert zlib.decompress(base64.b64decode(document["journal"])) == path.read_bytes()


def test_altered_or_foreign_documents_are_refused_and_change_nothing(tmp_path, monkeypatch):
    service = Service(str(tmp_path / "journal.jsonl"))
    populate(service)
    document = json.loads(service.handle(Request("GET", "/_test/export", "", {}, b"")).body)
    journal = zlib.decompress(base64.b64decode(document["journal"]))
    altered = dict(document, journal=base64.b64encode(
        zlib.compress(journal.replace(b'"severity":90', b'"severity":10'))).decode())
    monkeypatch.setattr(transfer, "MAX_JOURNAL_BYTES", len(journal) + 100)
    bomb = dict(document, journal=base64.b64encode(zlib.compress(journal + b"\n" * 101)).decode())
    for bad in [altered, bomb, dict(document, journal="not base64!"),
                dict(document, journal=base64.b64encode(b"not zlib").decode()),
                dict(document, digest="\u00e9"), dict(document, extra=1),
                dict(document, format="exposure-export/1")]:
        answer = service.handle(Request("POST", "/_test/import", "", {}, json.dumps(bad).encode()))
        assert answer.status == 422, bad.keys()
    assert service.handle(Request("GET", "/_test/export", "", {}, b"")).body \
        == json.dumps(document, separators=(",", ":")).encode()


def test_a_stage_1_document_still_imports(tmp_path):
    reset_line = json.dumps({"reset": {"teams": [], "deployments": [], "feed_token": "feed-tok",
                                       "scanner_token": "scan-tok", "ops_token": "ops-tok"}})
    release = json.dumps({"e": {"t": "release", "package": "lib", "version": "1.0.0", "day": 2},
                          "i": ["feed", "k", "/releases", "{}", 201,
                                '{"release":{"package":"lib","version":"1.0.0","day":2}}']})
    lines = [reset_line, release]
    data = "".join(line + "\n" for line in lines).encode()
    document = {"format": transfer.STAGE_1_FORMAT, "lines": lines,
                "digest": transfer._digest(data, transfer.STAGE_1_FORMAT).decode()}  # pylint: disable=protected-access
    service = Service(str(tmp_path / "journal.jsonl"))
    answer = service.handle(Request("POST", "/_test/import", "", {}, json.dumps(document).encode()))
    assert answer.status == 204
    stale = post(service, "feed", "/releases", {"package": "lib", "version": "1.1.0", "day": 1}, "x")
    assert stale.status == 409


def test_exports_between_writes_match_a_fresh_export(tmp_path):
    """The export absorbs lines written since the previous export; the result is the same."""
    path = tmp_path / "journal.jsonl"
    service = Service(str(path))
    populate(service)
    first = service.handle(Request("GET", "/_test/export", "", {}, b"")).body
    post(service, "ops", "/plans", {"day": 4, "slots": 1000}, "p4")
    later = service.handle(Request("GET", "/_test/export", "", {}, b"")).body
    assert later != first
    assert later == Service(str(path)).handle(Request("GET", "/_test/export", "", {}, b"")).body


_EARLIER_QUARTER = """
import json, sys
from exposure.service import Request, Service
service = Service(sys.argv[1])
def go(method, path, body, token="feed-tok", key="k"):
    answer = service.handle(Request(method, path, "", {"authorization": "Bearer " + token,
                            "idempotency-key": key}, json.dumps(body).encode()))
    return answer.status, answer.body.decode()
service.handle(Request("POST", "/_test/reset", "", {}, json.dumps({
    "teams": [], "deployments": [{"deployment_id": "d1", "team_id": "t", "criticality": 2,
    "windows": [0]}], "teams": [{"team_id": "t", "token": "team-tok"}], "feed_token": "feed-tok",
    "scanner_token": "scan-tok", "ops_token": "ops-tok"}).encode()))
answers = [go("POST", "/releases", {"ecosystem": "wren", "package": "lib", "version": "1.0.0",
                                     "day": 2}, key="r1"),
           go("POST", "/advisories", {"advisory_id": "A1", "ecosystem": "wren", "package": "lib",
              "ranges": [{"introduced": None, "fixed": None}], "severity": 90, "likelihood": 9,
              "day": 4}, key="a1"),
           go("POST", "/deployments/d1/scans", {"day": 9, "packages": [{"ecosystem": "wren",
              "package": "lib", "version": "1.0.0"}]}, token="scan-tok", key="s1"),
           go("POST", "/advisories/A1/exploited", {"day": 9}, key="x1")]
export = service.handle(Request("GET", "/_test/export", "", {}, b"")).body.decode()
print(json.dumps({"answers": answers, "export": export}))
"""


EARLIER_REQUESTS = [
    ("feed", "/releases", {"ecosystem": "wren", "package": "lib", "version": "1.0.0", "day": 2},
     "r1"),
    ("feed", "/advisories", {"advisory_id": "A1", "ecosystem": "wren", "package": "lib",
                             "ranges": [{"introduced": None, "fixed": None}], "severity": 90,
                             "likelihood": 9, "day": 4}, "a1"),
    ("scanner", "/deployments/d1/scans", {"day": 9, "packages": [
        {"ecosystem": "wren", "package": "lib", "version": "1.0.0"}]}, "s1"),
    ("feed", "/advisories/A1/exploited", {"day": 9}, "x1")]


def earlier_quarter(tmp_path, stage):
    """A small quarter (EARLIER_REQUESTS) run by an earlier stage's service: its answers and
    its export document."""
    folder = Path(__file__).resolve().parents[3] / f"stage-{stage}"
    out = subprocess.run([sys.executable, "-c", _EARLIER_QUARTER, str(tmp_path / "s.jsonl")],
                         cwd=folder, capture_output=True, text=True, check=True)
    result = json.loads(out.stdout)
    return result["answers"], result["export"].encode()


def get(service, path, query=""):
    answer = service.handle(Request("GET", path, query, {"authorization": "Bearer ops-tok"}, b""))
    return answer.status, json.loads(answer.body)


def test_a_stage_2_export_imports_with_exact_retries_and_a_history_floor(tmp_path):
    answers, document = earlier_quarter(tmp_path, 2)
    service = Service(str(tmp_path / "s4.jsonl"))
    assert service.handle(Request("POST", "/_test/import", "", {}, document)).status == 204
    retries = [post(service, *request) for request in EARLIER_REQUESTS]
    assert [[r.status, r.body.decode()] for r in retries] == answers
    assert "requires" not in json.loads(answers[0][1])["release"]
    assert get(service, "/summary", "as_of=8")[0] == 422
    assert get(service, "/summary", "as_of=9")[1]["open_exposures"] == 1
    assert get(service, "/exposures", "as_of=9")[1]["exposures"][0]["via"] == ["lib"]
    # An export of it keeps the floor; a reset clears it.
    again = Service(str(tmp_path / "again.jsonl"))
    exported = service.handle(Request("GET", "/_test/export", "", {}, b"")).body
    assert json.loads(exported)["format"] == "exposure-export/4"
    assert again.handle(Request("POST", "/_test/import", "", {}, exported)).status == 204
    assert get(again, "/summary", "as_of=8")[0] == 422
    assert get(Service(str(tmp_path / "again.jsonl")), "/summary", "as_of=8")[0] == 422
    reset(again)
    post(again, "feed", "/releases", {"package": "x", "version": "1.0.0", "day": 9}, "x")
    assert get(again, "/summary", "as_of=0")[0] == 200


def test_a_stage_3_export_imports_with_exact_retries_and_late_floors(tmp_path):
    """D-27: a stage-3 document keeps its history, but nothing may be dated back before its
    end: neither a scan nor `known`."""
    answers, document = earlier_quarter(tmp_path, 3)
    service = Service(str(tmp_path / "s4.jsonl"))
    assert service.handle(Request("POST", "/_test/import", "", {}, document)).status == 204
    for restarted in (False, True):
        if restarted:
            service = Service(str(tmp_path / "s4.jsonl"))
        retries = [post(service, *request) for request in EARLIER_REQUESTS]
        assert [[r.status, r.body.decode()] for r in retries] == answers
        assert "amended_day" not in json.loads(answers[1][1])["advisory"]
        assert get(service, "/summary", "as_of=4")[0] == 200
        assert get(service, "/summary", "as_of=9&known=8")[0] == 422
        assert get(service, "/summary", "as_of=9&known=9")[1]["exploited_open"] == 1
        late = post(service, "scanner", "/deployments/d1/scans", {"day": 8, "packages": []},
                    f"late{restarted}")
        assert (late.status, json.loads(late.body)["error"]["code"]) == (409, "stale_time")
    record = post(service, "feed", "/advisories/A1/amendments", {"day": 10, "severity": 10}, "m")
    assert json.loads(record.body)["advisory"]["amended_day"] == 10
    on_time = post(service, "scanner", "/deployments/d1/scans", {"day": 9, "packages": []}, "s")
    assert on_time.status == 200
