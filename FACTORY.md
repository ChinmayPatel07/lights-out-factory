# FACTORY.md

A five-seat coding factory for Band Desktop. One human message starts it; the seats plan, build, measure, verify and report without further input. Everything in `mandates/` is generic: point the same five seats at a different specification and they work the same way.


## At a glance

| Seat | Owns | Harness | Model | Effort |
|---|---|---|---|---|
| **lead** | Turns a specification into a numbered acceptance checklist, splits it into parallel work items, decides when a stage is done | Claude Code | claude-sonnet-5-5 | high |
| **builder** | Server logic, storage, packaging; all product code outside the user interface and decision logic | Claude Code | claude-opus-5-5 | medium |
| **designer** | Every user-facing surface; contract tests when a stage has no interface | Claude Code | claude-sonnet-5-5 | medium |
| **optimizer** | Decision quality: beats the baseline policy the specification describes, measured on fixed seeds | Claude Code | claude-sonnet-5-5 | max |
| **verifier** | Independent tests written from the specification, clean builds, accept or reject with evidence | Claude Code | claude-sonnet-5-5 | high |

```
 human ──one dispatch──▶ lead ──checklist + full spec──▶ builder · designer · optimizer   (in parallel)
                                                               │
                                                               ▼
                                     verifier ── clean build, own tests, supplied checks, isolated mode
                                        │                         │
                                  reject with evidence      accept a named revision
                                  (back to the owner)              │
                                                                   ▼
                                                 lead: stage report, open next spec
```

## How to stand it up

1. Install Band Desktop, Docker, Git and Claude Code, and sign Claude Code in once in a terminal.
2. In Band Desktop, **Agents → New agent** five times. Name each seat exactly as its file in `mandates/` (`lead`, `builder`, `designer`, `optimizer`, `verifier`), load the file with **Choose instructions file**, pick Claude Code, the model and effort in the table above, permission mode **Auto**, and a working directory that contains both the result repository and the task material.
3. Make sure no global `~/.claude/CLAUDE.md` or saved memory is active: those are instructions the room does not show.
4. Create a room with the five seats, tag `@lead` once with the task (what to build, where, the specification paths and the check command), and leave the room alone.

The mandates never name a problem domain, endpoint, field or error code. Everything task-specific travels in that one dispatch message.

## Design choices and why

| Choice | Why | What it costs |
|---|---|---|
| **A written acceptance checklist before any code** | Sample tests cover only a few percent of what is graded; the checklist turns every sentence of the specification into a line someone must satisfy and someone else must check | A few minutes of lead time per stage |
| **Builder, designer and optimizer work in parallel from one checklist** | Interfaces are agreed first in the room, then built side by side, so no seat waits on another | More coordination messages |
| **The verifier writes its own tests while the builder works** | A reviewer who only re-runs the builder's checks inherits the builder's blind spots | Extra test code per stage |
| **Verdicts only on checks the verifier ran itself, on a named commit** | "Works on my machine" reports cannot pass review | One clean container build per handoff |
| **A dedicated optimizer seat** | Where outcomes are scored, a literal implementation of the baseline earns nothing above it. Decision logic lives in its own module and every change is measured on fixed seeds and kept only if it improves the average without breaking a rule or a time limit | One seat's quota; benchmark runs |
| **One shared handoff format** (to, work item, requirements, revision, evidence, next) | Any seat can pick up any piece of work, and the full task travels with every handoff | Longer messages |
| **Opus only on the builder** | Code quality matters most where the code is written; the other seats run Sonnet to stay inside a Pro plan's usage window | Builder turns are slower |
| **Effort matched to the job** | Max reasoning where strategy is decided (optimizer), high where requirements are read and checked (lead, verifier), medium elsewhere | Optimizer turns are the slowest |
| **Every seat commits under its own name** | The Git history and the room log can be read against each other | None |

## How the factory catches and recovers from bad work

- **Rejections carry evidence.** The verifier posts the failing checklist item, the exact command, the observed output and the expected behaviour from the specification. The fix comes back through the room with a new revision and a regression test.
- **Earlier stages are re-checked on every handoff.** A stage that breaks an earlier one is rejected.
- **Silent seats are re-sent the full handoff, then reassigned.**
- **Late failures get the smallest fix**, never a redesign, and the next stage never starts on top of a failing one.
- **If the band is truly blocked**, the lead records the blocker and the evidence as the stage outcome instead of asking the human.

### Bad work caught in practice (toy track, before the submitted run)

| What went wrong | Caught by | Outcome |
|---|---|---|
| A deeply nested request body crashed the service container | verifier | Rejected; builder bounded the input before parsing; verifier re-ran its tests and accepted |
| A cut-off request still changed state | optimizer, reviewing outside its own area | Reported to builder, fixed, re-verified |

That run reached `claimed stage: 1` in both host and isolated mode with no human input after the dispatch.

### Bad work caught in the submitted run

| What went wrong | Caught by | Outcome |
|---|---|---|
| Stage 1: non-ASCII import, a 5,000-digit limit and OPTIONS/HEAD dropped the connection or answered 501 HTML; the official checker passed them | designer review | Lead rejected; builder fixed all four with regression tests |
| Stage 1: replies sent as two writes stalled under delayed ACK in Docker | builder | Fixed before handoff |
| Stage 2: a full quarter exported as 259 MB in 2.4–2.9 s (limit 1 s) and could not be re-imported | verifier | Rejected; export became 7.5 MB in 0.07 s |
| Stage 3: the planner's search budget ran out and stopped at 1,499 of 8,540 upgrades, breaking rule 4 | verifier | Refused to accept it as a documented limit; optimizer fixed the search |
| Stage 3: 50 cold plans 1.3–1.6 s, import 13 s | verifier | Lock split, cross-day memo and decision D-23; all passed with margin |
| Stage 4: summary and exposure list disagreed after two late scans | verifier | Builder fixed it with a regression test in 30 minutes |

## Measured cost and time

| Measure | Value |
|---|---|
| Delivery time, dispatch to stop | Dec 20 10:30 PM to Dec 22 10:38 AM ET; stage 3 accepted Dec 22 3:08 AM. About 6 hours of seat work; the rest was waiting on plan usage limits (see interruptions) |
| Delivery time, first to last seat message | 36 h 06 m (from `docs/xray.html`) |
| Output tokens by model (`usage.json`) | claude-sonnet-5-5: 3,128,824 in 9 sessions; claude-opus-5-5: 529,615 in 1 session |
| Cost | About $149 API-equivalent as shown by Band, run on a Claude Pro plan |
| Handoffs by @handle | 423 (matrix in `docs/xray.html`) |
| Rejections / acceptances | 13 rejections, 4 acceptances (stages 1–3 accepted; stage 4 had no verdict) |
| Commits | 109 |
| Messages / tool calls by seat | lead 46 / 659; builder 38 / 1,516; optimizer 30 / 3,118; verifier 39 / 1,057; designer 14 / 311 |

### Interruptions in the submitted run

| Time (ET) | What happened | What the human did |
|---|---|---|
| 10:38 PM | All five seats stopped with the Claude Pro plan's 5-hour usage limit error, just after the builder handed stage 1 to the lead | Nothing until the limit reset at 10:50 PM |
| 11:02 PM | The seats sat idle after the reset, waiting for a new message | Stopped and started the lead with Band's participant control (the two "System" lines in `room.json`). No message, instruction or hint was sent; the lead resumed from the room history on its own |
| 11:49 PM | The limit stopped the seats again, partway through stage 2 | Nothing until the reset at 3:50 AM |
| 3:50 AM | The seats were idle after the reset | Stopped and started the lead with Band's control. No message sent |
| 4:18 AM | The limit stopped the seats again, after the verifier rejected the first stage-2 revision | Nothing until the reset at 8:50 AM |
| 8:50 AM | The seats were idle after the reset | Stopped and started the lead with Band's control. No message sent |
| 9:45 AM | The limit stopped the seats again, after the verifier rejected stage 2 on plan time only | Nothing until the reset at 1:50 PM |
| 1:59 PM | The seats were idle after the reset | Stopped and started the lead with Band's control. No message sent |
| 6:52 PM, Dec 21 | Same | Stopped and started the lead. No message sent |
| 8:59 PM, Dec 21 | Limit hit at about 8:55 PM | Used the plan's one free limit reset, then stopped and started the lead. No message sent |
| 2:06 AM and 9:41 AM, Dec 22 | Same after each reset | Stopped and started the lead. No message sent |
| 10:38 AM, Dec 22 | Deadline | Stopped all agents with Band's control, stage 4 unfinished |

## What we tried or ruled out

| Tried or considered | What happened | Change |
|---|---|---|
| All seats on Opus (considered) | Five Opus seats would likely exhaust a Pro plan's 5-hour usage window early in an overnight run | Opus on the builder only; Sonnet elsewhere |
| Letting seats find the check tool themselves | Seats saw the system Python, too old for the event's checker | The dispatch names the checker's interpreter path; the mandates stay generic |
| Pro plan's 5-hour usage limit during the submitted run | All seats paused with an error at 10:38 PM and did not resume by themselves after the reset | The lead was stopped and started with Band's control, with no message sent; see the interruptions table above |
| A run on a laptop allowed to sleep | Work paused while the lid was closed | Mains power, lid open, `caffeinate` for the length of the run |
| Three seats, as in the sample mandates (considered) | No seat would own decision quality or the user interface | Five seats, each owning part of the result |

## Reusing it on another problem

Nothing in `mandates/` needs to change. Write a new dispatch message with the new specification, the result repository path and the check command, and send it to `@lead`. If the new problem has no scored outcome, the optimizer reviews and helps the verifier; if it has no user interface, the designer writes contract tests.
