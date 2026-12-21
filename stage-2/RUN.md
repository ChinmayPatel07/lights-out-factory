# Running the Exposure service (stage 1)

Needs only Docker. From this folder (`stage-1/`):

```sh
docker build -t exposure-s1 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-s1
```

The service listens on `0.0.0.0:$PORT` and answers `GET /health` with `200` once ready.
It needs no outbound network at run time; Python's standard library is its only dependency.

## State

State is kept in an append-only journal at `$DATA_DIR/journal.jsonl` (default
`/var/lib/exposure`), fsynced before each response. It survives a container restart, including a
kill. To keep it across containers, mount a volume there: `-v exposure-data:/var/lib/exposure`.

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
- `exposure/risk.py` — running totals by fix-by day behind `GET /summary`.
- `exposure/validate.py`, `versions.py` — body validators, versions and ranges.
- `exposure/journal.py` — durable journal. `transfer.py` — signed export/import (§13).
- `exposure/model.py`, `planner.py` — the planner's interface and the planner.
