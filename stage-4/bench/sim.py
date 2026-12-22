"""Plays the kickoff checkout's stage 4 world against a planning policy, in process.

The quarter generator, the loss arithmetic and the checks of rules 3 and 4 are all world_4's
(imported from the checkout, never copied). Only the HTTP service is stood in for: the policy is
handed a PlanInput built from exactly what the world has told the service, with version keys from
the service's own `versions.key`, and a release's requirements as the service keeps them. What
stage 4 adds to it: an exposure accepted on the plan's day is left out of `exposures` (rule 4
does not count it and it weighs 0), an advisory has the ranges and severity of its last
amendment, a withdrawn one is left out, an exposure's `opened_day` is the service's (a late scan
can make it earlier) and its `fix_by` follows today's severity.
"""

import functools
import importlib.util
import os
import sys
import time
from pathlib import Path
from types import MappingProxyType

BENCH = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH.parent))

from exposure import versions  # noqa: E402
from exposure.model import (Advisory, Deployment, Exposure, PlanInput, Range,  # noqa: E402
                            Requirement)


def _load(name):
    checkout = Path(os.environ.get("KICKOFF", Path.home() / "starfield-buildathon-2026"))
    path = checkout / "challenges" / "exposure" / "test" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.dont_write_bytecode = True      # leave the checkout untouched
    spec.loader.exec_module(module)
    return module


world_1 = _load("world_1")              # each world imports the one before it by name
world_2 = _load("world_2")
world_3 = _load("world_3")
world_4 = _load("world_4")
_key = functools.lru_cache(maxsize=None)(versions.key)

PROFILES = world_4.PROFILES


class _NoService:
    def reset(self, body):
        pass


class SimWorld(world_4.World):
    """world_4's World with the service replaced by a call to `policy(PlanInput)`."""

    def __init__(self, quarter, policy):
        self.policy = policy
        self.slowest = 0.0
        self.times = []
        self.upgrades = self.slots_used = self.slots_given = 0
        self.carried_out = 0    # of the planned upgrades, those the team carried out
        self.inside = {}        # memo of covered(): the simulator's hottest call
        self._deployments = {}  # id -> (stamp, Deployment)
        self._releases = {}     # package -> (stamp, installable keys)
        self._requires = {}     # package -> (stamp, mapping)
        self._texts = {}        # (package, key) -> text as released
        self._advisories = {}   # id -> Advisory
        super().__init__(quarter, _NoService())

    def covered(self, key, v, ranges):
        found = self.inside.get((id(ranges), v))
        if found is None:
            found = self.inside[(id(ranges), v)] = world_2.inside(key.split("/")[0], v, ranges)
        return found

    def step(self):
        return world_1.World.step(self)      # the reads of the past are not what is measured

    def carried(self, upgrade):
        done = super().carried(upgrade)
        self.carried_out += done
        return done

    def send(self, path, token, body, *expected):
        self.accepted = max(self.accepted, body["day"])
        if path != "/plans":
            return {}
        inp = self.plan_input(body["day"], body["slots"])
        started = time.perf_counter()
        upgrades = self.policy(inp)
        took = time.perf_counter() - started
        self.slowest = max(self.slowest, took)
        self.times.append(took)
        rows = [{"deployment_id": u.deployment_id, "ecosystem": u.package[0],
                 "package": u.package[1], "version": self._texts[u.package, u.version]}
                for u in upgrades]
        self.upgrades += len(rows)
        self.slots_used += self.cost(rows)
        self.slots_given += body["slots"]
        return {"plan": {"day": body["day"], "slots": body["slots"], "upgrades": rows}}

    def compare(self):
        pass        # the fabrication rule is about the service, not the planner

    def plan_input(self, day, slots):
        """What the service would hand the planner."""
        deployments = {}
        for deployment_id, row in self.deployments.items():
            stamp = (len(self.scans.get(deployment_id, ())), len(self.settings[deployment_id]))
            found = self._deployments.get(deployment_id)
            if found is None or found[0] != stamp:
                running = {}
                for name, text in (self.reported[deployment_id] or {}).items():
                    package = tuple(name.split("/"))
                    running[package] = _key(package[0], text)
                found = self._deployments[deployment_id] = (stamp, Deployment(
                    deployment_id, row["criticality"], frozenset(row["windows"]),
                    MappingProxyType(running)))
            deployments[deployment_id] = found[1]
        releases, requirements = {}, {}
        for name, released in self.releases.items():
            package = tuple(name.split("/"))
            gone = self.yanked.get(name, ())
            stamp = (len(released), len(gone))
            found = self._releases.get(package)
            if found is None or found[0] != stamp:
                dead = {_key(package[0], y) for y in gone}
                installable = []
                for text in released:
                    version = _key(package[0], text)
                    self._texts[package, version] = text
                    if version not in dead:
                        installable.append(version)
                found = self._releases[package] = (stamp, tuple(sorted(installable)))
            releases[package] = found[1]
            made = self.wants.get(name, ())
            found = self._requires.get(package)
            if found is None or found[0] != len(made):
                found = self._requires[package] = (len(made), MappingProxyType({
                    _key(package[0], text): tuple(
                        Requirement(tuple(dep.split("/")), Range(*(
                            None if wanted[end] is None else _key(package[0], wanted[end])
                            for end in ("introduced", "fixed"))))
                        for dep, wanted in needs) for text, needs in made}))
            requirements[package] = found[1]
        advisories = {}
        for advisory_id, row in self.advisories.items():
            if advisory_id in self.gone:
                continue
            ecosystem = row["ecosystem"]
            found = self._advisories.get(advisory_id)
            if (found is None or found[0].exploited_day != row["exploited_day"]
                    or found[0].severity != row["severity"] or found[1] is not row["ranges"]):
                ranges = tuple(Range(*(None if r[name] is None else _key(ecosystem, r[name])
                                       for name in ("introduced", "fixed")))
                               for r in row["ranges"])
                found = self._advisories[advisory_id] = (Advisory(
                    advisory_id, (ecosystem, row["package"]), ranges, row["severity"],
                    row["likelihood"], row["day"], row["exploited_day"]), row["ranges"])
            advisories[advisory_id] = found[0]
        exposures = {}
        for d, live in self.live.items():
            held = tuple(Exposure(d, a, e["opened_day"], self.due(a, e["opened_day"], day))
                         for a, e in live["held"].items() if self.until(d, a, day) is None)
            if held:
                exposures[d] = held
        frozen = frozenset(d for d, spans in self.frozen.items()
                           if any(start <= day <= until for start, until in spans))
        return PlanInput(day, slots, MappingProxyType(deployments),
                         MappingProxyType(releases), MappingProxyType(advisories),
                         MappingProxyType(exposures), frozen, MappingProxyType(requirements))


def sizes(profile):
    return {
        "default": {},                      # 200 deployments, 60 packages, 400 advisories, 90 days
        "largest": world_4.largest(profile),    # 300 deployments, up to 100 packages, 180 days
    }


def play(policy, seed, size="default", profile="standard"):
    """One quarter: (loss, slowest plan in seconds, upgrades planned, share of slots used)."""
    world = SimWorld(world_4.make_quarter(seed, profile=profile, **sizes(profile)[size]), policy)
    world.play()
    return (world.result.loss, world.slowest, world.upgrades,
            world.slots_used / max(1, world.slots_given))
