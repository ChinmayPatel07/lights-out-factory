"""Running totals of open exposures by fix-by day, so the summary (§11) never walks the fleet.

An exposure's weight on day `d` is its base (criticality x severity x 10 when exploited) times 5
when `d > fix_by`. Exploit flags are accepted only on a day no later than the highest accepted day,
so the exploited factor is the flag itself whenever the summary is read.
"""


class RiskLedger:
    def __init__(self) -> None:
        self._buckets: dict[int, list[int]] = {}  # fix_by -> [count, exploited count, base sum]

    def add(self, fix_by: int, base: int, exploited: bool, sign: int = 1) -> None:
        """Count one open exposure in (sign=1) or out (sign=-1)."""
        bucket = self._buckets.setdefault(fix_by, [0, 0, 0])
        bucket[0] += sign
        bucket[1] += sign if exploited else 0
        bucket[2] += sign * base
        if bucket[0] == 0:
            del self._buckets[fix_by]

    def copy(self) -> "RiskLedger":
        twin = RiskLedger()
        twin._buckets = {fix_by: list(bucket) for fix_by, bucket in self._buckets.items()}
        return twin

    def summary(self, day: int) -> dict:
        open_count = overdue = exploited = risk = 0
        for fix_by, (count, flagged, base) in self._buckets.items():
            late = day > fix_by
            open_count += count
            overdue += count if late else 0
            exploited += flagged
            risk += base * (5 if late else 1)
        return {"day": day, "open_exposures": open_count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}
