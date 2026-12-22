"""Release requirements (stage 3, D-17): validation, the release record and what plans read."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# pylint: disable=wrong-import-position
from exposure.model import Range, Requirement
from exposure.service import Request, Service
from exposure.versions import key

TOKENS = {"feed": "feed-tok", "scanner": "scan-tok", "ops": "ops-tok"}


@pytest.fixture(name="service")
def fresh_service(tmp_path):
    service = Service(str(tmp_path / "journal.jsonl"))
    body = {"teams": [{"team_id": "t1", "token": "team-tok"}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                             "windows": [0, 1, 2, 3, 4, 5, 6]}],
            "feed_token": TOKENS["feed"], "scanner_token": TOKENS["scanner"],
            "ops_token": TOKENS["ops"]}
    service.handle(Request("POST", "/_test/reset", "", {}, json.dumps(body).encode()))
    return service


def release(service, body, key_="k"):
    answer = service.handle(Request("POST", "/releases", "", {
        "authorization": "Bearer feed-tok", "idempotency-key": key_}, json.dumps(body).encode()))
    return answer.status, json.loads(answer.body)


def test_requires_is_recorded_as_given_and_defaults_to_empty(service):
    requires = [{"package": "libz", "range": {"introduced": "1.2.0", "fixed": "2.0.0"}},
                {"package": "abc", "range": {"introduced": None, "fixed": None}}]
    status, body = release(service, {"ecosystem": "wren", "package": "app", "version": "2.1.0",
                                     "day": 3, "requires": requires}, "a")
    assert status == 201
    assert body["release"]["requires"] == requires
    status, body = release(service, {"package": "app", "version": "1.0.0", "day": 3}, "b")
    assert (status, body["release"]["requires"]) == (201, [])
    state = service._state  # pylint: disable=protected-access
    wanted = (Requirement(("wren", "libz"), Range(key("wren", "1.2.0"), key("wren", "2.0.0"))),
              Requirement(("wren", "abc"), Range(None, None)))
    assert state.plan_input(3, 1).requirements[("wren", "app")][key("wren", "2.1.0")] == wanted
    assert state.plan_input(3, 1).requirements[("plain", "app")][key("plain", "1.0.0")] == ()


@pytest.mark.parametrize("requires", [
    None, {}, "libz",
    [{"package": "app", "range": {"introduced": None, "fixed": None}}],          # itself
    [{"package": "libz", "range": {"introduced": None, "fixed": None}}] * 2,      # twice
    [{"package": f"p{i}", "range": {"introduced": None, "fixed": None}} for i in range(11)],
    [{"package": "libz"}],
    [{"package": "libz", "range": {"introduced": None}}],
    [{"package": "libz", "range": {"introduced": None, "fixed": None}, "ecosystem": "wren"}],
    [{"package": "Libz", "range": {"introduced": None, "fixed": None}}],
    [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "1.0.0"}}],
    [{"package": "libz", "range": {"introduced": "1.0", "fixed": None}}],           # not wren
    [{"package": "libz", "range": None}],
])
def test_invalid_requires_is_refused(service, requires):
    status, body = release(service, {"ecosystem": "wren", "package": "app", "version": "2.1.0",
                                     "day": 3, "requires": requires})
    assert (status, body["error"]["code"]) == (422, "validation_failed")


def test_ten_requirements_on_packages_without_releases_are_accepted(service):
    requires = [{"package": f"p{i}", "range": {"introduced": None, "fixed": "1.0.0"}}
                for i in range(10)]
    assert release(service, {"package": "app", "version": "1.0.0", "day": 0,
                             "requires": requires})[0] == 201


def test_a_yank_takes_no_requires(service):
    release(service, {"package": "app", "version": "1.0.0", "day": 0}, "r")
    answer = service.handle(Request("POST", "/yanks", "", {
        "authorization": "Bearer feed-tok", "idempotency-key": "y"},
        json.dumps({"package": "app", "version": "1.0.0", "day": 0, "requires": []}).encode()))
    assert answer.status == 422
