"""Solar forecast arithmetic: how much sun an appliance can expect — pure.

From the forecast production per hour and the house's learned load, this
module works out how much surplus is expected to be usable by an appliance
between now and the end of the solar day.

Everything is deliberately on the cautious side: only a share of the
forecast is counted on, and an hour counts only when what is then left over
the house covers the appliance's minimum power.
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
    to tomorrow: on a winter Saturday at 17:00 the sun still to come is
    Sunday's, not that of an evening that has none.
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


def horizon_end(local_now: datetime, solar_wh: dict | None = None) -> datetime:
    """Until when sun counts: the end of the solar day."""
    return _day_end(local_now, solar_wh)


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
    """What the sun is expected to offer an appliance up to the horizon."""
    kwh: float
    # False when some daylight hour had no house-load figure yet (skipped).
    complete: bool
    # Per hour: (local start, solar kWh, house kW, counted kWh, share of the
    # forecast counted on).
    hours: list
    # The same estimate with the whole forecast counted on.
    raw_kwh: float = 0.0


def expected_sun(
    local_now: datetime,
    end: datetime,
    solar_wh: dict[datetime, float],
    house: HourProfile,
    min_kw: float,
    max_kw: float,
    caution: float = DEFAULT_CAUTION,
    workdays: dict[date, bool] | None = None,
    shares: dict[date, float] | None = None,
) -> SunEstimate:
    """Expected usable solar energy between ``local_now`` and ``end``.

    Per clock hour: the share ``caution`` of the forecast production, less
    the house's expected load, is the surplus. It counts only when it covers
    the appliance's minimum power (below that the rest would be imported),
    up to its maximum.

    The share is taken of the production, not of the surplus: it is learned
    as produced ÷ forecast, and the house draws what it draws whatever the
    sun does. Half the sun over a house that takes a third of the forecast
    leaves a sixth of it, not a third.

    ``shares`` gives a local date a share of its own, in place of
    ``caution``: today, once its own sun has said how the day is going.

    ``workdays`` says per local date whether it is a working day, where a
    workday sensor knows: a public holiday or a day's leave is then expected
    to go like a day off, whatever its weekday (see ``HourProfile.expect``).
    """
    total, raw, complete, hours = 0.0, 0.0, True, []
    cursor = local_now.replace(minute=0, second=0, microsecond=0)
    while cursor < end:
        nxt = cursor + timedelta(hours=1)
        inside = (min(nxt, end) - max(cursor, local_now)).total_seconds() / 3600.0
        solar_kwh = solar_wh.get(_hour_key(cursor), 0.0) / 1000.0
        if inside > 0 and solar_kwh > 0:
            workday = workdays.get(cursor.date()) if workdays else None
            house_w = house.expect(cursor.weekday(), cursor.hour, workday)
            if house_w is None:
                complete = False
            else:
                share = (shares or {}).get(cursor.date(), caution)
                house_kw = house_w / 1000.0

                def usable(solar_kw: float) -> float:
                    surplus_kw = solar_kw - house_kw
                    return min(max_kw, surplus_kw) if surplus_kw >= min_kw else 0.0

                counted = usable(solar_kwh * share) * inside
                total += counted
                raw += usable(solar_kwh) * inside
                hours.append((cursor, round(solar_kwh, 3), round(house_kw, 3),
                              round(counted, 3), round(share, 2)))
        cursor = nxt
    return SunEstimate(kwh=total, complete=complete, hours=hours, raw_kwh=raw)
