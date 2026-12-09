"""A quantity learned per hour of the week — pure.

Used for what the house draws and for whether a car is plugged in: both are
habits that repeat by weekday and hour. Samples are fed cycle by cycle; each
finished clock hour becomes one sample of its (weekday, hour) bucket, kept as
a running mean over the last few weeks.
"""
from __future__ import annotations

from datetime import datetime

# A finished hour counts only when at least this much of it was observed.
MIN_HOUR_SECONDS = 1800
# A bucket (or a fallback group) is trusted from this many hours on.
MIN_SAMPLES = 2
# The running mean weighs a new hour at least 1/MAX_WEIGHT: about two months
# of the same weekday-hour, so a changed routine shows within weeks.
MAX_WEIGHT = 8

_WEEKDAYS = (0, 1, 2, 3, 4)
_WEEKEND = (5, 6)


class HourProfile:
    """Mean of a value per (weekday, hour), learned online."""

    def __init__(self) -> None:
        # (weekday, hour) -> [mean, samples]
        self.buckets: dict[tuple[int, int], list] = {}
        # The clock hour being accumulated: (date iso, hour, weekday).
        self._current: tuple | None = None
        self._sum = 0.0
        self._seconds = 0.0

    # ---- learning ------------------------------------------------------------

    def observe(self, local_now: datetime, value: float | None, seconds: float) -> None:
        """Add ``seconds`` of ``value`` at local time ``local_now``.

        A None value is a gap: the time passes, nothing is added, and an hour
        that ends up mostly gaps is not learned from.
        """
        key = (local_now.date().isoformat(), local_now.hour, local_now.weekday())
        if key != self._current:
            self._commit()
            self._current = key
        if value is None:
            return
        self._sum += float(value) * seconds
        self._seconds += seconds

    def _commit(self) -> None:
        if self._current is not None and self._seconds >= MIN_HOUR_SECONDS:
            _, hour, weekday = self._current
            mean, count = self.buckets.get((weekday, hour), [0.0, 0])
            sample = self._sum / self._seconds
            count = min(count + 1, MAX_WEIGHT)
            self.buckets[(weekday, hour)] = [mean + (sample - mean) / count, count]
        self._sum = 0.0
        self._seconds = 0.0

    # ---- reading -------------------------------------------------------------

    def _group(self, weekdays, hour: int) -> float | None:
        total, weight = 0.0, 0
        for weekday in weekdays:
            bucket = self.buckets.get((weekday, hour))
            if bucket:
                total += bucket[0] * bucket[1]
                weight += bucket[1]
        return total / weight if weight >= MIN_SAMPLES else None

    def expect(self, weekday: int, hour: int) -> float | None:
        """The expected value for that weekday and hour, or None while unknown.

        The bucket's own mean once it has enough hours; until then the same
        hour over the days of its kind (working days or weekend), then over
        all days.
        """
        bucket = self.buckets.get((weekday, hour))
        if bucket and bucket[1] >= MIN_SAMPLES:
            return bucket[0]
        kind = _WEEKEND if weekday in _WEEKEND else _WEEKDAYS
        value = self._group(kind, hour)
        if value is None:
            value = self._group(range(7), hour)
        return value

    @property
    def learned_hours(self) -> int:
        """Hours of the day (0–24) for which some expectation exists."""
        return sum(1 for hour in range(24) if self._group(range(7), hour) is not None
                   or any((d, hour) in self.buckets and self.buckets[(d, hour)][1] >= MIN_SAMPLES
                          for d in range(7)))

    # ---- persistence ---------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "buckets": {f"{d}:{h}": [round(v[0], 4), v[1]] for (d, h), v in self.buckets.items()},
            "current": list(self._current) if self._current else None,
            "sum": self._sum,
            "seconds": self._seconds,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "HourProfile":
        profile = cls()
        if not isinstance(data, dict):
            return profile
        for key, value in (data.get("buckets") or {}).items():
            try:
                day, hour = (int(part) for part in key.split(":"))
                profile.buckets[(day, hour)] = [float(value[0]), int(value[1])]
            except (ValueError, TypeError, IndexError):
                continue
        current = data.get("current")
        if isinstance(current, list) and len(current) == 3:
            profile._current = (current[0], current[1], current[2])
            profile._sum = float(data.get("sum") or 0.0)
            profile._seconds = float(data.get("seconds") or 0.0)
        return profile
