"""What the fleet looked like at the end of each earlier day (stage 3, "Reading the past").

Accepted days never go down (§3), so every history is a list of (day, value) appended in day
order; a value recorded again on the same day replaces that day's. The value at the end of day
`d` is the last one recorded on a day at most `d`. Nothing here walks the fleet: the state records
what an event changed once the event is applied, and each read looks up one key per item it
returns.
"""

import bisect
from collections.abc import Hashable
from typing import Any

from .risk import RiskLedger


class Timeline:
    """One value's history: days ascending, one value per day."""

    __slots__ = ("days", "values")

    def __init__(self) -> None:
        self.days: list[int] = []
        self.values: list[Any] = []

    def record(self, day: int, value: Any) -> None:
        """`value` holds from the end of `day` on; None is also what a new timeline holds."""
        if self.days and self.days[-1] == day:
            self.values[-1] = value
            return
        unchanged = self.values[-1] == value if self.values else value is None
        if not unchanged:
            self.days.append(day)
            self.values.append(value)

    def at(self, day: int, default: Any = None) -> Any:
        index = bisect.bisect_right(self.days, day) - 1
        return self.values[index] if index >= 0 else default

    def last(self, default: Any = None) -> Any:
        return self.values[-1] if self.values else default


class History:
    """Timelines keyed by what they describe, and the risk totals at the end of each day."""

    def __init__(self) -> None:
        self._timelines: dict[Hashable, Timeline] = {}
        # deployment_id -> {advisory id: its package's ecosystem} ever exposed
        self._ever: dict[str, dict[str, str]] = {}
        # (deployment_id, ecosystem or None) -> those advisory ids, sorted when first read
        self._ever_sorted: dict[tuple[str, str | None], list[str]] = {}
        self._ledger_days: list[int] = []
        self._ledgers: list[RiskLedger] = []

    def record(self, name: Hashable, day: int, value: Any) -> None:
        timeline = self._timelines.get(name)
        if timeline is None:
            if value is None:
                return  # a new timeline holds None already
            timeline = self._timelines[name] = Timeline()
        timeline.record(day, value)

    def at(self, name: Hashable, day: int, default: Any = None) -> Any:
        timeline = self._timelines.get(name)
        return default if timeline is None else timeline.at(day, default)

    def last(self, name: Hashable, default: Any = None) -> Any:
        timeline = self._timelines.get(name)
        return default if timeline is None else timeline.last(default)

    # ---- exposures ------------------------------------------------------------------------

    def note_exposure(self, deployment_id: str, advisory_id: str, ecosystem: str) -> None:
        """Remember that this deployment was once exposed to this advisory."""
        ever = self._ever.setdefault(deployment_id, {})
        if advisory_id not in ever:
            ever[advisory_id] = ecosystem
            self._ever_sorted.pop((deployment_id, None), None)
            self._ever_sorted.pop((deployment_id, ecosystem), None)

    def ever_exposed(self, deployment_id: str, ecosystem: str | None) -> list[str]:
        """The advisory ids this deployment was ever exposed to, sorted."""
        scope = (deployment_id, ecosystem)
        ever = self._ever_sorted.get(scope)
        if ever is None:
            ever = self._ever_sorted[scope] = sorted(
                advisory_id for advisory_id, eco in self._ever.get(deployment_id, {}).items()
                if ecosystem is None or eco == ecosystem)
        return ever

    # ---- risk totals ----------------------------------------------------------------------

    def close_day(self, day: int, ledger: RiskLedger) -> None:
        """Keep the risk totals as they stand at the end of `day`, before a later day begins."""
        self._ledger_days.append(day)
        self._ledgers.append(ledger.copy())

    def ledger_at(self, day: int) -> RiskLedger:
        index = bisect.bisect_right(self._ledger_days, day) - 1
        return self._ledgers[index] if index >= 0 else RiskLedger()
