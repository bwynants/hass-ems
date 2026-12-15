"""Sun hold-back: the Home Assistant side.

Learns the house's load and each charger's plug-in habit per hour of the
week, reads the Energy dashboard's solar forecast, and from those works out
per appliance how much of tomorrow's sun the car can be expected to take (see
``ems_core.holdback`` for the arithmetic and the reasoning). In ``shadow``
mode the result is only published and reviewed; in ``on`` and ``auto`` mode
the coordinator hands the resulting grid-charge limit to the optimizer.
``auto`` takes the share of the estimate it counts on from a replay of the
reviewed nights instead of from the forecast's accuracy.

Nothing here needs configuring beyond the appliance's battery capacity: the
profiles are learned from EMS's own readings (no recorder queries) and the
forecast is whatever the Energy dashboard already uses. How much of that
forecast is counted on is learned too, from what the panels produced on the
days it was made for (``ems_core.solar_accuracy``).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN, CONTROLLER_UPDATE_INTERVAL, MODE_UNMANAGED, SUNDOWN_SOLAR_W,
    CONF_CONNECTED_SENSOR, CONF_EV_SOC_SENSOR, CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_CAPACITY_SENSOR, CONF_NEEDED_BY, CONF_SUN_HOLDBACK,
    CONF_CHARGE_TARGET_SOC, DEFAULT_CHARGE_TARGET_SOC, CONF_WORKDAY_SENSOR,
)
from .helpers import read_sensor_optional, UNAVAILABLE_STATES
from .ems_core import ForecastAccuracy, HourProfile, LayeredProfile, draw_ahead_amps, holdback

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 300
FORECAST_REFRESH = timedelta(minutes=30)
# A forecast older than this is not planned on.
FORECAST_MAX_AGE = timedelta(hours=3)
# The workday sensor is asked about the coming days this often (and at once
# when a day it has not been asked about comes into view).
WORKDAY_REFRESH = timedelta(hours=6)
# Today and the two days after: as far as an estimate ever looks.
WORKDAY_DAYS_AHEAD = 2
# Cars whose own plug-in habit is kept per charger. The names come from the
# user's car sensor; the cap keeps a sensor that reports nonsense from
# filling the store.
MAX_CARS = 6


async def async_fetch_solar_forecast(hass: HomeAssistant):
    """Wh per UTC hour from the Energy dashboard's solar forecasts, or None.

    Uses the same per-integration hook the Energy dashboard itself calls
    (``async_get_solar_forecast``), for every forecast selected on a solar
    source there. None when no forecast is configured or none answers.
    """
    from homeassistant.components.energy.data import async_get_manager
    from homeassistant.components.energy.websocket_api import async_get_energy_platforms

    manager = await async_get_manager(hass)
    prefs = manager.data or {}
    entry_ids: list[str] = []
    for source in prefs.get("energy_sources", []):
        if source.get("type") == "solar":
            entry_ids.extend(source.get("config_entry_solar_forecast") or [])
    if not entry_ids:
        return None
    platforms = await async_get_energy_platforms(hass)
    series = []
    for entry_id in dict.fromkeys(entry_ids):
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain not in platforms:
            continue
        getter = platforms[entry.domain]
        # Home Assistant has handed out both the platform module and the
        # function itself here, depending on the version.
        getter = getattr(getter, "async_get_solar_forecast", getter)
        forecast = await getter(hass, entry_id)
        raw = (forecast or {}).get("wh_hours") or {}
        parsed = {}
        for moment, value in raw.items():
            when = dt_util.parse_datetime(moment) if isinstance(moment, str) else moment
            if when is None:
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=dt_util.UTC)
            parsed[when] = value
        if parsed:
            series.append(parsed)
    return holdback.hourly_wh(series) if series else None


class SunPlanner:
    """Profiles, forecast and per-appliance hold-back plans of one EMS entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, f"{DOMAIN}_sun_{entry_id}")
        self.house = HourProfile()
        self.presence: dict[str, HourProfile] = {}
        # uid -> car name -> that car's own plug-in habit, where a car
        # sensor says which car is at the charger.
        self.car_presence: dict[str, dict[str, HourProfile]] = {}
        self.reviews: dict[str, holdback.HoldbackReview] = {}
        self.accuracy = ForecastAccuracy()
        self.solar_wh: dict | None = None
        self._forecast_at: datetime | None = None
        self._forecast_tried: datetime | None = None
        self._forecast_error: str | None = None
        self._fetching = False
        # Local date -> working day or not, as the optional workday sensor
        # says. Empty without one.
        self.workdays: dict[date, bool] = {}
        self._workdays_tried: datetime | None = None
        self._workdays_fetching = False
        self._workdays_error: str | None = None
        # uid -> the plan published for the sensors, the card and diagnostics.
        self.plans: dict[str, dict] = {}

    # ---- persistence ---------------------------------------------------------

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return
        self.house = HourProfile.from_dict(data.get("house"))
        self.presence = {
            uid: HourProfile.from_dict(raw)
            for uid, raw in (data.get("presence") or {}).items()
        }
        self.car_presence = {
            uid: {str(car): HourProfile.from_dict(raw) for car, raw in cars.items()}
            for uid, cars in (data.get("car_presence") or {}).items()
            if isinstance(cars, dict)
        }
        self.reviews = {
            uid: holdback.HoldbackReview.from_dict(raw)
            for uid, raw in (data.get("reviews") or {}).items()
        }
        self.accuracy = ForecastAccuracy.from_dict(data.get("accuracy"))

    def _snapshot(self) -> dict:
        return {
            "house": self.house.to_dict(),
            "presence": {uid: p.to_dict() for uid, p in self.presence.items()},
            "car_presence": {
                uid: {car: p.to_dict() for car, p in cars.items()}
                for uid, cars in self.car_presence.items()
            },
            "reviews": {uid: r.to_dict() for uid, r in self.reviews.items()},
            "accuracy": self.accuracy.to_dict(),
        }

    def save_soon(self) -> None:
        self._store.async_delay_save(self._snapshot, SAVE_DELAY_SECONDS)

    async def async_save_now(self) -> None:
        await self._store.async_save(self._snapshot())

    # ---- forecast ------------------------------------------------------------

    def _maybe_refresh_forecast(self, now: datetime) -> None:
        """Start a forecast refresh in the background when one is due."""
        if self._fetching:
            return
        if self._forecast_tried is not None and now - self._forecast_tried < FORECAST_REFRESH:
            return
        self._forecast_tried = now
        self._fetching = True
        self.hass.async_create_task(self._async_refresh_forecast(now))

    async def _async_refresh_forecast(self, now: datetime) -> None:
        try:
            result = await async_fetch_solar_forecast(self.hass)
            if result is None:
                self._forecast_error = "no solar forecast in the Energy dashboard"
            else:
                self.solar_wh = result
                self._forecast_at = now
                self._forecast_error = None
                # Its own guard: a failure in the bookkeeping must not be
                # reported as a forecast that could not be read.
                try:
                    self.accuracy.note_forecast(dt_util.as_local(now), result)
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("could not record the solar forecast for review")
        except Exception as err:  # noqa: BLE001 - any integration's hook may fail
            self._forecast_error = f"{type(err).__name__}: {err}"
            _LOGGER.warning("could not read the solar forecast: %s", err)
        finally:
            self._fetching = False

    def _forecast(self, now: datetime) -> dict | None:
        if self.solar_wh is None or self._forecast_at is None:
            return None
        if now - self._forecast_at > FORECAST_MAX_AGE:
            return None
        return self.solar_wh

    # ---- working days --------------------------------------------------------

    def _update_workdays(self, now: datetime, today: date, coordinator) -> bool | None:
        """Keep ``workdays`` current; return whether today is a working day.

        Today comes from the sensor's own state. The days after are asked
        from the Workday integration in the background. Without a sensor
        configured nothing is known and everything behaves as before.
        """
        entry = getattr(coordinator, "entry", None)
        config = {**entry.data, **entry.options} if entry is not None else {}
        entity_id = config.get(CONF_WORKDAY_SENSOR)
        if not entity_id:
            self.workdays = {}
            self._workdays_tried = None
            return None
        for old in [day for day in self.workdays if day < today]:
            del self.workdays[old]
        state = self.hass.states.get(entity_id)
        # An unavailable sensor leaves what was read earlier today standing.
        if state is not None and state.state in ("on", "off"):
            self.workdays[today] = state.state == "on"
        ahead = [today + timedelta(days=n) for n in range(1, WORKDAY_DAYS_AHEAD + 1)]
        due = (
            self._workdays_tried is None
            or now - self._workdays_tried >= WORKDAY_REFRESH
            or (any(day not in self.workdays for day in ahead)
                and now - self._workdays_tried >= FORECAST_REFRESH)
        )
        if due and not self._workdays_fetching:
            self._workdays_tried = now
            self._workdays_fetching = True
            self.hass.async_create_task(self._async_refresh_workdays(entity_id, ahead))
        return self.workdays.get(today)

    async def _async_refresh_workdays(self, entity_id: str, days: list[date]) -> None:
        try:
            for day in days:
                response = await self.hass.services.async_call(
                    "workday", "check_date",
                    {"entity_id": entity_id, "check_date": day},
                    blocking=True, return_response=True,
                )
                answer = ((response or {}).get(entity_id) or {}).get("workday")
                if isinstance(answer, bool):
                    self.workdays[day] = answer
            self._workdays_error = None
        except Exception as err:  # noqa: BLE001 - another integration's action
            self._workdays_error = f"{type(err).__name__}: {err}"
            _LOGGER.warning("could not ask the workday sensor about the coming days: %s", err)
        finally:
            self._workdays_fetching = False

    # ---- per cycle -----------------------------------------------------------

    def _connected(self, raw: dict) -> bool | None:
        """The connected sensor's reading; None when unknown or not configured."""
        entity_id = raw.get(CONF_CONNECTED_SENSOR)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in UNAVAILABLE_STATES:
            return None
        return state.state == "on"

    def _needed_by(self, raw: dict, local_now: datetime) -> datetime | None:
        """The appliance's needed-by moment (local), from its optional entity.

        A date-and-time state is taken as is; a time-only state means its
        next occurrence.
        """
        entity_id = raw.get(CONF_NEEDED_BY)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in UNAVAILABLE_STATES:
            return None
        moment = dt_util.parse_datetime(state.state)
        if moment is not None:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=local_now.tzinfo)
            return dt_util.as_local(moment)
        clock = dt_util.parse_time(state.state)
        if clock is None:
            return None
        moment = local_now.replace(
            hour=clock.hour, minute=clock.minute, second=0, microsecond=0
        )
        return moment if moment > local_now else moment + timedelta(days=1)

    def _capacity(self, raw: dict) -> float | None:
        sensor = raw.get(CONF_BATTERY_CAPACITY_SENSOR)
        value = read_sensor_optional(self.hass, sensor) if sensor else None
        if value is None:
            value = raw.get(CONF_BATTERY_CAPACITY_KWH)
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def update(self, now, inputs, raw_by_uid, coordinator, energy, excess_amps,
               voltage: float) -> None:
        """One control cycle: learn, plan, and set the limits that apply.

        ``excess_amps`` is the gross surplus (the managed appliances' own draw
        added back), so ``solar − excess`` is what the house draws without
        them. Sets ``grid_soc_limit`` on the inputs of appliances whose
        hold-back is ``on`` or ``auto`` and has a plan.
        """
        local_now = dt_util.as_local(now)
        seconds = CONTROLLER_UPDATE_INTERVAL
        house_w = max(0.0, energy.solar_w - excess_amps * voltage)
        # Working day or day off, where a workday sensor is configured: the
        # profiles learn both kinds, and the estimate is told about the days
        # it covers.
        workday_today = self._update_workdays(now, local_now.date(), coordinator)
        workdays = dict(self.workdays)
        self.house.observe(local_now, house_w, seconds, workday_today)
        self.accuracy.observe(local_now, energy.solar_w, seconds)
        self._maybe_refresh_forecast(now)
        forecast = self._forecast(now)
        # The share of the forecast that is counted on, learned from how the
        # forecast has matched this roof (the fixed default until it is).
        accuracy = self.accuracy.summary(local_now.date())
        day = holdback.solar_day(local_now, forecast)
        plans: dict[str, dict] = {}
        # What the appliances served before each one are drawing: that part
        # of the surplus is not on offer to it.
        ahead_amps = draw_ahead_amps(inputs)

        for app in inputs:
            raw = raw_by_uid.get(app.uid) or {}
            if app.mode == MODE_UNMANAGED or not raw.get(CONF_EV_SOC_SENSOR):
                continue
            surplus_kw = max(
                0.0, (excess_amps - ahead_amps.get(app.uid, 0.0)) * voltage / 1000.0
            )
            connected = self._connected(raw)
            has_presence = bool(raw.get(CONF_CONNECTED_SENSOR))
            if has_presence:
                profile = self.presence.setdefault(app.uid, HourProfile())
                profile.observe(
                    local_now, None if connected is None else float(connected), seconds,
                    workday_today,
                )
                # Each known car's own habit: plugged in or not. With
                # something plugged in but no name for it, nobody can say
                # which car it is, and the time is a gap for all of them.
                cars = self.car_presence.setdefault(app.uid, {})
                if app.car is not None and app.car not in cars and len(cars) < MAX_CARS:
                    cars[app.car] = HourProfile()
                for name, car_profile in cars.items():
                    if connected is None or (connected and app.car is None):
                        here = None
                    else:
                        here = 1.0 if connected and app.car == name else 0.0
                    car_profile.observe(local_now, here, seconds, workday_today)
            mode = coordinator.get_appliance_persistent_setting(
                app.uid, CONF_SUN_HOLDBACK, None, holdback.MODE_OFF
            )
            if mode not in holdback.MODES:
                mode = holdback.MODE_OFF
            target = coordinator.get_appliance_persistent_setting(
                app.uid, CONF_CHARGE_TARGET_SOC, None, DEFAULT_CHARGE_TARGET_SOC
            )
            try:
                target = float(target)
            except (TypeError, ValueError):
                target = float(DEFAULT_CHARGE_TARGET_SOC)
            capacity = self._capacity(raw)
            min_kw = app.min_amps * voltage / 1000.0
            max_kw = app.max_amps * voltage / 1000.0
            review = self.reviews.setdefault(app.uid, holdback.HoldbackReview())
            # The self-tuning replays the reviewed nights once per solar day,
            # in every mode: `shadow` and `on` show what `auto` would use.
            # Without a connected sensor there is no honest record of what
            # the sun offered the car, so nothing is tuned.
            if has_presence:
                review.tune(day, accuracy["share"])

            share = accuracy["share"]
            plan = {
                "mode": mode, "status": holdback.STATUS_OK, "target_soc": target,
                "capacity_kwh": capacity, "expected_kwh": None, "need_kwh": None,
                "grid_soc_limit": None, "needed_by": None, "active": False, "hours": [],
                "forecast_share": accuracy["share"],
                "forecast_share_learned": accuracy["learned"],
                "forecast_days": accuracy["days"],
                # The share really counted on, and where it comes from.
                "share": share,
                "share_source": "forecast" if accuracy["learned"] else "default",
                # What `auto` uses, or would use, for this car and this day.
                "tuning": (
                    holdback.TUNING_LEARNING if has_presence
                    else holdback.TUNING_NO_CONNECTED_SENSOR
                ),
                "tuned_share": None, "tuned_level": None, "tuned_nights": None,
                "habit": None,
                # Whose plug-in habit the estimate uses: the connected car's
                # name, or None for the charger's (any car).
                "habit_of": None,
                # Working day or not for the days the estimate can cover,
                # from the optional workday sensor (empty without one).
                "workdays": {day.isoformat(): value for day, value in sorted(workdays.items())},
            }
            if mode == holdback.MODE_OFF:
                plan["status"] = holdback.STATUS_OFF
            elif forecast is None:
                plan["status"] = holdback.STATUS_NO_FORECAST
            else:
                # The estimate needs no capacity: it is kWh of sun, not % of
                # battery. Only the limit does, so with no car plugged in (a
                # capacity sensor that follows the connected car reads
                # unknown) the expected sun is still shown.
                needed_by = self._needed_by(raw, local_now)
                horizon = holdback.horizon_end(local_now, needed_by, forecast)
                presence = self.presence.get(app.uid) if has_presence else None
                # The car's own habit where it has one, the charger's
                # (any car plugged in) for what is not known about it yet.
                own = self.car_presence.get(app.uid, {}).get(app.car) if has_presence else None
                if own is not None:
                    presence = LayeredProfile(own, presence)
                    plan["habit_of"] = app.car
                estimate = holdback.expected_sun(
                    local_now, horizon, forecast, self.house, presence,
                    min_kw, max_kw, caution=share, workdays=workdays,
                )
                plan["habit"] = None if estimate.habit is None else round(estimate.habit, 2)
                tuned = review.tuned_share(app.car, estimate.habit) if has_presence else None
                if tuned is not None:
                    plan.update(
                        tuning=holdback.TUNING_OK, tuned_share=tuned[0],
                        tuned_level=tuned[1], tuned_nights=tuned[2],
                    )
                    if mode == holdback.MODE_AUTO:
                        # The tuned share replaces the forecast share; the
                        # two are never stacked.
                        share = tuned[0]
                        plan.update(share=share, share_source="tuned")
                        estimate = holdback.expected_sun(
                            local_now, horizon, forecast, self.house, presence,
                            min_kw, max_kw, caution=share, workdays=workdays,
                        )
                plan.update(
                    expected_kwh=round(estimate.kwh, 2),
                    needed_by=needed_by,
                    hours=[
                        {"hour": start.isoformat(), "solar_kwh": solar, "house_kw": house,
                         "presence": chance, "counted_kwh": counted}
                        for start, solar, house, chance, counted in estimate.hours
                    ],
                )
                if not estimate.complete and estimate.kwh == 0:
                    plan["status"] = holdback.STATUS_LEARNING
                elif capacity is None:
                    plan["status"] = holdback.STATUS_NO_CAPACITY
            if plan["expected_kwh"] is not None and capacity is not None:
                limit = holdback.grid_soc_limit(target, capacity, estimate.kwh)
                plan.update(
                    need_kwh=holdback.need_kwh(app.soc, target, capacity),
                    grid_soc_limit=round(limit, 1),
                )
                if mode in holdback.ACTIVE_MODES:
                    app.grid_soc_limit = limit
                    plan["active"] = True
                # The review. A night cycle: cheap tariff, no sun, car there.
                if connected is not False and app.soc is not None:
                    if energy.off_peak and energy.solar_w <= SUNDOWN_SOLAR_W:
                        # A one-off charge in the night: it was charged past
                        # the plan on purpose, so the night says nothing
                        # about the plan and is left out.
                        if app.charge_once:
                            review.note_override(day)
                        # What the night starts from, for the replay. Only on
                        # a whole estimate, and with the car known to be there.
                        if estimate.complete and (connected is True or not has_presence):
                            review.note_start(
                                day, plan["need_kwh"], estimate.raw_kwh, estimate.habit,
                                share, app.car,
                            )
                        review.note_night(day, app.soc, limit, target, capacity, app.car)
            # What the sun could put in this car right now, whatever the mode:
            # this is the evidence the shadow weeks collect, and what the
            # self-tuning replays. Less what the appliances ahead of it take.
            if connected is not False and surplus_kw >= min_kw:
                review.note_sun(day, min(max_kw, surplus_kw), seconds, app.car)
            if plan["need_kwh"] is not None:
                plan["need_kwh"] = round(plan["need_kwh"], 2)
            plan["review"] = review.summary(
                max(0.0, energy.cost_offpeak - energy.gain_peak)
            )[:7]
            plans[app.uid] = plan

        for uid in set(self.presence) - {a.uid for a in inputs}:
            del self.presence[uid]
        for uid in set(self.car_presence) - {a.uid for a in inputs}:
            del self.car_presence[uid]
        for uid in set(self.reviews) - {a.uid for a in inputs}:
            del self.reviews[uid]
        self.plans = plans
        self.save_soon()

    def diagnostics(self) -> dict:
        return {
            "forecast_at": self._forecast_at,
            "forecast_error": self._forecast_error,
            "forecast_hours": len(self.solar_wh or {}),
            "house_profile": self.house.to_dict()["buckets"],
            "presence_profiles": {
                uid: p.to_dict()["buckets"] for uid, p in self.presence.items()
            },
            "car_presence_profiles": {
                uid: {car: p.to_dict()["buckets"] for car, p in cars.items()}
                for uid, cars in self.car_presence.items()
            },
            "plans": self.plans,
            "workdays": {day.isoformat(): value for day, value in sorted(self.workdays.items())},
            "workdays_error": self._workdays_error,
            "forecast_accuracy": self.accuracy.summary(dt_util.now().date()),
            "reviews": {uid: r.to_dict()["days"] for uid, r in self.reviews.items()},
            "tuning": {uid: r.to_dict()["tuned"] for uid, r in self.reviews.items()},
        }
