"""Totals of open exposures, so the summary (§11) never walks the fleet.

On a day `d`, an open exposure weighs its base (criticality x severity) times 10 when exploited
(`d >= exploited_day`) and times 5 when overdue (`d > fix_by`), and nothing while it is accepted
(`d <= accepted_until`, the highest `until` of its acceptances that began by then; D-30). The
totals are kept by (fix_by, exploited_day, accepted_until), so that one set of totals answers
for every day up to the next change of criticality, severity or acceptances.
"""

Weight = tuple[tuple[int, int | None, int | None], int]  # (fix_by, exploited, accepted), base


class RiskLedger:
    def __init__(self) -> None:
        self._buckets: dict[tuple[int, int | None, int | None], list[int]] = {}  # [count, base]

    def add(self, weight: Weight, sign: int = 1) -> None:
        """Count one open exposure in (sign=1) or out (sign=-1)."""
        bucket_key, base = weight
        bucket = self._buckets.get(bucket_key)
        if bucket is None:
            bucket = self._buckets[bucket_key] = [0, 0]
        bucket[0] += sign
        bucket[1] += sign * base
        if bucket == [0, 0]:  # undoing changes out of order passes through other zero counts
            del self._buckets[bucket_key]

    def copy(self) -> "RiskLedger":
        twin = RiskLedger()
        twin._buckets = {bucket_key: list(bucket) for bucket_key, bucket in self._buckets.items()}
        return twin

    def summary(self, day: int) -> dict:
        open_count = overdue = exploited = risk = 0
        for (fix_by, exploited_day, accepted_until), (count, base) in self._buckets.items():
            open_count += count
            flagged = exploited_day is not None and day >= exploited_day
            if flagged:
                exploited += count
            if accepted_until is not None and day <= accepted_until:
                continue
            late = day > fix_by
            if late:
                overdue += count
            risk += base * (10 if flagged else 1) * (5 if late else 1)
        return {"day": day, "open_exposures": open_count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}
