"""A quantity learned per hour of the week — pure.

Used for what the house draws and for whether a car is plugged in: both are
habits that repeat by weekday and hour. Samples are fed cycle by cycle; each
finished clock hour becomes one sample of its (weekday, hour) bucket, kept as
a running mean over the last few weeks.

Optionally each hour is also told whether its day was a working day (from a
workday sensor). The profile then learns, next to the weekdays, what a
working day and a day off look like in general, and which of the two each
weekday usually is. A date that is known to be the other kind than its
weekday usually is (a public holiday on a Tuesday, a working Saturday) is
then expected to go like that kind of day, not like its weekday.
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
# The "weekday" under which the hours of all working days, and of all days
# off, are kept next to the seven real ones.
KIND_WORK = 7
KIND_OFF = 8
# The count of a weekday's working days and days off is halved past this many
# hours, so a changed week shows within a few months.
_KIND_HOURS_CAP = 400


class HourProfile:
    """Mean of a value per (weekday, hour), learned online."""

    def __init__(self) -> None:
        # (weekday, hour) -> [mean, samples]
        self.buckets: dict[tuple[int, int], list] = {}
        # The clock hour being accumulated: (date iso, hour, weekday).
        self._current: tuple | None = None
        self._sum = 0.0
        self._seconds = 0.0
        # Whether the hour being accumulated is on a working day; None when
        # no workday sensor says.
        self._workday: bool | None = None
        # weekday -> [hours seen on a working day, hours seen on a day off]
        self.kinds: dict[int, list] = {}

    # ---- learning ------------------------------------------------------------

    def observe(self, local_now: datetime, value: float | None, seconds: float,
                workday: bool | None = None) -> None:
        """Add ``seconds`` of ``value`` at local time ``local_now``.

        A None value is a gap: the time passes, nothing is added, and an hour
        that ends up mostly gaps is not learned from. ``workday`` says
        whether today is a working day, where that is known.
        """
        key = (local_now.date().isoformat(), local_now.hour, local_now.weekday())
        if key != self._current:
            self._commit()
            self._current = key
        self._workday = workday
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
            if self._workday is not None:
                kind = KIND_WORK if self._workday else KIND_OFF
                mean, count = self.buckets.get((kind, hour), [0.0, 0])
                count = min(count + 1, MAX_WEIGHT)
                self.buckets[(kind, hour)] = [mean + (sample - mean) / count, count]
                seen = self.kinds.setdefault(weekday, [0, 0])
                seen[0 if self._workday else 1] += 1
                if seen[0] + seen[1] > _KIND_HOURS_CAP:
                    seen[0], seen[1] = seen[0] // 2, seen[1] // 2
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

    def usually_workday(self, weekday: int) -> bool | None:
        """Whether that weekday has mostly been a working day; None while
        no workday sensor has said, or when it is as often one as the other."""
        seen = self.kinds.get(weekday)
        if not seen or seen[0] == seen[1]:
            return None
        return seen[0] > seen[1]

    def expect(self, weekday: int, hour: int, workday: bool | None = None) -> float | None:
        """The expected value for that weekday and hour, or None while unknown.

        The bucket's own mean once it has enough hours; until then the same
        hour over the days of its kind (working days or weekend), then over
        all days.

        ``workday`` says what the date in question is, where a workday sensor
        knows. When that is not what the weekday usually is, the hour is
        expected to go like the working days, or the days off, in general.
        """
        learned = None
        if workday is not None:
            learned = self.buckets.get((KIND_WORK if workday else KIND_OFF, hour))
            if learned and learned[1] < MIN_SAMPLES:
                learned = None
            usual = self.usually_workday(weekday)
            if learned and usual is not None and usual != workday:
                return learned[0]
        bucket = self.buckets.get((weekday, hour))
        if bucket and bucket[1] >= MIN_SAMPLES:
            return bucket[0]
        # A weekday not seen enough yet: what its kind of day looks like.
        if learned:
            return learned[0]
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
            "kinds": {str(day): list(seen) for day, seen in self.kinds.items()},
            "workday": self._workday,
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
            workday = data.get("workday")
            profile._workday = workday if isinstance(workday, bool) else None
        for day, seen in (data.get("kinds") or {}).items():
            try:
                profile.kinds[int(day)] = [int(seen[0]), int(seen[1])]
            except (ValueError, TypeError, IndexError):
                continue
        return profile


class LayeredProfile:
    """A profile that falls back on another for what it does not know yet.

    Used for a car's own plug-in habit over the charger's: a car seen for a
    few days has no figure for most hours, and until it has, the charger's
    habit (any car plugged in) is the best there is.
    """

    def __init__(self, own: HourProfile, fallback: HourProfile | None) -> None:
        self.own = own
        self.fallback = fallback

    def expect(self, weekday: int, hour: int, workday: bool | None = None) -> float | None:
        value = self.own.expect(weekday, hour, workday)
        if value is None and self.fallback is not None:
            value = self.fallback.expect(weekday, hour, workday)
        return value
