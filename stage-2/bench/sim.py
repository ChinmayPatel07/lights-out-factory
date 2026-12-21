"""Plays the kickoff checkout's stage 2 world against a planning policy, in process.

The quarter generator, the loss arithmetic and the checks of rules 3 and 4 are all world_2's
(imported from the checkout, never copied). Only the HTTP service is stood in for: the policy is
handed a PlanInput built from exactly what the world has told the service, with version keys from
the service's own `versions.key`.
"""

import functools
import importlib.util
import os
import sys
import time
from pathlib import Path

BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH.parent))

from exposure import versions  # noqa: E402
from exposure.model import Advisory, Deployment, Exposure, PlanInput, Range  # noqa: E402


def _load(name):
    checkout = Path(os.environ.get("KICKOFF", Path.home() / "starfield-buildathon-2026"))
    path = checkout / "challenges" / "exposure" / "test" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.dont_write_bytecode = True      # leave the checkout untouched
    spec.loader.exec_module(module)
    return module


world_1 = _load("world_1")              # world_2 imports it by name
world_2 = _load("world_2")
_key = functools.lru_cache(maxsize=None)(versions.key)


class _NoService:
    def reset(self, body):
        pass


class SimWorld(world_2.World):
    """world_2's World with the service replaced by a call to `policy(PlanInput)`."""

    def __init__(self, quarter, policy):
        self.policy = policy
        self.slowest = 0.0
        self.upgrades = self.slots_used = self.slots_given = 0
        self.inside = {}        # memo of covered(): the simulator's hottest call
        super().__init__(quarter, _NoService())

    def covered(self, key, v, ranges):
        found = self.inside.get((id(ranges), v))
        if found is None:
            found = self.inside[(id(ranges), v)] = world_2.inside(key.split("/")[0], v, ranges)
        return found

    def send(self, path, token, body, *expected):
        self.accepted = max(self.accepted, body["day"])
        if path != "/plans":
            return {}
        inp, texts = self.plan_input(body["day"], body["slots"])
        started = time.perf_counter()
        upgrades = self.policy(inp)
        self.slowest = max(self.slowest, time.perf_counter() - started)
        rows = [{"deployment_id": u.deployment_id, "ecosystem": u.package[0],
                 "package": u.package[1], "version": texts[u.package, u.version]}
                for u in upgrades]
        self.upgrades += len(rows)
        self.slots_used += self.cost(rows)
        self.slots_given += body["slots"]
        return {"plan": {"day": body["day"], "slots": body["slots"], "upgrades": rows}}

    def compare(self):
        pass        # the fabrication rule is about the service, not the planner

    def plan_input(self, day, slots):
        """What the service would hand the planner, and each release's text by (package, key)."""
        deployments = {}
        for deployment_id, row in self.deployments.items():
            running = {}
            for name, text in (self.reported[deployment_id] or {}).items():
                package = tuple(name.split("/"))
                running[package] = _key(package[0], text)
            deployments[deployment_id] = Deployment(
                deployment_id, row["criticality"], frozenset(row["windows"]), running)
        releases, texts = {}, {}
        for name, released in self.releases.items():
            package = tuple(name.split("/"))
            gone = {_key(package[0], y) for y in self.yanked.get(name, ())}
            installable = []
            for text in released:
                version = _key(package[0], text)
                texts[package, version] = text
                if version not in gone:
                    installable.append(version)
            releases[package] = tuple(sorted(installable))
        advisories = {}
        for advisory_id, row in self.advisories.items():
            ecosystem = row["ecosystem"]
            ranges = tuple(Range(*(None if r[name] is None else _key(ecosystem, r[name])
                                   for name in ("introduced", "fixed"))) for r in row["ranges"])
            advisories[advisory_id] = Advisory(
                advisory_id, (ecosystem, row["package"]), ranges, row["severity"],
                row["likelihood"], row["day"], row["exploited_day"])
        exposures = {
            d: tuple(Exposure(d, a, e["opened_day"],
                              world_1.fix_by(e["opened_day"], self.advisories[a]["severity"]))
                     for a, e in held.items())
            for d, held in self.open.items() if held}
        frozen = frozenset(d for d, spans in self.frozen.items()
                           if any(start <= day <= until for start, until in spans))
        return PlanInput(day, slots, deployments, releases, advisories, exposures, frozen), texts


SIZES = {
    "default": {},                      # 200 deployments, 60 packages, 400 advisories, 90 days
    "largest": world_1.largest(),       # 300 deployments, 100 packages, 600 advisories, 180 days
}


def play(policy, seed, size="default"):
    """One quarter: (loss, slowest plan in seconds, upgrades planned, share of slots used)."""
    world = SimWorld(world_2.make_quarter(seed, **SIZES[size]), policy)
    world.play()
    return (world.result.loss, world.slowest, world.upgrades,
            world.slots_used / max(1, world.slots_given))
