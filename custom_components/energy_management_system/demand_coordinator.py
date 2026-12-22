"""Quarterly (15-minute) demand coordinator for the capacity-tariff feature.

Ports the logic of the ``peakpower.yaml`` template package into a native,
fast-refreshing coordinator. All values are expressed in kW. Source readings
are taken from user-selected sensors and normalised to kW so any W/kW source
works; the three threshold values come from plain numeric config fields.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .helpers import read_kw
from .ems_core.demand import quarter_flags, quarter_reset_offset, quarter_room
from .ems_core.models import DemandResult
from .ems_core.demand_alerts import DemandAlertState, resolve_quarter, step_alerts
from .const import (
    CONTROL_ANSWER_SECONDS,
    DEMAND_MIN_STEP_SECONDS,
    DOMAIN,
    CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR,
    CONF_DEMAND_POWER_CONSUMED_SENSOR,
    CONF_DEMAND_MONTH_MAX_SENSOR,
    CONF_MINIMAL_PEAK_WARNING,
    CONF_PEAK_HIGH_SAFETY,
    CONF_PEAK_CRITICAL_SAFETY,
    DEFAULT_MINIMAL_PEAK_WARNING,
    DEFAULT_PEAK_HIGH_SAFETY,
    DEFAULT_PEAK_CRITICAL_SAFETY,
    PEAK_AIM_SAFETY,
    DEMAND_UPDATE_INTERVAL_SECONDS,
    DEMAND_STALE_SECONDS,
    DEMAND_QUARTER_SECONDS,
    QUARTER_OFFSET_SMOOTHING,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class Reading:
    """One reading of the meter, placed in its quarter: what is measured.

    Nothing in it depends on what the controller does. The flags in ``room``
    are off; they are judged on it afterwards (``_judge``).
    """

    now: datetime
    room: DemandResult
    current_so_far: float
    power_consumed: float
    seconds_done: int
    minute_in_quarter: int
    quarter_id: int
    # The learned quarter offset moved enough to be stored.
    dirty: bool


class QuarterlyDemandCoordinator(DataUpdateCoordinator):
    """The quarter-hour demand: measured, then judged, once per control cycle.

    It has no timer of its own. The controller steps it: ``measure`` before
    it decides, so it decides on ceilings of the same reading, and
    ``async_judge`` after, so High and Critical are judged on what it has
    just decided. Two loops on two timers mixed figures of two moments.
    """

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_demand",
            config_entry=entry,
            update_interval=None,
        )
        self.entry = entry
        self._high_on = False
        self._critical_on = False
        # Since when the estimate has been over the Critical limit with a
        # managed appliance still running (Critical held back behind the
        # appliance gate); None when that is not the case. Feeds the bounded
        # hold-back in compute_demand.
        self._critical_held_since = None
        # Since when the quarter has been heading over the High limit with
        # the flag still off (see CONTROL_ANSWER_SECONDS).
        self._over_since = None
        # The month-max value before its most recent change (the "was X kW"),
        # so a new monthly peak can be reported against the previous one.
        # Persisted so it survives restarts.
        self._store = Store(hass, 1, f"{DOMAIN}_demand_{entry.entry_id}")
        self._month_max_value: float | None = None
        self._previous_month_max: float | None = None
        # Armed at each quarter boundary; the "previous month max" baseline is
        # snapshotted once, ~1 min into the quarter (see the persist block).
        self._quarter_snapshot_armed = False
        # Once-per-quarter announcement policy (ems_core.demand_alerts). The
        # per-quarter flags are persisted with the month max so an EMS reload
        # mid-quarter doesn't repeat a warning. Emitted alerts are published in
        # ``data["alerts"]`` with a monotonically increasing ``seq`` the event
        # entity uses to fire each one exactly once.
        self._alert_state = DemandAlertState()
        self._alert_seq = 0
        # Set by __init__.py after construction: the control coordinator,
        # whose published ``peak_action_until`` holds the High/Critical
        # announcement while it is throttling or shedding for peak, so a
        # risk EMS is already removing is only announced if it outlives the
        # action.
        self.control_coordinator = None
        # The last reading (``_measure``), None while there is none.
        self.reading: Reading | None = None
        # What that reading says, in the shape of the published data, and
        # when it was taken (see ``measure`` and ``view``).
        self.fresh: dict | None = None
        self._measured_at = None
        # Last known good readings, held when a source sensor is momentarily
        # unavailable: a dropout must not zero the estimate (which would
        # release the Critical latch mid-peak) or collapse the month max to
        # the minimal floor (false Critical + Store churn).
        self._last_current_avg = 0.0
        self._last_power_consumed = 0.0
        self._last_month_max: float | None = None
        # Consecutive cycles a configured source has been unavailable. Past
        # DEMAND_STALE_SECONDS the feature reports itself unavailable rather
        # than acting on frozen data.
        self._stale_cycles = 0
        # True once BOTH required sources have really reported in this runtime.
        # Until then the derived limits rest on the minimal-peak fallback, and
        # the optimizer's peak cap bypasses on/off hysteresis entirely — acting
        # on a fallback limit there would switch a running appliance straight
        # off at startup. Sticky: a later dropout is bridged by the held values.
        self._sourced_once = False
        # The meter's quarter against the clock's: how many seconds after
        # :00/:15/:30/:45 its running average resets (learned, persisted).
        # Everything below that speaks of "the quarter" means the meter's.
        self.quarter_offset = 0.0
        self._offset_learned = False
        # The last raw reading of the running average, to see it drop back,
        # and the (meter) quarter in which it was last seen to.
        self._previous_current_raw: float | None = None
        self._reset_seen_quarter: int | None = None

    async def async_load(self) -> None:
        """Load the persisted month-max history (call once before first refresh)."""
        data = await self._store.async_load()
        if not data:
            return

        def _f(v):
            try:
                return float(v) if v is not None else None
            except (ValueError, TypeError):
                return None

        self._month_max_value = _f(data.get("month_max_value"))
        self._previous_month_max = _f(data.get("previous_month_max"))
        self._alert_state = DemandAlertState.from_dict(data.get("alert_state"))
        offset = _f(data.get("quarter_offset"))
        if offset is not None:
            self.quarter_offset = offset
            self._offset_learned = True

    @property
    def feature_active(self) -> bool:
        """True when the sources are configured and have genuinely reported.

        ``sourced`` is what keeps the main coordinator's peak control off until
        the limits are backed by real readings rather than the minimal-peak
        fallback. Sensor availability still keys off ``configured`` alone.
        """
        view = self.view
        return bool(view and view.get("configured") and view.get("sourced"))

    @property
    def view(self) -> dict | None:
        """What the controller decides on: the published data, with this
        cycle's reading over it. The flags in it are the last ones judged."""
        if self.fresh is None:
            return self.data
        return {**(self.data or {}), **self.fresh}

    def measure(self, *, force: bool = False) -> bool:
        """Take this cycle's reading; False when the last one is still fresh.

        ``force`` takes one regardless (start-up, once the sources report).
        """
        now = dt_util.utcnow()
        if (
            not force and self._measured_at is not None
            and (now - self._measured_at).total_seconds() < DEMAND_MIN_STEP_SECONDS
        ):
            return False
        self._measured_at = now
        self.reading = self._measure()
        self.fresh = (
            {"configured": False, "sourced": False} if self.reading is None
            else self._room_data(self.reading)
        )
        return True

    async def async_judge(self, control_data: dict | None) -> None:
        """Judge the last reading on what the controller has just decided,
        and publish. ``control_data`` is None when its cycle failed."""
        if self.reading is None:
            data = self._inactive()
        else:
            data = await self._judge(
                self.reading, control_data or {}, control_data is not None
            )
        self.async_set_updated_data(data)

    def _read_kw(self, entity_id: str | None) -> float | None:
        """Read a sensor value in kW, or None if unavailable."""
        return read_kw(self.hass, entity_id)

    def _inactive(self) -> dict:
        """Return the data shape used when the feature is not configured."""
        self._high_on = False
        self._critical_on = False
        self._critical_held_since = None
        return {
            "configured": False,
            "sourced": False,
            "estimate": None,
            "month_max": None,
            "high_limit": None,
            "critical_limit": None,
            "max_power_to_peak": None,
            "high": False,
            "critical": False,
            "previous_month_max": None,
            "alerts": [],
            "shed_limit": None,
            "projected_ceiling": None,
            "aim_limit": None,
            "aim_ceiling": None,
            "high_ceiling": None,
            "peak_ceiling": None,
            "power": None,
            "reduce_by": None,
        }

    def _emit_alert(self, alerts: list[dict], alert_type: str, **attrs) -> None:
        """Append one alert to this cycle's list and log it."""
        self._alert_seq += 1
        alerts.append({"seq": self._alert_seq, "type": alert_type, **attrs})
        _LOGGER.info("demand alert: %s %s", alert_type, attrs)

    async def _async_update_data(self) -> dict:
        # On its own (the first refresh, before there is a controller): both
        # steps, judged on what the controller last published.
        self.measure(force=True)
        if self.reading is None:
            return self._inactive()
        control = self.control_coordinator
        return await self._judge(
            self.reading, getattr(control, "data", None) or {},
            bool(getattr(control, "last_update_success", False)),
        )

    def _measure(self) -> Reading | None:
        """Read the meter and work out the room the quarter has left.

        None when the feature is not configured or its sources have been
        silent for too long. Keeps the held readings, the learned quarter
        offset and the stale count; touches no flag.
        """
        config = {**self.entry.data, **self.entry.options}
        current_avg_id = config.get(CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR)
        month_max_id = config.get(CONF_DEMAND_MONTH_MAX_SENSOR)
        power_consumed_id = config.get(CONF_DEMAND_POWER_CONSUMED_SENSOR)

        # The feature needs at least the current-quarter average and the
        # monthly-max source; the power-consumed source is optional.
        if not current_avg_id or not month_max_id:
            # Also forget the held readings so a later reconfigure starts fresh.
            self._last_current_avg = 0.0
            self._last_power_consumed = 0.0
            self._last_month_max = None
            self._stale_cycles = 0
            self._sourced_once = False
            return None

        now = dt_util.now()

        # Read the sources, holding the last known value on a dropout.
        current_raw = self._read_kw(current_avg_id)
        if current_raw is not None:
            self._last_current_avg = current_raw
        consumed_raw = self._read_kw(power_consumed_id)
        if consumed_raw is not None:
            self._last_power_consumed = consumed_raw

        # The meter's quarter: learn its offset from the moment the running
        # average drops back, then place this cycle in it.
        dirty = False
        reset_seen = False
        if current_raw is not None:
            state = self.hass.states.get(current_avg_id)
            sample = quarter_reset_offset(
                self._previous_current_raw, current_raw,
                state.last_updated.timestamp() if state is not None else now.timestamp(),
                self._last_power_consumed,
            )
            self._previous_current_raw = current_raw
            if sample is not None:
                reset_seen = True
                previous = self.quarter_offset
                if self._offset_learned:
                    self.quarter_offset += QUARTER_OFFSET_SMOOTHING * (sample - previous)
                else:
                    self.quarter_offset = sample
                    self._offset_learned = True
                # Persist a move of a second or more, not every wobble.
                if abs(self.quarter_offset - previous) >= 1.0:
                    dirty = True
                    _LOGGER.info(
                        "meter quarter runs %.0f s behind the clock (was %.0f s)",
                        self.quarter_offset, previous,
                    )
        meter_ts = now.timestamp() - self.quarter_offset
        seconds_done = int(meter_ts % DEMAND_QUARTER_SECONDS)
        minute_in_quarter = seconds_done // 60
        quarter_id = int(meter_ts // DEMAND_QUARTER_SECONDS)
        if reset_seen:
            self._reset_seen_quarter = quarter_id
        month_raw = self._read_kw(month_max_id)
        if month_raw is not None:
            self._last_month_max = month_raw
        if not self._sourced_once and current_raw is not None and month_raw is not None:
            self._sourced_once = True
            _LOGGER.debug("demand sources reported; peak control now active")

        # Held values may only bridge SHORT dropouts. Past the stale limit,
        # report the feature unavailable instead of acting on frozen data
        # (a frozen estimate would re-latch Critical every quarter; a frozen
        # headroom would strangle the optimizer indefinitely).
        any_missing = (
            current_raw is None
            or month_raw is None
            or (bool(power_consumed_id) and consumed_raw is None)
        )
        self._stale_cycles = self._stale_cycles + 1 if any_missing else 0
        stale_limit = max(1, DEMAND_STALE_SECONDS // DEMAND_UPDATE_INTERVAL_SECONDS)
        if self._stale_cycles > stale_limit:
            if self._stale_cycles == stale_limit + 1:
                _LOGGER.warning(
                    "demand sources unavailable for over %d s; "
                    "quarterly-demand feature reporting unavailable",
                    DEMAND_STALE_SECONDS,
                )
            return None

        # The first cycles of a quarter can still read the previous one's
        # average (the offset is an estimate, and the sensor is polled):
        # until the reset has been seen, nothing has been used yet.
        awaiting_reset = (
            seconds_done < 30 and self._reset_seen_quarter != quarter_id
        )
        current_so_far = (
            0.0 if seconds_done == 0 or awaiting_reset else self._last_current_avg
        )
        power_consumed = self._last_power_consumed
        # If the month-max sensor has never reported (e.g. unavailable at
        # startup), fall back to the persisted value instead of 0.
        month_max_src = (
            self._last_month_max
            if self._last_month_max is not None
            else (self._month_max_value or 0.0)
        )

        minimal = float(config.get(CONF_MINIMAL_PEAK_WARNING, DEFAULT_MINIMAL_PEAK_WARNING))
        high_safety = float(config.get(CONF_PEAK_HIGH_SAFETY, DEFAULT_PEAK_HIGH_SAFETY))
        crit_safety = float(config.get(CONF_PEAK_CRITICAL_SAFETY, DEFAULT_PEAK_CRITICAL_SAFETY))
        # One fixed margin under the High limit, for shedding and steering alike.
        shed_safety = PEAK_AIM_SAFETY
        aim_safety = PEAK_AIM_SAFETY

        return Reading(
            now=now,
            # Pure quarter-hour math lives in the core library.
            room=quarter_room(
                current_so_far=current_so_far,
                power_consumed=power_consumed,
                month_max_src=month_max_src,
                minimal=minimal,
                high_safety=high_safety,
                crit_safety=crit_safety,
                seconds_done=seconds_done,
                shed_safety=shed_safety,
                aim_safety=aim_safety,
            ),
            current_so_far=current_so_far,
            power_consumed=power_consumed,
            seconds_done=seconds_done,
            minute_in_quarter=minute_in_quarter,
            quarter_id=quarter_id,
            dirty=dirty,
        )

    async def _judge(self, reading: Reading, control_data: dict, answering: bool) -> dict:
        """Judge High and Critical on ``reading``, announce and store.

        Everything with a memory is here: the latched flags, the hold-backs,
        the announcements and what is stored. ``control_data`` is what the
        controller decided; ``answering`` False when its cycle failed, so
        that a dead controller cannot mute High.
        """
        now = reading.now
        power_consumed = reading.power_consumed
        seconds_done = reading.seconds_done
        minute_in_quarter = reading.minute_in_quarter
        quarter_id = reading.quarter_id
        dirty = reading.dirty

        # While the controller still has a managed appliance drawing power,
        # High must not latch: the controller cuts or sheds that load first
        # (see compute_demand).
        control = self.control_coordinator
        sheddable_on = bool(control_data.get("peak_sheddable") and answering)

        r = quarter_flags(
            reading.room,
            current_so_far=reading.current_so_far,
            power_consumed=power_consumed,
            seconds_done=seconds_done,
            minute_in_quarter=minute_in_quarter,
            high_on=self._high_on,
            critical_on=self._critical_on,
            sheddable_on=sheddable_on,
            sheddable_kw=float(control_data.get("peak_sheddable_kw") or 0.0),
            held_seconds=(
                (now - self._critical_held_since).total_seconds()
                if self._critical_held_since is not None else 0.0
            ),
        )
        # A High that is new this cycle waits until the controller has had
        # a cycle on the same reading: it may cut an appliance or answer
        # with the battery, and says so only then.
        if r.high and not self._high_on:
            if self._over_since is None:
                self._over_since = now
            seen = getattr(control, "cycle_at", None)
            if (
                answering
                and (seen is None or seen < self._over_since)
                and (now - self._over_since).total_seconds() < CONTROL_ANSWER_SECONDS
            ):
                r = replace(r, high=False, critical=False)
        else:
            self._over_since = None
        if not r.critical_held:
            self._critical_held_since = None
        elif self._critical_held_since is None:
            self._critical_held_since = now
        elif r.critical and not self._critical_on:
            _LOGGER.warning(
                "estimate over the Critical limit for %d s with a managed appliance "
                "still running; hold-back lapsed, Critical backstop takes over",
                (now - self._critical_held_since).total_seconds(),
            )
        estimate = r.estimate
        month_max = r.month_max
        high_limit = r.high_limit
        critical_limit = r.critical_limit
        max_power_to_peak = r.max_power_to_peak
        high = r.high
        critical = r.critical
        # high/critical are the new latch state; carry them into the next cycle.
        self._high_on = r.high
        self._critical_on = r.critical

        # Threshold alerts: at most one High and one Critical per quarter. The
        # quarter id is the meter's quarter (the clock's epoch // 900, shifted
        # by the learned offset; that lines up with :00/:15/:30/:45 for
        # whole-quarter UTC offsets), so a restart lands in the same quarter
        # the persisted flags belong to.
        room_data = self._room_data(reading)
        peak_ceiling, reduce_by = room_data["peak_ceiling"], room_data["reduce_by"]
        alerts: list[dict] = []
        action_until = control_data.get("peak_action_until")
        alert_state, alert_types = step_alerts(
            self._alert_state, quarter_id=quarter_id, high=high, critical=critical,
            minute_in_quarter=minute_in_quarter,
            hold=action_until is not None and now < action_until,
            # Nothing to switch off: the draw as it is now ends the quarter
            # under the month peak. Not known in the first seconds of a
            # quarter (no ceiling yet); then it is not held for this.
            fits=reduce_by is not None and reduce_by <= 0,
        )
        for alert_type in alert_types:
            self._emit_alert(
                alerts, alert_type,
                month_max=round(month_max, 2), estimate=round(estimate, 2),
                previous_peak=None, new_peak=None,
                # What the house draws now, and what it may draw on average
                # to the quarter's end to stay under the month peak.
                power=round(power_consumed, 2), room=peak_ceiling,
                reduce_by=reduce_by,
            )

        # Persist the month-max (used as the source fallback above, so it
        # survives a restart / startup dropout) and snapshot the "previous
        # month max" baseline. Only once the source has actually reported this
        # runtime — persisting the minimal-floor fallback would fabricate a
        # bogus peak.
        if self._last_month_max is not None:
            if self._month_max_value is None or round(month_max, 2) != round(self._month_max_value, 2):
                self._month_max_value = month_max
                dirty = True

            # Snapshot the "previous month max" ONCE, ~1 minute into each
            # quarter: at that point month_max still reflects the peak from
            # BEFORE this quarter could set a new record, so a peak established
            # during the quarter is reported against the prior value. (Snapshot
            # once — not on every source change — so it doesn't chase a source
            # that climbs in small steps and end up equal to the new peak.)
            if seconds_done < 60:
                self._quarter_snapshot_armed = True
            elif self._quarter_snapshot_armed:
                self._quarter_snapshot_armed = False
                # The snapshot moment is also when the PREVIOUS quarter's
                # verdict is definitive: month_max now vs. the baseline taken
                # at its start says whether it set a record ("new monthly
                # peak") or merely scared us ("cleared"). Resolve before the
                # baseline moves on.
                alert_state, verdict_types = resolve_quarter(
                    alert_state, old_peak=self._previous_month_max, new_peak=month_max,
                )
                for alert_type in verdict_types:
                    self._emit_alert(
                        alerts, alert_type,
                        month_max=round(month_max, 2), estimate=round(estimate, 2),
                        previous_peak=(round(self._previous_month_max, 2)
                                       if self._previous_month_max is not None else None),
                        new_peak=round(month_max, 2),
                    )
                if (self._previous_month_max is None
                        or round(self._previous_month_max, 2) != round(month_max, 2)):
                    self._previous_month_max = month_max
                    dirty = True

        # Compare the persisted slice only: the transient sustain counters
        # change every cycle of a High and must not trigger a store write.
        if alert_state.as_dict() != self._alert_state.as_dict():
            dirty = True
        self._alert_state = alert_state

        if dirty:
            await self._store.async_save(
                {
                    "month_max_value": self._month_max_value,
                    "previous_month_max": self._previous_month_max,
                    "alert_state": self._alert_state.as_dict(),
                    "quarter_offset": (
                        round(self.quarter_offset, 1) if self._offset_learned else None
                    ),
                }
            )

        _LOGGER.debug(
            "demand: estimate=%.2f month_max=%.2f high_limit=%.2f crit_limit=%.2f "
            "max_to_peak=%.2f high=%s critical=%s (min_in_q=%d)",
            estimate, month_max, high_limit, critical_limit,
            max_power_to_peak, high, critical, minute_in_quarter,
        )

        return {
            **room_data,
            "high": high,
            "critical": critical,
            "previous_month_max": round(self._previous_month_max, 2) if self._previous_month_max is not None else None,
            "alerts": alerts,
        }

    def _room_data(self, reading: Reading) -> dict:
        """What a reading says, in the shape of the published data."""
        r = reading.room
        power_consumed = reading.power_consumed
        peak_ceiling = round(r.peak_ceiling, 2) if r.peak_ceiling is not None else None
        reduce_by = (
            None if peak_ceiling is None
            else round(max(power_consumed - peak_ceiling, 0.0), 2)
        )
        return {
            "configured": True,
            "sourced": self._sourced_once,
            "estimate": round(r.estimate, 2),
            "month_max": round(r.month_max, 2),
            "high_limit": round(r.high_limit, 2),
            "critical_limit": round(r.critical_limit, 2),
            "max_power_to_peak": round(r.max_power_to_peak, 2),
            # The optimizer's second grid ceiling (kW): the draw that ends the
            # quarter at the shed limit, None at the quarter boundary.
            "shed_limit": round(r.shed_limit, 2),
            "projected_ceiling": (
                round(r.projected_ceiling, 2) if r.projected_ceiling is not None else None
            ),
            # For an appliance with a setpoint: where it steers the quarter
            # (the aim limit) and what it is kept on against (the High
            # limit), as the draw for the rest of the quarter. Unrounded on
            # purpose: late in a quarter a hundredth of a kW is amps.
            "aim_limit": round(r.aim_limit, 2),
            "aim_ceiling": r.aim_ceiling,
            "high_ceiling": r.high_ceiling,
            # For a person: the average power the house may still draw to
            # the quarter's end without setting a new month peak, what it
            # draws now, and how much that is too much (0 when it fits).
            "peak_ceiling": peak_ceiling,
            "power": round(power_consumed, 2),
            "reduce_by": reduce_by,
            # The meter quarter these were worked out in, and how far it runs
            # behind the clock: the controller follows the same quarter and
            # does not act on ceilings from another one.
            "quarter": reading.quarter_id,
            "quarter_offset": round(self.quarter_offset, 1),
            # The time left that the ceilings above are spread over: what
            # the controller takes off them is spread over the same.
            "seconds_left": max(DEMAND_QUARTER_SECONDS - reading.seconds_done, 1),
        }
