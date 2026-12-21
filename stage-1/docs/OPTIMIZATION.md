# Planner: what it does and what each rule is worth

The planner (`exposure/planner.py`) picks each day's upgrades. The score is the quarter's loss
(spec §11): every day's weight of the exposures still open once that day's plan is carried out.
Lower is better. The number to beat is the starting policy of spec §14 (`bench/baseline.py`).

## Reproduce

    PY=~/starfield-buildathon-2026/.venv/bin/python      # needs the kickoff checkout (KICKOFF=)
    nice $PY bench/run.py --seeds 1 2 3 4 5 6 7 8
    nice $PY bench/run.py --seeds 101 102 103 104 105 106 107 108
    nice $PY bench/run.py --size largest --seeds 1 2 3 4
    $PY bench/timing.py

`bench/run.py` keeps one memo per quarter, as the service keeps one per state.
`bench/sim.py` plays world_1's quarters (imported from the checkout) with the planner in place of
the service; world_1 raises on any break of rules 3 or 4, and none did.

"Gap" below is the share of the starting policy's loss removed: `(baseline - ours) / baseline`.

## Result

| Quarters | Seeds | Starting policy loss | Planner loss | Mean gap | Worst seed |
|---|---|---|---|---|---|
| default (200 deployments, 90 days) | 1-8 (used for tuning) | 559,009,321 | 241,658,125 | 56.73% | 51.84% |
| default | 101-108 (not used for tuning) | 531,800,328 | 249,258,090 | 52.59% | 46.19% |
| largest (300 deployments, 180 days) | 1-4 | 909,589,164 | 374,552,215 | 59.06% | 54.00% |

## Speed

All requests share one lock, so a plan must not redo the whole fleet's work. `plan(inp, memo)`
keeps each (deployment, package) evaluation beside what it was worked out from (the deployment,
its open exposures, the package's releases and advisories) and uses it again while all of that
compares equal and the day has not changed its weights. A plan is the same with or without the
memo, so a restart or an import (which start a new one) cannot change it.

One plan, one core, ms as median / slowest (`bench/timing.py`):

| Input | Open exposures | Starting policy | Cold | Warm: same day | Warm: new day | Warm: after a scan |
|---|---|---|---|---|---|---|
| busiest day of a largest quarter | 6,012 | 6.1 / 6.4 | 3.2 / 4.0 | 0.2 / 0.2 | 0.5 / 1.7 | 0.2 / 0.2 |
| spec §2's full volume in every dimension | 9,274 | 18 / 20 | 17 / 34 | 1.0 / 1.1 | 1.4 / 4.7 | 1.1 / 1.1 |
| worst case: everything exposed, no release clears a pair, all dated day 0 | 54,000 | 327 / 366 | 97 / 99 | 1.2 / 1.3 | 1.3 / 64 | 1.3 / 1.4 |

The slow "new day" is one on which most pairs' weights change at once, which takes exposures that
all opened on the same day. In the verifier's shape of that (54,000 open, plans for days 11 to 60),
the fifty plans take 152 ms in total and the slowest 14 ms.

A simpler overdue rule (a factor that steps once, k days before the fix-by day, instead of
averaging the week) would recompute less, and was tried for that reason. It lost loss on all three
groups of quarters, so the average stays:

| Lookahead | Seeds 1-8 | Seeds 101-108 | Largest 1-4 |
|---|---|---|---|
| average over 7 days (kept) | 56.73% | 52.59% | 59.06% |
| step, k = 0 / 1 / 2 | 54.91 / 55.77 / 56.11% | 50.69 / 51.20 / 51.62% | 57.69 / 58.34 / 58.48% |
| step, k = 3 / 4 / 5 / 7 | 56.23 / 55.96 / 55.82 / 55.09% | 51.84 / 51.86 / 51.84 / 51.21% | 58.70 / 58.53 / 58.37 / 57.70% |

## Why it wins

Demand far exceeds capacity: on a typical day 300 to 700 (deployment, package) pairs could be
closed and there are 36 slots (12 at weekends). So what matters is what each slot buys. The
starting policy takes the oldest release that fixes one advisory, which leaves the pair's other
advisories open and the pair exposed to the next one. The planner ranks pairs by everything one
upgrade closes and moves to the newest such release.

## The rules in the planner

1. Target: the release that closes the most weight, less the weight of any exposure it would
   newly open (another advisory's range can start above the running version); among equals, the
   newest.
2. Rank by that net weight (not by the heaviest single exposure).
3. The overdue factor is averaged over the coming 7 days, so an exposure about to pass its fix-by
   day is taken before it does.
4. Rank × (1 + 0.1 × (days to the deployment's next window − 1)).
5. A pair that the upgrade leaves partly exposed (some fix not released yet) ranks at half.
6. Every closable pair is a candidate whatever its weight, so rule 4 of the spec holds.

## Experiments

All on default quarters, seeds 1-8. Mean gap and worst seed against the starting policy.

### 1. Target and ranking

| Change | Mean | Worst | Kept |
|---|---|---|---|
| Target closing most weight, ranked by heaviest exposure | 47.31% | 44.51% | no |
| Oldest release fixing the heaviest, ranked by total closed | 12.42% | 4.53% | no |
| Target closing most weight (newest of equals), ranked by total closed | 51.14% | 45.08% | **yes** (rules 1, 2) |

### 2. Looking ahead (each added to the 51.14% policy)

| Change | Mean | Worst | Kept |
|---|---|---|---|
| Overdue factor averaged over the next 3 / 5 / 7 / 10 / 14 days | 52.49 / 53.06 / 53.09 / 52.66 / 52.01% | 47.24 / 47.49 / 47.04 / 46.28 / 45.99% | **7 days** |
| ... over 30 / 60 / 120 days | 50.85 / 48.30 / 45.71% | 45.67 / 42.73 / 39.00% | no: overrates severe, short-dated items |
| Expected exploitation from likelihood and age, strength 0.3 / 1 | 51.33 / 50.64% | 46.22 / 45.18% | no: +0.2 at best, and nothing (56.21%) once rules 3-5 are in |
| Rank × (days to next window)^0.5 / ^1 (on the 60-day variant, 48.30%) | 47.37 / 38.89% | 42.34 / 32.58% | no: too strong |
| Rank × (1 + b (wait − 1)), b = 0.05 / 0.1 / 0.15 / 0.25 | 51.98 / 52.40 / 52.55 / 52.13% | 46.00 / 47.43 / 48.07 / 48.14% | **b = 0.1** (rule 4) |
| Bonus per release jumped, strength 2 / 10 / 40 | 51.08 / 50.45 / 47.84% | 45.20 / 44.69 / 43.46% | no |
| Bonus for the package's advisory volume, 0.5 / 2 / 8 | 50.65 / 49.51 / 42.62% | 44.35 / 43.81 / 35.77% | no |
| Spend spare slots on upgrades that close nothing | 50.94% | 44.96% | no: only 25 spare slots a quarter |
| Partly cleared pairs × 0.25 / 0.5 / 0.65 / 0.8 | 53.45 / 53.39 / 52.99 / 52.34% | 48.14 / 47.72 / 47.54 / 46.22% | **0.5** (rule 5) |

### 3. Combined (rules 1-6, then one change at a time)

| Change | Mean | Worst | Kept |
|---|---|---|---|
| Rules 1-6 | 56.32% | 51.17% | **yes** |
| Without rule 5 | 53.93% | 48.63% | no |
| Without rule 4 | 55.09% | 49.02% | no |
| Look 5 / 10 days ahead (b = 0.15) | 56.14 / 55.84% | 51.44 / 50.17% | no |
| Rule 5 factor 0.1 / 0.25 / 0.8 | 55.58 / 56.34 / 55.12% | 49.76 / 51.37 / 49.97% | no: 0.25 ties with 0.5 |
| Penalty in proportion to the weight left open, instead of a flat factor | 55.82% at best | 50.74% | no |
| Rank by heaviest exposure instead of total | 52.92% | 48.12% | no |
| b = 0.05 / 0.3 | 56.03 / 55.32% | 51.02 / 50.38% | no |
| Penalty for packages with many advisories (wait and batch), 0.5 / 2 | 56.54 / 56.98% | 51.51 / 52.15% | not yet: needs a check on fresh seeds |

The committed code of rules 1-6 scored 56.30% (it breaks exact ties differently from the
experiment code).

### 4. Not opening new exposures (revision after accb5db)

Rules 1-6 counted only what an upgrade closes. A newest release can sit inside a range that starts
above the running version and whose fix is not out, so the upgrade opened a fresh exposure.
Subtracting that weight (rule 1) is better on 19 of the 20 quarters and level on the other:

| Quarters | Before | After |
|---|---|---|
| default, seeds 1-8 | 56.30% (worst 51.17%) | 56.73% (worst 51.84%) |
| default, seeds 101-108 | 52.00% (worst 45.72%) | 52.59% (worst 46.19%) |
| largest, seeds 1-4 | 58.67% (worst 53.09%) | 59.06% (worst 54.00%) |

Kept.
