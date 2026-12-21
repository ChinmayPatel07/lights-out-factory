# Dark Factory: five seats, one dispatch

Entry for the Starfield Labs **Dark Factory Hackathon** with BAND. Track: **exposure**.

A five-seat Band Desktop factory (lead, builder, designer, optimizer, verifier) built the Exposure service from the specifications with one human message and no steering.

> Lines marked **TODO** are filled after the run.

## Results

| Stage | Folder | Shipped checks, isolated mode | Notes |
|---|---|---|---|
| 1 | `stage-1/` | TODO | |
| 2 | `stage-2/` | TODO | |
| 3 | `stage-3/` | TODO | |
| 4 | `stage-4/` | TODO | |

Planner quality on the stage simulator: TODO (our loss versus the specification's starting policy, same seeds, from `stage-N/docs/OPTIMIZATION.md`).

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
