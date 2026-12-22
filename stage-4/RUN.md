# Running the Exposure service (stage 4)

Needs only Docker. From this folder (`stage-4/`):

```sh
docker build -t exposure-s4 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-s4
```

The service listens on `0.0.0.0:$PORT` and answers `GET /health` with `200` once ready.
It needs no outbound network at run time; Python's standard library is its only dependency.

## Dashboard

Open `http://localhost:8080/dashboard` in a browser, paste the ops token from the reset and press
**Open**. The page and its assets (`/dashboard/dashboard.css`, `/dashboard/dashboard.js`) are
served by the service itself and need no token; the page reads `GET /summary` and
`GET /exposures` with the token you enter.

## State

State is kept in an append-only journal at `$DATA_DIR/journal.jsonl` (default
`/var/lib/exposure`), fsynced before each response. It survives a container restart, including a
kill. To keep it across containers, mount a volume there: `-v exposure-data:/var/lib/exposure`.

Reads with `as_of` (`GET /exposures`, `/summary`, `/deployments/{id}`) come from a history kept
alongside the state and rebuilt from the same journal, so they survive restarts and imports.
Facts are ordered by day and then by the order the service accepted them. That order is kept in
the journal, so `known` reads (what was known at the end of a day), amendments, withdrawals,
flags dated back with `since`, late scans (up to 14 days back) and acceptances all survive a
restart and an export/import.

`GET /_test/export` returns the journal compressed (zlib, base64) and signed
(`exposure-export/4`). `POST /_test/import` accepts documents exported by this service and by the
stage-3, stage-2 and stage-1 services (up to 1 GiB of request body). After importing an earlier
stage's document, a scan dated before the highest day it records is `409 stale_time`, and `known`
cannot go below that day. A stage-1 or stage-2 document requires nothing of any release, and
`as_of` cannot go below that day either. A later export keeps these floors; a reset clears them.

## Without Docker

Python 3.12 or later:

```sh
PORT=8080 DATA_DIR=./data python -m exposure.server
```

## Layout

- `exposure/server.py` — HTTP server and entry point.
- `exposure/service.py` — request pipeline: check order (§4), retries (§12), journal.
- `exposure/handlers.py` — each endpoint's validation, decision and response; the route table.
- `exposure/state.py` — state, events and exposure episodes; read views with `as_of`/`known`.
- `exposure/fleet.py` — each deployment's scans and settings, each advisory's revisions.
- `exposure/history.py` — per-day timelines and day totals behind `as_of` and `known`.
- `exposure/via.py` — top-level packages (`via`).
- `exposure/risk.py` — running totals by fix-by day, exploitation and acceptance behind
  `GET /summary`.
- `exposure/jsontext.py` — the compact JSON form of answers and journal lines.
- `exposure/errors.py` — error answers. `requires.py` — rule 3 of stage 3 for plans.
- `exposure/validate.py` — body validators. `versions.py` — version grammar and order per ecosystem.
- `exposure/journal.py` — durable journal. `transfer.py` — signed export/import (§13).
- `exposure/static.py`, `exposure/static/` — the dashboard and its files.
- `exposure/model.py`, `planner.py` — the planner's interface and the planner.
- `exposure/writeorder.py` — the queue that applies writes in order.
- `tests/` — the tests of each seat; `bench/` — the planner's benchmark.

## Tests

With Python 3.12 and `pytest`, from this folder:

```sh
python -m pytest tests/builder tests/optimizer        # in process, no server needed
PORT=8080 DATA_DIR=$(mktemp -d) python -m exposure.server &
BASE_URL=http://127.0.0.1:8080 python -m pytest tests/contract
BASE_URL=http://127.0.0.1:8080 python -m pytest tests/verifier   # IMAGE=exposure-s4 for restarts
```
