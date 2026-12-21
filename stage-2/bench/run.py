"""Compare exposure.planner with the stage-2 starting policy over fixed world_2 seeds.

    nice python bench/run.py [--size default|largest] [--seeds 1 2 3 4 5] [--jobs 4]

Loss is spec §11's (lower is better). "gap" is the share of the baseline's loss removed:
(baseline - planner) / baseline. "slots" is the share of the quarter's slots each plan used.
world_2 raises on any break of rules 3 or 4.
"""

import argparse
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import sim  # noqa: E402  (first: puts the service package on the path)
import baseline  # noqa: E402
from exposure import planner  # noqa: E402


def warm():
    """The planner as the service runs it: one Memo for the whole quarter."""
    memo = planner.Memo()
    return lambda inp: planner.plan(inp, memo)


def one(job):
    seed, size = job
    base = sim.play(baseline.plan, seed, size)
    ours = sim.play(warm(), seed, size)
    return seed, base, ours


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", choices=sorted(sim.SIZES), default="default")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3, 4, 5, 6, 7, 8])
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = list(pool.map(one, [(seed, args.size) for seed in args.seeds]))
    print(f"{'seed':>4} {'baseline loss':>15} {'planner loss':>15} {'gap':>7} "
          f"{'slots':>11} {'slowest plan':>13}")
    gaps = []
    for seed, (base_loss, _, _, base_used), (loss, slowest, _, used) in rows:
        gaps.append((base_loss - loss) / base_loss)
        print(f"{seed:>4} {base_loss:>15,} {loss:>15,} {gaps[-1]:>7.2%} "
              f"{base_used:>4.0%}/{used:>4.0%} {slowest * 1000:>10.1f} ms")
    total_base = sum(base[0] for _, base, _ in rows)
    total = sum(ours[0] for _, _, ours in rows)
    print(f" all {total_base:>15,} {total:>15,} {(total_base - total) / total_base:>7.2%}"
          f"   mean gap {sum(gaps) / len(gaps):.2%}, worst {min(gaps):.2%}")


if __name__ == "__main__":
    main()
