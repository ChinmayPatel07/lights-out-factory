"""The order in which waiting writes run, one at a time (D-23).

The head of the queue runs next unless it is a plan; then the plan with the highest day among
the plans waiting at the head runs (ties: arrival order). Other writes keep their place, and a
plan never passes an earlier write that is not a plan. Nothing waits for more requests to arrive.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager


class _Ticket:
    __slots__ = ("plan_day",)

    def __init__(self, plan_day: int | None) -> None:
        self.plan_day = plan_day  # None for any write that is not a plan


class WriteQueue:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._waiting: list[_Ticket] = []  # in arrival order
        self._busy = False

    @contextmanager
    def turn(self, plan_day: int | None) -> Iterator[None]:
        """Wait for this write's turn and hold it for the block."""
        ticket = _Ticket(plan_day)
        with self._changed:
            self._waiting.append(ticket)
            while self._busy or self._next() is not ticket:
                self._changed.wait()
            self._waiting.remove(ticket)
            self._busy = True
        try:
            yield
        finally:
            with self._changed:
                self._busy = False
                self._changed.notify_all()

    def waiting(self) -> int:
        with self._changed:
            return len(self._waiting)

    def _next(self) -> _Ticket:
        chosen = self._waiting[0]
        if chosen.plan_day is None:
            return chosen
        for ticket in self._waiting[1:]:
            if ticket.plan_day is None:
                break
            if ticket.plan_day > chosen.plan_day:
                chosen = ticket
        return chosen
