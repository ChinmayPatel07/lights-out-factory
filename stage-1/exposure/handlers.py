"""What each endpoint checks, decides and answers (spec §5-§11).

A state-changing endpoint is split in three: `parse` validates the body (422), `decide` checks the
state and returns the event to apply (or raises a refusal), and `respond` builds the answer from the
state after the event is applied. Reads have a single `read` step.
"""

import bisect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import validate as v
from .errors import conflict, invalid, not_found
from .planner import plan
from .state import State, team_caller
from .versions import format_version


def role_of(caller: str) -> str:
    return caller.split(":", 1)[0]


# ---- path ids ---------------------------------------------------------------------------------

def visible_deployment(state: State, caller: str, deployment_id: str) -> bool:
    record = state.deployments.get(deployment_id)
    if record is None:
        return False
    return role_of(caller) != "team" or caller == team_caller(record.team_id)


def check_deployment(state: State, caller: str, params: dict) -> None:
    if not visible_deployment(state, caller, params["id"]):
        raise not_found(f"no deployment {params['id']!r}")


def check_advisory(state: State, caller: str, params: dict) -> None:  # pylint: disable=unused-argument
    if params["id"] not in state.advisories:
        raise not_found(f"no advisory {params['id']!r}")


# ---- releases and advisories (§6, §7) -----------------------------------------------------------

def parse_release(body: Any) -> dict:
    return v.obj(body, "body", {"package": v.package, "version": v.version, "day": v.day})


def decide_release(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if (body["package"], body["version"]) in state.release_set:
        raise conflict("already_released", "that package and version are already released")
    return {"t": "release", "package": body["package"],
            "version": format_version(body["version"]), "day": body["day"]}


def respond_release(state: State, event: dict) -> tuple[int, dict]:  # pylint: disable=unused-argument
    return 201, {"release": {"package": event["package"], "version": event["version"],
                             "day": event["day"]}}


def parse_advisory(body: Any) -> dict:
    return v.obj(body, "body", {
        "advisory_id": v.identifier, "package": v.package, "ranges": v.items(v.range_, 1, 10),
        "severity": v.integer(0, 100), "likelihood": v.integer(0, 1000), "day": v.day})


def decide_advisory(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if body["advisory_id"] in state.advisories:
        raise conflict("already_exists", "an advisory with that id exists")
    ranges = [{"introduced": _optional(r.introduced), "fixed": _optional(r.fixed)}
              for r in body["ranges"]]
    return {"t": "advisory", "advisory_id": body["advisory_id"], "package": body["package"],
            "ranges": ranges, "severity": body["severity"], "likelihood": body["likelihood"],
            "day": body["day"]}


def respond_advisory(state: State, event: dict) -> tuple[int, dict]:
    return 201, {"advisory": state.advisory_view(event["advisory_id"])}


def parse_day_only(body: Any) -> dict:
    return v.obj(body, "body", {"day": v.day})


def decide_exploited(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if state.advisories[params["id"]].exploited_day is not None:
        raise conflict("already_exploited", "the advisory is already flagged exploited")
    return {"t": "exploited", "advisory_id": params["id"], "day": body["day"]}


def respond_exploited(state: State, event: dict) -> tuple[int, dict]:
    return 200, {"advisory": state.advisory_view(event["advisory_id"])}


def read_advisory(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    return {"advisory": state.advisory_view(params["id"])}


# ---- deployments and scans (§8) -----------------------------------------------------------------

def parse_scan(body: Any) -> dict:
    return v.obj(body, "body", {"day": v.day, "packages": v.running_packages})


def decide_scan(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    for package, version in body["packages"].items():
        if (package, version) not in state.release_set:
            raise conflict("unknown_release",
                           f"{package} {format_version(version)} has not been released")
    return {"t": "scan", "deployment_id": params["id"], "day": body["day"],
            "packages": [[p, format_version(ver)] for p, ver in sorted(body["packages"].items())]}


def parse_change(body: Any) -> dict:
    parsed = v.obj(body, "body", {"day": v.day},
                   {"criticality": v.integer(1, 5), "windows": v.windows})
    if len(parsed) == 1:
        raise invalid("a change needs criticality or windows")
    return parsed


def decide_change(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    return {"t": "change", "deployment_id": params["id"], **body}


def respond_deployment(state: State, event: dict) -> tuple[int, dict]:
    return 200, {"deployment": state.deployment_view(event["deployment_id"])}


def read_deployment(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    return {"deployment": state.deployment_view(params["id"])}


# ---- tokens (§5) --------------------------------------------------------------------------------

def parse_token(body: Any) -> dict:
    parsed = v.obj(body, "body", {"token": v.text, "day": v.day},
                   {"role": _token_role, "team_id": v.identifier})
    if ("role" in parsed) == ("team_id" in parsed):
        raise invalid("name exactly one of role or team_id")
    return parsed


def _token_role(value: Any, where: str) -> str:
    if value not in ("feed", "scanner"):
        raise invalid(f"{where} must be 'feed' or 'scanner'")
    return value


def decide_token(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if "team_id" in body:
        if body["team_id"] not in state.teams:
            raise not_found(f"no team {body['team_id']!r}")
        holder = team_caller(body["team_id"])
    else:
        holder = body["role"]
    if body["token"] in state.used_tokens:
        raise conflict("token_taken", "that token is or was held by a caller")
    return {"t": "token", "caller": holder, "token": body["token"], "day": body["day"]}


def respond_token(state: State, event: dict) -> tuple[int, dict]:  # pylint: disable=unused-argument
    holder = event["caller"]
    named = ({"team_id": holder.split(":", 1)[1]} if role_of(holder) == "team"
             else {"role": holder})
    return 200, {"token": {**named, "day": event["day"]}}


# ---- plans (§10) --------------------------------------------------------------------------------

def parse_plan(body: Any) -> dict:
    return v.obj(body, "body", {"day": v.day, "slots": v.integer(0, 1000)})


def decide_plan(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if body["day"] in state.plans:
        raise conflict("already_planned", "that day already has a plan")
    upgrades = plan(state.plan_input(body["day"], body["slots"]))
    return {"t": "plan", "day": body["day"], "slots": body["slots"],
            "upgrades": [{"deployment_id": u.deployment_id, "package": u.package,
                          "version": format_version(u.version)} for u in upgrades]}


def respond_plan(state: State, event: dict) -> tuple[int, dict]:
    return 201, {"plan": state.plans[event["day"]]}


# ---- exposures and summary (§9, §11) ------------------------------------------------------------

def read_exposures(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    deployment_id = query.get("deployment_id")
    if deployment_id is not None and not visible_deployment(state, caller, deployment_id):
        raise not_found(f"no deployment {deployment_id!r}")
    limit = _limit(query.get("limit"))
    after = _after(query.get("after"))
    if deployment_id is not None:
        keys = state.deployment_exposure_keys(deployment_id)
    elif role_of(caller) == "team":
        team_id = caller.split(":", 1)[1]
        keys = [key for d in sorted(state.deployments) if state.deployments[d].team_id == team_id
                for key in state.deployment_exposure_keys(d)]
    else:
        keys = state.exposure_keys()
    start = 0 if after is None else bisect.bisect_right(keys, after)
    keys = keys[start:start + limit + 1]
    return {"exposures": [state.exposure_view(k) for k in keys[:limit]],
            "has_more": len(keys) > limit}


def _limit(raw: str | None) -> int:
    if raw is None:
        return 100
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 3) or not 1 <= int(raw) <= 500:
        raise invalid("limit must be an integer from 1 to 500")
    return int(raw)


def _after(raw: str | None) -> tuple[str, str] | None:
    if raw is None:
        return None
    parts = raw.split("/")
    if len(parts) != 2 or not all(v.is_id(p) for p in parts):
        raise invalid("after must be <deployment_id>/<advisory_id>")
    return parts[0], parts[1]


def read_summary(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    return state.summary_view()


def _optional(version) -> str | None:
    return None if version is None else format_version(version)


# ---- the route table ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Route:  # pylint: disable=too-many-instance-attributes
    method: str
    pattern: str  # path with {id} for the one id segment
    roles: frozenset[str]
    check_path: Callable[[State, str, dict], None] | None = None
    read: Callable[[State, str, dict, dict], dict] | None = None
    parse: Callable[[Any], dict] | None = None
    decide: Callable[[State, str, dict, dict], dict] | None = None
    respond: Callable[[State, dict], tuple[int, dict]] | None = None


def _roles(*names: str) -> frozenset[str]:
    return frozenset(names)


ROUTES = (
    Route("POST", "/releases", _roles("feed"),
          parse=parse_release, decide=decide_release, respond=respond_release),
    Route("POST", "/advisories", _roles("feed"),
          parse=parse_advisory, decide=decide_advisory, respond=respond_advisory),
    Route("POST", "/advisories/{id}/exploited", _roles("feed"), check_path=check_advisory,
          parse=parse_day_only, decide=decide_exploited, respond=respond_exploited),
    Route("GET", "/advisories/{id}", _roles("ops"), check_path=check_advisory,
          read=read_advisory),
    Route("POST", "/deployments/{id}/scans", _roles("scanner"), check_path=check_deployment,
          parse=parse_scan, decide=decide_scan, respond=respond_deployment),
    Route("POST", "/deployments/{id}/changes", _roles("ops"), check_path=check_deployment,
          parse=parse_change, decide=decide_change, respond=respond_deployment),
    Route("GET", "/deployments/{id}", _roles("ops", "team"), check_path=check_deployment,
          read=read_deployment),
    Route("POST", "/tokens", _roles("ops"),
          parse=parse_token, decide=decide_token, respond=respond_token),
    Route("POST", "/plans", _roles("ops"),
          parse=parse_plan, decide=decide_plan, respond=respond_plan),
    Route("GET", "/exposures", _roles("ops", "team"), read=read_exposures),
    Route("GET", "/summary", _roles("ops"), read=read_summary),
)


def match(method: str, path: str) -> tuple[Route, dict] | None:
    """The route for a method and path, with the path's id; None when nothing matches."""
    segments = path.split("/")
    for route in ROUTES:
        pattern = route.pattern.split("/")
        if route.method != method or len(pattern) != len(segments):
            continue
        params = {}
        for want, got in zip(pattern, segments):
            if want == "{id}":
                params["id"] = got
            elif want != got:
                break
        else:
            return route, params
    return None

