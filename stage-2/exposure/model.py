"""Plain domain values shared by the service and the planner."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .versions import Version, inside


@dataclass(frozen=True)
class Range:
    introduced: Version | None
    fixed: Version | None

    def contains(self, version: Version) -> bool:
        return inside(version, self.introduced, self.fixed)


@dataclass(frozen=True)
class Advisory:
    advisory_id: str
    package: str
    ranges: tuple[Range, ...]
    severity: int
    likelihood: int
    published_day: int
    exploited_day: int | None

    def affects(self, version: Version) -> bool:
        return any(r.contains(version) for r in self.ranges)


@dataclass(frozen=True)
class Deployment:
    deployment_id: str
    criticality: int
    windows: frozenset[int]
    packages: Mapping[str, Version]


@dataclass(frozen=True)
class Exposure:
    deployment_id: str
    advisory_id: str
    opened_day: int
    fix_by: int


@dataclass(frozen=True)
class PlanInput:
    day: int
    slots: int
    deployments: Mapping[str, Deployment]
    releases: Mapping[str, Sequence[Version]]  # per package, ascending
    advisories: Mapping[str, Advisory]
    exposures: Mapping[str, Sequence[Exposure]]  # per deployment; absent when it has none


@dataclass(frozen=True)
class Upgrade:
    deployment_id: str
    package: str
    version: Version
