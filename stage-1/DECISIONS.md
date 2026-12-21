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
