# Running the Exposure service (stage 3)

Needs only Docker. From this folder (`stage-3/`):

```sh
docker build -t exposure-s3 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-s3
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

`GET /_test/export` returns the journal compressed (zlib, base64) and signed
(`exposure-export/3`). `POST /_test/import` accepts documents exported by this service and by the
stage-2 and stage-1 services (up to 1 GiB of request body). An earlier stage's document requires
nothing of any release, and `as_of` cannot go below the highest day it records; a stage-3 export
keeps that floor and a reset clears it.

## Without Docker

Python 3.12 or later:

```sh
PORT=8080 DATA_DIR=./data python -m exposure.server
```

## Layout

- `exposure/server.py` — HTTP server and entry point.
- `exposure/service.py` — request pipeline: check order (§4), retries (§12), journal.
- `exposure/handlers.py` — each endpoint's validation, decision and response; the route table.
- `exposure/state.py` — state, events and exposure lifecycle; read views.
- `exposure/history.py` — per-day timelines behind `as_of`. `via.py` — top-level packages (`via`).
- `exposure/risk.py` — running totals by fix-by day behind `GET /summary`.
- `exposure/jsontext.py` — the compact JSON form of answers and journal lines.
- `exposure/validate.py` — body validators. `versions.py` — version grammar and order per ecosystem.
- `exposure/journal.py` — durable journal. `transfer.py` — signed export/import (§13).
- `exposure/static.py`, `exposure/static/` — the dashboard and its files.
- `exposure/model.py`, `planner.py` — the planner's interface and the planner.
