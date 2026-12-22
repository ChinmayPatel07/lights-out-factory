"""Top-level packages and `via` (stage 3, "Top-level packages", D-21).

On one deployment, package A requires package B when the release of the version A runs lists B
and the deployment runs B, whether or not B's version is inside the range (D-21). A package is
top-level when nothing it runs requires it; a package's `via` is the top-level packages from
which requirements lead to it, itself included when it is top-level.
"""

from collections.abc import Iterable, Mapping

from .model import Package, Requirement
from .versions import VersionKey

Requirements = Mapping[Package, Mapping[VersionKey, tuple[Requirement, ...]]]


def via_of(running: Mapping[Package, VersionKey],
           requirements: Requirements) -> dict[Package, tuple[str, ...]]:
    """Each running package's `via`: top-level package names, sorted and unique."""
    edges: dict[Package, list[Package]] = {}
    required: set[Package] = set()
    for package, version in running.items():
        needs = [r.package for r in requirements.get(package, {}).get(version, ())
                 if r.package in running and r.package != package]
        edges[package] = needs
        required.update(needs)
    reached: dict[Package, set[str]] = {package: set() for package in running}
    for top in running.keys() - required:
        for package in _reachable(top, edges):
            reached[package].add(top[1])
    return {package: tuple(sorted(names)) for package, names in reached.items()}


def _reachable(start: Package, edges: Mapping[Package, Iterable[Package]]) -> set[Package]:
    seen = {start}
    stack = [start]
    while stack:
        for following in edges[stack.pop()]:
            if following not in seen:
                seen.add(following)
                stack.append(following)
    return seen
