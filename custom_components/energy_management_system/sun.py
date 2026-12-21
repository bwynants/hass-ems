"""The solar forecast and the learned house load: the Home Assistant side.

Learns the house's load per hour of the week from EMS's own readings (no
recorder queries) and reads the Energy dashboard's solar forecast. How much
of that forecast can be counted on is learned too, from what the panels
produced on the days it was made for (``ems_core.solar_accuracy``).

Nothing here decides anything: after each cycle the planner holds the usable
forecast, the share of it to count on and the known working days, for
whoever plans on tomorrow's sun (see ``ems_core.forecast`` for the
arithmetic).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, CONTROLLER_UPDATE_INTERVAL, CONF_WORKDAY_SENSOR
from .ems_core import ForecastAccuracy, HourProfile, forecast
from .ems_core.solar_accuracy import share_today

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
        answer = await getter(hass, entry_id)
        raw = (answer or {}).get("wh_hours") or {}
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
    return forecast.hourly_wh(series) if series else None


class SunPlanner:
    """The house-load profile and the solar forecast of one EMS entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self._store = Store(hass, STORAGE_VERSION, f"{DOMAIN}_sun_{entry_id}")
        self.house = HourProfile()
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
        # As of the last cycle: the usable forecast (Wh per UTC hour; None
        # without one, or when it is too old) and the share of it that is
        # counted on (``ForecastAccuracy.summary``).
        self.forecast_now: dict | None = None
        self.share: dict | None = None
        # How today is going against its forecast so far
        # (``ForecastAccuracy.today_ratio``): it moves the share for the
        # hours of today still to come.
        self.today: dict | None = None

    # ---- persistence ---------------------------------------------------------

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if not isinstance(data, dict):
            return
        # A store written by an older version may hold more (plug-in habits,
        # reviews): those keys are ignored and gone at the next save.
        self.house = HourProfile.from_dict(data.get("house"))
        self.accuracy = ForecastAccuracy.from_dict(data.get("accuracy"))

    def _snapshot(self) -> dict:
        return {
            "house": self.house.to_dict(),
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

    def update(self, now, inputs, raw_by_uid, coordinator, energy, excess_amps,
               voltage: float) -> None:
        """One control cycle: learn the house load and keep the forecast current.

        ``excess_amps`` is the gross surplus (the managed appliances' own draw
        added back), so ``solar − excess`` is what the house draws without
        them. Afterwards ``forecast_now``, ``share`` and ``workdays`` hold
        what a plan on the coming sun needs.
        """
        local_now = dt_util.as_local(now)
        seconds = CONTROLLER_UPDATE_INTERVAL
        house_w = max(0.0, energy.solar_w - excess_amps * voltage)
        # Working day or day off, where a workday sensor is configured: the
        # profile learns both kinds.
        workday_today = self._update_workdays(now, local_now.date(), coordinator)
        self.house.observe(local_now, house_w, seconds, workday_today)
        self.accuracy.observe(local_now, energy.solar_w, seconds)
        self._maybe_refresh_forecast(now)
        self.forecast_now = self._forecast(now)
        # The share of the forecast that is counted on, learned from how the
        # forecast has matched this roof (the fixed default until it is).
        self.share = self.accuracy.summary(local_now.date())
        self.today = self.accuracy.today_ratio(local_now)
        self.save_soon()

    def battery_plan(self, now, max_charge_kw: float, capacity_kwh: float | None,
                     soc: float | None, full_soc: float) -> dict:
        """What the sun is expected to offer the home battery, as of the last cycle.

        Per hour up to the end of the solar day: the share of the forecast
        that is counted on, less the house's learned load, up to what the
        battery can take. For the hours of today that share follows how
        today's sun has gone so far. ``full_at`` is the hour in
        which that adds up to the room the battery has now; it needs a
        capacity and a state of charge.
        """
        local_now = dt_util.as_local(now)
        share = (self.share or {}).get("share", forecast.DEFAULT_CAUTION)
        ratio = (self.today or {}).get("ratio")
        today = share_today(share, ratio)
        plan = {
            "status": "ok", "expected_kwh": None, "full_at": None, "hours": [],
            "share": share, "share_learned": bool((self.share or {}).get("learned")),
            "room_kwh": None,
            # What today's sun says so far, and the share the rest of today
            # gets with it.
            "today_ratio": ratio,
            "share_today": round(today, 2),
        }
        if self.forecast_now is None:
            plan["status"] = "no_forecast"
            return plan
        estimate = forecast.expected_sun(
            local_now, forecast.horizon_end(local_now, self.forecast_now),
            self.forecast_now, self.house, 0.0, max(0.0, max_charge_kw),
            caution=share, workdays=dict(self.workdays),
            shares=None if ratio is None else {local_now.date(): today},
        )
        if not estimate.complete and estimate.kwh == 0:
            plan["status"] = "learning"
        room = None
        if capacity_kwh and soc is not None:
            room = max(0.0, (full_soc - soc) / 100.0 * capacity_kwh)
            plan["room_kwh"] = round(room, 2)
        total = 0.0
        for start, solar_kwh, house_kw, counted, hour_share in estimate.hours:
            total += counted
            if room is not None and plan["full_at"] is None and room > 0 and total >= room:
                plan["full_at"] = start.isoformat()
            plan["hours"].append({
                "hour": start.isoformat(), "solar_kwh": solar_kwh,
                "house_kw": house_kw, "counted_kwh": counted, "share": hour_share,
            })
        plan["expected_kwh"] = round(estimate.kwh, 2)
        return plan

    def diagnostics(self) -> dict:
        return {
            "forecast_at": self._forecast_at,
            "forecast_error": self._forecast_error,
            "forecast_hours": len(self.solar_wh or {}),
            "house_profile": self.house.to_dict()["buckets"],
            "workdays": {day.isoformat(): value for day, value in sorted(self.workdays.items())},
            "workdays_error": self._workdays_error,
            "forecast_accuracy": self.accuracy.summary(dt_util.now().date()),
            "today_ratio": self.today,
            "forecast_hourly": self.accuracy.to_dict()["hourly"],
        }
