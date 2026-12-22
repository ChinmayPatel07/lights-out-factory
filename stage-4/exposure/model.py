"""Plain domain values shared by the service and the planner.

A package is its ecosystem and its name. Versions are order keys from `versions.key`, compared
only within one package's ecosystem.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from .versions import VersionKey

Package = tuple[str, str]  # (ecosystem, name)


@dataclass(frozen=True)
class Range:
    introduced: VersionKey | None
    fixed: VersionKey | None

    def contains(self, version: VersionKey) -> bool:
        if self.introduced is not None and version < self.introduced:
            return False
        return self.fixed is None or version < self.fixed


@dataclass(frozen=True)
class Requirement:
    """A release's requirement: another package of its ecosystem, inside a range (stage 3)."""
    package: Package
    range: Range


@dataclass(frozen=True)
class Advisory:
    advisory_id: str
    package: Package
    ranges: tuple[Range, ...]
    severity: int
    likelihood: int
    published_day: int
    exploited_day: int | None

    def affects(self, version: VersionKey) -> bool:
        for r in self.ranges:  # Range.contains, inlined: replay asks this millions of times
            if (r.introduced is None or version >= r.introduced) \
                    and (r.fixed is None or version < r.fixed):
                return True
        return False


@dataclass(frozen=True)
class Deployment:
    deployment_id: str
    criticality: int
    windows: frozenset[int]
    packages: Mapping[Package, VersionKey]


@dataclass(frozen=True)
class Exposure:
    deployment_id: str
    advisory_id: str
    opened_day: int
    fix_by: int


@dataclass(frozen=True)
class PlanInput:  # pylint: disable=too-many-instance-attributes
    day: int
    slots: int
    deployments: Mapping[str, Deployment]
    releases: Mapping[Package, Sequence[VersionKey]]  # ascending; yanked releases left out
    advisories: Mapping[str, Advisory]  # as they stand on `day`; withdrawn ones left out
    # Open exposures per deployment, but those accepted on `day`; absent when it has none.
    exposures: Mapping[str, Sequence[Exposure]]
    frozen: frozenset[str]  # deployments frozen on `day`: no upgrade for them
    # package -> released version (yanked too, D-20) -> what it requires; () for nothing. A
    # package's mapping is replaced, not changed, when the package gets a release.
    requirements: Mapping[Package, Mapping[VersionKey, tuple[Requirement, ...]]] = \
        MappingProxyType({})


@dataclass(frozen=True)
class Upgrade:
    deployment_id: str
    package: Package
    version: VersionKey


def shares_slots(package: Package) -> bool:
    """Whether upgrades of this package to one version take one slot together."""
    return package[0] != "plain"
