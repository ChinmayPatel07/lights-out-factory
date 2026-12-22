"""What each endpoint checks, decides and answers (spec §5-§11).

A state-changing endpoint is split in three: `parse` validates the body (422), `decide` checks the
state and returns the event to apply (or raises a refusal), and `respond_event` builds the answer from
the state after the event is applied. Reads have a single `read` step.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import validate as v
from .errors import conflict, invalid, not_found
from .jsontext import encode
from .planner import plan
from .state import State, team_caller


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

def parse_yank(body: Any) -> dict:
    """A yank body: a package in its ecosystem and one of its versions."""
    parsed = v.obj(body, "body", {"package": v.package, "version": v.version_text, "day": v.day},
                   {"ecosystem": v.ecosystem})
    parsed["package"] = v.package_of(parsed)
    parsed["key"] = v.version_key(parsed["package"][0], parsed["version"], "body.version")
    return parsed


def parse_release(body: Any) -> dict:
    """A release body: a yank's fields and what the release requires (stage 3)."""
    fields = body.get("requires", []) if isinstance(body, dict) else []
    without = {name: value for name, value in body.items() if name != "requires"} \
        if isinstance(body, dict) else body
    parsed = parse_yank(without)
    parsed["requires"] = v.requirements(*parsed["package"])(fields, "body.requires")
    return parsed


def _named(package) -> dict:
    return {"ecosystem": package[0], "package": package[1]}


def decide_release(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if state.release_text(body["package"], body["key"]) is not None:
        raise conflict("already_released", "that package and version are already released")
    return {"t": "release", **_named(body["package"]), "version": body["version"],
            "day": body["day"],
            "requires": [{"package": name, "range": published}
                         for name, published, _ in body["requires"]]}


def respond_release(state: State, event: dict) -> tuple[int, dict]:  # pylint: disable=unused-argument
    release = {"ecosystem": event["ecosystem"], "package": event["package"],
               "version": event["version"], "day": event["day"]}
    if "requires" in event:  # a stage-2 release answered without it; a retry repeats that
        release["requires"] = event["requires"]
    return 201, {"release": release}


def decide_yank(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    released = state.release_text(body["package"], body["key"])
    if released is None:
        raise conflict("unknown_release", "that package and version have not been released")
    if (body["package"], body["key"]) in state.yanked:
        raise conflict("already_yanked", "that release is already yanked")
    return {"t": "yank", **_named(body["package"]), "version": released, "day": body["day"]}


def respond_yank(state: State, event: dict) -> tuple[int, dict]:  # pylint: disable=unused-argument
    return 200, {"yank": {"ecosystem": event["ecosystem"], "package": event["package"],
                          "version": event["version"], "day": event["day"]}}


def parse_advisory(body: Any) -> dict:
    parsed = v.obj(body, "body", {
        "advisory_id": v.identifier, "package": v.package, "ranges": lambda value, where: value,
        "severity": v.integer(0, 100), "likelihood": v.integer(0, 1000), "day": v.day},
        {"ecosystem": v.ecosystem})
    parsed["package"] = v.package_of(parsed)
    parsed["ranges"] = v.ranges(parsed["package"][0])(parsed["ranges"], "body.ranges")
    return parsed


def decide_advisory(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if body["advisory_id"] in state.advisories:
        raise conflict("already_exists", "an advisory with that id exists")
    return {"t": "advisory", "advisory_id": body["advisory_id"], **_named(body["package"]),
            "ranges": [published for published, _ in body["ranges"]],
            "severity": body["severity"], "likelihood": body["likelihood"], "day": body["day"],
            "stage": 4}


def respond_advisory(state: State, event: dict) -> tuple[int, dict]:
    status = 201 if event["t"] == "advisory" else 200
    # Advisories and flags of stages 1-3 (imported) answer in their own shape, which a retry
    # repeats; this stage's events carry "stage" or are of a kind those stages did not have.
    revisions = "stage" in event or event["t"] in ("amendment", "withdrawal")
    return status, {"advisory": state.advisory_view(event["advisory_id"], revisions)}


def parse_day_only(body: Any) -> dict:
    return v.obj(body, "body", {"day": v.day})


def parse_exploited(body: Any) -> dict:
    parsed = v.obj(body, "body", {"day": v.day}, {"since": v.day})
    if parsed.get("since", 0) > parsed["day"]:
        raise invalid("since must be a day from 0 to day")
    return parsed


def _not_withdrawn(state: State, advisory_id: str) -> None:
    if state.advisory_logs[advisory_id].withdrawn_day is not None:
        raise conflict("withdrawn", "the advisory is withdrawn")


def decide_exploited(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    _not_withdrawn(state, params["id"])  # D-25: withdrawn, already_exploited, before_publication
    advisory = state.advisories[params["id"]]
    if advisory.exploited_day is not None:
        raise conflict("already_exploited", "the advisory is already flagged exploited")
    if body.get("since", advisory.published_day) < advisory.published_day:
        raise conflict("before_publication", "since is before the advisory's publication")
    return {"t": "exploited", "advisory_id": params["id"], **body, "stage": 4}


def read_advisory(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    return {"advisory": state.advisory_view(params["id"])}


# ---- amendments and withdrawals (stage 4) -------------------------------------------------------

def parse_amendment(body: Any) -> dict:
    parsed = v.obj(body, "body", {"day": v.day},
                   {"ranges": lambda value, where: value, "severity": v.integer(0, 100)})
    if len(parsed) == 1:
        raise invalid("an amendment needs ranges or severity")
    return parsed


def refine_amendment(state: State, params: dict, body: dict) -> dict:
    """Check the amended ranges in the ecosystem of the advisory the path names."""
    if "ranges" in body:
        ecosystem = state.advisories[params["id"]].package[0]
        body["ranges"] = v.ranges(ecosystem)(body["ranges"], "body.ranges")
    return body


def decide_amendment(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    _not_withdrawn(state, params["id"])
    event = {"t": "amendment", "advisory_id": params["id"], "day": body["day"]}
    if "ranges" in body:
        event["ranges"] = [published for published, _ in body["ranges"]]
    if "severity" in body:
        event["severity"] = body["severity"]
    return event


def decide_withdrawal(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    _not_withdrawn(state, params["id"])
    return {"t": "withdrawal", "advisory_id": params["id"], "day": body["day"]}


# ---- accepted risk (stage 4) --------------------------------------------------------------------

def parse_acceptance(body: Any) -> dict:
    parsed = v.obj(body, "body", {"deployment_id": v.identifier, "advisory_id": v.identifier,
                                  "until": v.day, "day": v.day})
    if parsed["until"] < parsed["day"]:
        raise invalid("until must be at least day")
    return parsed


def decide_acceptance(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if not visible_deployment(state, caller, body["deployment_id"]):  # D-25: a state refusal
        raise not_found(f"no deployment {body['deployment_id']!r}")
    if (body["deployment_id"], body["advisory_id"]) not in state.exposures:
        raise conflict("not_exposed", "the deployment has no open exposure to that advisory")
    return {"t": "acceptance", **body}


def respond_acceptance(state: State, event: dict) -> tuple[int, dict]:  # pylint: disable=unused-argument
    return 201, {"acceptance": {"deployment_id": event["deployment_id"],
                                "advisory_id": event["advisory_id"], "from": event["day"],
                                "until": event["until"]}}


# ---- deployments and scans (§8) -----------------------------------------------------------------

def parse_scan(body: Any) -> dict:
    return v.obj(body, "body", {"day": v.day, "packages": v.running_packages})


def decide_scan(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    for package, (text, version) in body["packages"].items():
        if state.release_text(package, version) is None:
            raise conflict("unknown_release",
                           f"{package[0]} {package[1]} {text} has not been released")
    return {"t": "scan", "deployment_id": params["id"], "day": body["day"],
            "packages": [[p[0], p[1], text] for p, (text, _) in sorted(body["packages"].items())]}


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
    return {"deployment": state.deployment_view(params["id"], _as_of(state, query.get("as_of")))}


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


# ---- freezes (stage 2) --------------------------------------------------------------------------

def parse_freeze(body: Any) -> dict:
    parsed = v.obj(body, "body", {"deployment_id": v.identifier, "from": v.day,
                                  "until": v.day, "day": v.day})
    if parsed["from"] < parsed["day"]:
        raise invalid("from must be at least day")
    if parsed["until"] < parsed["from"]:
        raise invalid("until must be at least from")
    return parsed


def decide_freeze(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if not visible_deployment(state, caller, body["deployment_id"]):  # D-12: a state refusal
        raise not_found(f"no deployment {body['deployment_id']!r}")
    return {"t": "freeze", **body}


def respond_freeze(state: State, event: dict) -> tuple[int, dict]:  # pylint: disable=unused-argument
    return 201, {"freeze": {name: event[name] for name in ("deployment_id", "from", "until",
                                                             "day")}}


# ---- plans (§10) --------------------------------------------------------------------------------

def parse_plan(body: Any) -> dict:
    return v.obj(body, "body", {"day": v.day, "slots": v.integer(0, 1000)})


def decide_plan(state: State, caller: str, params: dict, body: dict) -> dict:  # pylint: disable=unused-argument
    if body["day"] in state.plans:
        raise conflict("already_planned", "that day already has a plan")
    upgrades = plan(state.plan_input(body["day"], body["slots"]), state.plan_memo)
    return {"t": "plan", "day": body["day"], "slots": body["slots"],
            "upgrades": state.plan_views(upgrades)}


def prewarm_planner(state: State) -> None:
    """Fill the planner's memo for a replayed state before serving, so the first plans after a
    restart do not pay for it. The memo is keyed by content, so plans come out the same; the
    views of the upgrades it chose are kept too."""
    state.plan_views(plan(state.plan_input(state.highest_day, 1000), state.plan_memo))


def respond_plan(state: State, event: dict) -> tuple[int, str]:
    return 201, '{"plan":' + state.plans[event["day"]] + "}"


# ---- exposures and summary (§9, §11) ------------------------------------------------------------

def read_exposures(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    deployment_id = query.get("deployment_id")
    if deployment_id is not None and not visible_deployment(state, caller, deployment_id):
        raise not_found(f"no deployment {deployment_id!r}")
    limit = _limit(query.get("limit"))
    after = _after(query.get("after"))
    ecosystem = query.get("ecosystem")
    if ecosystem is not None:
        v.ecosystem(ecosystem, "ecosystem")
    as_of = _as_of(state, query.get("as_of"))
    known = _known(state, query.get("known"), as_of)
    if deployment_id is not None:
        deployment_ids = [deployment_id]
    elif role_of(caller) == "team":
        deployment_ids = state.team_deployments[caller.split(":", 1)[1]]
    else:
        deployment_ids = state.deployment_order
    exposures, more = state.exposure_page(deployment_ids, ecosystem, after, limit, as_of,
                                           known)
    return {"exposures": exposures, "has_more": more}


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


def _as_of(state: State, raw: str | None) -> int | None:
    """An `as_of` day (stage 3, D-18): ASCII digits naming a day from the history floor (D-19)
    to the highest accepted day."""
    return None if raw is None else _day_between(raw, "as_of", state.history_floor,
                                                 state.highest_day)


def _known(state: State, raw: str | None, as_of: int | None) -> int | None:
    """A `known` day (stage 4): with `as_of`, a day from `as_of` (and the floor an import left,
    D-27) to the highest accepted day."""
    if raw is None:
        return None
    if as_of is None:
        raise invalid("known needs as_of")
    return _day_between(raw, "known", max(as_of, state.late_floor), state.highest_day)


def _day_between(raw: str, name: str, low: int, high: int) -> int:
    digits = raw.lstrip("0") or "0"
    # Days are unbounded, so compare lengths before converting a long digit string.
    if not (raw.isascii() and raw.isdigit() and len(digits) <= len(str(high))) \
            or not low <= int(digits) <= high:
        raise invalid(f"{name} must be a day from {low} to {high}")
    return int(digits)


def read_summary(state: State, caller: str, params: dict, query: dict) -> dict:  # pylint: disable=unused-argument
    as_of = _as_of(state, query.get("as_of"))
    return state.summary_view(as_of, _known(state, query.get("known"), as_of))


# ---- the route table ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Route:  # pylint: disable=too-many-instance-attributes
    method: str
    pattern: str  # path with {id} for the one id segment
    roles: frozenset[str]
    check_path: Callable[[State, str, dict], None] | None = None
    read: Callable[[State, str, dict, dict], dict] | None = None
    parse: Callable[[Any], dict] | None = None
    # A body check that needs the state, such as the ecosystem of the advisory in the path.
    refine: Callable[[State, dict, dict], dict] | None = None
    decide: Callable[[State, str, dict, dict], dict] | None = None
    late: bool = False  # dated up to LATE_SCAN_DAYS before the highest accepted day (scans)


def _roles(*names: str) -> frozenset[str]:
    return frozenset(names)


ROUTES = (
    Route("POST", "/releases", _roles("feed"),
          parse=parse_release, decide=decide_release),
    Route("POST", "/yanks", _roles("feed"),
          parse=parse_yank, decide=decide_yank),
    Route("POST", "/freezes", _roles("ops", "team"),
          parse=parse_freeze, decide=decide_freeze),
    Route("POST", "/advisories", _roles("feed"),
          parse=parse_advisory, decide=decide_advisory),
    Route("POST", "/advisories/{id}/exploited", _roles("feed"), check_path=check_advisory,
          parse=parse_exploited, decide=decide_exploited),
    Route("POST", "/advisories/{id}/amendments", _roles("feed"), check_path=check_advisory,
          parse=parse_amendment, refine=refine_amendment, decide=decide_amendment),
    Route("POST", "/advisories/{id}/withdrawal", _roles("feed"), check_path=check_advisory,
          parse=parse_day_only, decide=decide_withdrawal),
    Route("POST", "/acceptances", _roles("ops", "team"),
          parse=parse_acceptance, decide=decide_acceptance),
    Route("GET", "/advisories/{id}", _roles("ops"), check_path=check_advisory,
          read=read_advisory),
    Route("POST", "/deployments/{id}/scans", _roles("scanner"), check_path=check_deployment,
          parse=parse_scan, decide=decide_scan, late=True),
    Route("POST", "/deployments/{id}/changes", _roles("ops"), check_path=check_deployment,
          parse=parse_change, decide=decide_change),
    Route("GET", "/deployments/{id}", _roles("ops", "team"), check_path=check_deployment,
          read=read_deployment),
    Route("POST", "/tokens", _roles("ops"),
          parse=parse_token, decide=decide_token),
    Route("POST", "/plans", _roles("ops"),
          parse=parse_plan, decide=decide_plan),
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



# The answer to each kind of event, built from the state right after it is applied. Replaying the
# journal reaches that same state, so an accepted change's answer need not be journalled (§12).
_RESPONDERS = {
    "release": respond_release, "yank": respond_yank, "freeze": respond_freeze,
    "advisory": respond_advisory, "exploited": respond_advisory,
    "amendment": respond_advisory, "withdrawal": respond_advisory,
    "acceptance": respond_acceptance, "scan": respond_deployment,
    "change": respond_deployment, "token": respond_token, "plan": respond_plan,
}


def respond_event(state: State, event: dict) -> tuple[int, str]:
    """The status and JSON text answering an event just applied."""
    status, payload = _RESPONDERS[event["t"]](state, event)
    return status, payload if isinstance(payload, str) else encode(payload)


def event_text(state: State, event: dict) -> str:
    """encode(event) for an event just applied; a plan's is assembled from its stored text."""
    if event["t"] == "plan":
        return '{"t":"plan",' + state.plans[event["day"]][1:]
    return encode(event)
