# Stage 1 decisions

Ambiguities settled inside the band, from the specification.

- **D-1 Stack.** Python 3.12 (`python:3.12-alpine`), standard library only. Reason: nothing to download at run time, and the simulator is Python, so the planner can be benchmarked in-process. One process, a threaded HTTP server (listen backlog >= 128), one lock around state.
- **D-2 Durability.** A write is durable (fsync; e.g. SQLite `synchronous=FULL` or an fsynced journal) before its response is sent. §2 requires surviving a kill.
- **D-3 Which responses a key stores.** Only those decided at or after the "repeated key" step of §4: successes and `stale_time`/state refusals (including 404 unknown team in `/tokens`, which names a team in the body). 401, 403, path 404 and 422 come earlier and are not stored, so the same key may be used again after them.
- **D-4 "Same body".** Equal parsed JSON (object key order and whitespace ignored). "Path" is the URL path without query.
- **D-5 Idempotency header.** Validated at the "body" step (422).
- **D-6 Reset** also clears stored retry responses and token history (it replaces all state).
- **D-7 Query parameters of `GET /exposures`.** `deployment_id` is an id check: unknown, malformed or another team's -> 404, checked before `limit`/`after` (422). `limit` is ASCII digits only. `after` is split after percent-decoding into exactly two valid ids and compared as the pair (deployment_id, advisory_id); it need not name an existing exposure. Unknown query parameters are ignored (the unknown-field rule is about bodies).
- **D-8 `/tokens` echo** is `{"token":{"role":...,"day":...}}` for feed/scanner and `{"token":{"team_id":...,"day":...}}` for a team.
- **D-9 Unknown route or method** -> `404 not_found`.
- **D-10 `windows`** are reported in the order they were given.
- **D-11 Export integrity.** The document carries a format marker and a keyed digest (key fixed in the image, so another instance of the same image can import it); any altered or foreign document is 422.

# Stage 2 decisions

- **D-12 Freeze targets.** The deployment id is in the body, so unknown/other team's deployment (404) is a state-step refusal: after repeated key and stale_time, and stored for retries (as D-3 does for /tokens). A malformed id is 422.
- **D-13 Teams and keys.** A team's freeze keys are scoped to the team, not its token.
- **D-14 `ecosystem` query.** Checked with limit/after (422) after the deployment_id 404; an empty value is 422. The dashboard's "every ecosystem" option sends no parameter.
- **D-15 Dashboard reads.** `GET /summary` (ops only) decides whether a token is the ops token; refresh uses the token of the last successful open. Errors other than a non-ops token use a separate element, not `dashboard-error`.
- **D-16 Versions in plans.** An upgrade names the release text as released.

# Stage 3 decisions

- **D-17 `requires` shape.** Each entry is exactly {package, range}; a range is exactly {introduced, fixed}. Any other field (incl. `ecosystem`) or `requires: null` is 422. Order is kept as given.
- **D-18 `as_of` text.** ASCII digits only; checked after the id check (404) and after limit/after. On `GET /deployments/{id}` after the path 404.
- **D-19 History floor.** After importing a stage-1 or stage-2 document the floor is that document's highest accepted day; stage-3 exports carry it; reset clears it.
- **D-20 Requirements of yanked releases** still apply to a deployment running them.
- **D-21 `via`** follows requirement edges whether or not the range holds ("requires" is defined without it); a cycle no top-level package reaches gives [].
- **D-22 Load shapes.** verifier fixes its timing shapes (full volume, simulator-like and uniform worst case) before the first verdict; shapes invented afterwards are recorded as notes unless they show a real defect.
- **D-23 Order of waiting plan requests.** 50 plans on 50 distinct days at 1,000 slots on the full churned fleet cannot all be computed within 1 s on one core in any order, and the spec bounds each request to 1 s. Requests that are in flight together have no defined order, so the service may pick among those already waiting. Rule: the next waiting POST to run is the head of the queue if it is not a plan; if the head is a plan, it is the plan with the highest day among the plan requests waiting at the head (ties: arrival order). Every other write keeps its place and plans never pass an earlier non-plan write. Nothing is held back to collect more requests, nothing is dropped, and every answer is what some serial order of those requests gives (a lower day after a higher one is 409 stale_time, answered at once without planning). Sequential clients are unaffected.
