"""Sun hold-back: how much cheap night grid power to leave unbought — pure.

A car on an ``off_peak`` charger is normally filled from the grid overnight.
When tomorrow's sun is expected to deliver part of that, buying it at night
only to export the sun the next day costs the difference between the night
price and the injection price. This module works out how much the sun is
expected to put in the car, and from that the state of charge up to which
the night may charge from the grid.

Everything is deliberately on the cautious side: an hour counts only when the
surplus covers the charger's minimum, only for the share of such hours the
car has been plugged in before, and only for part of the forecast. Being
wrong one way (the car was home after all) costs nothing; being wrong the
other way leaves the car short.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .profile import HourProfile

# Local hour at which one "solar day" ends and the next begins: the evening
# belongs to the night before tomorrow's daylight.
ROLLOVER_HOUR = 20
# Share of the expected usable sun that is counted on.
DEFAULT_CAUTION = 0.7
# Days of review kept per appliance.
REVIEW_DAYS = 30

# Why there is (no) plan — the state of the per-appliance sun sensor.
STATUS_OK = "ok"
STATUS_OFF = "off"
STATUS_NO_CAPACITY = "no_capacity"
STATUS_NO_FORECAST = "no_forecast"
STATUS_LEARNING = "learning"
STATUSES = [STATUS_OK, STATUS_OFF, STATUS_NO_CAPACITY, STATUS_NO_FORECAST, STATUS_LEARNING]

MODE_OFF = "off"
MODE_SHADOW = "shadow"
MODE_ON = "on"
MODES = [MODE_OFF, MODE_SHADOW, MODE_ON]


def _hour_key(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _sun_between(solar_wh: dict, start: datetime, end: datetime) -> bool:
    """Whether the forecast has any production in a clock hour of [start, end)."""
    cursor = start.replace(minute=0, second=0, microsecond=0)
    while cursor < end:
        if solar_wh.get(_hour_key(cursor), 0.0) > 0:
            return True
        cursor += timedelta(hours=1)
    return False


def _day_end(local_now: datetime, solar_wh: dict | None = None) -> datetime:
    """The end of the solar day ``local_now`` belongs to.

    Normally the next ROLLOVER_HOUR. But once today's sun is over (the
    forecast has nothing left before that hour), the evening already belongs
    to tomorrow: a car plugged in on a winter Saturday at 17:00 is waiting
    for Sunday's sun, not for an evening that has none.
    """
    day = local_now.date()
    if local_now.hour >= ROLLOVER_HOUR:
        day += timedelta(days=1)
    end = datetime.combine(day, datetime.min.time(), local_now.tzinfo)
    end = end.replace(hour=ROLLOVER_HOUR)
    if solar_wh is not None and not _sun_between(solar_wh, local_now, end):
        end += timedelta(days=1)
    return end


def solar_day(local_now: datetime, solar_wh: dict | None = None) -> date:
    """The day whose daylight ``local_now`` belongs to (see ``_day_end``)."""
    return _day_end(local_now, solar_wh).date()


def horizon_end(local_now: datetime, needed_by: datetime | None = None,
                solar_wh: dict | None = None) -> datetime:
    """Until when sun counts: the end of the solar day, or when the car is needed."""
    end = _day_end(local_now, solar_wh)
    if needed_by is not None and local_now < needed_by < end:
        return needed_by
    return end


def hourly_wh(forecasts) -> dict[datetime, float]:
    """Sum forecast series into Wh per UTC clock hour.

    ``forecasts`` is an iterable of mappings ``moment -> Wh`` (aware
    datetimes); several arrays, or half-hourly series, add up.
    """
    total: dict[datetime, float] = {}
    for series in forecasts:
        for moment, value in series.items():
            if value is None:
                continue
            key = _hour_key(moment)
            total[key] = total.get(key, 0.0) + float(value)
    return total


@dataclass
class SunEstimate:
    """What the sun is expected to put in the car up to the horizon."""
    kwh: float
    # False when some daylight hour had no house-load figure yet (skipped).
    complete: bool
    # Per hour: (local start, solar kWh, house kW, presence, counted kWh).
    hours: list


def expected_sun(
    local_now: datetime,
    end: datetime,
    solar_wh: dict[datetime, float],
    house: HourProfile,
    presence: HourProfile | None,
    min_kw: float,
    max_kw: float,
    caution: float = DEFAULT_CAUTION,
) -> SunEstimate:
    """Expected usable solar energy for the car between ``local_now`` and ``end``.

    Per clock hour: the forecast production less the house's expected load is
    the surplus. It counts only when it covers the charger's minimum power
    (below that the car would import the rest), up to the charger's maximum,
    weighted by how often the car has been plugged in at that weekday and
    hour, and by ``caution``. Without a presence profile (no connected
    sensor) the car is taken to be there.
    """
    total, complete, hours = 0.0, True, []
    cursor = local_now.replace(minute=0, second=0, microsecond=0)
    while cursor < end:
        nxt = cursor + timedelta(hours=1)
        inside = (min(nxt, end) - max(cursor, local_now)).total_seconds() / 3600.0
        solar_kwh = solar_wh.get(_hour_key(cursor), 0.0) / 1000.0
        if inside > 0 and solar_kwh > 0:
            house_w = house.expect(cursor.weekday(), cursor.hour)
            if house_w is None:
                complete = False
            else:
                surplus_kw = solar_kwh - house_w / 1000.0
                usable_kw = min(max_kw, surplus_kw) if surplus_kw >= min_kw else 0.0
                if presence is None:
                    chance = 1.0
                else:
                    chance = presence.expect(cursor.weekday(), cursor.hour) or 0.0
                counted = usable_kw * inside * chance * caution
                total += counted
                hours.append((cursor, round(solar_kwh, 3), round(house_w / 1000.0, 3),
                              round(chance, 2), round(counted, 3)))
        cursor = nxt
    return SunEstimate(kwh=total, complete=complete, hours=hours)


def need_kwh(soc: float | None, target: float, capacity_kwh: float) -> float | None:
    """Energy to bring the car from ``soc`` to ``target`` (%), or None if unknown."""
    if soc is None:
        return None
    return max(0.0, (target - soc) / 100.0 * capacity_kwh)


def grid_soc_limit(target: float, capacity_kwh: float, expected_kwh: float) -> float:
    """State of charge (%) up to which the night may charge from the grid.

    The target less what the sun is expected to add. At or above it the car
    waits for the sun; as the day goes on and less sun is left to come, it
    rises back to the target.
    """
    if capacity_kwh <= 0:
        return target
    return max(0.0, min(target, target - expected_kwh / capacity_kwh * 100.0))


class HoldbackReview:
    """What the hold-back planned per solar day, against what the sun offered.

    The shadow evidence: ``planned`` is what would be (or was) left unbought
    on the night before, ``offered`` is what the sun could really have put in
    the car that day while it was plugged in.
    """

    def __init__(self) -> None:
        # day iso -> {"planned": kWh | None, "offered": kWh, "limit": %,
        #             "target": %, "car": name | None}
        self.days: dict[str, dict] = {}

    def _day(self, day: date) -> dict:
        key = day.isoformat()
        if key not in self.days:
            self.days[key] = {
                "planned": None, "offered": 0.0, "limit": None, "target": None, "car": None,
            }
            for old in sorted(self.days)[:-REVIEW_DAYS]:
                del self.days[old]
        return self.days[key]

    def note_night(self, day: date, soc: float, limit: float, target: float,
                   capacity_kwh: float, car: str | None = None) -> None:
        """A grid-charging night cycle: note the plan the first time the car
        reaches the limit (the moment the night would stop buying), and
        which car it was."""
        record = self._day(day)
        if record["planned"] is None and soc >= limit and limit < target:
            record["planned"] = round(max(0.0, target - soc) / 100.0 * capacity_kwh, 2)
            record["limit"] = round(limit, 1)
            record["target"] = target
            record["car"] = car

    def note_sun(self, day: date, usable_kw: float, seconds: float) -> None:
        """A cycle with the car plugged in: what the sun could deliver now."""
        if usable_kw > 0:
            record = self._day(day)
            record["offered"] += usable_kw * seconds / 3600.0

    def summary(self, saving_per_kwh: float) -> list[dict]:
        """Newest first: planned, offered, covered, short and the saving."""
        out = []
        for key in sorted(self.days, reverse=True):
            record = self.days[key]
            planned = record["planned"] or 0.0
            covered = min(planned, record["offered"])
            out.append({
                "day": key,
                "car": record.get("car"),
                "planned_kwh": round(planned, 2),
                "offered_kwh": round(record["offered"], 2),
                "covered_kwh": round(covered, 2),
                "short_kwh": round(planned - covered, 2),
                "saving": round(covered * saving_per_kwh, 2),
            })
        return out

    def to_dict(self) -> dict:
        return {"days": self.days}

    @classmethod
    def from_dict(cls, data: dict | None) -> "HoldbackReview":
        review = cls()
        if isinstance(data, dict) and isinstance(data.get("days"), dict):
            for key, record in data["days"].items():
                if isinstance(record, dict):
                    review.days[key] = {
                        "planned": record.get("planned"),
                        "offered": float(record.get("offered") or 0.0),
                        "limit": record.get("limit"),
                        "target": record.get("target"),
                        "car": record.get("car"),
                    }
        return review
