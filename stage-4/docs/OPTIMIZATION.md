# Planner: what it does and what each rule is worth (stage 4)

The planner (`exposure/planner.py`, with `exposure/requires.py` for requirements) picks each day's
upgrades. The score is the quarter's loss (spec §11): every day's weight of the exposures still
open once that day's plan is carried out. Lower is better. The number to beat is the starting
policy (spec, "A starting policy"), frozen in `bench/baseline.py`: stage 3's, the §14 walk with
rule 3 as an allowance, then, when a walk adds nothing, the smallest set of one deployment's
upgrades that closes some exposure; in stage 4 with the exposures accepted on the plan's day left
off. This file starts with stage 4 (world_4); stage 3's record (world_3) and stage 2's follow it.

## Stage 4 (world_4)

### What the planner is given, and why it did not change

The service builds a plan's input for the day it is asked about (`State.plan_input`, builder's
75cd0f5):

* `exposures` leaves out every exposure an acceptance covers on that day: it weighs 0 and rule 4
  does not count it, so the planner needs no field for acceptances;
* `advisories` holds the ranges and severity as they stand, and leaves out a withdrawn advisory,
  with its exposures (the withdrawal empties its ranges and closes its pairs in the same step);
* `Exposure.opened_day` and `fix_by` are the service's own: a late scan's earlier opened day and
  an amended severity's fix-by day arrive as they are;
* `Advisory.exploited_day` may be earlier than the plan's day (a flag with `since`).

The planner reads exactly that and nothing else, so a plan stays a function of its input (D-35).
Its memo already read a package afresh when the package's advisories differ by value
(`Catalog`), and a deployment's pairs when its exposures differ (`Fleet.made_from`), so an
amended range, a new severity or a late opened day are new inputs, not stale ones. It relies on
two things the service guarantees: an advisory keeps its package and its id is never used again,
and a withdrawn advisory's exposures leave the input with it (a pair is looked up by its
advisory's id). A fuzzer that gave a withdrawn advisory's id to another package raised a
`KeyError` on the first; the service never does that.

What the world does that the plan cannot see (`world_4.py`): 8% of changes are reported up to 14
days late, 10% of the upgrades a plan asks for are not carried out, 15% of the exposures that are
low in severity (under 40) and open for a week are accepted for 30 days, and in the `interrupted`
profile half the teams cannot carry out upgrades for 4 days in every 12. The loss is judged on
what happened, not on what the plan asked for.

### Reproduce

    PY=~/starfield-buildathon-2026/.venv/bin/python      # needs the kickoff checkout (KICKOFF=)
    nice $PY bench/run.py --seeds 1 2 3 4 5 6 7 8                  # standard shared staggered interrupted
    nice $PY bench/run.py --profile interrupted --seeds 1 2 3 4 5 6 7 8
    nice $PY bench/run.py --size largest --seeds 1 2 3 4
    nice $PY bench/run.py --seeds 101 102 103 104 105 106 107 108  # seeds no experiment saw
    nice $PY bench/timing.py                                       # speed, as in stage 3
    nice $PY -m pytest tests/optimizer                             # rules 3 and 4, volume, exact cuts

`bench/sim.py` plays world_4's quarters with the planner in place of the service (one memo per
quarter, as the service keeps one per state): its input is the service's, accepted exposures left
out, withdrawn advisories gone, `opened_day` and `fix_by` as the world has them. world_4 raises on
any break of rule 3 or 4; none did. `bench/baseline.py` is stage 3's policy, unchanged: it works
as it stands because it reads only the exposures it is given.

### Result

World_4, planner v2.4 (this file's revision; its losses equal v2.3's to the unit, see "Exact speed
cuts"). Seeds 1-8 are the seeds the experiments below ran on; 101-108 no experiment saw.
"Gap" is the share of the starting policy's loss removed.

| Quarters | Seeds | Starting policy loss | Planner loss | Gap | Worst seed |
|---|---|---|---|---|---|
| standard, default (200 deployments, 90 days) | 1-8 | 1,668,441,651 | 673,234,957 | 59.65% | 49.49% |
| shared, default | 1-8 | 2,427,813,375 | 722,771,963 | 70.23% | 63.34% |
| staggered, default | 1-8 | 2,312,444,389 | 687,465,905 | 70.27% | 61.90% |
| interrupted, default | 1-8 | 2,583,601,259 | 860,663,198 | 66.69% | 59.80% |
| all four, default | 1-8 | 8,992,300,674 | 2,944,136,023 | 67.26% | |
| standard, default | 101-108 | 2,181,103,372 | 704,327,649 | 67.71% | 56.54% |
| shared, default | 101-108 | 2,752,219,943 | 673,556,558 | 75.53% | 63.15% |
| staggered, default | 101-108 | 2,709,720,126 | 683,751,744 | 74.77% | 64.77% |
| interrupted, default | 101-108 | 2,975,491,763 | 826,593,219 | 72.22% | 59.60% |
| all four, default | 101-108 | 10,618,535,204 | 2,888,229,170 | 72.80% | |
| standard, largest (300 deployments, 180 days) | 1-4 | 4,567,319,571 | 1,270,020,135 | 72.19% | 65.95% |
| shared, largest | 1-4 | 5,250,946,064 | 1,232,076,660 | 76.54% | 71.02% |
| staggered, largest | 1-4 | 5,121,229,002 | 1,194,406,499 | 76.68% | 71.82% |
| interrupted, largest | 1-4 | 5,485,733,083 | 1,463,772,234 | 73.32% | 67.89% |
| all four, largest | 1-4 | 20,425,227,720 | 5,160,275,528 | 74.74% | |

The gap on the held-out seeds (72.80%) is larger than on the tuning seeds (67.26%), so the tuning
did not flatter the planner. Slowest plan in a quarter: 41 ms (default, seeds 1-8), 43 ms
(held-out) and 77 ms (largest), against 1 s; slots used 94-100% on every seed, by the starting
policy as well.

### Experiments (stage 4)

| # | Change | Loss, all four profiles, default, seeds 1-8 | Gap | Kept |
|---|---|---|---|---|
| 0 | Stage-4 starting policy (stage 3's, accepted exposures left off) | 8,992,300,674 | | baseline |
| 1 | v2.3 as handed over at 3214bb2 (the planner of stage 3, unchanged) | 2,944,136,023 | 67.26% | yes: items 92, 93 and 99 are met by it, with the input above |
| 2 | v2.4: the exact speed cuts below (the loss to the unit) | 2,944,136,023 | 67.26% | yes: same plans, faster |
| 3 | the exposures whose acceptance ends within 3 / 7 days given to the planner as ordinary exposures (the lead's `accepted_until`); standard, default, seeds 1-8 | 673,415,125 / 673,605,281 against 673,234,957 | +0.03% / +0.06% (worse) | no: no gain |
| 4 | every accepted exposure given as an ordinary exposure (the other extreme: slots spent on what weighs 0 today) | 673,195,842 against 673,234,957 | -0.01% (a single seed moves up to 3% either way) | no: no gain |

**Failures of planned upgrades (`interrupted`; measured, not in this revision).** 30% of the
upgrades a plan asks for are not carried out in `interrupted` (half the teams blocked 4 days in
12, and 10% at random), so a slot spent on a blocked team buys nothing that day. Two bounds, with
the stage-4 planner as it stands (interrupted, default, seeds 1-8, loss 860,663,198), by scratch
wrappers (not in the repo) that scale each deployment's criticality in the planner's input:

| Variant | Loss | Change | Every seed better |
|---|---|---|---|
| The oracle: it leaves out the deployments of the teams that cannot carry out upgrades on the plan's day (not obtainable from the input) | 771,933,474 | -10.31% (-7.7% to -12.9% a seed) | yes |
| The learner: a team is suspected when, on the latest of the last 4 days on which at least 3 upgrades were planned for it, none of them shows in what its deployments run now; a suspect's deployments weigh 0.1 of the others' | 817,563,885 | -5.01% (-2.8% to -8.5%) | yes |
| the same, weight 0.3 | 828,529,327 | -3.73% | yes |
| weight 0.02, window 4 / 3 / 6 days | 826,279,827 / 824,835,104 / 826,279,827 | -3.99% / -4.16% / -3.99% | |
| weight 0.05, window 4, at least 2 upgrades | 825,702,366 | -4.06% | |
| the learner (0.1) on `shared`, where nothing is blocked | 719,476,637 (722,771,963 without) | -0.46% (seed 8 +0.51%, seeds 3 and 4 +0.7% and +0.8%) | no: harmless |

The learner needs two more things in `PlanInput`: each deployment's team, and the plans of the
last 4 days (both are in the service's state); the plan stays a function of the input. It is not
in this revision: it is a bonus that item 99 does not need, and it goes in as a commit of its own,
which can be dropped, once the timing on the verifier's shapes is shown to be no worse with it
(the memo and the cross-day reuse must keep working with it).

### Exact speed cuts (v2.4: every plan the same as v2.3's)

v2.3's slowest plan on the churned fleet and in the ramp days of the bundle shapes was the fill:
`_fill` buys, one pair at a time in gain order, what rule 4 still asks for, and it must know what
every earlier pick took of the slots. When the slots are no object (the picks leave more room than
the pairs left could need), each deployment's closable pairs can be settled on their own, and what
a deployment got can be kept for the next plan while its pairs, its upgrades and the rules are as
they were. That is `_fill_free`; it gives way to `_fill` wherever it could make another plan.

* **Gain order within the tied packages.** `_fill` visits pairs in gain order, and packages tied
  by requirements (one deployment's component) interact, while different components do not. The
  fleet's closing pairs are sorted by (first package of the tied group, the most to gain, the
  package), which is `_fill`'s order inside a group; the groups are independent, so their order
  does not matter.
* **A strict room.** `_fill_free` runs only if `plain + len(fresh) < room`, so `_fill`'s "riding"
  (a pair adds no slot because a set already bought its release) cannot apply.
* **A release the plan buys already.** `_fill`'s close prefers a shared release the plan has
  bought. `_bought_instead` finds that case (a release other than the chosen one in the stretch
  has been bought), and `_fill_free` returns False so `_fill` runs (`STATS["instead"]`).
* **Sampling.** The path is taken after `FREE_SAMPLE = 8` deployments only if the slots look to be
  no object when extrapolated.

With it: refresh of unchanged fleets takes a fast path (`rules_stamp`), `Catalog.unopened`,
`Catalog.shape`/`Scores.shape`, `Catalog.reach`, layout tokens, a negative cache in `_settle` and
shared fill rows keep what does not change from being found again.

Where it was wrong first, and kept out (the record of why the checks are what they are): a first
free fill that visited the pairs in package order, allowed `plain + fresh <= room` and ignored a
shared release already bought made another plan than `_fill`: world_3 shared seed 8 lost 133,703
more, day 11, d092 (lib001, lib005, lib013: 2 upgrades by `_fill`, 1 by it). The identity fuzzer
(plans equal to the reference as sets of upgrades, which the spec does not order) finds it at once
(seeds 511 and 512), and `tests/optimizer` has it. The version that was kept groups, orders and
checks as above. A faster grouping sort was no faster in the refresh (12.2 ms a plan) and was
dropped.

Planner alone, one core, `bench/timing.py` on the verifier's four bundle shapes, ms (median /
slowest), v2.3 (3214bb2) then v2.4, run back to back on one quiet machine (the columns are those
of "Speed" in the stage-3 section below):

| Input | Cold | New day, slowest | After a flag | 50 tight, sum / slowest |
|---|---|---|---|---|
| trios | 107.6 / 109.1 then 99.8 / 102.1 | 34.0 then 28.8 | 15.5 / 17.1 then 13.9 / 15.4 | 487 / 90 then 468 / 76 |
| heron-trios | 153.5 / 158.9 then 144.6 / 147.9 | 41.9 then 32.1 | 22.8 / 25.8 then 8.8 / 14.1 | 613 / 88 then 483 / 81 |
| knots | 182.3 / 183.6 then 191.8 / 194.9 | 35.2 then 34.1 | 12.8 / 22.6 then 11.7 / 21.9 | 639 / 155 then 630 / 155 |
| wren-knots | 184.9 / 186.9 then 195.5 / 196.5 | 34.6 then 34.5 | 16.3 / 19.2 then 9.9 / 13.1 | 639 / 138 then 565 / 146 |

The sum of fifty plans in a row (the verifier's cold burst) is smaller on every shape (-21%
heron-trios, -12% wren-knots, -4% trios, -1% knots); after a flag the plan takes 9-61% less. The
cold plan is 5-6% slower on `knots` and `wren-knots`; it is made once, at the service's prewarm.
It pays for what each fleet now keeps for the short way (the tied groups of the pairs it reads)
and, on `knots`, where the slots bind, for the 18 deployments the short way looks at before it
gives way to `_fill`. A first version that put the pairs of every deployment in that order made
`knots` 17% slower (217 against 185 ms): the order is now made only for a deployment the short
way reads, and one search of a deployment's tied packages serves each package of the group
(`Fleet.group`, `Fleet.tie`).

The churned fleet (the input of "The churned fleet" below: 300 deployments, 29,252 open
exposures, 1,000 slots, days 180, 183, ... 327 on one memo), ms: v2.3 sum 2,024, mean 40.5,
slowest 68.8; v2.4 sum 1,964, mean 39.3, slowest 60.4, the same plans on all 50 days. Slots bind
there, so the short way hardly touches it; the rest is the micro-cuts (the refresh of fleets whose
weights did not change, `Catalog.unopened`, `Catalog.reach`, tokens for what the fill reads).

### Checks (stage 4)

* world_4 raised on any break of rule 3 or 4 on every plan of every quarter above (four
  profiles; seeds 1-8 and 101-108 default, 1-4 largest): none. The losses of v2.4 equal v2.3's to
  the unit on every one of those quarters (80: 3214bb2's planner played them all).
* `tests/builder` + `tests/optimizer`: 178 pass on the tree at 08b8b49 with these files (the 15
  tests of `tests/optimizer`: four new since 3214bb2, for 200 days on one memo, the short way of
  the fill, the release the plan buys already, and the events of stage 4; builder's
  `test_server.py` needs a local socket, which this machine does not let a test open, so it was
  not run here).
* A scratch fuzzer with stage 4's events (`fuzz4.py`: random worlds with requirements; an amended
  advisory, a withdrawn one with its exposures, a flag dated back, a late scan, an acceptance (its
  exposure left out of the input), a plan asked for a day before or after the state's; rule 3 by
  construction and rule 4 by exhausting every set of one deployment's upgrades; a warm memo equal
  to a cold one; shuffled input; `violates_with` compared with `violates` on each call):
  seeds 601 and 602 (400 one-off + 1,200 evolving each) with 3214bb2's planner as the reference,
  the same upgrades on every plan (as sets: the spec does not order the list); seed 603 (400 +
  1,500) rules only. `STATS["short"]` 0 in all three. Its first runs reused an advisory id after
  a withdrawal, for another package, and raised a `KeyError` in the memo (a pair is looked up by
  its advisory's id): the service never does that, and the fuzzer no longer does.
* The 50 churned plans: the same on every day as 3214bb2's.

## Reproduce (stage 3, world_3)

The sections from here to the end are stage 3's and stage 2's, measured with world_3 by
`stage-3/bench/sim.py` (3214bb2); run the commands below from `stage-3/`. `bench/sim.py` of this
tree plays world_4.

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

## Result (stage 3, world_3)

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

## Experiments (stage 3, world_3)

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

## Checks (stage 3 and earlier)

* world_3 raised on any break of rule 3 or 4 on every plan of every quarter above (seeds 1-8,
  largest 1-4, held-out 101-108): none.
* `tests/builder` + `tests/optimizer`: 141 passed at v2.2, 147 at v2.3.
* A scratch fuzzer on random worlds with requirements: rules 3 and 4 checked by exhaustion over
  every set of one deployment's upgrades, inputs in shuffled order, a plan with a warm memo equal
  to one from nothing. v2.1: seeds 61-64, 12,000 one-off cases and 40,000 slowly changing states
  each. v2.2: seed 82 (1,500 + 4,000) and 93 (6,000 + 20,000). The exact cuts of v2.2: seeds 91
  and 92 (1,500 + 4,000 each) and the four bundle shapes against the version before, plans equal.
  No break, `STATS["short"]` (the fill's budget ran out) 0 throughout.
