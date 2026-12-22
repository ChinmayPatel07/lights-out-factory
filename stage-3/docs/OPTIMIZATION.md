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
    nice $PY bench/run.py --seeds 101 102 103 104 105 106 107 108       # seeds no experiment saw
    nice $PY bench/timing.py                                            # speed, see below
    nice $PY -m pytest tests/optimizer                                  # rules 3 and 4, volume

`bench/sim.py` plays world_3's quarters (profiles `standard`, `shared`, `staggered`; imported from
the checkout) with the planner in place of the service, keeping one memo per quarter as the
service keeps one per state. world_3 raises on any break of rule 3 or 4, and none did.

"Gap" is the share of the starting policy's loss removed: `(baseline - ours) / baseline`.

## Result

v2.2 (the revision of this file). Seeds 1-8 (and 1-4 for the largest quarters) are the tuning
seeds: every experiment below ran on them. v1.1 is 53c4a79, the planner of the first stage-3
handoff; v2.1 is c0708a5.

| Quarters | Seeds | Starting policy loss | v1.1 loss | v2.1 loss | v2.2 loss | Gap | Worst seed |
|---|---|---|---|---|---|---|---|
| standard, default (200 deployments, 90 days) | 1-8 | 1,476,873,621 | 956,581,799 | 516,599,325 | 509,772,079 | 65.48% | 58.04% |
| shared, default | 1-8 | 2,255,089,542 | 1,717,511,160 | 547,717,884 | 540,733,076 | 76.02% | 70.83% |
| staggered, default | 1-8 | 2,170,026,214 | 1,696,358,400 | 502,959,644 | 498,006,112 | 77.05% | 69.35% |
| all three, default | 1-8 | 5,901,989,377 | 4,370,451,359 | 1,567,276,853 | 1,548,511,267 | 73.76% | |
| standard, largest (300 deployments, 180 days) | 1-4 | 4,170,970,889 | 2,742,209,573 | 1,026,513,440 | 1,016,064,216 | 75.64% | 71.44% |
| shared, largest | 1-4 | 5,115,425,776 | 3,701,332,116 | 982,611,829 | 965,321,332 | 81.13% | 76.45% |
| staggered, largest | 1-4 | 5,103,115,169 | 3,724,516,112 | 934,475,741 | 919,401,201 | 81.98% | 78.89% |
| all three, largest | 1-4 | 14,389,511,834 | 10,168,057,801 | 2,943,601,010 | 2,900,786,749 | 79.84% | |

Slowest plan in a quarter: 38 ms (default) and 80 ms (largest), against 1 s.

Seeds 101-108 (default quarters), which no experiment saw: starting policy 7,098,303,538, v2.2
1,558,816,517, a gap of 78.04% (standard 73.07%, worst seed 64.10%; shared 79.85%, worst 69.13%;
staggered 80.11%, worst 73.07%). The gap on the tuning seeds is 73.76%, so the tuning did not
flatter the planner.

## What stage 3 added

* **Rule 3 as a mask.** Each package keeps, per release, the ranges it requires; a release a
  pair may move to is one that rule 3 allows with nothing else moving (`Rules.allowed`, a
  bitmask over the package's releases). Scores are per stretch of releases that the same
  advisories cover, and a stretch is worth its newest allowed release.
* **Upgrades of one deployment can still conflict** with each other (each is fine alone); the
  later ones are dropped (`_settle`) until rule 3 holds for what is left.
* **Sets compete with the picks (v2).** A pair whose best release no upgrade allowed alone
  reaches (what requires the package, or what it requires, must move too) is closed by a set of
  upgrades of its deployment: the fewest, at most `MOVES` = 5, found by `Rules.closing` and kept
  for every deployment that runs the same versions of what is tied to the package
  (`_cheapest`). In a shared ecosystem the set's releases are bought once for every deployment
  that takes the same set, a bundle. When the picks use every slot, each set whose worth per
  slot beats the last picks it would displace is bought first (`_sets`, sets that cost nothing
  first), and the picks are made again with the slots left. v1 only used sets for rule 4 after
  the picks, which left the slots to single upgrades: 26% below the starting policy, against 73%.
* **Rule 4 exactly.** A slot may stay free only if no set that rule 3 lets join the plan would
  close an exposure (`_fill`). `Rules.closing` searches those sets: variables are the packages
  tied to the target by requirements (the connected component of the requirement graph at the
  running versions), domains are masks of releases, the most constrained package is assigned
  next (newest release, or an already bought one, first), a signature dedupe stops equal
  subproblems, and a price limit cuts what the slots left cannot pay. It returns a set that fits
  the slots left, or none, or "out of nodes". The search is checked against brute force on
  random small cases (`tests/optimizer`, and 12,000 + 40,000 case fuzz runs on several seeds).
* **Bounded.** A plan spends at most 30,000 search nodes (`NODES`), counted rather than timed, so
  a plan depends only on its input. A search that finds a set is kept per deployment and reused
  until a release or requirement changes (its node count is charged again, so a warm plan equals
  a cold one). If the nodes run out the fill stops and rule 4 is no longer guaranteed
  (`STATS["short"]` counts it).
* **Bundle riders (v2.2).** When the picks use every slot rule 4 asks nothing, but a set whose
  releases the plan buys already costs no slot, and the starting policy takes it (its walk goes
  on after the slots are gone, at no cost). The verifier's case: three slots buy a bundle of
  three packages for one deployment, five more run the same old versions; v2.1 upgraded one,
  the starting policy all six. `_fill` now also runs with the slots taken, but only for pairs
  of a shared package some release of which the plan buys, takes a set only if it costs nothing
  (the search allows nothing else) and closes weight (`_worth`), and spends a search budget of
  its own, `RIDE_NODES` = 1,000, on the pairs with the most to gain first. v2.1 upgrades 3 of
  the 18; v2.2 all 18, for the same 3 slots.

### The budget ran out at volume (found in the timing round, fixed in c0708a5)

At ac488e5 and 53c4a79 the 30,000 nodes ran out on the verifier's densest shapes (300
deployments, 30 packages each, requirement bands that force bundles), and the fill stopped after
1,499 upgrades on heron-trios and 165 on wren-knots, where a complete fill makes 8,540 and
8,947: rule 4 was not met at that volume. The quarters of world_3 never come near it, which is
why no run there noticed. Two things spent the budget: a set already found was charged again
each time it was looked up (once per pair, and again in the second phase), and sets that cost no
slot were put off to a second phase and solved a second time. Now `_fill` is one pass: a set
that costs nothing is applied at once, and a pair with no set is looked at again only when one
of the packages its set could depend on moved (a stamp of what the deployment's tied packages
had moved when it failed). The four shapes spend 3,257 / 10,662 / 7,940 / 10,754 nodes of
30,000 (trios, heron-trios, knots, wren-knots). `tests/optimizer` has a full-volume dense
fleet (300 deployments, heron trios) that fails at ac488e5 (the budget runs out) and passes.

A second, older defect came out of fuzzing: `_sets` ordered ties between deployments by the
order of the input. It goes by id now (test: a tie between deployments does not depend on the
input order).

## Experiments

One change at a time against the kept planner, over seeds 1-8 and the three profiles (losses
are the sum over the eight seeds); kept only if the total improved and no run broke a rule or
exceeded the time limit.

| # | Change | Standard | Shared | Staggered | Total | Gap | Kept |
|---|---|---|---|---|---|---|---|
| 0 | Stage-3 starting policy (`bench/baseline.py`) | 1,476,873,621 | 2,255,089,542 | 2,170,026,214 | 5,901,989,377 | | baseline |
| 1 | v1.1: stage-2 greedy over allowed releases, rule-4 fill with `closing` after it | 956,581,799 | 1,717,511,160 | 1,696,358,400 | 4,370,451,359 | 25.95% | superseded by 5 |
| 2 | v1.1 + the first 3 slots of a day to sets, before the picks | 736,109,599 | 1,431,957,791 | 1,295,412,760 | 3,463,480,150 | 41.32% | no: 5 beats it |
| 3 | same, 6 slots | 678,628,544 | 1,316,221,985 | 1,136,489,134 | 3,131,339,663 | 46.94% | no |
| 4 | same, 100 slots (all of them) | 744,827,619 | 1,588,939,834 | 1,301,627,086 | 3,635,394,539 | 38.40% | no |
| 5 | v2 (ac488e5): sets compete with the picks per slot, bundles bought once, `MOVES` 4 | 522,744,863 | 552,839,862 | 507,691,213 | 1,583,275,938 | 73.17% | yes |
| 6 | `MOVES` 3 | 546,320,357 | 569,341,424 | 537,242,356 | 1,652,904,137 | 71.99% | no |
| 7 | `MOVES` 5 | 516,592,697 | 547,741,362 | 502,938,739 | 1,567,272,798 | 73.45% | yes |
| 8 | `MOVES` 6 | 516,414,233 | 547,666,533 | 502,034,659 | 1,566,115,425 | 73.46% | no: 0.07%, wider searches |
| 9 | v2.1 (c0708a5): complete fill, ties by id, faster searches | 516,599,325 | 547,717,884 | 502,959,644 | 1,567,276,853 | 73.44% | yes (differs from 7 by +4,055 only where a fill used to stop early or a tie went by input order) |
| 10 | v2.2: bundle riders with the slots taken, one shared search budget of 30,000 nodes | 509,772,079 | 540,733,076 | 498,006,112 | 1,548,511,267 | 73.76% | superseded by 14 (the fill after the slots went spent the whole budget on pairs that could not ride: 29,000 nodes, 115-180 ms per plan with 40 slots) |
| 11 | riders with a budget of their own, 100 nodes | | | | 1,553,317,540 | 73.68% | no: 0.3% worse |
| 12 | same, 300 nodes | | | | 1,548,109,874 | 73.77% | no: 0.03% better, but a cohort of more than 30 or so deployments would run out (a cached set is charged what it took to find) |
| 13 | same, 3,000 nodes | | | | 1,548,511,267 | 73.76% | no: same loss, slower |
| 14 | same, 1,000 nodes (v2.2) | 509,772,079 | 540,733,076 | 498,006,112 | 1,548,511,267 | 73.76% | yes |
| 15 | riders without the search for a set within the slots left (only sets already found) | | | | 1,549,277,938 | 73.75% | no: 0.05% worse, 0-2 ms faster |

Sweeps against row 5 (`MOVES` 4):

| Change | Total | Gap | Kept |
|---|---|---|---|
| `BLOCKED` 4 / 16 (pairs per deployment only a set can close, looked at each plan; kept 8) | 1,590,041,188 / 1,583,262,849 | 73.06 / 73.17% | no: 8 is as good |
| `LOOKS` 16 / 128 (plain pairs whose sets one plan looks for; kept 48) | 1,586,652,259 / 1,583,275,938 | 73.12 / 73.17% | no |
| `SET_NODES` 2,000 (nodes for those searches; kept 6,000) | 1,583,275,938 | 73.17% | no: same plans |
| A set's value × 0.7 / × 1.3 against the picks it displaces | 1,641,351,840 / 1,581,460,142 | 72.19 / 73.20% | no: +0.1% at most, and the 1 is the principled number |

Sweeps against row 7 (`MOVES` 5):

| Change | Total | Gap | Kept |
|---|---|---|---|
| `WAIT_BONUS` 5 / 20 (rank bonus per day to the next window; kept 10) | 1,574,152,818 / 1,564,627,568 | 73.33 / 73.49% | no: -0.17% at best |
| `AHEAD` 3 / 14 (days of overdue weight looked at; kept 7) | 1,576,842,793 / 1,564,940,943 | 73.28 / 73.48% | no: -0.15% at best |
| `CLEARS_ALL` 1 / 3 (rank factor of an upgrade that leaves no exposure; kept 2) | 1,608,858,874 / 1,566,487,783 | 72.74 / 73.46% | no |
| Retry the picks with the slots freed when rule 3 drops one (1 / 3 attempts; kept 1) | 1,567,272,798 / 1,563,688,536 | 73.45 / 73.51% | no: -0.23% for a second pass of the picks |

Capacity: with the slots ×2 the v2 planner's total loss is 661,488,419, with them ×1000
299,463,689 (against 1,583,275,938): the result is still limited by slots, so what each slot
buys matters most, as in stage 2. In the default quarters the planner uses 93-100% of the slots
on every seed.

### Speed (planner alone, one core, ms median / slowest, `bench/timing.py`)

| Input | Open exposures | Upgrades | Starting policy | Cold, v2.2 (v2.1) | Same day | New day, v2.2 (v2.1) | After a flag, v2.2 (v2.1) | 50 tight, sum / slowest, v2.2 (v2.1) |
|---|---|---|---|---|---|---|---|---|
| quarter | 13,220 | 289 | 306.9 / 309.7 | 45.5 / 47.8 (34.5) | 0.1 / 0.2 | 13.0 / 26.6 (9.0 / 18.8) | 10.4 / 15.8 (7.0) | 564 / 34 (405 / 30) |
| full | 10,062 | 7,677 | 71.7 / 83.4 | 71.9 / 74.6 (61.3) | 0.2 / 0.3 | 0.2 / 28.0 (0.2 / 21.2) | 14.7 / 16.1 (14.2) | 368 / 58 (344 / 50) |
| alike | 48,778 | 7,680 | 887.9 / 893.0 | 61.9 / 62.9 (56.8) | 0.2 / 0.2 | 0.2 / 23.3 (0.2 / 19.2) | 13.8 / 14.9 (13.0) | 305 / 49 (263 / 44) |
| worst | 54,000 | 7,681 | 598.0 / 598.5 | 58.9 / 59.1 (53.6) | 0.2 / 0.3 | 0.2 / 20.7 (0.2 / 17.1) | 11.8 / 12.4 (11.1) | 254 / 47 (218 / 43) |
| trios | 53,853 | 3,705 | not defined | 105.6 / 107.5 (102.6) | 0.1 / 0.2 | 0.2 / 35.5 (0.2 / 34.2) | 15.4 / 17.0 (15.5) | 489 / 88 (392 / 83) |
| heron-trios | 53,853 | 8,540 | not defined | 157.5 / 163.9 (158.4) | 0.2 / 0.3 | 0.2 / 43.5 (0.2 / 45.0) | 23.4 / 26.2 (26.6) | 622 / 88 (557 / 82) |
| knots | 53,333 | 5,049 | not defined | 184.5 / 186.8 (177.3) | 0.2 / 0.3 | 0.2 / 35.6 (0.2 / 37.3) | 12.7 / 22.4 (12.8) | 647 / 149 (518 / 140) |
| wren-knots | 53,333 | 8,947 | not defined | 188.0 / 193.3 (191.0) | 0.2 / 0.3 | 0.2 / 35.7 (0.2 / 39.0) | 16.6 / 19.5 (19.9) | 650 / 137 (551 / 129) |

"50 tight" is the verifier's "fifty days at once, tight and ample slots" after a restart as the
sum and the slowest of 50 plans with 1, 3, 8, 40 and 1000 slots in turn. The input shapes are the
verifier's: `trios` and `knots` are clusters of 3 and 5 packages with requirement bands over four
ecosystems, `heron-trios` and `wren-knots` the same in one shared ecosystem (where every cluster
is a bundle that costs one slot for everyone). Cold is a plan from an empty memo.

Exact cuts that keep every plan (checked on the four shapes and on 1,500 + 4,000 random inputs
against the planner before the cut): the price of a set is not summed when the slots left cover
its size, `Draft.add` does its dict work without a call, `Fleet.refresh` maps rather than loops
for what has not changed. About 5-8% of a new day. Tried and not kept: stopping `closing` early
for sets it has no node to spend on (0-4 ms, the failures are cheap anyway); caching a deployment's
fill by the order of its rows (on each ramp day the order changes on 214 to 298 of 300
deployments while the picks stay the same, so it would miss).

Bundle riders cost time only where every slot is taken (a plan with ample slots, as the
verifier's heron-trios and wren-knots at 1,000 slots, never rides). Warm median over days with
1,000, 3, 8, 40 and 1,000 slots, ms (`bench/timing.py`-style, `diffmods` in the scratch dir):

| Riders | trios | heron-trios | knots | wren-knots |
|---|---|---|---|---|
| none (v2.1) | 29 | 42-45 | 30 | 31-33 |
| 100 nodes | 29 | 39 | 35 | 35 |
| 300 nodes | 30 | 40 | 36 | 37 |
| 1,000 nodes (v2.2) | 32 | 41 | 38 | 41 |
| 3,000 nodes | 36 | 39 | 43 | 47 |
| 30,000 nodes, shared budget | 53-79 | 49-77 | 99-108 | 71-108 |

### The cold fifty-day burst

The verifier's `test_plans_that_need_bundles` restarts the service and has 50 threads ask for
plans on 50 consecutive days at once; the slowest answer must come within 1 s (2 CPUs, 3 GiB).
The service answers one request at a time, and the threads reach it almost in day order, so
almost every request is accepted (33-49 of 50): the burst is the sum of up to 50 plans. In
process, heron-trios, 50 plans in day order (c0708a5's planner in HEAD d95fe86, builder's prewarm
in): 834 ms, of which the planner 572 and the service 262. Days 25-36, when exposures near their fix-by day change
weight every day, are full recomputes of 43-54 ms; days 21-24 and 37-69 answer from the plan
cache in under 1 ms (the service still takes about 4 ms per accepted plan, 8,500 upgrades to
show, journal and send). With a rest day each weekday needs its own first plan: 937 ms. The
planner alone cannot take that below the limit with margin; what it can do is each ramp day's
plan, and each cut there counts about twelve times.

### The verifier's bundle cases in Docker (`test_load.py -k bundles`, 2 CPUs, 3 GiB)

"Cold, fifty days at once": the slowest of 50 plans, one thread each, right after a restart
(limit 1.0 s); in seconds, every-day / six-days-a-week windows. Run by the optimizer under
`heavy.lock` on an image built from the committed tree.

| Shapes | c0708a5, plain | c0708a5 + a prewarm at start (experiment) | v2.2, ed1bd58 (builder's prewarm and reads change in) |
|---|---|---|---|
| trios | 0.630 / 0.786 | 0.537 / 0.645 | 0.509 / 0.733 |
| heron-trios | 0.757 / **1.366** | 0.726 / 0.958 | 0.451 / 0.867 |
| knots | 0.874 / 0.920 | 0.398 / **1.027** | 0.515 / 0.735 |
| wren-knots | **1.165** / **1.200** | 0.871 / 0.835 | 0.761 / 0.961 |
| first plan after the restart | 0.198-0.404 | 0.057-0.146 | 0.063-0.142 |

Bold is over the limit: 3 of 8 failed at c0708a5, 1 of 8 with the prewarm, none at ed1bd58 (8
passed in 82 s), but wren-knots six-days at 0.961 s has no margin. The verifier's own runs on a
busier machine: c0708a5 heron-trios 0.945 / 1.257, wren-knots 1.299 / 1.220; dfaa361 (c0708a5
with the prewarm) heron-trios 0.908 / 1.164, wren-knots 0.881 / 0.885. The same image gives
runs 10-20% apart, so a case under 1.0 s by less than that is not yet safe.

### The churned fleet, reads of the past between plans (v2.3)

The verifier's `test_reads_of_the_past_at_volume` (fixture `churned`, `tests/verifier/test_load.py`)
plans on a fleet that has churned for a quarter: 300 deployments, 99 packages, 600 advisories,
29,252 open exposures, 1,000 slots. Every plan spends all of them (4,050-4,250 upgrades), and
every plan is made fresh (a new day, and from day 25 of a ramp every fleet is scored afresh), so
the slowest answer is the sum of the plans in flight. The 150 requests are a plan every third,
for day 180 + i, 50 at once. Planner alone on that input (one memo, as after the service's
prewarm: a plan for day 179, then days 180, 183, ... 327), ms:

| | 50 plans, sum | mean | slowest | first | upgrades |
|---|---|---|---|---|---|
| v2.2 (ed1bd58) | 3,263 | 65.3 | 92.6 | 81.8 | 4,048-4,245 |
| v2.3 (cut A, below) | 2,024 | 40.5 | 68.8 | 52.3 | the same plans |

Where a plan's time went at v2.2 (ms per plan over plans 8-27, each phase timed by wrapping the
function; the same plans at v2.3 in brackets): the plan 71.7 (42.0); the draft 61.4 (32.9) of
which `_bring_along` 30.0 (5.3), `_choose` (twice) 11.7 (10.9), `_sets` 5.9 (5.4), `_fill` 5.4
(4.9), `_settle` 3.1 (1.9), `_market` 2.1 (1.7); refresh of the fleets whose weights changed
9.8 (8.8). In the days around the ramp (plans 22-29) the refresh takes 19 ms, 155 fleets a plan.

**Cut A (kept; a plan is exactly the same as before).** `_bring_along` took 3,368 calls of
`Rules.violates` a plan, each over every upgrade of the deployment, to see whether one more
package could join the others. Now (1) `Rules.violates_with(running, moved, package, version)`
looks only at what a requirement of or on `package` reaches, for moves that rule 3 allows (the
deployment's moves are checked once, with the answer kept; if they were not allowed the exact
`violates` is used); (2) what a deployment takes along is kept with the releases that are clear
for it, the moves the plan already has of it, and the rules (`memo.along`), and the additions
are made in the order the loop made them (package, then deployment), so the list is the same;
(3) what `_settle` drops of a deployment is kept the same way (`memo.settled`), and the upgrades
it drops from are found from the deployment's moves instead of a scan of every upgrade.

Checked: the 50 plans above equal to v2.2's on every day; the fuzzer with the committed v2.2 as
reference (every plan equal, rules 3 and 4 by exhaustion, warm memo equal to cold, input order):
seeds 301, 302 (300 + 800 each), 311 (150 + 400), 321, 322, 323 (400 + 1,500 each); in seeds
311 and 321-323 `violates_with` was compared with `violates` on each of its 1,355 calls and
agreed (943 refused the move, 412 allowed it), and in 321-323 the memos were read for 296 of
1,275 settled and 307 of 1,502 deployments brought along; the two memos and `violates_with` have tests
(`tests/optimizer`, 147 pass); world_3 losses unchanged to the unit on all 60 quarters (seeds 1-8,
largest 1-4, 101-108, three profiles), `STATS["short"]` 0; `bench/timing.py` on the four shapes
unchanged (cold 108-189 ms, a new day 34.9-41.3, after a flag 13.0-22.8).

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

* world_3 raised on any break of rule 3 or 4 on every plan of every quarter above (seeds 1-8,
  largest 1-4, held-out 101-108): none.
* `tests/builder` + `tests/optimizer`: 141 passed at v2.2, 147 at v2.3.
* A scratch fuzzer on random worlds with requirements: rules 3 and 4 checked by exhaustion over
  every set of one deployment's upgrades, inputs in shuffled order, a plan with a warm memo equal
  to one from nothing. v2.1: seeds 61-64, 12,000 one-off cases and 40,000 slowly changing states
  each. v2.2: seed 82 (1,500 + 4,000) and 93 (6,000 + 20,000). The exact cuts of v2.2: seeds 91
  and 92 (1,500 + 4,000 each) and the four bundle shapes against the version before, plans equal.
  No break, `STATS["short"]` (the fill's budget ran out) 0 throughout.
