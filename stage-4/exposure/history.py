"""What the fleet looked like at the end of earlier days (stage 3 "Reading the past", stage 4).

`Timeline` keeps one value per day for what changes only going forward (a deployment's
criticality and windows). `Ledgers` keeps the risk totals at the end of each day that saw a
change: the totals of the day in progress (`live`) and a snapshot per earlier day. Each snapshot
answers for its day and every day up to the next snapshot.

A late scan or a late exploit flag (stage 4) changes snapshots of earlier days. Each such change
is kept as a delta with the position of the request that made it, so the totals of a day as they
were known before a given request (`known`, D-31) are the snapshot without the later deltas.
"""

import bisect
from typing import Any

from .risk import RiskLedger, Weight


class Timeline:
    """One value's history: days ascending, one value per day."""

    __slots__ = ("days", "values")

    def __init__(self) -> None:
        self.days: list[int] = []
        self.values: list[Any] = []

    def record(self, day: int, value: Any) -> None:
        """`value` holds from the end of `day` on."""
        if self.days and self.days[-1] == day:
            self.values[-1] = value
        elif not self.values or self.values[-1] != value:
            self.days.append(day)
            self.values.append(value)

    def at(self, day: int, default: Any = None) -> Any:
        index = bisect.bisect_right(self.days, day) - 1
        return self.values[index] if index >= 0 else default


class Snapshot:
    __slots__ = ("day", "ledger", "deltas")

    def __init__(self, day: int, ledger: RiskLedger, deltas: list) -> None:
        self.day = day
        self.ledger = ledger
        self.deltas: list[tuple[int, Weight, int]] = deltas  # (position, weight, sign), in order

    def move(self, position: int, old: Weight | None, new: Weight | None) -> None:
        for weight, sign in ((old, -1), (new, 1)):
            if weight is not None:
                self.ledger.add(weight, sign)
                self.deltas.append((position, weight, sign))

    def known_before(self, position: int) -> RiskLedger:
        """The totals without the changes of requests at `position` or later."""
        later = len(self.deltas) - bisect.bisect_left(self.deltas, (position,))
        if not later:
            return self.ledger
        ledger = self.ledger.copy()
        for _, weight, sign in self.deltas[-later:]:
            ledger.add(weight, -sign)
        return ledger


class Ledgers:
    def __init__(self) -> None:
        self.live = RiskLedger()
        self._days: list[int] = []
        self._snapshots: list[Snapshot] = []

    def close_day(self, day: int) -> None:
        """Keep the totals as they stand at the end of `day`, before a later day begins."""
        self._days.append(day)
        self._snapshots.append(Snapshot(day, self.live.copy(), []))

    def at(self, day: int, known_before: int | None = None) -> RiskLedger:
        """The totals for `day` (below the live day), optionally as known before a position."""
        index = bisect.bisect_right(self._days, day) - 1
        if index < 0:
            return RiskLedger()
        snapshot = self._snapshots[index]
        return snapshot.ledger if known_before is None else snapshot.known_before(known_before)

    def snapshots_from(self, day: int) -> list[Snapshot]:
        """The snapshots answering for `day` and later days."""
        return self._snapshots[max(bisect.bisect_right(self._days, day) - 1, 0):]

    def split(self, day: int) -> None:
        """Give `day` a snapshot of its own (a copy of the one answering for it, deltas
        included), so that a change from `day` on leaves the days before it alone."""
        index = bisect.bisect_right(self._days, day) - 1
        if index >= 0 and self._days[index] != day:
            source = self._snapshots[index]
            self._days.insert(index + 1, day)
            self._snapshots.insert(index + 1, Snapshot(day, source.ledger.copy(),
                                                       list(source.deltas)))
