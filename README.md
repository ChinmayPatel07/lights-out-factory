# Dark Factory: five seats, one dispatch

Entry for the Starfield Labs **Dark Factory Hackathon** with BAND. Track: **exposure**.

A five-seat Band Desktop factory (lead, builder, designer, optimizer, verifier) built the Exposure service from the specifications with one human message and no steering.


## Results

| Stage | Folder | Shipped checks, isolated mode | Notes |
|---|---|---|---|
| 1 | `stage-1/` | Accepted by the verifier; harness `claimed stage: 1` in host and isolated mode | Four defects the checker passed were caught in review and fixed |
| 2 | `stage-2/` | Accepted by the verifier; harness `claimed stage: 2`; dashboard checked at 1280 and 360 px | Known limit D-17: 50 plans at the largest test shape took 1.19 s |
| 3 | `stage-3/` | Accepted at `3214bb2`: 72 of 72 checklist items; harness `claimed stage: 3` in host and isolated mode | 363 verifier, 154 contract and 136 builder tests; import 7.63 s (limit 10 s) |
| 4 | `stage-4/` | Harness `claimed stage: 4` on the shipped checks (host mode); run stopped at 10:38 AM ET before the verifier's verdict | Not accepted by our verifier. Its load test still failed two cases (import 14.3 s against 10 s; one reads mix 1.05 s against 1 s). Planner −67% loss vs the starting policy, −73% on held-out seeds |

Planner quality, loss against the specification's starting policy on the same seeds (lower is better): stage 1 −56.7% (−52.6% on seeds never used for tuning); stage 3 −64% to −87% by profile on the verifier's own runs. Details in `stage-N/docs/OPTIMIZATION.md`.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, setup, design choices, costs, how it catches bad work |
| `mandates/` | One generic instruction file per seat, each naming its harness and model |
| `room.json` | The full Band room download of the submitted run, unchanged |
| `usage.json` | Tokens and time per model, from `harness usage` |
| `stage-N/` | The service as it stood at the end of stage N: source, `Dockerfile`, `RUN.md` |
| `docs/xray.html` | **Factory X-ray**: who did what, every handoff and rejection, a timeline of the run, built from `room.json` and the Git history |
| `tools/xray.py` | The script that builds the X-ray (standard library only): `python3 tools/xray.py room.json --repo . --out docs/xray.html` |

Everything under `stage-N/` was written by the seats in the Band room. `README.md`, `FACTORY.md`, `docs/` and `tools/` were written by the team.

## Run a stage

Follow `stage-N/RUN.md`. Each stage folder is a complete service on its own.

## Team

Chinmay Patel

Deck: [docs/deck.pdf](docs/deck.pdf). Factory X-ray: [docs/xray.html](docs/xray.html). Room log: `room.json`. Token usage: `usage.json`.
