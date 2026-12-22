# Planner: what it does and what each rule is worth (stage 3)

The planner (`exposure/planner.py`, with `exposure/requires.py` for requirements) picks each day's
upgrades. The score is the quarter's loss (spec §11): every day's weight of the exposures still
open once that day's plan is carried out. Lower is better. The number to beat is the stage-3
starting policy (spec, "A starting policy"), frozen in `bench/baseline.py`: the §14 walk with
rule 3 as an allowance, then, when a walk adds nothing, the smallest set of one deployment's
upgrades that closes some exposure.

## Reproduce

    PY=~/starfield-buildathon-2026/.venv/bin/python      # needs the kickoff checkout (KICKOFF=)
    nice $PY bench/run.py --seeds 1 2 3 4 5 6 7 8                       # all three profiles
    nice $PY bench/run.py --profile shared --seeds 1 2 3 4 5 6 7 8
    nice $PY bench/run.py --size largest --seeds 1 2 3 4
    nice $PY bench/timing.py                                            # speed, see below

`bench/sim.py` plays world_3's quarters (profiles `standard`, `shared`, `staggered`; imported from
the checkout) with the planner in place of the service, keeping one memo per quarter as the
service keeps one per state. world_3 raises on any break of rule 3 or 4, and none did.

"Gap" is the share of the starting policy's loss removed: `(baseline - ours) / baseline`.

## Result

Revision 53c4a79 (planner v1.1). Seeds 1-8 are the tuning seeds; there are no others yet for
stage 3 (the fill, the only part tuned, was chosen for speed and exactness, not for loss).

| Quarters | Seeds | Starting policy loss | Planner loss | Gap | Worst seed |
|---|---|---|---|---|---|
| standard, default (200 deployments, 90 days) | 1-8 | 1,476,873,621 | 956,581,799 | 35.23% | 25.42% |
| shared, default | 1-8 | 2,255,089,542 | 1,717,511,160 | 23.84% | 18.08% |
| staggered, default | 1-8 | 2,170,026,214 | 1,696,358,400 | 21.83% | 15.97% |
| all three, default | 1-8 | 5,901,989,377 | 4,370,451,359 | 25.95% | |
| standard, largest (300 deployments, 180 days) | 1-4 | 4,170,970,889 | not run yet | | |
| shared, largest | 1-4 | 5,115,425,776 | not run yet | | |
| staggered, largest | 1-4 | 5,103,115,169 | not run yet | | |

## What stage 3 added

* **Rule 3 as a mask.** Each package keeps, per release, the ranges it requires; a release a
  pair may move to is one that rule 3 allows with nothing else moving (`Rules.allowed`, a
  bitmask over the package's releases). Scores are per stretch of releases that the same
  advisories cover, and a stretch is worth its newest allowed release.
* **Upgrades of one deployment can still conflict** with each other (each is fine alone); the
  later ones are dropped (`_settle`) until rule 3 holds for what is left.
* **Rule 4 exactly.** Rule 4 now means sets of upgrades, so a slot may stay free only if no set
  that rule 3 lets join the plan would close an exposure. `Rules.closing` searches those sets:
  variables are the packages tied to the target by requirements (the connected component of the
  requirement graph at the running versions), domains are masks of releases, a forced-move
  variable is assigned most-constrained first (newest, or already bought, first), a signature
  dedupe stops equal subproblems, and a price limit cuts what the slots left cannot pay. It
  returns a set that fits the slots left, or none, or "out of nodes". The search is checked
  against brute force on 15,000 random small cases.
* **Bounded.** A plan spends at most 30,000 search nodes (`NODES`), counted rather than timed, so
  a plan depends only on its input. A search that finds a set is kept per deployment and reused
  until a release or requirement changes (a node count is charged again, so a warm plan equals a
  cold one). If the nodes run out the plan stops filling: rule 4 would then be unproved, which
  never happened in any quarter below or in any fuzz case.

## Experiments

One change at a time against the kept planner, over seeds 1-8 and the three profiles; kept only
if the total improved and no run broke a rule or exceeded the time limit.

| # | Change | Standard | Shared | Staggered | Kept |
|---|---|---|---|---|---|
| 0 | Stage-3 starting policy (`bench/baseline.py`) | 1,476,873,621 | 2,255,089,542 | 2,170,026,214 | baseline |
| 1 | v1: stage-2 greedy over allowed releases, rule-4 fill with `closing` | 956,581,799 | 1,717,511,160 | 1,696,358,400 | yes |
| 2 | v1.1: fill keeps sets per deployment, closing order per stretch (speed only) | same | same | same | yes (identical plans, 3 to 6 times faster) |

### Speed (planner alone, one core, ms median / slowest, `bench/timing.py`)

| Input | Open exposures | Cold | New day | After a new exploit flag |
|---|---|---|---|---|
| stage-2 shapes (four ecosystems) | 10,000 to 54,000 | 55-59 | 0.2 / 16 | 10-14 |
| trios (clusters of 3, bands of 5 versions) | 53,853 | 100 | 33 slowest | 17.5 / 21.8 |
| knots (clusters of 5) | 53,333 | 233 | 43 slowest | 14.8 / 27.8 |

## Stage 2's planner (carried over)

Everything below is stage 2's record (world_2, stage-2 starting policy). The rules still hold in
stage 3 for what they say; in stage 3 each is read over the releases rule 3 allows.

### Why it won there

Capacity is what limits the result, so what matters is what each slot buys. Over the default
quarters of seeds 1-8 a day has 14.7 slots on average and, after the plan, about 110 (deployment,
package) pairs (median 107) that could have been upgraded to close something. The slots go to
4.7 shared releases, which upgrade 49 pairs between them, and 9.8 plain upgrades. The starting
policy takes the oldest release that closes one exposure, on one deployment at a time: it leaves
the pair open to the package's other advisories, and it does not look for the release that many
deployments can share.

| Slots | as given | × 1.25 | × 2 | × 1000 |
|---|---|---|---|---|
| Planner loss, stage 2 (millions) | 164.6 | 126.0 | 74.5 | 58.7 |

### The rules in the planner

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

### Speed (stage 2)

All requests share one lock, so a plan must not redo the whole fleet's work (50 concurrent plans
within 1 s on 2 CPUs). `plan(inp, memo)` keeps what it worked out beside what it was worked out
from, and uses it again only while that still holds: each package's releases and advisories, and
each pair's scores, while the package and the pair are unchanged and the day has not changed
their weights; each upgrade record per deployment and release; the whole plan while every input
to it is unchanged: the latest plan, or the one made for the same weekday a week before. A plan
is the same with or without the memo, so a restart or an import cannot change it. The garbage
collector is paused while a plan is made.

### Stage 2 experiments (seeds 1-8, gap against the stage-2 starting policy; kept 62.51%)

| Change | Gap | Kept |
|---|---|---|
| Releases priced one deployment at a time (sharing only saves slots) | 57.58% | no: group pricing is the largest single gain |
| No free riders (rule 6) | 62.12% | no: riders stay |
| Shared releases' value × 0.7 / 0.85 / 1.2 / 1.5 / 3 against plain pairs | 62.15 / 62.53 / 62.44 / 62.13 / 59.70% | 1 stays |
| Clear release × 1 / 1.5 / 2.5 / 3, shared pairs (kept 2) | 61.12 / 62.37 / 62.39 / 62.15% | 2 |
| Clear release × 1 / 2.5 / 3, plain pairs (kept 2) | 60.74 / 62.55 / 62.26% | 2 |
| Overdue factor averaged over 3 / 14 days (kept 7) | 61.92 / 62.41% | 7 |
| Window wait 0.2 / 0.04 per day (kept 0.1) | 62.35 / 62.29% | 0.1 |
| Weigh an unexploited advisory's likelihood of exploitation, strength 0.15 / 0.3 / 0.5 / 1 | 62.56 / 62.59 / 62.68 / 62.35% | no: 0.5 is worse on seeds 101-108 |
| Spend slots left after rule 4 on upgrades that close nothing | 62.51 to 62.55% | no: 98.6% of slots are used already |

Stage 1's experiments (`stage-1/docs/OPTIMIZATION.md`, world_1) chose the plain target (most
weight, newest of equals, ranked by that total), the 7-day lookahead, the window wait, and
counting newly opened exposures.

## Checks

* world_3 checked rules 3 and 4 on every plan of every quarter above.
* `tests/builder`: 129 passed at 53c4a79.
* A scratch fuzzer on random worlds with requirements: 10,500 states (one-off and slowly
  changing), rules 3 and 4 checked by exhaustion, inputs in shuffled order, memo carried over
  against from nothing. All equal, no breaks.
