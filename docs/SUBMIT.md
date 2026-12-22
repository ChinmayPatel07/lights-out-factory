# Submission runbook

Deadline extended to Tue Dec 22, 12:00 PM ET (17:00 UTC). The organisers ask for submission at least an hour early, so start this runbook by 9:30 AM ET on Tuesday and submit by 11:00 AM.

## 1. Stop point

At 9:30 AM ET on Tuesday, or earlier if the lead posts its final report, take whatever stage the seats reached.
Do not type in the room. Note the time and the last stage the verifier accepted.

## 2. Download the room

Band → Exposure room → ⋮ → Open in Band → ⋮ → Download → Download full session.
Save it as `~/band-work/result/room.json` and do not edit it.

## 3. Usage, X-ray and commit (Terminal on the Mac)

```bash
cd ~/band-work/result
git status --short                      # should be clean apart from room.json
find stage-* -name .git -maxdepth 2     # must print nothing

cd ~/starfield-buildathon-2026
.venv/bin/python -m harness usage ~/band-work --out ~/band-work/result/usage.json

cd ~/band-work/result
git remote add origin https://github.com/ChinmayPatel07/lights-out-factory.git
git pull origin main --allow-unrelated-histories --no-rebase --no-edit -X theirs
~/starfield-buildathon-2026/.venv/bin/python tools/xray.py room.json --repo . --out docs/xray.html
git add room.json usage.json docs/xray.html
git commit -m "Add room log, usage and Factory X-ray"
git push -u origin main                 # username ChinmayPatel07, password = the GitHub token
```

Copy the summary that `xray.py` prints. It holds the numbers for README.md, FACTORY.md and the deck.

## 4. Check the public repo from scratch

```bash
cd /tmp && rm -rf lof && git clone https://github.com/ChinmayPatel07/lights-out-factory.git lof
cd ~/starfield-buildathon-2026
.venv/bin/python -m harness check /tmp/lof --track exposure
.venv/bin/python -m harness run --track exposure --repo /tmp/lof --stage 2 --out /tmp/lof-run --mode isolated
```

`check` must pass. The run should print `claimed stage: 2` (or higher).

## 5. Fill the TODOs

README.md and FACTORY.md have TODO rows. Fill them from the X-ray summary and the harness run:
delivery time, tokens by model, handoffs, rejections and acceptances, commits by seat, stage reached.

## 6. Deck (PDF, 6 slides)

1. **Lights-Out Factory.** Five Claude Code seats in Band built the Exposure service from one dispatch. Stage reached, delivery time.
2. **Design.** Lead (Sonnet) plans and decides. Builder (Opus) owns the service. Designer owns the dashboard and contract tests. Optimizer owns the planner. Verifier rejects or accepts with evidence. One flow diagram.
3. **Bad result caught.** Stage 1: the designer's review found four defects the official checker passed (non-ASCII import dropped the connection, a 5,000-digit limit dropped it, OPTIONS/HEAD gave 501 HTML). The lead rejected, the builder fixed, regression tests were committed. Stage 2: the verifier rejected a 259 MB export that took 2.4–2.9 s against a 1 s limit.
4. **Planner quality.** Quarter loss against the spec's starting policy: −56.7% on tuning seeds, −52.6% on seeds never used for tuning, −59.1% on the largest quarters. Plan time 7.7 ms against 21 ms at full volume.
5. **Cost and time.** Tokens by model from usage.json, room cost, delivery time, and the usage-limit pauses with how they were handled (no messages sent).
6. **What we would change.** A plan that does not pause on usage limits. Stage results and the X-ray screenshot.

## 7. Video (at most 5 minutes, YouTube, unlisted is fine)

- 0:00 Who we are and the one-line idea.
- 0:20 The Band room: the dispatch, then scroll through seats handing off by @handle.
- 1:30 The stage-1 rejection: designer's four defects, lead's rejection, builder's fix.
- 2:30 The dashboard running from `stage-2` (`docker build` and `docker run`, open `/dashboard`).
- 3:20 `docs/xray.html`: handoff matrix, timeline, rejections.
- 4:10 Results, cost, and the usage-limit pauses stated plainly. Close.

## 8. Submit

Event hub: the public repo URL, the deck PDF and the video link. Then restore the global Claude setup:

```bash
mv ~/.claude/CLAUDE.md.hackathon-off ~/.claude/CLAUDE.md
```
