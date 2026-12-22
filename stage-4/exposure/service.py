"""The request pipeline: checks in the order of §4, retries (§12), and durable state (§2).

Writes (every POST) run one at a time, in the order of writeorder (D-23), so each decides on a
consistent state; nothing else changes the state. The state lock is held by
reads, and by a change only while it applies its event, builds its answer and writes it to the
journal: a change is on disk before anyone can observe it, and a read never waits for a plan
being worked out, since working it out only reads the state.
"""

import gc
import json
import threading
import traceback
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote

from . import handlers, static, transfer, writeorder
from .errors import ApiError, conflict, invalid, not_found
from .journal import Journal
from .jsontext import encode
from .state import State, StoredResponse, parse_reset


@dataclass
class Request:
    method: str
    path: str
    query: str
    headers: dict[str, str]  # lower-case names
    body: bytes


@dataclass
class Response:
    status: int
    body: bytes = b""
    content_type: str = "application/json"


def plan_day(request: Request) -> int | None:
    """The day a write asks to plan, or None when it is not a well-formed plan request."""
    if request.path != "/plans":
        return None
    try:
        day = json.loads(request.body).get("day")
    except (ValueError, AttributeError, RecursionError):
        return None
    return day if type(day) is int else None  # pylint: disable=unidiomatic-typecheck


def error_response(error: ApiError) -> Response:
    return Response(error.status, encode(error.body()).encode("utf-8"))


def parse_json(body: bytes) -> object:
    def refuse_constant(name: str) -> None:
        raise ValueError(name)
    try:
        parsed = json.loads(body.decode("utf-8"), parse_constant=refuse_constant)
        # A string with a lone surrogate (e.g. "\ud800") is not text and could not be stored.
        json.dumps(parsed, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:  # UnicodeError is a ValueError
        raise invalid("the body is not valid JSON") from exc
    return parsed


def replay(lines: list[str]) -> State | None:
    """The state a journal describes: a reset line followed by applied requests.

    A line holds the request's event, if it changed anything, and what a retry must repeat. The
    answer to an accepted change is null there: replay rebuilds it from the state the event leaves.
    """
    if not lines:
        return None
    gc.disable()  # replay only adds objects; cycle collection would rescan them over and over
    try:
        state = _replay(lines)
        # The replayed state lives on; keep it out of later collections, whose first full pass
        # would otherwise stall the next request for the whole heap. It holds no cycles, so
        # dropping it later (reset, import) still frees it by reference counting.
        gc.freeze()
        return state
    finally:
        gc.enable()


def _replay(lines: list[str]) -> State:
    state = State(parse_reset(json.loads(lines[0])["reset"]))
    for line in lines[1:]:
        record = json.loads(line)
        if "floor" in record:  # where an imported earlier stage's quarter ended (D-19)
            state.history_floor = record["floor"]
            continue
        if "late_floor" in record:  # no late scan or `known` before it (D-27)
            state.late_floor = record["late_floor"]
            continue
        caller, key, path, body, status, response = record["i"]
        if record["e"] is not None:
            state.apply(record["e"])
            if response is None:
                response = handlers.respond_event(state, record["e"])[1]
        state.remember(caller, key, StoredResponse(path, body, status, response))
    return state


class Service:
    def __init__(self, journal_path: str):
        self._writes = writeorder.WriteQueue()
        self._state_lock = threading.Lock()
        self._journal = Journal(journal_path)
        lines = self._journal.load()
        self._state = replay(lines)
        self._exporter = transfer.Exporter(lines)
        # Only on restart: an import must finish within its own limit and stays lazy.
        if self._state is not None:
            try:
                handlers.prewarm_planner(self._state)
            except Exception:  # pylint: disable=broad-exception-caught
                traceback.print_exc()  # a cold memo is slower, never wrong: keep starting

    def handle(self, request: Request) -> Response:
        if request.method == "GET":
            page = static.lookup(request.path)
            if page is not None:  # the dashboard needs no token and no state
                return Response(200, page[1], page[0])
        try:
            if request.method == "GET":
                with self._state_lock:
                    answer = self._route(request)
            else:
                with self._writes.turn(plan_day(request)):
                    answer = self._route(request)
            if isinstance(answer, Response):
                return answer
            # A read's payload is built fresh for this request, so it is encoded after the lock
            # is released, while other requests go ahead.
            return Response(200, encode(answer).encode("utf-8"))
        except ApiError as error:
            return error_response(error)
        except Exception:  # pylint: disable=broad-exception-caught
            # Never drop a connection or answer without the error shape (§4).
            traceback.print_exc()
            return error_response(ApiError(500, "internal", "the request could not be handled"))

    # ---- routing --------------------------------------------------------------------------

    def _route(self, request: Request) -> Response | dict:
        """The response to a change or test endpoint, or the payload a read returns."""
        path = request.path
        if (request.method, path) == ("GET", "/health"):
            return Response(200, b'{"status":"ok"}')
        if (request.method, path) == ("POST", "/_test/reset"):
            return self._reset(request)
        if (request.method, path) == ("GET", "/_test/export"):
            return Response(200, self._exporter.document())
        if (request.method, path) == ("POST", "/_test/import"):
            return self._import(request)
        found = handlers.match(request.method, path)
        if found is None:
            raise not_found("no such endpoint")
        route, params = found
        params = {name: unquote(value) for name, value in params.items()}
        caller = self._caller(request)
        if handlers.role_of(caller) not in route.roles:
            raise ApiError(403, "forbidden", "this caller may not make this call")
        if route.check_path is not None:
            route.check_path(self._state, caller, params)
        if route.read is not None:
            query = {name: values[0] for name, values in
                     parse_qs(request.query, keep_blank_values=True).items()}
            return route.read(self._state, caller, params, query)
        return self._change(route, request, caller, params)

    def _caller(self, request: Request) -> str:
        header = request.headers.get("authorization", "")
        token = header[len("Bearer "):] if header.startswith("Bearer ") else None
        caller = None if self._state is None or token is None \
            else self._state.token_callers.get(token)
        if caller is None:
            raise ApiError(401, "unauthenticated", "a known bearer token is required")
        return caller

    # ---- state changes --------------------------------------------------------------------

    def _change(self, route: handlers.Route, request: Request, caller: str,
                params: dict) -> Response:
        raw = parse_json(request.body)
        body = route.parse(raw)
        if route.refine is not None:
            body = route.refine(self._state, params, body)
        key = request.headers.get("idempotency-key")
        if key is None or not 1 <= len(key) <= 200:
            raise invalid("an Idempotency-Key header of 1 to 200 characters is required")
        canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"))
        state = self._state
        stored = state.responses.get((caller, key))
        if stored is not None:
            if (stored.path, stored.body) != (request.path, canonical):
                raise conflict("idempotency_key_reuse",
                               "this key was used with another request")
            return Response(stored.status, stored.response.encode("utf-8"))
        event = refusal = None
        try:
            earliest = state.earliest_day(route.late)
            if body["day"] < earliest:
                raise conflict("stale_time", f"day {body['day']} is before day {earliest}")
            event = route.decide(state, caller, params, body)  # reads only; may take long
        except ApiError as error:
            refusal = error
        with self._state_lock:
            if refusal is None:
                state.apply(event)
                status, response = handlers.respond_event(state, event)
            else:
                status, response = refusal.status, encode(refusal.body())
            state.remember(caller, key, StoredResponse(request.path, canonical, status, response))
            journalled = None if event is not None else response  # replay rebuilds an acceptance
            # As encode({"e": event, "i": ...}), reusing the event's text where a handler has it.
            self._record("".join((
                '{"e":', "null" if event is None else handlers.event_text(state, event), ',"i":',
                encode([caller, key, request.path, canonical, status, journalled]), "}")))
        return Response(status, response.encode("utf-8"))

    def _record(self, line: str) -> None:
        self._journal.append(line)
        self._exporter.add(line)

    def _start_over(self, lines: list[str], state: State | None) -> None:
        with self._state_lock:
            self._journal.rewrite(lines)
            self._exporter = transfer.Exporter(lines)
            self._state = state

    # ---- test endpoints -------------------------------------------------------------------

    def _reset(self, request: Request) -> Response:
        raw = parse_json(request.body)
        state = State(parse_reset(raw))
        self._start_over([encode({"reset": raw})], state)
        return Response(204)

    def _import(self, request: Request) -> Response:
        lines, stage = transfer.import_lines(parse_json(request.body))
        try:
            state = replay(lines)
        except (ApiError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise invalid("the export document cannot be restored") from exc
        if stage < 4 and state is not None:
            end = state.highest_day
            state.late_floor = end  # no late scan or `known` before its end (D-27)
            lines = lines + [encode({"late_floor": end})]
            if stage < 3:  # it kept no history: nothing before its end (D-19)
                state.history_floor = end
                lines.append(encode({"floor": end}))
        self._start_over(lines, state)
        return Response(204)
