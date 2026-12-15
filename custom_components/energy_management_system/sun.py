"""Sun hold-back: the Home Assistant side.

Learns the house's load and each charger's plug-in habit per hour of the
week, reads the Energy dashboard's solar forecast, and from those works out
per appliance how much of tomorrow's sun the car can be expected to take (see
``ems_core.holdback`` for the arithmetic and the reasoning). In ``shadow``
mode the result is only published and reviewed; in ``on`` mode the
coordinator hands the resulting grid-charge limit to the optimizer.

Nothing here needs configuring beyond the appliance's battery capacity: the
profiles are learned from EMS's own readings (no recorder queries) and the
forecast is whatever the Energy dashboard already uses. How much of that
forecast is counted on is learned too, from what the panels produced on the
days it was made for (``ems_core.solar_accuracy``).
"""
from __future__ import annotations

from datetime import datetime, timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN, CONTROLLER_UPDATE_INTERVAL, MODE_UNMANAGED, SUNDOWN_SOLAR_W,
    CONF_CONNECTED_SENSOR, CONF_EV_SOC_SENSOR, CONF_BATTERY_CAPACITY_KWH,
    CONF_BATTERY_CAPACITY_SENSOR, CONF_NEEDED_BY, CONF_SUN_HOLDBACK,
    CONF_CHARGE_TARGET_SOC, DEFAULT_CHARGE_TARGET_SOC,
)
from .helpers import read_sensor_optional, UNAVAILABLE_STATES
from .ems_core import ForecastAccuracy, HourProfile, holdback

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 300
FORECAST_REFRESH = timedelta(minutes=30)
# A forecast older than this is not planned on.
FORECAST_MAX_AGE = timedelta(hours=3)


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
        self.reviews: dict[str, holdback.HoldbackReview] = {}
        self.accuracy = ForecastAccuracy()
        self.solar_wh: dict | None = None
        self._forecast_at: datetime | None = None
        self._forecast_tried: datetime | None = None
        self._forecast_error: str | None = None
        self._fetching = False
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
        self.reviews = {
            uid: holdback.HoldbackReview.from_dict(raw)
            for uid, raw in (data.get("reviews") or {}).items()
        }
        self.accuracy = ForecastAccuracy.from_dict(data.get("accuracy"))

    def _snapshot(self) -> dict:
        return {
            "house": self.house.to_dict(),
            "presence": {uid: p.to_dict() for uid, p in self.presence.items()},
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
        hold-back is ``on`` and has a plan.
        """
        local_now = dt_util.as_local(now)
        seconds = CONTROLLER_UPDATE_INTERVAL
        house_w = max(0.0, energy.solar_w - excess_amps * voltage)
        self.house.observe(local_now, house_w, seconds)
        self.accuracy.observe(local_now, energy.solar_w, seconds)
        self._maybe_refresh_forecast(now)
        forecast = self._forecast(now)
        # The share of the forecast that is counted on, learned from how the
        # forecast has matched this roof (the fixed default until it is).
        accuracy = self.accuracy.summary(local_now.date())
        day = holdback.solar_day(local_now, forecast)
        surplus_kw = max(0.0, excess_amps * voltage / 1000.0)
        plans: dict[str, dict] = {}

        for app in inputs:
            raw = raw_by_uid.get(app.uid) or {}
            if app.mode == MODE_UNMANAGED or not raw.get(CONF_EV_SOC_SENSOR):
                continue
            connected = self._connected(raw)
            has_presence = bool(raw.get(CONF_CONNECTED_SENSOR))
            if has_presence:
                profile = self.presence.setdefault(app.uid, HourProfile())
                profile.observe(
                    local_now, None if connected is None else float(connected), seconds
                )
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

            plan = {
                "mode": mode, "status": holdback.STATUS_OK, "target_soc": target,
                "capacity_kwh": capacity, "expected_kwh": None, "need_kwh": None,
                "grid_soc_limit": None, "needed_by": None, "active": False, "hours": [],
                "forecast_share": accuracy["share"],
                "forecast_share_learned": accuracy["learned"],
                "forecast_days": accuracy["days"],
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
                estimate = holdback.expected_sun(
                    local_now, holdback.horizon_end(local_now, needed_by, forecast), forecast,
                    self.house, self.presence.get(app.uid) if has_presence else None,
                    min_kw, max_kw, caution=accuracy["share"],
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
                if mode == holdback.MODE_ON:
                    app.grid_soc_limit = limit
                    plan["active"] = True
                # The review. A night cycle: cheap tariff, no sun, car there.
                if connected is not False and app.soc is not None:
                    if energy.off_peak and energy.solar_w <= SUNDOWN_SOLAR_W:
                        review.note_night(day, app.soc, limit, target, capacity, app.car)
            # What the sun could put in the car right now, whatever the mode:
            # this is the evidence the shadow weeks collect.
            if connected is not False and surplus_kw >= min_kw:
                review.note_sun(day, min(max_kw, surplus_kw), seconds)
            if plan["need_kwh"] is not None:
                plan["need_kwh"] = round(plan["need_kwh"], 2)
            plan["review"] = review.summary(
                max(0.0, energy.cost_offpeak - energy.gain_peak)
            )[:7]
            plans[app.uid] = plan

        for uid in set(self.presence) - {a.uid for a in inputs}:
            del self.presence[uid]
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
            "plans": self.plans,
            "forecast_accuracy": self.accuracy.summary(dt_util.now().date()),
            "reviews": {uid: r.to_dict()["days"] for uid, r in self.reviews.items()},
        }
