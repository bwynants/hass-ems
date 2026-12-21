"""How well the solar forecast has matched this roof — pure.

Whoever plans on tomorrow's forecast has to know how far to trust it. A
forecast is wrong in its own way per installation: one runs steadily high, another is
right on clear days and far off on broken cloud. Instead of one fixed
discount for everybody, this module keeps, per day, the forecast as it stood
before that day's sun came up and what the panels then really produced, and
derives from those days the share of a forecast that can be counted on.

That share is a low quantile of "produced ÷ forecast", not the middle: the
planning errs on the cautious side, so it counts on what the sun delivered
on most days, not on the average day. It is never more than the
forecast itself, and until enough days are known it is the fixed default.

Next to the days it keeps the same two figures per clock hour: the forecast
of an hour as it stood when that hour began, and what was produced in it.
From the hours of today that are over comes today's ratio (``today_ratio``):
how this day is going against its forecast so far. The share for the rest
of today is the learned one moved part of the way to it (``share_today``).
How far, and over how many hours the ratio is best taken, can be measured on
a roof from the recorded hours (``rest_of_day``,
``tools/forecast_backtest.py``).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from .forecast import DEFAULT_CAUTION

# Days of history kept.
KEEP_DAYS = 45
# The share is learned from this many usable days on.
MIN_DAYS = 5
# A day weighs half as much after this many days: the error of a forecast
# changes with the season (low sun, snow, shade from bare or leafy trees).
HALF_LIFE_DAYS = 14.0
# The quantile of "produced ÷ forecast" that is planned on: on three days in
# four the sun delivered at least this share of its forecast.
CAUTIOUS_QUANTILE = 0.25
# The learned share is pulled toward the default while days are few: it
# counts for days ÷ (days + SHRINK_DAYS).
SHRINK_DAYS = 5.0
# Bounds of the share. Never above the forecast itself.
MIN_SHARE = 0.3
MAX_SHARE = 1.0
# A day with less forecast than this says nothing about the error.
MIN_FORECAST_KWH = 1.0
# A day counts only when production was observed for this part of the hours
# the forecast had sun in (a restart or a lost sensor leaves a hole).
MIN_COVERAGE = 0.9
# Today's ratio is taken over this many of the last finished clock hours.
RATIO_HOURS = 3
# Under this much forecast in those hours there is no ratio: at dawn a few
# watts either way are a ratio of anything.
RATIO_MIN_FORECAST_KWH = 0.5
# How far today's ratio moves the share for the rest of today. Not measured
# yet: half and half until the recorded hours say otherwise.
TODAY_WEIGHT = 0.5


def _utc_hour(moment: datetime) -> datetime:
    return moment.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def window_ratio(hours: dict, before_hour: int, window: int = RATIO_HOURS) -> dict | None:
    """Produced ÷ forecast over the last ``window`` clock hours before
    ``before_hour``, from one day's hourly records.

    An hour without a forecast, or not observed for MIN_COVERAGE of it, is
    left out; None when what is left has too little forecast to say anything.
    """
    forecast_wh, actual_wh, used = 0.0, 0.0, 0
    for hour in range(max(0, before_hour - window), before_hour):
        record = hours.get(hour)
        if record is None or record["seen"] < MIN_COVERAGE * 3600.0:
            continue
        forecast_wh += record["forecast"]
        actual_wh += record["actual"]
        used += 1
    if forecast_wh < RATIO_MIN_FORECAST_KWH * 1000.0:
        return None
    return {
        "ratio": round(actual_wh / forecast_wh, 2),
        "forecast_kwh": round(forecast_wh / 1000.0, 2),
        "actual_kwh": round(actual_wh / 1000.0, 2),
        "hours": used,
    }


def rest_of_day(hours: dict, from_hour: int) -> tuple[float, float]:
    """(forecast kWh, produced kWh) of the observed hours from ``from_hour``
    on: what a ratio taken before that hour is measured against."""
    forecast_wh, actual_wh = 0.0, 0.0
    for hour, record in hours.items():
        if hour >= from_hour and record["seen"] >= MIN_COVERAGE * 3600.0:
            forecast_wh += record["forecast"]
            actual_wh += record["actual"]
    return forecast_wh / 1000.0, actual_wh / 1000.0


def share_today(share: float, ratio: float | None, weight: float = TODAY_WEIGHT) -> float:
    """The share for the rest of today: the learned share moved ``weight``
    of the way to today's ratio, never above the forecast itself. Without a
    ratio it is the learned share."""
    if ratio is None:
        return share
    return max(0.0, min(MAX_SHARE, share + weight * (ratio - share)))


def weighted_quantile(values: list[float], weights: list[float], q: float) -> float | None:
    """The smallest value at which the weight at or below it reaches ``q``."""
    pairs = sorted(zip(values, weights))
    total = sum(weight for _, weight in pairs)
    if not pairs or total <= 0:
        return None
    running = 0.0
    for value, weight in pairs:
        running += weight
        if running >= q * total:
            return value
    return pairs[-1][0]


class ForecastAccuracy:
    """Per local day: the forecast before sunrise, and what was produced."""

    def __init__(self) -> None:
        # day iso -> {"forecast": kWh, "first": local hour, "last": local hour,
        #             "actual": kWh, "seen": seconds observed in first..last}
        self.days: dict[str, dict] = {}
        # day iso -> local hour -> {"forecast": Wh as it stood when the hour
        # began, "actual": Wh, "seen": seconds observed}
        self.hourly: dict[str, dict[int, dict]] = {}

    # ---- recording -----------------------------------------------------------

    def note_forecast(self, local_now: datetime, solar_wh: dict[datetime, float]) -> None:
        """Keep the forecast of today and tomorrow, as long as it is still a
        forecast: once a day's first hour of sun has begun its figure is
        frozen, and a day first seen after that is not recorded at all.
        """
        for offset in (0, 1):
            day = local_now.date() + timedelta(days=offset)
            total, sunny = 0.0, []
            for hour in range(24):
                start = datetime.combine(day, time(hour), local_now.tzinfo)
                wh = solar_wh.get(_utc_hour(start), 0.0) or 0.0
                if wh > 0:
                    total += wh
                    sunny.append(hour)
                # Per hour the same rule as per day, an hour at a time: its
                # figure follows the forecast until the hour begins.
                if start > local_now:
                    hours = self.hourly.setdefault(day.isoformat(), {})
                    if wh > 0:
                        hours.setdefault(hour, {"actual": 0.0, "seen": 0.0})["forecast"] = float(wh)
                    else:
                        hours.pop(hour, None)
            if not sunny:
                continue
            if local_now >= datetime.combine(day, time(sunny[0]), local_now.tzinfo):
                continue
            record = self.days.setdefault(day.isoformat(), {"actual": 0.0, "seen": 0.0})
            record.update(forecast=round(total / 1000.0, 3), first=sunny[0], last=sunny[-1])
        for old in sorted(self.days)[:-KEEP_DAYS]:
            del self.days[old]
        for key in [key for key, hours in self.hourly.items() if not hours]:
            del self.hourly[key]
        for old in sorted(self.hourly)[:-KEEP_DAYS]:
            del self.hourly[old]

    def observe(self, local_now: datetime, solar_w: float | None, seconds: float) -> None:
        """Add ``seconds`` of production ``solar_w``; None is a gap."""
        if solar_w is None:
            return
        produced_wh = max(0.0, float(solar_w)) * seconds / 3600.0
        hour = self.hourly.get(local_now.date().isoformat(), {}).get(local_now.hour)
        if hour is not None:
            hour["actual"] += produced_wh
            hour["seen"] += seconds
        record = self.days.get(local_now.date().isoformat())
        if record is None:
            return
        record["actual"] += produced_wh / 1000.0
        if record["first"] <= local_now.hour <= record["last"]:
            record["seen"] += seconds

    # ---- reading -------------------------------------------------------------

    def _usable(self, today: date) -> list[tuple[date, float]]:
        """(day, produced ÷ forecast) of the finished days that can be judged."""
        out = []
        for key in sorted(self.days):
            day = date.fromisoformat(key)
            record = self.days[key]
            if day >= today or record["forecast"] < MIN_FORECAST_KWH:
                continue
            sun_seconds = (record["last"] - record["first"] + 1) * 3600.0
            if record["seen"] < MIN_COVERAGE * sun_seconds:
                continue
            out.append((day, record["actual"] / record["forecast"]))
        return out

    def _quantile(self, today: date, q: float) -> tuple[float | None, int]:
        usable = self._usable(today)
        value = weighted_quantile(
            [ratio for _, ratio in usable],
            [0.5 ** ((today - day).days / HALF_LIFE_DAYS) for day, _ in usable],
            q,
        )
        return value, len(usable)

    def share(self, today: date) -> float:
        """The share of a forecast to count on: learned, or the default."""
        low, count = self._quantile(today, CAUTIOUS_QUANTILE)
        if low is None or count < MIN_DAYS:
            return DEFAULT_CAUTION
        low = max(MIN_SHARE, min(MAX_SHARE, low))
        return DEFAULT_CAUTION + (low - DEFAULT_CAUTION) * count / (count + SHRINK_DAYS)

    def today_ratio(self, local_now: datetime) -> dict | None:
        """How today is going against its forecast: produced ÷ forecast over
        the last finished clock hours (see ``window_ratio``), or None."""
        hours = self.hourly.get(local_now.date().isoformat())
        return window_ratio(hours, local_now.hour) if hours else None

    def summary(self, today: date) -> dict:
        """The share in use, what it rests on, and the days behind it."""
        median, count = self._quantile(today, 0.5)
        judged = dict(self._usable(today))
        return {
            "share": round(self.share(today), 2),
            "learned": count >= MIN_DAYS,
            "days": count,
            # The typical day: above 1 the forecast runs low, below 1 high.
            "typical": None if median is None else round(median, 2),
            "history": [
                {
                    "day": key,
                    "forecast_kwh": round(record["forecast"], 2),
                    "actual_kwh": round(record["actual"], 2),
                    "ratio": (
                        round(judged[date.fromisoformat(key)], 2)
                        if date.fromisoformat(key) in judged else None
                    ),
                }
                for key, record in sorted(self.days.items(), reverse=True)
                if date.fromisoformat(key) < today
            ],
        }

    # ---- persistence ---------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "days": self.days,
            # JSON keys are strings; the figures need no more than a Wh.
            "hourly": {
                day: {
                    str(hour): {
                        "forecast": round(record["forecast"], 1),
                        "actual": round(record["actual"], 1),
                        "seen": round(record["seen"]),
                    }
                    for hour, record in sorted(hours.items())
                }
                for day, hours in sorted(self.hourly.items())
            },
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> "ForecastAccuracy":
        accuracy = cls()
        hourly = data.get("hourly") if isinstance(data, dict) else None
        for key, hours in (hourly.items() if isinstance(hourly, dict) else ()):
            try:
                date.fromisoformat(key)
                parsed = {
                    int(hour): {
                        "forecast": float(record["forecast"]),
                        "actual": float(record.get("actual") or 0.0),
                        "seen": float(record.get("seen") or 0.0),
                    }
                    for hour, record in hours.items()
                }
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            if parsed:
                accuracy.hourly[key] = parsed
        raw = data.get("days") if isinstance(data, dict) else None
        if not isinstance(raw, dict):
            return accuracy
        for key, record in raw.items():
            try:
                date.fromisoformat(key)
                accuracy.days[key] = {
                    "forecast": float(record["forecast"]),
                    "first": int(record["first"]),
                    "last": int(record["last"]),
                    "actual": float(record.get("actual") or 0.0),
                    "seen": float(record.get("seen") or 0.0),
                }
            except (KeyError, TypeError, ValueError):
                continue
        return accuracy
