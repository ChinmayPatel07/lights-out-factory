# Planner: what it does and what each rule is worth

The planner (`exposure/planner.py`) picks each day's upgrades. The score is the quarter's loss
(spec §11): every day's weight of the exposures still open once that day's plan is carried out.
Lower is better. The number to beat is the stage-2 starting policy (spec, "A starting policy"),
frozen in `bench/baseline.py`.

## Reproduce

    PY=~/starfield-buildathon-2026/.venv/bin/python      # needs the kickoff checkout (KICKOFF=)
    nice $PY bench/run.py --seeds 1 2 3 4 5 6 7 8
    nice $PY bench/run.py --seeds 101 102 103 104 105 106 107 108
    nice $PY bench/run.py --size largest --seeds 1 2 3 4
    nice $PY bench/timing.py

`bench/sim.py` plays world_2's quarters (four ecosystems, yanks, freezes; imported from the
checkout) with the planner in place of the service, keeping one memo per quarter as the service
keeps one per state. world_2 raises on any break of rules 3 or 4, and none did.

"Gap" is the share of the starting policy's loss removed: `(baseline - ours) / baseline`.

## Result

| Quarters | Seeds | Starting policy loss | Planner loss | Gap | Worst seed |
|---|---|---|---|---|---|
| default (200 deployments, 90 days) | 1-8 (used for tuning) | 439,177,912 | 164,640,792 | 62.51% | 56.43% |
| default | 101-108 (not used for tuning) | 419,268,127 | 159,003,866 | 62.08% | 54.99% |
| largest (300 deployments, 180 days) | 1-4 (not used for tuning) | 607,503,450 | 203,367,866 | 66.52% | 62.24% |

Seeds 1-8, one by one:

| Seed | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| Starting policy (millions) | 86.3 | 33.5 | 54.5 | 59.7 | 59.7 | 34.0 | 57.4 | 53.9 |
| Planner (millions) | 37.6 | 14.1 | 18.9 | 15.7 | 21.2 | 14.1 | 24.1 | 18.8 |
| Gap | 56.4% | 58.0% | 65.3% | 73.7% | 64.5% | 58.5% | 57.9% | 65.1% |

## Why it wins

Capacity is what limits the result, so what matters is what each slot buys. Over the default
quarters of seeds 1-8 a day has 14.7 slots on average and, after the plan, about 110 (deployment,
package) pairs (median 107) that could have been upgraded to close something. The slots go to
4.7 shared releases, which upgrade 49 pairs between them, and 9.8 plain upgrades. The starting
policy takes the oldest release that closes one exposure, on one deployment at a time: it leaves
the pair open to the package's other advisories, and it does not look for the release that many
deployments can share.

The same planner with more slots (seeds 1-8) shows how much capacity still matters:

| Slots | as given | × 1.25 | × 2 | × 1000 |
|---|---|---|---|---|
| Planner loss (millions) | 164.6 | 126.0 | 74.5 | 58.7 |

## The rules in the planner

1. **Plain package, one (deployment, package) per slot:** the target is the release that closes
   the most weight less the weight of any exposure it would newly open (the newest among equals),
   and the pair is ranked by that weight.
2. **Shared package, one release per slot:** a release is worth what every deployment that may
   be upgraded today gains by it, beyond the releases already bought. The most valuable of those
   and of the plain pairs is bought next, until the slots are spent. That value only shrinks as
   releases are bought, so buying the best each time is sure of at least 63% (1 − 1/e) of the
   best value the day's slots could buy.
3. **Weight:** spec §11's, with the overdue factor averaged over the coming 7 days, so an exposure
   about to pass its fix-by day is taken before it does.
4. **Window wait:** × (1 + 0.1 × (days to the deployment's next window − 1)).
5. **Clear release:** × 2 when the upgrade leaves the pair with no exposure (no advisory covers
   the release).
6. **Free riders:** a bought release that no advisory covers takes along every other deployment
   running an older version of the package that may be upgraded today. It costs no slot, and a
   later advisory is less likely to find them.
7. **Rule 4 of the spec:** while slots remain, every pair that an upgrade could still close gets
   one, least harmful first; exposed pairs that a bought release closes ride it.

Yanked releases are never in the planner's input and frozen deployments are skipped.

## Speed

All requests share one lock, so a plan must not redo the whole fleet's work (item 4: 50
concurrent plans within 1 s on 2 CPUs). `plan(inp, memo)` keeps what it worked out beside what it
was worked out from, and uses it again only while that still holds:

* each package's releases and advisories, and each pair's scores, while the package and the pair
  are unchanged and the day has not changed their weights; pairs with the same exposures share
  one score list;
* each upgrade record, per deployment and release;
* the whole plan while every input to it is unchanged: the latest plan, or the one made for the
  same weekday a week before (who may be upgraded goes by weekday).

A plan is the same with or without the memo, so a restart or an import (which start a new one)
cannot change it. The garbage collector is paused while a plan is made: a plan creates no
reference cycle, and collections meanwhile rescanned the whole state.

Planner alone, one core, ms as median / slowest (`bench/timing.py`):

| Input | Open exposures | Starting policy | Cold | Same day | New day | After a new exploit flag |
|---|---|---|---|---|---|---|
| busiest day of a largest quarter | 5,738 | 5.8 / 6.3 | 5.1 / 5.3 | 0.1 / 0.1 | 1.4 / 2.3 | 0.9 / 1.7 |
| full volume, mostly recent versions | 10,062 | 17.7 / 18.1 | 45 / 46 | 0.1 / 0.2 | 0.2 / 16 | 10 / 11 |
| full volume, hardly two alike | 48,778 | 175 / 188 | 36 / 36 | 0.1 / 0.2 | 0.2 / 13 | 8.2 / 8.9 |
| everything exposed | 54,000 | 511 / 523 | 34 / 35 | 0.2 / 0.2 | 0.2 / 12 | 7.1 / 7.5 |

Cold is a first plan with no memo, as after a restart; then, with the memo, the same day again,
each of the 50 days after, and 30 plans each after one more advisory is flagged.

In Docker (2 CPUs, 3 GiB), on the verifier's hardest load cases
(`tests/verifier/test_load.py -k hardly`: about 48,000 open exposures whose ranges, versions and
fix-by days hardly repeat; 50 plans for days 7 to 56 at once after a restart), worst reply in
seconds over the verifier's run and mine:

| Ecosystems | A window every day | A day off, a different one per deployment |
|---|---|---|
| plain | 0.28 to 0.29 | 0.25 to 0.27 |
| heron | 0.61 to 0.68 | 0.58 to 0.77 |
| all four | 0.53 | 0.61 to 0.79 |

The day off is the worst case: consecutive days then have different deployments to upgrade, so
each day is planned anew. Some of the 50 requests can arrive late and be refused as `stale_time`;
with all 50 accepted one at a time, the heron case with a day off needs 1.03 s of server work
(planner 0.56 s, median 11.6 ms a plan), so a run that refuses none can come near the 1 s limit.
On the other load shapes, fifty days at once take 0.30 s and the mixed load 0.24 s.

## Experiments

Stage 2, seeds 1-8, one change at a time against the kept planner (loss 164,640,792, gap 62.51%).
A change was kept only if it clearly did better on these seeds and held up on seeds 101-108.

### Shared slots (new in stage 2)

| Change | Gap | Loss against kept | Kept |
|---|---|---|---|
| Releases priced one deployment at a time (sharing only saves slots) | 57.58% | +13.2% (101-108: +13.6%, worse on every seed) | no: group pricing is the largest single gain |
| No free riders (rule 6) | 62.12% | +1.06% (101-108: +1.62%, worse on every seed) | no: riders stay |
| Shared releases' value × 0.7 / 0.85 / 1.2 / 1.5 / 3 against plain pairs | 62.15 / 62.53 / 62.44 / 62.13 / 59.70% | +0.98 / −0.06 / +0.18 / +1.01 / +7.49% | 1 stays |

### Weights and timing

| Change | Gap | Kept |
|---|---|---|
| Clear release × 1 / 1.5 / 2.5 / 3, shared pairs (kept 2) | 61.12 / 62.37 / 62.39 / 62.15% | 2 |
| Clear release × 1 / 2.5 / 3, plain pairs (kept 2) | 60.74 / 62.55 / 62.26% | 2 (2.5 is noise) |
| Overdue factor averaged over 3 / 14 days (kept 7) | 61.92 / 62.41% | 7 |
| Window wait 0.2 / 0.04 per day (kept 0.1) | 62.35 / 62.29% | 0.1 |
| No window wait for shared pairs | 62.02% | no |
| Own window wait for shared pairs, 1 / 0.33 / 0.17 per day | 62.50 / 62.59 / 62.53% | no: noise |

### Ideas not kept

| Change | Gap | Why not |
|---|---|---|
| Weigh an unexploited advisory's likelihood of exploitation, strength 0.15 / 0.3 / 0.5 / 1 | 62.56 / 62.59 / 62.68 / 62.35% | 0.5 is worse on 101-108 (61.89% against 62.08%) |
| Weigh an exposure an upgrade would open at 0.5 / 2 of one it closes | 62.53 / 62.50% | noise |
| Scale a partial upgrade by 0.25 / 0.5 / 0.75 while an announced fix is not out | 62.02 / 62.50 / 62.51% | no gain |
| Spend slots left after rule 4 on upgrades that close nothing | 62.51 to 62.55% | the planner already uses 98.6% of the slots |
| Shared wait 0.33 per day with shared value × 1.3 | 62.60% | mixed seed by seed on 101-108 (62.08%) |

### Carried over from stage 1

Stage 1's experiments (`stage-1/docs/OPTIMIZATION.md`, world_1) chose the plain target (most
weight, newest of equals, ranked by that total: 47% to 51%), the 7-day lookahead (against 3 to
120 days), the window wait, and counting newly opened exposures.

## Checks

* world_2 checked rules 3 and 4 on every plan of every quarter above.
* A scratch fuzzer, at this version: 6,000 random small states against a brute-force check of
  rules 3 and 4 and a plain reference greedy, with inputs in shuffled order; and 60,000 plans on
  slowly changing states, memo carried over against from nothing, rules checked. All equal, no
  breaks. The plans also match the previous version's on 690 days of the load-test states.
