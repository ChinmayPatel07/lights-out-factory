"""Deployments and advisories over time (stage 4 "Exposures over time").

Facts are ordered by moment: (day, position), where the position is the order in which the
service accepted the request (D-34). A deployment runs, at a moment, what its last scan up to that
moment reported; an advisory covers, at a moment, the ranges of its last amendment up to then, or
those it was published with, and nothing before its publication or after its withdrawal.
"""

import bisect
from dataclasses import dataclass, field

from .model import Package, Range
from .versions import VersionKey

Moment = tuple[int, int]  # (day, position)
INF = float("inf")


def end_of(day: int) -> tuple[int, float]:
    """A moment after every moment of `day` and before any of the next day."""
    return (day, INF)


@dataclass
class Scan:
    moment: Moment
    packages: dict[Package, tuple[str, VersionKey]]  # text as scanned, its order key
    via: dict[Package, tuple[str, ...]]


@dataclass
class DeploymentRecord:
    team_id: str
    criticality: int
    windows: list[int]
    scans: list[Scan] = field(default_factory=list)  # by moment
    moments: list[Moment] = field(default_factory=list)  # the scans' moments, for bisect

    @property
    def packages(self) -> dict[Package, tuple[str, VersionKey]]:
        """What the deployment runs now."""
        return self.scans[-1].packages if self.scans else {}

    @property
    def last_scan_day(self) -> int | None:
        return self.scans[-1].moment[0] if self.scans else None

    def insert(self, scan: Scan) -> int:
        index = bisect.bisect(self.moments, scan.moment)
        self.moments.insert(index, scan.moment)
        self.scans.insert(index, scan)
        return index

    def scan_at(self, moment: tuple, known_before: int | None = None) -> Scan | None:
        """The scan in effect at a moment; only scans accepted before a position when given."""
        index = bisect.bisect_right(self.moments, moment) - 1
        while index >= 0:
            scan = self.scans[index]
            if known_before is None or scan.moment[1] < known_before:
                return scan
            index -= 1
        return None


@dataclass
class AdvisoryLog:
    """An advisory's publication, amendments and withdrawal, by moment."""
    published: Moment
    moments: list[Moment]
    ranges: list[tuple[Range, ...] | None]  # None from the withdrawal on
    severities: list[int]
    texts: list[dict]  # the current ranges as published or amended
    amended_day: int | None = None
    withdrawn_day: int | None = None
    exploited_day: int | None = None
    flagged_at: int | None = None  # the flag's position

    def change(self, moment: Moment, ranges: tuple[Range, ...] | None, severity: int) -> None:
        self.moments.append(moment)
        self.ranges.append(ranges)
        self.severities.append(severity)

    def ranges_at(self, moment: tuple) -> tuple[Range, ...] | None:
        index = bisect.bisect_right(self.moments, moment) - 1
        return self.ranges[index] if index >= 0 else None

    def severity_on(self, day: int) -> int:
        """The severity of its last amendment on a day at most `day`, else as published (D-32)."""
        index = bisect.bisect_right(self.moments, end_of(day)) - 1
        return self.severities[max(index, 0)]

    def exploited_known(self, known_before: int | None) -> int | None:
        """`exploited_day`, as known before a position when given (D-33)."""
        if known_before is not None and (self.flagged_at is None
                                         or self.flagged_at >= known_before):
            return None
        return self.exploited_day


def covers(ranges: tuple[Range, ...] | None, version: VersionKey) -> bool:
    if ranges is None:
        return False
    for r in ranges:
        if (r.introduced is None or version >= r.introduced) \
                and (r.fixed is None or version < r.fixed):
            return True
    return False
