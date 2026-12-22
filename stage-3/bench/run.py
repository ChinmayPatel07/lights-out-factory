"""Compare exposure.planner with the stage-3 starting policy over fixed world_3 seeds.

    nice python bench/run.py [--profile standard shared staggered] [--size default|largest]
                             [--seeds 1 2 3 4 5 6 7 8] [--jobs 4] [--cache FILE]
                             [--planner exposure.planner]

Loss is spec §11's (lower is better). "gap" is the share of the baseline's loss removed:
(baseline - planner) / baseline. "slots" is the share of the quarter's slots each plan used.
world_3 raises on any break of rules 3 or 4. The baseline never changes, so `--cache` keeps its
results (by profile, size and seed) between runs.
"""

import argparse
import importlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sim  # noqa: E402  (first: puts the service package on the path)
import baseline  # noqa: E402


def warm(name):
    """The planner as the service runs it: one Memo for the whole quarter."""
    planner = importlib.import_module(name)
    memo = planner.Memo()
    return lambda inp: planner.plan(inp, memo)


def one(job):
    profile, seed, size, which, name = job
    base = sim.play(baseline.plan, seed, size, profile) if "baseline" in which else None
    ours = sim.play(warm(name), seed, size, profile) if "planner" in which else None
    return profile, seed, base, ours


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", nargs="+", choices=sim.PROFILES, default=list(sim.PROFILES))
    parser.add_argument("--size", choices=("default", "largest"), default="default")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5, 6, 7, 8])
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--cache", type=Path, help="keep the baseline's results in this file")
    parser.add_argument("--baseline-only", action="store_true")
    parser.add_argument("--planner", default="exposure.planner", help="module with plan and Memo")
    args = parser.parse_args()
    cache = json.loads(args.cache.read_text()) if args.cache and args.cache.exists() else {}
    jobs, rows = [], {}
    for profile in args.profile:
        for seed in args.seeds:
            found = cache.get(f"{profile}/{args.size}/{seed}")
            which = ("planner",) if found and not args.baseline_only else (
                ("baseline",) if args.baseline_only else ("baseline", "planner"))
            if found and args.baseline_only:
                continue
            jobs.append((profile, seed, args.size, which, args.planner))
    with ProcessPoolExecutor(args.jobs) as pool:
        for profile, seed, base, ours in pool.map(one, jobs):
            if base is not None:
                cache[f"{profile}/{args.size}/{seed}"] = list(base)
            rows[profile, seed] = ours
    if args.cache:
        args.cache.write_text(json.dumps(cache, indent=0))
    if args.baseline_only:
        for profile in args.profile:
            total = sum(cache[f"{profile}/{args.size}/{seed}"][0] for seed in args.seeds)
            print(f"{profile:>9} {args.size}: baseline loss over seeds {args.seeds}: {total:,}")
        return
    grand_base = grand = 0
    for profile in args.profile:
        print(f"\n{profile} ({args.size})")
        print(f"{'seed':>4} {'baseline loss':>15} {'planner loss':>15} {'gap':>7} "
              f"{'slots':>11} {'slowest plan':>13}")
        gaps, total_base, total = [], 0, 0
        for seed in args.seeds:
            base_loss, _, _, base_used = cache[f"{profile}/{args.size}/{seed}"]
            loss, slowest, _, used = rows[profile, seed]
            gaps.append((base_loss - loss) / base_loss)
            total_base += base_loss
            total += loss
            print(f"{seed:>4} {base_loss:>15,} {loss:>15,} {gaps[-1]:>7.2%} "
                  f"{base_used:>4.0%}/{used:>4.0%} {slowest * 1000:>10.1f} ms")
        print(f" all {total_base:>15,} {total:>15,} {(total_base - total) / total_base:>7.2%}"
              f"   mean gap {sum(gaps) / len(gaps):.2%}, worst {min(gaps):.2%}")
        grand_base += total_base
        grand += total
    if len(args.profile) > 1:
        print(f"\nall profiles: {grand_base:,} -> {grand:,} ({(grand_base - grand) / grand_base:.2%})")


if __name__ == "__main__":
    main()
