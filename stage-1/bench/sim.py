"""Plays the kickoff checkout's stage 1 world against a planning policy, in process.

The quarter generator, the loss arithmetic and the checks of rules 3 and 4 are all world_1's
(imported from the checkout, never copied). Only the HTTP service is stood in for: the policy is
handed a PlanInput built from exactly what the world has told the service.
"""

import functools
import importlib.util
import os
import sys
import time
from pathlib import Path

BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH.parent))

from exposure.model import Advisory, Deployment, Exposure, PlanInput, Range  # noqa: E402
from exposure.versions import format_version, parse  # noqa: E402


def _load_world():
    checkout = Path(os.environ.get("KICKOFF", Path.home() / "starfield-buildathon-2026"))
    path = checkout / "challenges" / "exposure" / "test" / "world_1.py"
    spec = importlib.util.spec_from_file_location("world_1", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["world_1"] = module
    sys.dont_write_bytecode = True      # leave the checkout untouched
    spec.loader.exec_module(module)
    return module


world_1 = _load_world()
_parsed = functools.lru_cache(maxsize=None)(parse)


class _NoService:
    def reset(self, body):
        pass


class SimWorld(world_1.World):
    """world_1's World with the service replaced by a call to `policy(PlanInput)`."""

    def __init__(self, quarter, policy):
        self.policy = policy
        self.slowest = 0.0
        self.upgrades = 0
        self.inside = {}        # memo of covered(): the simulator's hottest call
        super().__init__(quarter, _NoService())

    def covered(self, key, v, ranges):
        found = self.inside.get((id(ranges), v))
        if found is None:
            found = self.inside[(id(ranges), v)] = world_1.inside(v, ranges)
        return found

    def send(self, path, token, body, *expected):
        self.accepted = max(self.accepted, body["day"])
        if path != "/plans":
            return {}
        inp = self.plan_input(body["day"], body["slots"])
        started = time.perf_counter()
        upgrades = self.policy(inp)
        self.slowest = max(self.slowest, time.perf_counter() - started)
        self.upgrades += len(upgrades)
        rows = [{"deployment_id": u.deployment_id, "package": u.package,
                 "version": format_version(u.version)} for u in upgrades]
        return {"plan": {"day": body["day"], "slots": body["slots"], "upgrades": rows}}

    def compare(self):
        pass        # the fabrication rule is about the service, not the planner

    def plan_input(self, day, slots):
        deployments = {
            d: Deployment(d, row["criticality"], frozenset(row["windows"]),
                          {p: _parsed(v) for p, v in (self.reported[d] or {}).items()})
            for d, row in self.deployments.items()}
        releases = {p: sorted(_parsed(v) for v in vs) for p, vs in self.releases.items()}
        advisories = {
            a: Advisory(a, row["package"],
                        tuple(Range(_parsed(r["introduced"]) if r["introduced"] else None,
                                    _parsed(r["fixed"]) if r["fixed"] else None)
                              for r in row["ranges"]),
                        row["severity"], row["likelihood"], row["day"], row["exploited_day"])
            for a, row in self.advisories.items()}
        exposures = {
            d: tuple(Exposure(d, a, e["opened_day"],
                              world_1.fix_by(e["opened_day"], self.advisories[a]["severity"]))
                     for a, e in held.items())
            for d, held in self.open.items() if held}
        return PlanInput(day, slots, deployments, releases, advisories, exposures)


SIZES = {
    "default": {},                      # 200 deployments, 60 packages, 400 advisories, 90 days
    "largest": world_1.largest(),       # 300 deployments, 100 packages, 600 advisories, 180 days
}


def play(policy, seed, size="default"):
    """One quarter: (loss, slowest plan in seconds, upgrades planned)."""
    world = SimWorld(world_1.make_quarter(seed, **SIZES[size]), policy)
    world.play()
    return world.result.loss, world.slowest, world.upgrades
