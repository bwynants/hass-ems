from __future__ import annotations

from datetime import timedelta
import dataclasses
import logging
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
from .const import (
    DOMAIN, CONF_PEAK_TARIFF_SENSOR, CONF_NAME, CONF_VOLTAGE,
    CONF_AUTO_SWITCHING, DEFAULT_AUTO_SWITCHING, DEFAULT_VOLTAGE,
    CONTROLLER_UPDATE_INTERVAL, CONF_GRID_EXPORT, GRID_STALE_SECONDS, get_appliances,
    CONF_SOLAR_PRODUCTION,
    CONF_ENTITY_ID, CONF_POWER_SENSOR, CONF_FIXED_AMPS, CONF_CONNECTED_SENSOR,
    CONF_DEMAND_POWER_CONSUMED_SENSOR, CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR, MODE_UNMANAGED, STARTUP_GRACE_SECONDS,
    CONF_DEMAND_MONTH_MAX_SENSOR,
    PEAK_ACTION_HOLD_SECONDS,
    SHED_SETTLE_MAX_SECONDS,
    SHED_SETTLE_SECONDS,
    NOT_CONSUMING_AMPS,
    ISSUE_SOURCE_UNAVAILABLE_SECONDS, ISSUE_WRITE_FAILURES,
    REASON_UNMANAGED, REASON_WARMING_UP, REASON_AUTO_OFF,
    GRID_LOST_SECONDS, TARIFF_HOLD_SECONDS, COMMAND_VERIFY_SECONDS,
    DEMAND_QUARTER_SECONDS,
    CONF_RUNTIME_MODE, CONF_RUNTIME_MODES, DEFAULT_MODE, MODE_OFF_PEAK,
    CONF_EV_SOC_SENSOR, CONF_CHARGE_ONCE_SOC, CONF_CHARGE_ONCE_HOURS,
    get_battery, CONF_IS_BATTERY, CONF_BATTERY_SOC_SENSOR,
    CONF_BATTERY_CHARGE_POWER_SENSOR, CONF_BATTERY_DISCHARGE_POWER_SENSOR,
    CONF_BATTERY_POWER_ENTITY, CONF_BATTERY_CAPACITY_KWH, CONF_BATTERY_ROOM_FOR_SUN,
    CONF_BATTERY_OFFPEAK_DISCHARGE, CONF_BATTERY_DIRECTION_ENTITY,
    CONF_BATTERY_DIRECTION_CHARGE, CONF_BATTERY_DIRECTION_DISCHARGE,
    CONF_BATTERY_CONTROL_ENTITY, CONF_BATTERY_CONTROL_OPTION,
    CONF_BATTERY_RELEASE_OPTION, CONF_BATTERY_SETPOINT_SCALE,
    CONF_BATTERY_INVERT_SETPOINT,
)
from .issues import (
    IssueReporter, ISSUE_GRID_STALE, ISSUE_SOURCE_UNAVAILABLE, ISSUE_WRITE_FAILED,
    ISSUE_SWITCH_NOT_FOLLOWED, ISSUE_SETPOINT_NOT_FOLLOWED,
    ISSUE_OFF_PEAK_SINGLE_TARIFF, ISSUE_BATTERY_NOT_FOLLOWED, ISSUE_NO_GRID_SENSOR,
)
from .ems_core.verify import SWITCH, SETPOINT
from .ems_core import replay
from .ems_core import charge_once
from .helpers import read_sensor, sensors_stale, not_ready_entities, UNAVAILABLE_STATES
from . import control
from . import battery_control
from . import ems_core
from .ems_core import battery
from .ems_core import efficiency as battery_efficiency

_LOGGER = logging.getLogger(__name__)

# Runtime-state persistence. Storing the hysteresis timestamps (not just the
# on/off flags) is what makes a restart transparent: a short outage leaves the
# window still running, a long one lets it expire on its own.
STATE_STORAGE_VERSION = 1
STATE_SAVE_DELAY_SECONDS = 30
# How long after a peak action the demand side holds its announcement.
_PEAK_ACTION_HOLD = timedelta(seconds=PEAK_ACTION_HOLD_SECONDS)

# Every configured entity a control decision reads. The price fields are
# deliberately absent: they have safe defaults (and may hold a plain number), so
# they must never hold up the start.
_GLOBAL_SOURCE_KEYS = (
    CONF_GRID_EXPORT, CONF_SOLAR_PRODUCTION,
    CONF_VOLTAGE, CONF_PEAK_TARIFF_SENSOR,
)
_APPLIANCE_SOURCE_KEYS = (
    CONF_ENTITY_ID, CONF_POWER_SENSOR, CONF_FIXED_AMPS,
    CONF_CONNECTED_SENSOR,
)
# What of the battery's config is kept with the runtime state while EMS
# drives it: enough to give it back after its subentry was removed.
_BATTERY_DEVICE_KEYS = (
    CONF_NAME, CONF_BATTERY_POWER_ENTITY, CONF_BATTERY_DIRECTION_ENTITY,
    CONF_BATTERY_DIRECTION_CHARGE, CONF_BATTERY_DIRECTION_DISCHARGE,
    CONF_BATTERY_CONTROL_ENTITY, CONF_BATTERY_CONTROL_OPTION,
    CONF_BATTERY_RELEASE_OPTION, CONF_BATTERY_SETPOINT_SCALE,
    CONF_BATTERY_INVERT_SETPOINT,
)
# How many cycles a battery whose subentry is gone is tried to be given back.
BATTERY_RELEASE_TRIES = 30
# A battery that does something else than it was told for this long is
# reported (see ``_battery_followed``).
BATTERY_NOT_FOLLOWED_SECONDS = 180
# How far (W) off still counts as following.
BATTERY_FOLLOW_TOLERANCE_W = 200.0


def _parse_dt(value):
    """Parse a persisted ISO timestamp, tolerating anything unexpected."""
    if not value:
        return None
    return dt_util.parse_datetime(value)


def _parse_number(value, cast=float):
    try:
        return cast(value) if value is not None else None
    except (ValueError, TypeError):
        return None


class SolarApplianceCoordinator(DataUpdateCoordinator):
    """Coordinator — the imperative shell around the pure ``ems_core`` engine.

    Each cycle it reads a snapshot of the sensors/config into ``ems_core``
    dataclasses (via :mod:`control`), calls the pure decision functions, and
    applies the returned commands via HA services. It owns the runtime state
    (``appliance_states``), config persistence, and the demand-coordinator link.
    """
    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry, update_interval=timedelta(seconds=CONTROLLER_UPDATE_INTERVAL))
        self.entry = entry
        # appliance uid (config subentry id) -> ems_core.ApplianceState
        self.appliance_states: dict[str, ems_core.ApplianceState] = {}
        # appliance uid -> (setpoint entity, (min, max)) as last read: what
        # stands while the entity cannot be read (see control.build_appliance_inputs).
        self.setpoint_bounds: dict[str, tuple[str, tuple[float, float]]] = {}
        self._enabled = entry.options.get(CONF_AUTO_SWITCHING, DEFAULT_AUTO_SWITCHING)
        # Set by __init__.py after construction; the fast quarter-hour demand
        # coordinator, read here for peak-aware control.
        self.demand_coordinator = None
        # Set by __init__.py when cycle recording is switched on.
        self.cycle_recorder = None
        # Set by __init__.py: the learned house load and the solar forecast.
        self.sun = None
        # Set by __init__.py after construction; registry id of the parent
        # "EMS" device, used as via_device_id by the per-appliance devices.
        self.main_device_id: str | None = None
        # Number of pending update-listener calls to skip (live per-appliance /
        # auto-switching setting changes applied without a full reload). A
        # counter, not a flag: it only stays raised when the update actually
        # changed something (a no-op update fires no listener and would leave a
        # flag latched), and rapid consecutive changes each consume one. Raise
        # it BEFORE the update: Home Assistant starts the listener at once,
        # inside the update call (see ``live_update``).
        self.suppress_reloads = 0
        # Startup warm-up. Control is held until the source sensors report (or
        # the grace expires); ``_seed_states_from_entities`` then adopts the
        # appliances' real state as the controller's starting point.
        self._control_started = False
        self._warmup_deadline = None
        self._warmup_logged = False
        # Runtime-state persistence (survives both a reload and a restart).
        self._store = Store(hass, STATE_STORAGE_VERSION, f"{DOMAIN}_state_{entry.entry_id}")
        self._persisted_snapshot: dict | None = None
        # Until when the controller counts as "acting for peak" (throttling,
        # cutting or shedding). Published in the data; the demand coordinator
        # holds its High/Critical announcement while it is in the future.
        self._peak_action_until = None
        # Until when the last load EMS switched off still counts as load it
        # is taking off the meter (see ``peak_sheddable``).
        self._shed_settle_until = None
        self._shed_at = None
        # Repairs issues: when each source entity was first seen unavailable,
        # and each appliance's run of failed commands.
        self.issues = IssueReporter(hass, entry.entry_id)
        # Set for good once Home Assistant starts to shut down (see
        # ``_shutting_down``).
        self._stop_seen = False
        # uid -> the car plugged in this cycle (chargers with a car sensor).
        self._cars: dict[str, str | None] = {}
        self.entry.async_on_unload(
            hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._on_ha_stop)
        )
        self._source_missing_since: dict = {}
        self._write_failures: dict[str, int] = {}
        # Problem flags for the binary sensors, set with the issues every
        # cycle: grid feed stale (None before the first cycle), and the uids
        # whose commands fail or are not followed.
        self.grid_stale: bool | None = None
        self.command_failing_ids: set[str] = set()
        # Whether the appliances' entities follow what was commanded.
        self._verifier = ems_core.CommandVerifier()
        # Since when the configured grid sensor has had no usable reading.
        self._grid_lost_since = None
        # The peak-tariff sensor's last usable reading and when it was taken.
        self._tariff = ems_core.TariffLatch()
        # What was decided per appliance and why: the current decision feeds
        # the per-appliance status sensors, the changes go to the diagnostics.
        # In memory only — a reload starts a fresh log.
        self.decision_log = ems_core.DecisionLog()
        # uid -> the appliance's one-off charge (see ems_core.charge_once).
        # Persisted with the runtime state: it must survive a restart.
        self.charge_once: dict[str, charge_once.ChargeOnce] = {}
        # The home battery (see ems_core.battery): its runtime state, what
        # was decided for it last (for its entities and the card), its run
        # of failed writes, and since when it has not done what it was told.
        self.battery_state = battery.BatteryState()
        # The battery's efficiency as learnt from its own energy counters.
        self.battery_efficiency = battery_efficiency.Efficiency()
        self.battery_data: dict | None = None
        self._battery_write_failures = 0
        self._battery_mismatch_since = None
        self._battery_not_followed: tuple[float, float] | None = None
        self._battery_efficiency_info: dict = {}
        # The grid reading as the meter gave it, before the battery was
        # taken out of it.
        self._battery_grid_w: float | None = None
        # A boost is running: the battery discharges for a one-off charge
        # that asked for it, and the appliances see what it gives. And what
        # it was counted to discharge this cycle (W).
        self._battery_boost = False
        self._battery_discharge_w = 0.0
        # What a battery EMS drives was counted to charge this cycle (W):
        # load EMS can still take off the meter (see ``peak_sheddable_kw``).
        self._battery_charge_w = 0.0
        self._battery_counted_charge_w = 0.0
        # The battery holds the quarter this cycle (it covers what the house
        # is over, or waits with power to make it up later), and what it
        # can still give on top (W): load EMS can still take off the meter
        # as much as an appliance it can cut (see ``peak_sheddable``).
        self._battery_holds_peak = False
        self._battery_spare_w = 0.0
        # Cycles in a row the need read as more than the battery can give
        # after it held the quarter; None when it did not hold it.
        self._battery_uncovered_cycles = None
        # The battery's call this cycle, (snapshot, decision), for the cycle
        # record; the snapshot is None while recording is off.
        self._battery_record = None
        # How the battery's entities are read and written.
        self.battery_driver = battery_control.BatteryDriver(hass)
        # EMS has taken the battery over (put it in the mode that obeys the
        # setpoint, or written one): it is given back when the mode is set
        # to unmanaged, or once its subentry is gone. Kept with the runtime
        # state, with what is needed to reach the device then.
        self._battery_taken = False
        self._battery_device: dict | None = None
        self._battery_release_tries = 0

    # ---- Runtime-state persistence -------------------------------------------

    async def async_load_state(self) -> None:
        """Restore the persisted per-appliance runtime state.

        Call once before the first refresh. Restoring the hysteresis timestamps
        means a quick restart resumes mid-window instead of re-arming it, while
        a long outage lets the window expire on its own.
        """
        data = await self._store.async_load()
        if not data:
            return
        for uid, raw in (data.get("appliances") or {}).items():
            if not isinstance(raw, dict):
                continue
            self.appliance_states[uid] = ems_core.ApplianceState(
                is_on=bool(raw.get("is_on")),
                last_change=_parse_dt(raw.get("last_change")),
                last_fixed_amps=_parse_number(raw.get("last_fixed_amps")),
                last_fixed_amps_change=_parse_dt(raw.get("last_fixed_amps_change")),
                peak_shed_quarter=_parse_number(raw.get("peak_shed_quarter"), int),
            )
        for uid, raw in (data.get("charge_once") or {}).items():
            if not isinstance(raw, dict):
                continue
            restored = charge_once.ChargeOnce.from_dict(raw, _parse_dt)
            if restored.choice != charge_once.OFF:
                self.charge_once[uid] = restored
        stored = data.get("battery") if isinstance(data.get("battery"), dict) else {}
        self.battery_state = battery.BatteryState.from_dict(stored)
        self.battery_efficiency = battery_efficiency.Efficiency.from_dict(stored.get("efficiency"))
        self._battery_taken = bool(stored.get("taken"))
        device = stored.get("device")
        self._battery_device = dict(device) if isinstance(device, dict) else None
        self._persisted_snapshot = self._state_snapshot()
        _LOGGER.debug(
            "restored runtime state for %d appliance(s)", len(self.appliance_states)
        )

    def _state_snapshot(self) -> dict:
        """The persistable slice of the runtime state.

        ``excess_history`` is deliberately excluded: after any real outage those
        samples describe a house that no longer exists, and the averaging code
        already falls back to the instantaneous excess while it refills.
        """
        return {
            "appliances": {
                uid: {
                    "is_on": st.is_on,
                    "last_change": st.last_change.isoformat() if st.last_change else None,
                    "last_fixed_amps": st.last_fixed_amps,
                    "last_fixed_amps_change": (
                        st.last_fixed_amps_change.isoformat()
                        if st.last_fixed_amps_change else None
                    ),
                    # The per-quarter shed lockout must survive a reload
                    # mid-quarter, or the reload restarts the appliance into
                    # the same tight projection.
                    "peak_shed_quarter": st.peak_shed_quarter,
                }
                for uid, st in self.appliance_states.items()
            },
            # One-off charges that were asked for and have not ended.
            "charge_once": {
                uid: st.to_dict()
                for uid, st in self.charge_once.items()
                if st.choice != charge_once.OFF
            },
            # The battery's hysteresis flags only. What it discharged this
            # quarter changes every cycle and would keep the save from ever
            # being written; after a restart the quarter starts clean.
            "battery": {
                "restoring": self.battery_state.restoring,
                "at_reserve": self.battery_state.at_reserve,
                "at_floor": self.battery_state.at_floor,
                # To the cent: it moves a little every cycle while charging,
                # and a save that is asked again is put off again.
                "stored_price": (
                    None if self.battery_state.stored_price is None
                    else round(self.battery_state.stored_price, 2)
                ),
                "taken": self._battery_taken,
                "device": self._battery_device if self._battery_taken else None,
                # The window the efficiency is being learnt over, and the result.
                "efficiency": self.battery_efficiency.to_dict(),
            },
        }

    def _persist_state(self) -> None:
        """Queue a debounced save, but only when something actually changed.

        ``async_delay_save`` restarts its timer on every call, so saving
        unconditionally on each 10 s cycle would postpone the write forever.
        """
        snapshot = self._state_snapshot()
        if snapshot == self._persisted_snapshot:
            return
        self._persisted_snapshot = snapshot
        self._store.async_delay_save(lambda: snapshot, STATE_SAVE_DELAY_SECONDS)

    async def async_save_state_now(self) -> None:
        """Flush the runtime state immediately (on unload, ahead of a reload).

        A reload constructs a new coordinator that loads the store right away —
        without this flush it would read back the state from before the change.
        """
        snapshot = self._state_snapshot()
        self._persisted_snapshot = snapshot
        await self._store.async_save(snapshot)

    @property
    def enabled(self) -> bool:
        """Return whether the controller is enabled."""
        return self._enabled

    async def async_set_auto_switching(self, value: bool) -> None:
        """Set whether automatic switching is enabled and persist the option.

        Use this method for user-driven changes so the coordinator's enabled
        flag is only changed via an explicit API (prevents incidental toggles).
        """
        self._enabled = value
        options = dict(self.entry.options)
        options[CONF_AUTO_SWITCHING] = value
        # Applied live below; skip the reload the update listener would do.
        self.live_update(
            lambda: self.hass.config_entries.async_update_entry(self.entry, options=options)
        )
        await self.async_refresh()
        _LOGGER.info("Auto switching set to %s", value)

    def live_update(self, update) -> bool:
        """Run a config-entry update that is applied live, without the reload.

        ``update`` is the call to ``async_update_entry`` / ``_subentry``; its
        result (whether anything changed) is returned. The update listener
        is started inside that call, so the skip has to be in place before
        it and is taken back when nothing changed (no listener fired).
        """
        self.suppress_reloads += 1
        changed = False
        try:
            changed = bool(update())
        finally:
            if not changed:
                self.suppress_reloads -= 1
        return changed

    @callback
    def _on_ha_stop(self, _event: Event) -> None:
        self._stop_seen = True
        # The battery keeps no watchdog: whatever it was last told it goes
        # on doing while Home Assistant is down. Stop it first.
        self.hass.async_create_task(self.async_battery_failsafe())

    @property
    def _shutting_down(self) -> bool:
        """Home Assistant is going down: decide and command nothing.

        ``hass.is_stopping`` alone is not enough. It is True only in the
        stopping and final-write stages; in the last stage (not running) it
        is False again, while the update timer can still fire one cycle with
        the sources already torn down. That cycle reads the grid, the sun and
        the house as 0 W and would act on it: switch a charger off, or set a
        solar setpoint in the dark. The stop event is seen once and the flag
        stays set.
        """
        return self._stop_seen or self.hass.is_stopping

    def setup_trigger_listeners(self) -> None:
        """Refresh immediately when an off-peak / tariff input changes state.

        Without this, a tariff transition would only take effect on the next
        scheduled poll. The listener unsubscribe is tied to the config entry
        so it is cleaned up on unload/reload.
        """
        config = {**self.entry.data, **self.entry.options}
        entities = [
            e
            for e in (
                config.get(CONF_PEAK_TARIFF_SENSOR),
            )
            if e
        ]
        if not entities:
            return

        @callback
        def _on_trigger_change(event) -> None:
            # Shutdown tears the source integrations down one by one, and
            # each teardown flips its entities to unavailable — which a
            # template built on them may turn into a *valid-looking* value.
            # That is a tariff "change" we must not act on: it is the house
            # disappearing, not the tariff switching. Rendering it here would
            # command an appliance a few ms before HA dies and leave it in
            # that state for the whole restart.
            if self._shutting_down:
                _LOGGER.debug("Trigger entity changed during shutdown; ignored")
                return
            _LOGGER.debug(
                "Trigger entity %s changed (%s -> %s); requesting refresh",
                event.data.get("entity_id"),
                getattr(event.data.get("old_state"), "state", None),
                getattr(event.data.get("new_state"), "state", None),
            )
            self.hass.async_create_task(self.async_request_refresh())

        self.entry.async_on_unload(
            async_track_state_change_event(self.hass, entities, _on_trigger_change)
        )
        _LOGGER.debug("Watching tariff trigger entities for changes: %s", entities)

    def _get_subentry(self, appliance_id: str | None):
        if not appliance_id:
            return None
        return getattr(self.entry, "subentries", {}).get(appliance_id)

    @property
    def dual_tariff(self) -> bool:
        """Whether the contract has a cheap and a dear period.

        It has when a peak-tariff sensor is configured. Without one there is a
        single tariff, and nothing to wait for.
        """
        config = {**self.entry.data, **self.entry.options}
        return bool(config.get(CONF_PEAK_TARIFF_SENSOR))

    def stored_mode(self, appliance_id: str | None) -> str:
        """The mode that was chosen for an appliance, as it is stored."""
        return self.get_appliance_persistent_setting(
            appliance_id, CONF_RUNTIME_MODE, CONF_RUNTIME_MODES, DEFAULT_MODE,
        )

    def appliance_mode(self, appliance_id: str | None) -> str:
        """The mode an appliance is run in (see ``ems_core.mode_for``)."""
        return ems_core.mode_for(self.stored_mode(appliance_id), self.dual_tariff)

    def get_appliance_persistent_setting(
        self,
        appliance_id: str | None,
        key: str,
        fallback_key: str | None = None,
        default=None,
    ):
        """Return a persistent appliance setting from subentry or fallback options."""
        if not appliance_id:
            return default
        subentry = self._get_subentry(appliance_id)
        if subentry and key in subentry.data:
            return subentry.data.get(key, default)
        if fallback_key:
            return self.entry.options.get(fallback_key, {}).get(appliance_id, default)
        return default

    async def async_set_appliance_persistent_setting(
        self,
        appliance_id: str | None,
        key: str,
        value,
        title: str | None = None,
    ) -> bool:
        """Persist a per-appliance setting to the config subentry."""
        if not appliance_id:
            return False
        subentry = self._get_subentry(appliance_id)
        if not subentry or not hasattr(self.hass.config_entries, "async_update_subentry"):
            return False
        try:
            new_data = dict(subentry.data)
            new_data[key] = value
            title = title or getattr(subentry, "title", None) or self.entry.data.get(CONF_NAME)
            # Applied live via async_refresh below; a per-appliance setting change
            # (mode/enabled) doesn't need a full reload, which would reset state
            # and briefly disturb control. Only count the skip when the update
            # actually changed something (a no-op fires no listener).
            self.live_update(
                lambda: self.hass.config_entries.async_update_subentry(
                    self.entry, subentry, data=new_data, title=title,
                )
            )
            await self.async_refresh()
            return True
        except Exception as err:
            _LOGGER.exception("Failed to persist %s for appliance %s: %s", key, appliance_id, err)
            return False

    # ---- Charge once ---------------------------------------------------------

    def charge_once_state(self, appliance_id: str | None) -> charge_once.ChargeOnce:
        """The appliance's one-off charge; an idle one when none was asked."""
        return self.charge_once.get(appliance_id) or charge_once.ChargeOnce()

    def charge_once_choices(self, appliance_id: str | None) -> list[str]:
        """The one-off charges on offer for an appliance.

        ``now_battery`` (a boost) needs a home battery, and is not for the
        battery itself.
        """
        batt = get_battery(self.entry)
        return charge_once.choices_for(
            self.dual_tariff,
            battery=batt is not None and batt["subentry_id"] != appliance_id,
        )

    async def async_set_charge_once(self, appliance_id: str, choice: str) -> None:
        """The user asked for a one-off charge, or called it off."""
        if choice not in self.charge_once_choices(appliance_id):
            return
        name = self._appliance_name(appliance_id)
        if choice == charge_once.OFF:
            if self.charge_once.pop(appliance_id, None) is not None:
                _LOGGER.info("%s: charge once switched off", name)
        elif self.appliance_mode(appliance_id) == MODE_UNMANAGED:
            _LOGGER.warning(
                "%s: charge once is not available for an unmanaged appliance", name
            )
            return
        else:
            self.charge_once.setdefault(
                appliance_id, charge_once.ChargeOnce()
            ).request(choice)
            _LOGGER.info("%s: charge once asked for (%s)", name, choice)
        self._persist_state()
        await self.async_refresh()

    def cancel_charge_once(self, appliance_id: str, why: str) -> None:
        """Drop a one-off charge, as when a mode is chosen by hand.

        Not followed by a refresh: the caller does one.
        """
        if self.charge_once.pop(appliance_id, None) is not None:
            _LOGGER.info(
                "%s: charge once ended (%s)", self._appliance_name(appliance_id), why
            )
            self._persist_state()

    def _appliance_name(self, appliance_id: str) -> str:
        subentry = self._get_subentry(appliance_id)
        return (subentry.data.get(CONF_NAME) if subentry else None) or appliance_id

    def _known_connected(self, raw: dict) -> bool | None:
        """The connected sensor's reading; None when unknown or not configured."""
        entity_id = raw.get(CONF_CONNECTED_SENSOR)
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None or state.state in UNAVAILABLE_STATES:
            return None
        return state.state == "on"

    def _step_charge_once(self, inputs, raw_by_uid, now) -> None:
        """Move every one-off charge a cycle on and mark the running ones.

        Sets ``charge_once`` on the inputs of the appliances to drive as
        ``forced`` this cycle. Runs only once control has started: before
        that the sources are blank, and a blank connected sensor is not an
        unplugged car.
        """
        batt = get_battery(self.entry)
        known = {app.uid for app in inputs} | ({batt["subentry_id"]} if batt else set())
        for uid in set(self.charge_once) - known:
            del self.charge_once[uid]
        if not self.charge_once:
            return
        # The tariff period as the latch believes it; unknown once the
        # sensor has been unavailable for too long.
        believed = self._tariff.value
        off_peak = None if believed is None else not believed
        dual_tariff = self.dual_tariff
        for app in inputs:
            state = self.charge_once.get(app.uid)
            if state is None:
                continue
            raw = raw_by_uid.get(app.uid) or {}
            runtime = self.appliance_states.get(app.uid)
            is_ev = bool(raw.get(CONF_EV_SOC_SENSOR))
            event = charge_once.step(
                state,
                now=now,
                mode=app.mode,
                dual_tariff=dual_tariff,
                off_peak=off_peak,
                connected=self._known_connected(raw),
                soc=app.soc if is_ev else None,
                stop_soc=_parse_number(raw.get(
                    CONF_CHARGE_ONCE_SOC, charge_once.DEFAULT_STOP_SOC
                )) if is_ev else None,
                car=app.car,
                max_hours=_parse_number(raw.get(
                    CONF_CHARGE_ONCE_HOURS, charge_once.DEFAULT_MAX_HOURS
                )) or 0.0,
                switched_on=bool(
                    runtime is not None and runtime.is_on
                    and app.entity_on and app.entity_available
                ),
                drawing_amps=(
                    app.measured_amps
                    if app.has_power_sensor and app.measured_live else None
                ),
            )
            if event in charge_once.END_EVENTS:
                _LOGGER.info("%s: charge once ended (%s)", app.name, event)
                del self.charge_once[app.uid]
            elif event is not None:
                _LOGGER.info("%s: charge once %s", app.name, event)
            app.charge_once = state.active

    def _read_sensor(self, entity_id: str | None, default: float = 0.0) -> float:
        """Read a numeric sensor (watts-normalised for power) or return default."""
        return read_sensor(self.hass, entity_id, default)

    # ---- Quarter-hour demand (peak control) reads from the demand coordinator ----
    def _demand_data(self):
        """Return the demand coordinator's data when the feature is active."""
        dc = self.demand_coordinator
        if dc is None or not getattr(dc, "feature_active", False):
            return None
        return dc.view

    def _is_demand_critical(self) -> bool:
        """True when the quarter-hour demand is critical (peak control always on)."""
        demand = self._demand_data()
        return bool(demand and demand.get("critical"))

    def _quarter_offset(self) -> float:
        """Seconds the meter's quarter runs behind the clock (0 if unknown)."""
        demand = self._demand_data()
        return float((demand or {}).get("quarter_offset") or 0.0)

    def _demand_amps(self, key: str, voltage: float):
        """A demand-coordinator kW value as amps, or None when unavailable.

        ``high_limit`` is the instantaneous grid ceiling the optimizer scales
        into — the High limit itself, NOT Max Power To Peak: it is constant, so
        it can't balloon or collapse at the quarter boundary (when the
        current-average source lags the reset). ``projected_ceiling`` is the
        second ceiling for the rest of the quarter, None at that boundary.

        Base load is not subtracted here: ``excess_amps`` (the optimizer's
        ``remaining``) already nets it out — it is SIGNED, negative while the
        house imports — so ``remaining + ceiling`` is the true max draw.
        """
        demand = self._demand_data()
        if not demand:
            return None
        return ems_core.kw_to_amps(demand.get(key), voltage)

    def _note_peak_action(self, now) -> None:
        """Record that the controller is acting for peak this cycle.

        Published as ``peak_action_until``; the demand coordinator holds the
        High/Critical announcement until then and warns only if the risk
        outlives the shed.
        """
        self._peak_action_until = now + _PEAK_ACTION_HOLD

    # ---- Decisions ------------------------------------------------------------

    @staticmethod
    def _shell_decisions(inputs, reason: str) -> list:
        """Decisions for a cycle the core did not decide (warm-up, auto off).

        Nothing is commanded, so each appliance is reported as it stands.
        """
        return [
            ems_core.ApplianceDecision(
                app.uid, app.entity_on,
                REASON_UNMANAGED if app.mode == MODE_UNMANAGED else reason,
                mode=app.mode,
            )
            for app in inputs
        ]

    def _record_decisions(self, decisions, names_by_uid, now) -> dict:
        """Log this cycle's decisions; returns the current one per uid."""
        return dict(self.decision_log.record(decisions, names_by_uid, now, self._cars))

    # ---- Repairs issues -------------------------------------------------------

    def _grid_sources(self, config: dict) -> tuple:
        """The sensors whose reports prove the grid feed is alive.

        The grid sensor and the meter's power sensor often write only when
        their value changes, so on a flat load both go quiet for many
        minutes while the meter is fine. The running average of the quarter
        keeps moving through such a stretch (it builds up as the quarter
        goes), so it counts too: without it a steady 0.3 kW raised the
        "grid sensors stale" alarm five times in a day.
        """
        return (
            config.get(CONF_GRID_EXPORT),
            config.get(CONF_DEMAND_POWER_CONSUMED_SENSOR),
            config.get(CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR),
        )

    def _update_issues(self, config, inputs, raw_by_uid, now, grid_stale: bool) -> None:
        """Raise / clear the repairs issues for this cycle's picture.

        Runs every cycle, whatever branch the cycle then takes (warm-up,
        critical, auto-switching off): a dead sensor is a problem in all of
        them. Failed commands are counted where they are sent
        (``_note_command_outcomes``) and show up here one cycle later.
        Also sets the flags the "grid stale" and "command not followed"
        binary sensors show; those are entities, so an ``alert`` can watch
        them.
        """
        wanted: dict[str, tuple[str, dict[str, str]]] = {}
        if grid_stale:
            wanted[self.issues.issue_id(ISSUE_GRID_STALE)] = (
                ISSUE_GRID_STALE,
                {
                    "entities": ", ".join(e for e in self._grid_sources(config) if e),
                    "minutes": str(GRID_STALE_SECONDS // 60),
                },
            )
        missing = not_ready_entities(
            self.hass, self._source_entities(config, inputs, raw_by_uid)
        )
        for entity_id in ems_core.overdue(
            self._source_missing_since, missing, now, ISSUE_SOURCE_UNAVAILABLE_SECONDS
        ):
            wanted[self.issues.issue_id(ISSUE_SOURCE_UNAVAILABLE, entity_id)] = (
                ISSUE_SOURCE_UNAVAILABLE,
                {
                    "entity": entity_id,
                    "minutes": str(ISSUE_SOURCE_UNAVAILABLE_SECONDS // 60),
                },
            )
        # No grid sensor: an entry from before it was required, which ran on
        # the solar − house estimate. There is nothing to control on.
        if not config.get(CONF_GRID_EXPORT):
            wanted[self.issues.issue_id(ISSUE_NO_GRID_SENSOR)] = (ISSUE_NO_GRID_SENSOR, {})
        # A mode that waits for a cheap period the contract does not have.
        if not self.dual_tariff:
            for app in get_appliances(self.entry):
                uid = app["subentry_id"]
                if self.stored_mode(uid) == MODE_OFF_PEAK:
                    wanted[self.issues.issue_id(ISSUE_OFF_PEAK_SINGLE_TARIFF, uid)] = (
                        ISSUE_OFF_PEAK_SINGLE_TARIFF,
                        {"appliance": str(app.get(CONF_NAME) or uid)},
                    )
        # An appliance that was removed or set to unmanaged takes its count
        # with it.
        names = {app.uid: app.name for app in inputs if app.mode != MODE_UNMANAGED}
        for uid in set(self._write_failures) - set(names):
            del self._write_failures[uid]
        # Appliances whose commands fail or are not followed: the issues
        # below, and the "command not followed" binary sensors.
        failing: set[str] = set()
        for uid in ems_core.count_failures(self._write_failures, {}, ISSUE_WRITE_FAILURES):
            failing.add(uid)
            wanted[self.issues.issue_id(ISSUE_WRITE_FAILED, uid)] = (
                ISSUE_WRITE_FAILED,
                {"appliance": names[uid], "count": str(self._write_failures[uid])},
            )
        # Commands that were accepted but not carried out: the entity still
        # reads something else, several settle times in a row.
        for (uid, kind), (expected, actual) in self._verifier.failing(
            ISSUE_WRITE_FAILURES
        ).items():
            if uid not in names:
                continue
            if kind == SWITCH:
                key = ISSUE_SWITCH_NOT_FOLLOWED
                placeholders = {
                    "appliance": names[uid],
                    "expected": "on" if expected else "off",
                    "actual": "on" if actual else "off",
                }
            else:
                key = ISSUE_SETPOINT_NOT_FOLLOWED
                placeholders = {
                    "appliance": names[uid],
                    "expected": f"{expected:g}",
                    "actual": f"{actual:g}",
                }
            wanted[self.issues.issue_id(key, uid)] = (key, placeholders)
            failing.add(uid)
        # The home battery: writes that fail, and a battery that does
        # something else than it was told.
        batt = get_battery(self.entry)
        if batt is not None:
            uid, name = batt["subentry_id"], str(batt.get(CONF_NAME) or "battery")
            if self._battery_write_failures >= ISSUE_WRITE_FAILURES:
                wanted[self.issues.issue_id(ISSUE_WRITE_FAILED, uid)] = (
                    ISSUE_WRITE_FAILED,
                    {"appliance": name, "count": str(self._battery_write_failures)},
                )
            if self._battery_not_followed is not None:
                expected, actual = self._battery_not_followed
                wanted[self.issues.issue_id(ISSUE_BATTERY_NOT_FOLLOWED, uid)] = (
                    ISSUE_BATTERY_NOT_FOLLOWED,
                    {"battery": name, "expected": f"{expected:.0f}", "actual": f"{actual:.0f}"},
                )
        self.issues.sync(wanted)
        self.grid_stale = grid_stale
        self.command_failing_ids = failing

    def _verify_commands(self, inputs, now) -> None:
        """Compare each appliance's entities with what was last commanded.

        Runs at the start of a cycle, on the fresh readings, before anything
        new is commanded. An entity that cannot be read gives no verdict (the
        source-unavailable issue covers that).
        """
        managed = [app for app in inputs if app.mode != MODE_UNMANAGED]
        self._verifier.prune(app.uid for app in managed)
        for app in managed:
            if app.entity_available:
                self._verifier.check(
                    app.uid, SWITCH, app.entity_on, now, COMMAND_VERIFY_SECONDS
                )
            if app.has_fixed_amps:
                self._verifier.check(
                    app.uid, SETPOINT, app.fixed_amps_value, now,
                    COMMAND_VERIFY_SECONDS,
                    # Half a step: what the setpoint quantiser itself treats
                    # as "the same value".
                    tolerance=max(app.fixed_amps_step / 2, 0.05),
                )

    def _expect_commands(self, inputs, active, now) -> None:
        """Note what the entities should read after this cycle's commands."""
        active_set = set(active)
        for app in inputs:
            if app.mode == MODE_UNMANAGED:
                continue
            on = app.uid in active_set
            if app.entity_available:
                self._verifier.expect(app.uid, SWITCH, on, now)
            else:
                # Nothing was sent to an unavailable switch.
                self._verifier.forget(app.uid, SWITCH)
            state = self.appliance_states.get(app.uid)
            setpoint = state.last_fixed_amps if state is not None else None
            if on and app.has_fixed_amps and setpoint is not None:
                self._verifier.expect(app.uid, SETPOINT, float(setpoint), now)
            else:
                # Off: the setpoint is not EMS's to hold.
                self._verifier.forget(app.uid, SETPOINT)

    def _grid_unknown(self, config, energy) -> bool:
        """True when this cycle has no grid reading to go by.

        The grid sensor is often a template over the meter's own sensors,
        and one written with ``| float(0)`` reads 0 W (no import) while the
        meter is gone. Taken as a reading, that 0 is a surplus as large as
        what the managed appliances draw: the battery charged on it from the
        grid at night. So while the meter's power sensor is unreadable, the
        grid sensor's figure is not believed either.
        """
        meter = config.get(CONF_DEMAND_POWER_CONSUMED_SENSOR)
        if energy.grid_w is not None and meter and meter != config.get(CONF_GRID_EXPORT):
            state = self.hass.states.get(meter)
            if state is None or state.state in UNAVAILABLE_STATES:
                _LOGGER.debug(
                    "grid reading %.0f W not used: the meter's %s is %s",
                    energy.grid_w, meter, None if state is None else state.state,
                )
                energy.grid_w = None
        return energy.grid_w is None

    def _grid_lost(self, config, energy, now) -> bool:
        """True once the grid sensor has been unreadable for a while, and at
        once when none is configured (an entry from before it was required)."""
        if not config.get(CONF_GRID_EXPORT):
            return True
        if energy.grid_w is not None:
            # Only a loss that was reported is worth reporting as over: a
            # reading that misses a cycle or two never changed the control.
            since = self._grid_lost_since
            if since is not None and (now - since).total_seconds() >= GRID_LOST_SECONDS:
                _LOGGER.warning("grid measurement is back; resuming normal control")
            self._grid_lost_since = None
            return False
        if self._grid_lost_since is None:
            self._grid_lost_since = now
        return (now - self._grid_lost_since).total_seconds() >= GRID_LOST_SECONDS

    def _peak_tariff(self, config, now) -> bool:
        """Peak hours or not, as the controller believes it.

        A single reading is not acted on: an unavailable sensor keeps its
        last value for a while, and a change of period must be read for
        TARIFF_CONFIRM_SECONDS first (see ``ems_core.TariffLatch``).
        """
        latch = self._tariff
        believed = latch.value
        is_peak = latch.update(control.read_peak_tariff(self.hass, config), now)
        if latch.note == "held":
            _LOGGER.warning(
                "peak-tariff sensor unavailable; holding the last value (%s) "
                "for up to %d s",
                "peak" if is_peak else "off-peak", TARIFF_HOLD_SECONDS,
            )
        elif latch.note == "expired":
            _LOGGER.warning(
                "peak-tariff sensor unavailable for %d s; assuming peak hours",
                TARIFF_HOLD_SECONDS,
            )
        elif latch.note == "back":
            _LOGGER.warning("peak-tariff sensor is back")
        elif latch.note == "changed" and believed is not None:
            _LOGGER.info("tariff period is now %s", "peak" if is_peak else "off-peak")
        return is_peak

    def _note_command_outcomes(self, outcomes: dict[str, bool]) -> None:
        """Count this cycle's failed / succeeded commands per appliance."""
        ems_core.count_failures(self._write_failures, outcomes, ISSUE_WRITE_FAILURES)


    # ---- Home battery --------------------------------------------------------

    def _ceilings(self, now, voltage: float) -> dict:
        """The quarter-hour ceilings (amps) the appliances are judged on.

        The quarter is the meter's. In a control cycle the ceilings are of
        this cycle's own reading. A refresh between two cycles decides on
        the last reading, up to a cycle old, and that can be the previous
        quarter's: at the boundary there is no projection, and the aim is
        the flat rate.

        With a home battery they are lowered by what it discharged this
        quarter: energy the meter did not count, and room the appliances
        would not have had without it (``battery.hidden_ceiling_amps``).
        """
        peak = self._demand_amps("high_limit", voltage)
        proj = self._demand_amps("projected_ceiling", voltage)
        aim = self._demand_amps("aim_ceiling", voltage)
        high_proj = self._demand_amps("high_ceiling", voltage)
        quarter_offset = self._quarter_offset()
        demand = self._demand_data() or {}
        meter_ts = now.timestamp() - quarter_offset
        quarter = int(meter_ts // DEMAND_QUARTER_SECONDS)
        seconds_left = DEMAND_QUARTER_SECONDS - int(meter_ts % DEMAND_QUARTER_SECONDS)
        current = True
        if peak is not None and demand.get("quarter") not in (None, quarter):
            proj = high_proj = None
            aim = self._demand_amps("aim_limit", voltage)
            current = False
        # Spread over the time the ceilings themselves were spread over, not
        # over what is left now. In a control cycle those are the same; in
        # a refresh between two cycles they are not, and both terms grow
        # with 1/seconds_left: seconds before the end of a quarter a few
        # seconds' difference between them is tens of amps.
        hidden_left = (demand.get("seconds_left") if current else None) or seconds_left
        hidden = battery.hidden_ceiling_amps(
            self.battery_state, quarter, hidden_left, voltage
        )
        if hidden > 0:
            proj = None if proj is None else proj - hidden
            high_proj = None if high_proj is None else high_proj - hidden
            if aim is not None and current:
                aim -= hidden
        return {
            "peak": peak, "proj": proj, "aim": aim, "high_proj": high_proj,
            "quarter_offset": quarter_offset, "quarter": quarter,
            "seconds_left": seconds_left, "current": current,
        }

    def _read_battery(self, now, energy):
        """Read the battery and take its power out of the grid reading.

        Returns ``(BatteryInput, raw config)``, or ``(None, None)`` without a
        battery. ``energy.grid_w`` then reads as it would with the battery
        idle: what it charges is taken off, what it discharges is put back.
        That is what keeps the appliances from running on battery power, and
        what lets the surplus be shared out by priority.
        """
        # The battery's call of this cycle, for the cycle record.
        self._battery_record = None
        self._battery_holds_peak = False
        self._battery_spare_w = 0.0
        raw = get_battery(self.entry)
        if raw is None:
            self.battery_data = None
            self._battery_charge_w = 0.0
            return None, None
        batt = self.battery_driver.build_input(raw, self)
        batt = self._learn_battery_efficiency(raw, batt)
        charge_w, discharge_w = battery.readings(batt, self.battery_state, now)
        self._battery_grid_w = energy.grid_w
        if energy.grid_w is not None:
            energy.grid_w += discharge_w - charge_w
        self._battery_discharge_w = discharge_w
        # What it charges whoever drives it: what is stored was bought.
        self._battery_counted_charge_w = charge_w
        # An unmanaged battery's charging is not EMS's to stop.
        self._battery_charge_w = charge_w if batt.mode != MODE_UNMANAGED else 0.0
        # During a boost the discharge is meant for an appliance: it is not
        # kept from them (the flag is the previous cycle's; a boost is
        # settled further on in this one).
        if not self._battery_boost:
            quarter = int((now.timestamp() - self._quarter_offset()) // DEMAND_QUARTER_SECONDS)
            battery.note_discharge(
                self.battery_state, quarter, discharge_w, CONTROLLER_UPDATE_INTERVAL
            )
        return batt, raw

    def _battery_peak_need_w(
        self, managed_amps: float, discharge_w: float, charge_w: float = 0.0,
        appliances_first: bool = True,
    ) -> float:
        """How far the house is over what the quarter still allows (W).

        Only once nothing managed is left to cut: the appliances are
        throttled and shed first, as without a battery. Judged on the real
        meter and against the High limit, which is where EMS would
        otherwise have to warn. ``charge_w`` is what the battery itself is
        charging, which is taken out: see ``battery.peak_need_w``.

        ``appliances_first`` False asks for the meter as it is, whatever
        still runs: not a peak for the battery to answer, but no moment for
        it to start charging either.
        """
        demand = self._demand_data()
        if not demand or (appliances_first and managed_amps > NOT_CONSUMING_AMPS):
            return 0.0
        allowed_kw = demand.get("high_ceiling")
        if allowed_kw is None:
            allowed_kw = demand.get("high_limit")
        if allowed_kw is None:
            return 0.0
        import_w = self._battery_grid_w
        if import_w is None:
            import_w = float(demand.get("power") or 0.0) * 1000.0
        return battery.peak_need_w(import_w, discharge_w, allowed_kw * 1000.0, charge_w)

    def _step_battery_charge_once(self, batt, raw: dict, now) -> None:
        """Move the battery's one-off charge a cycle on (see ``_step_charge_once``)."""
        state = self.charge_once.get(batt.uid)
        if state is None:
            return
        believed = self._tariff.value
        event = charge_once.step(
            state, now=now, mode=batt.mode, dual_tariff=self.dual_tariff,
            off_peak=None if believed is None else not believed,
            connected=None, soc=batt.soc,
            stop_soc=_parse_number(raw.get(CONF_CHARGE_ONCE_SOC, charge_once.DEFAULT_STOP_SOC)),
            max_hours=_parse_number(
                raw.get(CONF_CHARGE_ONCE_HOURS, charge_once.DEFAULT_MAX_HOURS)
            ) or 0.0,
        )
        if event in charge_once.END_EVENTS:
            _LOGGER.info("%s: charge once ended (%s)", batt.name, event)
            del self.charge_once[batt.uid]
        elif event is not None:
            _LOGGER.info("%s: charge once %s", batt.name, event)
        batt.charge_once = state.active

    def _battery_followed(self, batt, now) -> None:
        """Note whether the battery does what it was last told.

        A battery that charges while told to stop, runs the other way, or
        does next to nothing on a real setpoint, for minutes: something else
        is driving it (its own app, another mode), and EMS's figures are off.
        Tapering off near full and stopping near empty are its own business.
        """
        commanded = self.battery_state.power_w
        net = None
        if batt.charge_w is not None and batt.discharge_w is not None:
            net = batt.charge_w - batt.discharge_w
        off = False
        if commanded is not None and net is not None and batt.mode != MODE_UNMANAGED:
            tolerance = BATTERY_FOLLOW_TOLERANCE_W
            if commanded == 0:
                off = abs(net) > tolerance
            elif (commanded > 0 and net < -tolerance) or (commanded < 0 and net > tolerance):
                off = True
            elif abs(commanded) >= 500 and abs(net) < 0.2 * abs(commanded):
                soc = batt.soc
                off = soc is not None and batt.floor_soc + 5 < soc < batt.full_soc - 5
        if not off:
            self._battery_mismatch_since = None
            self._battery_not_followed = None
            return
        if self._battery_mismatch_since is None:
            self._battery_mismatch_since = now
        elif (now - self._battery_mismatch_since).total_seconds() >= BATTERY_NOT_FOLLOWED_SECONDS:
            self._battery_not_followed = (commanded, net)

    async def _run_battery(
        self, now, batt, raw, inputs, raw_by_uid, energy, gross_amps, managed_amps,
        voltage, ceil, hold: bool, grid_unknown: bool = False,
    ):
        """Decide the battery for this cycle, write its power, publish it."""
        state = self.battery_state
        # A device that is not in the mode that obeys the setpoint is put
        # there first; the setpoint follows next cycle, once its entity is
        # there. Not while EMS is not controlling: then it stays as it is.
        if batt.mode != MODE_UNMANAGED and not self.battery_driver.engaged(raw):
            if batt.available and not hold:
                if await self.battery_driver.async_engage(raw):
                    self._note_battery_taken(raw)
                    # Whatever it was told before no longer stands.
                    state.power_w = None
            batt.available = False
        self._battery_followed(batt, now)
        self._step_battery_charge_once(batt, raw, now)
        # Room for the sun: the forecast as the last cycle left it.
        plan = None
        if self.sun is not None:
            try:
                plan = self.sun.battery_plan(
                    now, batt.max_charge_w / 1000.0,
                    _parse_number(raw.get(CONF_BATTERY_CAPACITY_KWH)), batt.soc, batt.full_soc,
                )
            except Exception:  # noqa: BLE001
                _LOGGER.exception("battery sun plan failed; continuing without it")
        room = raw.get(CONF_BATTERY_ROOM_FOR_SUN) == battery.ROOM_ON
        if plan is not None:
            limit = battery.grid_soc_limit(
                batt.full_soc, batt.reserve_soc,
                _parse_number(raw.get(CONF_BATTERY_CAPACITY_KWH)), plan.get("expected_kwh"),
            )
            plan["grid_charge_until"] = None if limit is None else round(limit, 1)
            plan["active"] = bool(room and limit is not None)
            if plan["active"]:
                batt.grid_soc_limit = limit
        # Discharging in the cheap period: everything is kept, or what the
        # sun is not expected to put back (the same figure as the grid
        # charge limit; everything while there is no estimate).
        offpeak = battery.discharge_choice(
            raw.get(CONF_BATTERY_OFFPEAK_DISCHARGE), self.dual_tariff
        )
        if offpeak == battery.OFFPEAK_OFF:
            # Not for the house at all: it is there for the quarter-hour peak.
            batt.house_discharge = False
        elif offpeak == battery.OFFPEAK_NEVER:
            batt.offpeak_floor_soc = batt.full_soc
        elif offpeak == battery.OFFPEAK_SMART:
            keep = (plan or {}).get("grid_charge_until")
            batt.offpeak_floor_soc = batt.full_soc if keep is None else keep

        # A boost: a one-off charge that asked for the battery. It ends
        # (the charge goes on from the grid) once the battery is down to its
        # boost level, or is not EMS's to drive.
        for uid, once in self.charge_once.items():
            if once.choice != charge_once.NOW_BATTERY or uid == batt.uid:
                continue
            if batt.mode == MODE_UNMANAGED or (
                batt.soc is not None and batt.soc <= batt.boost_floor_soc
            ):
                once.choice = charge_once.NOW
                _LOGGER.info(
                    "%s: battery boost ended (battery at %s%%), charging on from the grid",
                    self._appliance_name(uid), batt.soc,
                )

        ahead_w = after_w = feedable_w = boost_w = 0.0
        boosting = False
        for app in inputs:
            # A draw held over a power-sensor dropout is not counted: it is
            # left out of the battery's surplus below as well, and nothing
            # measured says the appliance still draws it.
            if app.mode == MODE_UNMANAGED or not app.entity_on or ems_core.is_held(app):
                continue
            draw_w = ems_core.actual_amps(app) * voltage
            if app.priority < batt.priority:
                ahead_w += draw_w
            else:
                after_w += draw_w
            conf = raw_by_uid.get(app.uid) or {}
            once = self.charge_once.get(app.uid)
            boosted = once is not None and once.boost
            boosting = boosting or boosted
            if not (conf.get(CONF_EV_SOC_SENSOR) or conf.get(CONF_IS_BATTERY)):
                feedable_w += draw_w
            elif boosted:
                boost_w += draw_w
        self._battery_boost = boosting and not hold
        ceiling = None
        if ceil["peak"] is not None:
            steer = ceil["aim"] if ceil["aim"] is not None else ceil["proj"]
            ceiling = (ceil["peak"] if steer is None else min(ceil["peak"], steer)) * voltage
        # On what the battery is counted to give (``battery.readings``: the
        # setpoint while it follows it or has just been written), not on the
        # bare measurement. That lags a write by up to a cycle: the meter
        # already reads lower while the sensor still says 0 W, the need then
        # reads as gone, the discharge is stopped, and the next cycle it is
        # back, cycle after cycle.
        # Without what the battery itself charges (0 for an unmanaged one,
        # whose charging is the house's as far as EMS can help it): a house
        # that fits under the limit is no peak, and stopping the charge is
        # all there is to do. With it, the meter says whether to stop.
        need_w = self._battery_peak_need_w(
            managed_amps, self._battery_discharge_w, self._battery_charge_w
        )
        meter_over = self._battery_peak_need_w(managed_amps, self._battery_discharge_w) > 0
        # The same with an appliance still drawing: it is cut first, and
        # the battery does not come on top of it with a charge.
        quarter_over = self._battery_peak_need_w(
            managed_amps, self._battery_discharge_w, appliances_first=False
        ) > 0
        # The appliances keep counting an unreachable appliance's last draw,
        # so it does not vanish from their budget. The battery does not: with
        # nobody measuring it, that add-back would be charged from the grid
        # as if it were sun.
        held_amps = ems_core.held_consumption_amps(inputs)
        ctx = battery.BatteryContext(
            surplus_w=(gross_amps - held_amps) * voltage,
            ahead_w=ahead_w,
            after_w=after_w,
            feedable_w=feedable_w,
            ceiling_w=ceiling,
            off_peak=bool(energy.off_peak and self.dual_tariff),
            dual_tariff=self.dual_tariff,
            peak_need_w=need_w,
            meter_over=meter_over,
            quarter_over=quarter_over,
            hold=hold,
            grid_known=not grid_unknown,
            cost_now=(
                energy.cost_offpeak if energy.off_peak and self.dual_tariff
                else energy.cost_peak
            ),
            cost_best=(
                max(energy.cost_peak, energy.cost_offpeak) if self.dual_tariff
                else energy.cost_peak
            ),
            gain_now=energy.gain_now,
            # What the boosted appliance draws now. It starts on grid power;
            # the battery follows its draw, and what the battery gives is
            # room for it to draw more.
            boost_w=boost_w if self._battery_boost else 0.0,
        )
        # What it charged this cycle was bought at this cycle's prices: the
        # sun's part at the export price, the rest at the import price.
        battery.note_charge(
            batt, state, ctx, self._battery_counted_charge_w, CONTROLLER_UPDATE_INTERVAL,
            _parse_number(raw.get(CONF_BATTERY_CAPACITY_KWH)),
        )
        cost = battery.stored_cost(batt, ctx, state)
        if self.battery_driver.direction_moved(raw):
            # The setpoint in force now works the wrong way round: write it
            # again this cycle, rather than when it is next due.
            state.written_at = None
        before = state.power_w
        snapshot = (
            replay.snapshot_battery(batt, state, ctx, now, meter_w=self._battery_grid_w)
            if self.cycle_recorder is not None else None
        )
        decision = battery.decide(batt, state, ctx, now)
        self._battery_record = (snapshot, decision)
        if decision.reason == battery.REASON_UNMANAGED:
            # Handed back: stop it and put it back in its own mode, once.
            if self._battery_taken or before:
                await self.battery_driver.async_release(raw)
                self._battery_taken = False
            state.power_w = None
            self._battery_write_failures = 0
        elif decision.write:
            if decision.power_w != before:
                _LOGGER.info(
                    "%s: %s W (%s)", batt.name, round(decision.power_w), decision.reason
                )
            if await self.battery_driver.async_write(raw, decision.power_w):
                self._battery_write_failures = 0
                self._note_battery_taken(raw)
            else:
                # Written again next cycle.
                state.written_at = None
                self._battery_write_failures += 1
        # Holding the quarter for the peak holds back its announcement, as
        # an appliance being cut does; a battery that cannot cover the whole
        # need is not holding it, and the warning must go out.
        # Above the reserve it covers the house, and a peak with it, under
        # its ordinary `discharging`: that helps as much, and needs no hold
        # (the meter is then under the limit, so nothing is announced).
        helping = need_w > 0 and (decision.power_w or 0.0) < 0
        covers = helping and battery.covers_peak(
            decision.power_w, need_w, batt.step_w,
            batt.max_discharge_w if decision.reason == battery.REASON_PEAK else None,
        )
        # Waiting with it is holding it too: the battery has the power to
        # make it up later, which is why it waits.
        holds = (covers and decision.reason == battery.REASON_PEAK) or (
            decision.reason == battery.REASON_PEAK_WAIT
        )
        if holds:
            self._battery_uncovered_cycles = 0
        elif (
            helping and decision.reason == battery.REASON_PEAK
            and self._battery_uncovered_cycles is not None
            and self._battery_uncovered_cycles < battery.PEAK_COVER_GRACE_CYCLES
        ):
            # It held the quarter a moment ago, and the need read on a meter
            # that has yet to show its answer says nothing against that.
            self._battery_uncovered_cycles += 1
            holds = True
        else:
            self._battery_uncovered_cycles = None
        if holds:
            self._note_peak_action(now)
            # And it is load the controller can still take off, for the
            # High and Critical flags themselves: they were on for seven
            # minutes of a quarter the battery waited for and then covered.
            self._battery_holds_peak = True
            self._battery_spare_w = max(
                0.0, batt.max_discharge_w + min(decision.power_w or 0.0, 0.0)
            )

        usable = None
        capacity = _parse_number(raw.get(CONF_BATTERY_CAPACITY_KWH))
        if capacity:
            usable = round(max(0.0, batt.reserve_soc - batt.floor_soc) / 100.0 * capacity, 2)
        self.battery_data = {
            "uid": batt.uid,
            "name": batt.name,
            "mode": batt.mode,
            "reason": decision.reason,
            "power_w": None if decision.power_w is None else round(decision.power_w),
            "would_w": None if decision.would_w is None else round(decision.would_w),
            "would_reason": decision.would_reason,
            "soc": batt.soc,
            "charge_w": None if batt.charge_w is None else round(batt.charge_w),
            "discharge_w": None if batt.discharge_w is None else round(batt.discharge_w),
            "claim_w": round(decision.claim_w),
            "first": decision.first,
            "peak_need_w": round(need_w),
            # Discharging while the house is over what the quarter allows,
            # and whether that covers all of it (the quarter is then held).
            "peak": helping,
            "covers_peak": covers,
            "reserve_soc": batt.reserve_soc,
            "floor_soc": batt.floor_soc,
            "usable_reserve_kwh": usable,
            "min_w": batt.min_w,
            "max_charge_w": batt.max_charge_w,
            "max_discharge_w": batt.max_discharge_w,
            "charge_once": batt.charge_once,
            "not_followed": self._battery_not_followed is not None,
            "setpoint_readback_w": batt.setpoint_w,
            "efficiency": batt.efficiency,
            **self._battery_efficiency_info,
            "boost": self._battery_boost,
            "boost_floor_soc": batt.boost_floor_soc,
            "offpeak_floor_soc": batt.offpeak_floor_soc,
            "stored_cost": None if cost is None else round(cost, 4),
            "price_now": ctx.cost_now,
            "plan": plan,
        }
        return decision

    def _learn_battery_efficiency(self, raw: dict, batt):
        """Learn the efficiency from the battery's own counters, where it has
        them, and use it instead of the configured one once there is one."""
        charged, discharged = self.battery_driver.read_energies(raw)
        learner = self.battery_efficiency
        idle = (
            batt.charge_w is not None and batt.discharge_w is not None
            and batt.charge_w < battery_efficiency.IDLE_W
            and batt.discharge_w < battery_efficiency.IDLE_W
        )
        capacity = _parse_number(raw.get(CONF_BATTERY_CAPACITY_KWH))
        before = learner.learned
        learner.update(charged, discharged, batt.soc, capacity, idle)
        if learner.learned is not None and learner.learned != before:
            _LOGGER.info(
                "%s: round-trip efficiency learnt from its counters: %.0f %% (configured %.0f %%)",
                batt.name, learner.learned * 100, batt.efficiency * 100,
            )
        self._battery_efficiency_info = {
            "efficiency_configured": batt.efficiency,
            "efficiency_learned": learner.learned,
            "efficiency_charged_kwh": learner.charged_kwh(charged),
            "efficiency_needed_kwh": (
                None if not capacity or charged is None or discharged is None
                else battery_efficiency.MIN_CAPACITIES * capacity
            ),
            "standby_kwh": None if charged is None else learner.standby_kwh(capacity),
        }
        if charged is None or discharged is None or learner.learned is None:
            return batt
        return dataclasses.replace(batt, efficiency=max(0.5, min(1.0, learner.learned)))

    async def async_battery_failsafe(self) -> None:
        """Stop the battery: EMS is about to stop controlling it.

        The device keeps no watchdog, so a setpoint left standing goes on
        until its own limits. Called when Home Assistant stops and when the
        entry is unloaded. An unmanaged battery is not touched.
        """
        raw = get_battery(self.entry)
        if raw is None or not self.battery_state.power_w:
            return
        if not self.battery_driver.engaged(raw):
            return
        _LOGGER.info("%s: battery set to 0 W (EMS stops controlling)", raw.get(CONF_NAME))
        await self.battery_driver.async_write(raw, 0.0)
        self.battery_state.power_w = 0.0

    def _note_battery_taken(self, raw: dict) -> None:
        """EMS drives the battery from here on: remember how to reach it."""
        self._battery_taken = True
        self._battery_device = {
            key: raw[key] for key in _BATTERY_DEVICE_KEYS if raw.get(key) is not None
        }

    async def _release_removed_battery(self) -> None:
        """Give back a battery whose subentry is gone while EMS still drove it.

        Removing the battery reloads the entry, and by then its config is no
        longer there: what was kept with the runtime state is used. Tried
        for a few cycles, until the device's entities answer.
        """
        if not self._battery_taken or not self._battery_device:
            self._battery_taken = False
            self._battery_device = None
            return
        device = self._battery_device
        self._battery_release_tries += 1
        control_id = device.get(CONF_BATTERY_CONTROL_ENTITY)
        power_id = device.get(CONF_BATTERY_POWER_ENTITY)
        reachable = self.hass.states.get(control_id or power_id or "") is not None
        if reachable or self._battery_release_tries >= BATTERY_RELEASE_TRIES:
            if reachable:
                _LOGGER.info("%s: battery removed from EMS, giving it back", device.get(CONF_NAME))
                await self.battery_driver.async_release(device)
            self._battery_taken = False
            self._battery_device = None
            self._persist_state()

    # ---- Startup warm-up ------------------------------------------------------

    def _source_entities(self, config: dict, inputs, raw_by_uid) -> list:
        """Every configured entity the control decision reads this cycle.

        Unmanaged appliances are excluded — EMS neither reads nor commands
        them, so a dead sensor on one must not hold up the whole controller.
        """
        ids = [config.get(key) for key in _GLOBAL_SOURCE_KEYS]
        for app in inputs:
            if app.mode == MODE_UNMANAGED:
                continue
            raw = raw_by_uid.get(app.uid) or {}
            ids.extend(raw.get(key) for key in _APPLIANCE_SOURCE_KEYS)
        batt = get_battery(self.entry)
        if batt is not None:
            ids.extend(battery_control.source_entities(batt))
        return ids

    async def _demand_not_sourced(self, config: dict) -> list:
        """The demand sources peak control still waits on at start-up.

        The demand coordinator runs on its own timer and only turns peak
        control on once both its sources have reported (``sourced``). After a
        restart its first refresh ran before the meter had populated, so the
        first control cycle could see every ceiling as None. The optimizer
        then treats the house as having no peak control at all: an off-peak
        charge falls back to the solar budget, none at night, and the charger
        is written down to its minimum for a cycle, then ramped back up.

        Once the sources do report, the demand side takes a reading at once
        rather than a cycle later.
        """
        dc = self.demand_coordinator
        ids = [
            config.get(CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR),
            config.get(CONF_DEMAND_MONTH_MAX_SENSOR),
        ]
        if dc is None or not all(ids):
            return []
        waiting = not_ready_entities(self.hass, ids)
        if waiting:
            return waiting
        if not dc.feature_active:
            dc.measure(force=True)
        return [] if dc.feature_active else ids

    def _seed_states_from_entities(self, inputs, now) -> None:
        """Adopt the appliances' real state as the controller's starting point.

        Without this the controller starts every appliance from ``is_on=False``
        with no hysteresis timer, so its first cycle commands a running
        appliance off — and, because ``last_change`` is still None, commands it
        straight back on once the budget recovers. Seeding the switch state, the
        setpoint the appliance is actually running at, and the timers makes the
        first cycle a no-op for an appliance that should keep running; a genuine
        off decision still has to survive the hysteresis window first.
        """
        adopted = []
        for app in inputs:
            state = self.appliance_states.setdefault(app.uid, ems_core.ApplianceState())
            # Physical truth wins over whatever was restored: the appliance may
            # have been switched by hand while we were down.
            state.is_on = app.entity_on
            if state.last_change is None:
                # Nothing restored (fresh install, or a newly added appliance):
                # arm the window now so the first decision can't flip it.
                state.last_change = now
            if app.has_fixed_amps and app.fixed_amps_value is not None:
                state.last_fixed_amps = app.fixed_amps_value
                if state.last_fixed_amps_change is None:
                    state.last_fixed_amps_change = now
            adopted.append(f"{app.name}={'on' if app.entity_on else 'off'}")
        # Force the adopted state out to the store on the next persist.
        self._persisted_snapshot = None
        _LOGGER.info(
            "control starting; adopted appliance state: %s", ", ".join(adopted) or "none"
        )

    def _warmup_data(self, appliances, inputs, names_by_uid, managed_amps, kw, missing):
        """Observation-only result while warming up: report, never decide."""
        on_names = [
            names_by_uid.get(app.uid, app.uid)
            for app in inputs
            if app.mode != MODE_UNMANAGED and app.entity_on
        ]
        return {
            # The budget isn't trustworthy yet. Report unknown rather than a
            # blank 0, which would read as a genuine "no surplus".
            "excess_amps": None,
            "excess_kw": None,
            # No decision yet -> the force-charge binary sensors read unavailable.
            "forced_appliance_ids": None,
            "forced_appliances": [],
            "not_consuming_appliance_ids": None,
            "not_consuming_appliances": [],
            "active_appliances": on_names,
            "appliances": appliances,
            "auto_switching": self.enabled,
            "managed_amps": round(managed_amps, 2),
            "managed_power": kw(managed_amps),
            "warming_up": True,
            "warming_up_waiting_on": missing,
        }

    async def _async_update_data(self):
        """One cycle: measure the quarter, decide, judge the quarter.

        The demand side has no timer of its own. It takes its reading
        before the controller decides, so the ceilings are of the same
        moment as everything else, and judges High and Critical after, on
        what was decided. A refresh between two cycles decides on the last
        reading and judges nothing.
        """
        demand = self.demand_coordinator
        if self._shutting_down or demand is None or not demand.measure():
            return await self._cycle()
        result = None
        try:
            result = await self._cycle()
            return result
        finally:
            # Also when the cycle failed: the flags are then judged without
            # a controller that answers.
            try:
                await demand.async_judge(result)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("judging the quarter failed")

    async def _cycle(self):
        # Never command anything while Home Assistant is going down. The
        # sources are being torn down in arbitrary order, so any cycle run now
        # sees a half-dead house: templates over unavailable entities collapse
        # to defaults, and a decision made on them is written to the appliance
        # and then frozen there for the whole restart. Hold the last data
        # (the entities keep their values) and decide nothing.
        if self._shutting_down:
            _LOGGER.debug("==== EMS cycle skipped: Home Assistant is stopping ====")
            return self.data if self.data is not None else {}

        config = {**self.entry.data, **self.entry.options}
        appliances = get_appliances(self.entry)
        _LOGGER.debug(
            "==== EMS cycle start: %d appliance(s), auto_switching=%s ====",
            len(appliances), self.enabled,
        )

        voltage = self._read_sensor(config.get(CONF_VOLTAGE), default=DEFAULT_VOLTAGE)
        inputs, raw_by_uid = control.build_appliance_inputs(
            self.hass, appliances, self, voltage
        )
        # Which car is plugged in at each charger, for the decision records.
        self._cars = {app.uid: app.car for app in inputs}
        now = dt_util.utcnow()
        energy = control.build_energy_input(
            self.hass, config, voltage, self._peak_tariff(config, now)
        )
        grid_unknown = self._grid_unknown(config, energy)
        # The home battery: read it, and take what it does out of the grid
        # reading, so everything below sees the grid as it is without it.
        batt, batt_raw = self._read_battery(now, energy)
        if batt is None and self._battery_taken:
            await self._release_removed_battery()
        # The core keys everything by appliance uid; map back to display names
        # for the user-facing data and logs.
        names_by_uid = {i.uid: i.name for i in inputs}

        def _names(uids) -> list[str]:
            return [names_by_uid.get(u, u) for u in uids]

        def _kw(amps: float) -> float:
            """Amps → kW at this cycle's voltage (for the *_kw sensor values)."""
            return round(amps * voltage / 1000.0, 2)

        # Amps the managed appliances are currently drawing (added back below).
        managed_amps = ems_core.managed_consumption_amps(inputs)
        _LOGGER.debug("managed appliances currently drawing %.2f A", managed_amps)

        # A frozen grid feed makes the surplus add-back unverifiable; the
        # optimizer then holds setpoints (no ramp-up) so it can't feed a
        # runaway. Three sensors count as proof of life (`_grid_sources`): the
        # net/export sensor, the meter's import sensor and its quarter average. A signed net sensor
        # derived from a template only writes state when its value *changes*,
        # so a flat load can leave it quiet for minutes while the meter behind
        # it is reporting normally — judging one side alone holds the ramp on a
        # healthy system.
        grid_stale = sensors_stale(
            self.hass, self._grid_sources(config), GRID_STALE_SECONDS, now
        )
        self._verify_commands(inputs, now)
        self._update_issues(config, inputs, raw_by_uid, now, grid_stale)
        # The grid sensor itself unreadable (not merely quiet) for a while:
        # the budget below would rest on the solar − house fallback, which
        # knows nothing of the base load. Running appliances are then held at
        # their minimum and nothing is started (see ems_core `_hold_at_min`).
        measurement_lost = self._grid_lost(config, energy, now)

        # Hold every decision until the source sensors are actually reporting.
        # At HA start this entry is set up before the inverter/meter/power
        # integrations have populated, and a blank reading looks exactly like
        # "no surplus": acted on, it switches a running appliance off and
        # then, once the sensors arrive, back on again.
        if not self._control_started:
            if self._warmup_deadline is None:
                self._warmup_deadline = now + timedelta(seconds=STARTUP_GRACE_SECONDS)
            missing = not_ready_entities(
                self.hass, self._source_entities(config, inputs, raw_by_uid)
            )
            missing += await self._demand_not_sourced(config)
            expired = now >= self._warmup_deadline
            # Critical demand overrides the wait: the shed protects the monthly
            # peak and works off the appliances' own on/off state, not the
            # budget, so it is safe to run on incomplete sources.
            critical = self._is_demand_critical()
            if missing and not expired and not critical:
                if not self._warmup_logged:
                    self._warmup_logged = True
                    _LOGGER.info(
                        "warming up: holding control until these report: %s",
                        ", ".join(missing),
                    )
                # No record_excess here on purpose: blank samples in the
                # averaging history kept suppressing the run condition for
                # minutes after the sensors had come good.
                _LOGGER.debug(
                    "==== EMS cycle end: warming up (waiting on %s) ====", ", ".join(missing)
                )
                data = self._warmup_data(
                    appliances, inputs, names_by_uid, managed_amps, _kw, missing
                )
                data["decisions"] = self._record_decisions(
                    self._shell_decisions(inputs, REASON_WARMING_UP), names_by_uid, now
                )
                self._verifier.clear()
                return data
            if missing:
                _LOGGER.warning(
                    "starting control with %s still unavailable (%s)",
                    ", ".join(missing),
                    "demand critical" if critical else f"warm-up grace of {STARTUP_GRACE_SECONDS}s expired",
                )
            self._seed_states_from_entities(inputs, now)
            self._control_started = True

        # One-off charges: which appliances are driven as `forced` this cycle.
        self._step_charge_once(inputs, raw_by_uid, now)

        demand = self._demand_data()
        if demand:
            _LOGGER.debug(
                "demand: estimate=%s kW high_limit=%s crit_limit=%s high=%s critical=%s "
                "max_to_peak=%s kW projected_ceiling=%s kW",
                demand.get("estimate"), demand.get("high_limit"), demand.get("critical_limit"),
                demand.get("high"), demand.get("critical"), demand.get("max_power_to_peak"),
                demand.get("projected_ceiling"),
            )

        # Total surplus = grid surplus + managed draw added back (gross surplus).
        grid_surplus = ems_core.calculate_excess_amps(energy.grid_w, voltage)
        excess_amps = grid_surplus + managed_amps
        _LOGGER.debug(
            "budget: excess=%.2f A (grid surplus %.2f A + managed add-back %.2f A)",
            excess_amps, grid_surplus, managed_amps,
        )

        # The quarter-hour ceilings, as they are without the battery.
        ceil = self._ceilings(now, voltage)
        # The home battery is decided first: what it charges is off the
        # budget of the appliances after it in priority (all of them while it
        # is under its reserve). ``gross_amps`` stays what the house itself
        # leaves; ``excess_amps`` is what the appliances may use.
        gross_amps = excess_amps
        claim_priority, claim_amps, behind = None, 0.0, set()
        # The battery was told to charge this cycle, by a decision EMS takes
        # back the moment the house is over what the quarter allows (see
        # ``peak_sheddable``). Not a setpoint that merely still stands
        # because the battery or the grid cannot be read.
        battery_charging = False
        if batt is not None:
            decision = await self._run_battery(
                now, batt, batt_raw, inputs, raw_by_uid, energy, gross_amps,
                managed_amps, voltage, ceil,
                hold=not self.enabled or measurement_lost or grid_stale,
                grid_unknown=grid_unknown,
            )
            claim_amps = decision.claim_w / voltage if voltage > 0 else 0.0
            battery_charging = (decision.power_w or 0.0) > 0 and decision.reason in (
                battery.REASON_CHARGING_SOLAR, battery.REASON_CHARGING_GRID,
                battery.REASON_CHARGING_ONCE, battery.REASON_RESTORING,
            )
            if self._battery_boost and voltage > 0:
                # A boost: what the battery gives is there for the appliances.
                excess_amps += self._battery_discharge_w / voltage
            if claim_amps > 0:
                managed = [a for a in inputs if a.mode != MODE_UNMANAGED]
                behind = {
                    a.uid for a in managed
                    if decision.first or a.priority >= batt.priority
                }
                if len(behind) == len(managed):
                    excess_amps -= claim_amps
                elif behind:
                    claim_priority = batt.priority
            _LOGGER.debug(
                "battery: %s, %s W | claim %.2f A (%s)",
                decision.reason, decision.power_w, claim_amps,
                "all appliances" if claim_priority is None else f"from priority {claim_priority}",
            )

        # Roll the excess into the averaging history on EVERY cycle — critical
        # and disabled ones included — so the rolling average stays continuous
        # and the first post-critical cycle doesn't act on stale samples.
        # Not while the grid measurement is lost: the fallback estimate would
        # sit in the averaging windows long after the reading is back.
        # Nor for a cycle without a grid reading: the estimate is what
        # stands in for it until it counts as lost.
        if not measurement_lost and not grid_unknown:
            if claim_priority is None:
                ems_core.record_excess(inputs, self.appliance_states, excess_amps)
            else:
                # The appliances after the battery see the budget less its claim.
                ems_core.record_excess(
                    [a for a in inputs if a.uid not in behind],
                    self.appliance_states, excess_amps,
                )
                ems_core.record_excess(
                    [a for a in inputs if a.uid in behind],
                    self.appliance_states, excess_amps - claim_amps,
                )
            # Learn the house load from this cycle and keep the solar forecast
            # current. A failure here must never stop control.
            if self.sun is not None:
                try:
                    self.sun.update(
                        now, inputs, raw_by_uid, self, energy, gross_amps, voltage
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("solar forecast update failed; continuing without it")

        # Critical demand: force everything off to protect the monthly peak.
        if self._is_demand_critical():
            if self.enabled:
                _LOGGER.warning(
                    "demand CRITICAL -> throttling managed appliances to min, then shedding"
                )
                snapshot = (
                    replay.snapshot_critical(
                        inputs, self.appliance_states, now,
                        quarter_offset=self._quarter_offset(),
                    )
                    if self.cycle_recorder is not None else None
                )
                shed = ems_core.critical_shed(
                    inputs, self.appliance_states, now,
                    quarter_offset=self._quarter_offset(),
                )
                if snapshot is not None:
                    self.cycle_recorder.write(replay.with_battery(
                        replay.with_result(snapshot, shed), *(self._battery_record or (None, None))
                    ))
                self._note_command_outcomes(await control.apply_commands(
                    self.hass, shed.kept, shed.fixed_amps_commands, inputs, raw_by_uid
                ))
                kept, kept_amps = shed.kept, shed.kept_amps
                decisions = shed.decisions
                self._expect_commands(inputs, shed.kept, now)
                # A peak action only while there is load to take off: an
                # appliance that is still on and drawing. Once everything is
                # off (or draws nothing) the shed has nothing left to show,
                # and the Critical announcement must not be held any longer.
                if any(
                    app.mode != MODE_UNMANAGED and app.entity_on
                    and not ems_core.draws_nothing(app)
                    for app in inputs
                ):
                    self._note_peak_action(now)
            else:
                # Not intervening: nothing is "kept at min", but the appliances
                # are still drawing — report the real managed draw, not 0.
                kept, kept_amps = [], managed_amps
                decisions = self._shell_decisions(inputs, REASON_AUTO_OFF)
                self._verifier.clear()
                _LOGGER.warning("demand CRITICAL (auto-switching off; not intervening)")
            self._persist_state()
            kept_names = _names(kept)
            _LOGGER.debug(
                "==== EMS cycle end: critical (kept at min: %s) ====", kept_names or "none"
            )
            return {
                "excess_amps": 0,
                "excess_kw": 0,
                "forced_appliance_ids": [],
                "forced_appliances": [],
                "not_consuming_appliance_ids": [],
                "not_consuming_appliances": [],
                "active_appliances": kept_names,
                "appliances": appliances,
                "auto_switching": self.enabled,
                "demand_critical": True,
                "decisions": self._record_decisions(decisions, names_by_uid, now),
                "peak_limited_appliances": kept_names if self.enabled else [],
                "peak_action_until": self._peak_action_until,
                "managed_amps": round(kept_amps, 2),
                "managed_power": _kw(kept_amps),
                # No appliance counts here (see ``peak_sheddable`` below),
                # but the battery is decided in a critical cycle as in any
                # other: while it holds the quarter the flags are released.
                # Critical can latch a cycle before the battery is seen to
                # answer, and would otherwise stand for the rest of it.
                "peak_sheddable": self.enabled and self._battery_holds_peak,
                "peak_sheddable_kw": round(
                    self._battery_spare_w / 1000.0
                    if self.enabled and self._battery_holds_peak else 0.0, 2
                ),
            }

        if not self.enabled:
            # Persist anyway: the adopted startup state (and any appliance added
            # while switched off) must survive to the next restart, or the first
            # cycle after re-enabling starts from a blank slate again.
            self._persist_state()
            self._verifier.clear()
            _LOGGER.debug(
                "auto-switching OFF -> optimizer skipped; spare=%.2f A", excess_amps
            )
            _LOGGER.debug("==== EMS cycle end: auto-switching off ====")
            return {
                "excess_amps": round(excess_amps, 2),
                "excess_kw": _kw(excess_amps),
                "forced_appliance_ids": [],
                "forced_appliances": [],
                "not_consuming_appliance_ids": [],
                "not_consuming_appliances": [],
                "active_appliances": [],
                "appliances": appliances,
                "auto_switching": False,
                "decisions": self._record_decisions(
                    self._shell_decisions(inputs, REASON_AUTO_OFF), names_by_uid, now
                ),
                "managed_amps": round(managed_amps, 2),
                "managed_power": _kw(managed_amps),
            }

        peak_amps, proj_amps = ceil["peak"], ceil["proj"]
        aim_amps, high_proj_amps = ceil["aim"], ceil["high_proj"]
        quarter_offset = ceil["quarter_offset"]
        _LOGGER.debug(
            "peak headroom: %s%s",
            "off (no demand feature)" if peak_amps is None else f"{peak_amps:.2f} A",
            "" if proj_amps is None else f", projected {proj_amps:.2f} A",
        )
        if grid_stale:
            _LOGGER.warning(
                "grid sensors stale (no import or export report in >%ds); holding setpoints",
                GRID_STALE_SECONDS,
            )
        snapshot = (
            replay.snapshot_optimize(
                inputs, self.appliance_states, excess_amps, peak_amps, energy, now,
                hold_ramp=grid_stale or grid_unknown, proj_amps=proj_amps,
                aim_amps=aim_amps, high_proj_amps=high_proj_amps,
                measurement_lost=measurement_lost, quarter_offset=quarter_offset,
                claim_priority=claim_priority, claim_amps=claim_amps,
            )
            if self.cycle_recorder is not None else None
        )
        result = ems_core.optimize(
            inputs, self.appliance_states, excess_amps, peak_amps, energy, now,
            hold_ramp=grid_stale or grid_unknown, proj_amps=proj_amps,
            aim_amps=aim_amps, high_proj_amps=high_proj_amps,
            measurement_lost=measurement_lost, quarter_offset=quarter_offset,
            claim_priority=claim_priority, claim_amps=claim_amps,
        )
        if snapshot is not None:
            self.cycle_recorder.write(replay.with_battery(
                replay.with_result(snapshot, result), *(self._battery_record or (None, None))
            ))
        if measurement_lost:
            _LOGGER.warning(
                "grid measurement lost for >%ds; holding running appliances at "
                "their minimum and starting nothing", GRID_LOST_SECONDS,
            )
        self._note_command_outcomes(await control.apply_commands(
            self.hass, result.active, result.fixed_amps_commands, inputs, raw_by_uid
        ))
        self._expect_commands(inputs, result.active, now)
        if result.peak_limited:
            self._note_peak_action(now)
        self._persist_state()

        active_names = _names(result.active)
        forced_names = _names(result.forced)
        _LOGGER.debug(
            "result: active=%s | forced=%s | decided draw=%.2f A | spare(excess)=%.2f A",
            active_names, forced_names, result.decided_amps, excess_amps,
        )
        _LOGGER.debug("==== EMS cycle end ====")
        if managed_amps > NOT_CONSUMING_AMPS and result.decided_amps <= NOT_CONSUMING_AMPS:
            # The last running load goes off this cycle; the meter has yet
            # to show it.
            self._shed_settle_until = now + timedelta(seconds=SHED_SETTLE_SECONDS)
            self._shed_at = now
        elif (
            self._shed_at is not None
            and now - self._shed_at < timedelta(seconds=SHED_SETTLE_MAX_SECONDS)
            and any(
                app.mode != MODE_UNMANAGED and not app.entity_on
                and (app.measured_amps or 0.0) > NOT_CONSUMING_AMPS
                for app in inputs
            )
        ):
            # Its own sensor still reads the load that was switched off: so
            # does the meter, for this cycle and the next.
            self._shed_settle_until = max(
                self._shed_settle_until,
                now + timedelta(seconds=CONTROLLER_UPDATE_INTERVAL),
            )
        shed_settling = (
            self._shed_settle_until is not None and now < self._shed_settle_until
        )
        return {
            "excess_amps": round(excess_amps, 2),
            "excess_kw": _kw(excess_amps),
            # Appliances the car-SoC rule drove as `forced` this cycle: uids for
            # the per-appliance binary sensors, names for the status attribute.
            "forced_appliance_ids": list(result.forced),
            "forced_appliances": forced_names,
            # Switched on by EMS but drawing nothing past the grace period.
            "not_consuming_appliance_ids": list(result.not_consuming),
            "not_consuming_appliances": _names(result.not_consuming),
            # Throttled, cut or shed for the quarter-hour peak this cycle, and
            # until when that counts as "acting" for the demand side's hold.
            "peak_limited_appliances": _names(result.peak_limited),
            "peak_action_until": self._peak_action_until,
            "active_appliances": active_names,
            "appliances": appliances,
            "auto_switching": True,
            # The grid sensor has been unreadable long enough that control
            # is holding at the minimum instead of following the budget.
            "measurement_lost": measurement_lost,
            # What was decided per appliance and why (uid -> decision).
            "decisions": self._record_decisions(result.decisions, names_by_uid, now),
            # Report the draw the optimizer just decided (fresh setpoints), so
            # Managed Consumption updates this cycle instead of lagging one.
            "managed_amps": round(result.decided_amps, 2),
            "managed_power": _kw(result.decided_amps),
            # True while a managed appliance is still drawing, i.e. there is
            # load left to cut or shed: the demand side then keeps the High
            # flag off (see compute_demand). Judged on the draw decided this
            # cycle, so a full car drawing nothing does not hide a real
            # risk. A shed clears it SHED_SETTLE_SECONDS later, not at once:
            # the meter still shows the load for a cycle, and the estimate
            # made on that reading would latch the flags for a quarter the
            # shed has just saved. Absent (= False) in the
            # warm-up, auto-switching-off and critical results: EMS is not
            # (or no longer) running anything there, so High and Critical
            # must stay able to fire.
            # A battery EMS has charging counts as well: its charge is
            # stopped in the cycle the house goes over what the quarter
            # allows, which clears this at once too.
            # So does a battery that holds the quarter by discharging, or
            # waits with the power to: with what it can still give as the
            # amount, the hold-back lapses as for an appliance once the
            # quarter is lost even with the battery at full power.
            "peak_sheddable": (
                result.decided_amps > NOT_CONSUMING_AMPS or battery_charging
                or self._battery_holds_peak or shed_settling
            ),
            # What that load draws on the meter (measured at the start of the
            # cycle): the demand side's Critical hold-back only times out
            # once the quarter is lost even without it. With what the battery
            # charges: that is stopped too once the appliances are off, so
            # the quarter is not lost while stopping it would still save it.
            "peak_sheddable_kw": round(
                _kw(managed_amps) + self._battery_charge_w / 1000.0
                + (self._battery_spare_w / 1000.0 if self._battery_holds_peak else 0.0), 2
            ),
        }
