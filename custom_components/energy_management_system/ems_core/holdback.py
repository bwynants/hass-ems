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
# Days of review kept per appliance: the self-tuning replays them.
REVIEW_DAYS = 90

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
# On, with the share of the estimate tuned on the reviewed nights (see the
# tuning section below) instead of taken from the forecast's accuracy alone.
MODE_AUTO = "auto"
MODES = [MODE_OFF, MODE_SHADOW, MODE_ON, MODE_AUTO]
# The modes in which the grid-charge limit is really applied.
ACTIVE_MODES = (MODE_ON, MODE_AUTO)

# ---- self-tuning ------------------------------------------------------------
# Each reviewed night says what the car needed, what the estimate was before
# any share was taken of it, and what the sun then offered. For any share the
# night can be replayed: the plan is min(need, share x estimate), the offer
# covers part of it and the rest is short. The share that scores best over
# the recent nights is the tuned one. It replaces the forecast share: the
# replay already holds the forecast's error, the house-load error and the
# days the car was away.

# A night is replayed only when both figures are at least this many kWh.
TUNE_MIN_KWH = 0.5
# A group of nights is tuned from this many usable nights on.
TUNE_MIN_NIGHTS = 10
# A night weighs half as much after this many days.
TUNE_HALF_LIFE_DAYS = 21.0
# The candidate shares: 0, 0.05, ... 1.0. Never more than the estimate.
TUNE_STEPS = 20
# A share moves at most this much per day.
TUNE_DAILY_STEP = 0.10
# What a kWh short weighs against a kWh covered. A shortfall costs no money
# (it is bought in the next cheap period), so this is how much a car under
# its target is minded: at 3, one kWh short cancels three kWh saved, roughly
# "what the sun delivered three days in four".
TUNE_SHORT_WEIGHT = 3.0
# Nights are grouped by the plug-in habit of the coming day: at or above this
# share of the day's usable sun falling in hours the car is usually plugged
# in, it is a "usually home" day.
HABIT_HOME = 0.7
KIND_HOME = "home"
KIND_SOMETIMES = "sometimes"

# Which group a tuned share came from, most specific first.
LEVEL_CAR_KIND = "car_day"
LEVEL_CAR = "car"
LEVEL_CHARGER = "charger"

# Why there is (no) tuned share.
TUNING_OK = "ok"
TUNING_LEARNING = "learning"
TUNING_NO_CONNECTED_SENSOR = "no_connected_sensor"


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
    # The same estimate before the caution was taken of it.
    raw_kwh: float = 0.0
    # The plug-in habit of these hours: the share of the usable sun that
    # falls in hours the car is usually plugged in (0-1). None without a
    # presence profile, or when there is no usable sun at all.
    habit: float | None = None


def expected_sun(
    local_now: datetime,
    end: datetime,
    solar_wh: dict[datetime, float],
    house: HourProfile,
    presence: HourProfile | None,
    min_kw: float,
    max_kw: float,
    caution: float = DEFAULT_CAUTION,
    workdays: dict[date, bool] | None = None,
) -> SunEstimate:
    """Expected usable solar energy for the car between ``local_now`` and ``end``.

    Per clock hour: the forecast production less the house's expected load is
    the surplus. It counts only when it covers the charger's minimum power
    (below that the car would import the rest), up to the charger's maximum,
    weighted by how often the car has been plugged in at that weekday and
    hour, and by ``caution``. Without a presence profile (no connected
    sensor) the car is taken to be there.

    ``workdays`` says per local date whether it is a working day, where a
    workday sensor knows: a public holiday or a day's leave is then expected
    to go like a day off, whatever its weekday (see ``HourProfile.expect``).
    """
    total, complete, hours = 0.0, True, []
    raw, full = 0.0, 0.0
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
                surplus_kw = solar_kwh - house_w / 1000.0
                usable_kw = min(max_kw, surplus_kw) if surplus_kw >= min_kw else 0.0
                if presence is None:
                    chance = 1.0
                else:
                    chance = presence.expect(cursor.weekday(), cursor.hour, workday) or 0.0
                counted = usable_kw * inside * chance * caution
                total += counted
                raw += usable_kw * inside * chance
                full += usable_kw * inside
                hours.append((cursor, round(solar_kwh, 3), round(house_w / 1000.0, 3),
                              round(chance, 2), round(counted, 3)))
        cursor = nxt
    habit = raw / full if presence is not None and full > 0 else None
    return SunEstimate(kwh=total, complete=complete, hours=hours, raw_kwh=raw, habit=habit)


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


def day_kind(habit: float | None) -> str | None:
    """The kind of day a plug-in habit figure stands for, or None if unknown."""
    if habit is None:
        return None
    return KIND_HOME if habit >= HABIT_HOME else KIND_SOMETIMES


def replay_score(nights: list[dict], share: float, today: date,
                 short_weight: float = TUNE_SHORT_WEIGHT) -> float:
    """How ``share`` would have done on ``nights``: kWh covered less the
    weighted kWh short, recent nights counting more."""
    score = 0.0
    for night in nights:
        plan = min(night["need"], share * night["raw"])
        covered = min(plan, night["offered"])
        weight = 0.5 ** ((today - night["day"]).days / TUNE_HALF_LIFE_DAYS)
        score += weight * (covered - short_weight * (plan - covered))
    return score


def best_share(nights: list[dict], today: date, current: float,
               short_weight: float = TUNE_SHORT_WEIGHT) -> float:
    """The candidate share that scores best on ``nights``.

    Many shares can score the same (a night whose need caps the plan does
    not tell them apart); the one closest to ``current`` then stands, so the
    share does not wander without a reason.
    """
    candidates = [step / TUNE_STEPS for step in range(TUNE_STEPS + 1)]
    scores = [replay_score(nights, share, today, short_weight) for share in candidates]
    top = max(scores)
    tied = [share for share, score in zip(candidates, scores) if top - score <= 1e-9]
    return min(tied, key=lambda share: (abs(share - current), share))


def _group_key(car: str | None, kind: str | None) -> str:
    """The key a group's tuned share is kept under: "car|kind", "car|" for
    all of a car's days, "*" for every night at the charger."""
    return f"{car or ''}|{kind or ''}"


CHARGER_KEY = "*"


class HoldbackReview:
    """What the hold-back planned per solar day, against what the sun offered.

    The shadow evidence: ``planned`` is what would be (or was) left unbought
    on the night before, ``offered`` is what the sun could really have put in
    the car that day while it was plugged in.
    """

    def __init__(self) -> None:
        # day iso -> {"planned": kWh | None, "offered": kWh, "limit": %,
        #             "target": %, "car": name | None,
        #             and, for the self-tuning, as they stood when the night
        #             began: "need": kWh | None, "raw": kWh (the estimate
        #             before any share), "habit": 0-1 | None, "share": the
        #             share in force,
        #             "skipped": True when the night was charged past the
        #             plan on purpose (a one-off charge): no plan is noted
        #             for it and it is not replayed}
        self.days: dict[str, dict] = {}
        # The tuned shares: group key -> share, and the nights each rests on.
        # Worked out once per solar day (``tuned_day``).
        self.shares: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self.tuned_day: str | None = None

    def _day(self, day: date) -> dict:
        key = day.isoformat()
        if key not in self.days:
            self.days[key] = {
                "planned": None, "offered": 0.0, "limit": None, "target": None, "car": None,
                "need": None, "raw": None, "habit": None, "share": None,
                "skipped": False,
            }
            for old in sorted(self.days)[:-REVIEW_DAYS]:
                del self.days[old]
        return self.days[key]

    def note_start(self, day: date, need_kwh: float, raw_kwh: float,
                   habit: float | None, share: float, car: str | None = None) -> None:
        """The first night cycle with the car there: what it needs, what the
        sun is expected to bring before any share is taken of it, and the
        plug-in habit of the coming day. Noted once: later in the night the
        car has charged and the need no longer says what was decided on."""
        record = self._day(day)
        if record.get("skipped"):
            return
        if record["need"] is None:
            record["need"] = round(need_kwh, 2)
            record["raw"] = round(raw_kwh, 2)
            record["habit"] = None if habit is None else round(habit, 2)
            record["share"] = round(share, 2)
            if record["car"] is None:
                record["car"] = car

    def note_night(self, day: date, soc: float, limit: float, target: float,
                   capacity_kwh: float, car: str | None = None) -> None:
        """A grid-charging night cycle: note the plan the first time the car
        reaches the limit (the moment the night would stop buying), and
        which car it was."""
        record = self._day(day)
        if record.get("skipped"):
            return
        if record["planned"] is None and soc >= limit and limit < target:
            record["planned"] = round(max(0.0, target - soc) / 100.0 * capacity_kwh, 2)
            record["limit"] = round(limit, 1)
            record["target"] = target
            record["car"] = car

    def note_override(self, day: date) -> None:
        """The night before ``day`` was charged past the plan on purpose (a
        one-off charge): drop what was noted for it and note nothing more,
        so it counts neither as a plan in the review nor in the tuning."""
        record = self._day(day)
        if not record.get("skipped"):
            record.update(
                skipped=True, planned=None, limit=None, target=None,
                need=None, raw=None, habit=None, share=None,
            )

    def note_sun(self, day: date, usable_kw: float, seconds: float,
                 car: str | None = None) -> None:
        """A cycle with the car plugged in: what the sun could deliver now.

        Not when another car than the night's is plugged in: sun that car
        gets says nothing about the plan made for the first one.
        """
        if usable_kw > 0:
            record = self._day(day)
            if car is not None and record["car"] is not None and car != record["car"]:
                return
            record["offered"] += usable_kw * seconds / 3600.0

    # ---- self-tuning ---------------------------------------------------------

    def nights(self, today: date) -> list[dict]:
        """The finished solar days that can be replayed, oldest first."""
        out = []
        for key in sorted(self.days):
            day = date.fromisoformat(key)
            record = self.days[key]
            need, raw = record.get("need"), record.get("raw")
            if day >= today or need is None or raw is None or record.get("skipped"):
                continue
            if need < TUNE_MIN_KWH or raw < TUNE_MIN_KWH:
                continue
            out.append({
                "day": day, "car": record.get("car"), "kind": day_kind(record.get("habit")),
                "need": need, "raw": raw, "offered": record["offered"],
            })
        return out

    def tune(self, today: date, start_share: float) -> None:
        """Work out the tuned shares, once per solar day.

        Per group with enough nights: the best share on its nights, reached
        in steps of at most TUNE_DAILY_STEP a day. A group tuned for the
        first time starts from ``start_share`` (the share in use until now).
        """
        if self.tuned_day == today.isoformat():
            return
        self.tuned_day = today.isoformat()
        nights = self.nights(today)
        groups: dict[str, list[dict]] = {CHARGER_KEY: nights}
        for night in nights:
            groups.setdefault(_group_key(night["car"], None), []).append(night)
            if night["kind"] is not None:
                groups.setdefault(_group_key(night["car"], night["kind"]), []).append(night)
        shares, counts = {}, {}
        for key, group in groups.items():
            counts[key] = len(group)
            if len(group) < TUNE_MIN_NIGHTS:
                continue
            current = self.shares.get(key, start_share)
            best = best_share(group, today, current)
            step = max(-TUNE_DAILY_STEP, min(TUNE_DAILY_STEP, best - current))
            shares[key] = round(max(0.0, min(1.0, current + step)), 3)
        self.shares, self.counts = shares, counts

    def tuned_share(self, car: str | None, habit: float | None) -> tuple[float, str, int] | None:
        """The tuned share for ``car`` on a day with this plug-in habit:
        (share, level, nights), from the most specific group that has one.
        None while no group has enough nights."""
        ladder = [(_group_key(car, None), LEVEL_CAR), (CHARGER_KEY, LEVEL_CHARGER)]
        kind = day_kind(habit)
        if kind is not None:
            ladder.insert(0, (_group_key(car, kind), LEVEL_CAR_KIND))
        for key, level in ladder:
            if key in self.shares:
                return self.shares[key], level, self.counts.get(key, 0)
        return None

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
                "share": record.get("share"),
                "planned_kwh": round(planned, 2),
                "offered_kwh": round(record["offered"], 2),
                "covered_kwh": round(covered, 2),
                "short_kwh": round(planned - covered, 2),
                "saving": round(covered * saving_per_kwh, 2),
            })
        return out

    def to_dict(self) -> dict:
        return {
            "days": self.days,
            "tuned": {"day": self.tuned_day, "shares": self.shares, "counts": self.counts},
        }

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
                        # Absent in a review saved before the self-tuning:
                        # such a day cannot be replayed.
                        "need": record.get("need"),
                        "raw": record.get("raw"),
                        "habit": record.get("habit"),
                        "share": record.get("share"),
                        "skipped": bool(record.get("skipped")),
                    }
        tuned = data.get("tuned") if isinstance(data, dict) else None
        if isinstance(tuned, dict):
            try:
                review.shares = {str(k): float(v) for k, v in (tuned.get("shares") or {}).items()}
                review.counts = {str(k): int(v) for k, v in (tuned.get("counts") or {}).items()}
                review.tuned_day = tuned.get("day")
            except (TypeError, ValueError):
                review.shares, review.counts, review.tuned_day = {}, {}, None
        return review
