"""Home battery: what it should charge or discharge this cycle — pure.

A home battery is not an appliance. It can take power and give it back, it is
always there, and it keeps a reserve for the quarter-hour peak. So it is
decided here, outside the optimizer, and the optimizer is handed a budget
that already accounts for it.

The rules, in the order they are applied:

* **Below the reserve the battery comes first.** It takes the sun before any
  appliance, and in the cheap tariff period it charges from the grid up to
  the reserve, under the peak limit. Its charging then counts as house load,
  so the appliances make room for it. In the dear period it waits for the
  cheap one, unless it is down at the critical reserve (where one is set):
  it is then charged a little above that, and no further.
* **Above the reserve it follows its priority and its mode**, like an
  appliance: the sun the appliances ahead of it leave, and in ``off_peak``
  (cheap period), ``forced`` or a one-off charge also the room under the
  peak limit.
* **It discharges for the house**, above the reserve, whatever the tariff:
  never more than the house draws beyond the sun, plus the managed
  appliances that are not themselves a battery (a car charger is one). So it
  never charges a car.
* **For a peak it goes below the reserve**, down to the device's own floor,
  but only by what the house is over the limit, and only once the shell
  finds nothing left to cut (``BatteryContext.peak_need_w``).

The appliances never see the discharge: the shell adds it back to the grid
reading and to the quarter so far (``hidden_ceiling_amps``), so they are
planned, throttled and shed exactly as without a battery.

Power is signed throughout: positive charges, negative discharges.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from .const import (
    MODE_FORCED, MODE_FULL_SOLAR, MODE_OFF_PEAK, MODE_PARTIAL_SOLAR, MODE_UNMANAGED,
)

# The reserve kept for peaks (%), unless the user sets another.
DEFAULT_RESERVE_SOC = 20
# The device's own discharge floor (%), unless configured: what is left
# between it and the reserve is what a peak can draw on.
DEFAULT_FLOOR_SOC = 5
DEFAULT_FULL_SOC = 100
# Restoring the reserve from the grid starts this far (%) under it and runs
# up to it, so charging and discharging do not alternate at the boundary.
RESTORE_HYSTERESIS_SOC = 3.0
# Down at the critical reserve in the dear tariff period, it is charged from
# the grid this far (%) above it; the rest waits for the cheap period.
CRITICAL_BAND_SOC = 5.0
# Having discharged down to the reserve (or the floor), the battery
# discharges again only this far (%) above it.
RESUME_HYSTERESIS_SOC = 2.0
# A setpoint is written only when it differs this much from the one in
# force: WRITE_DEADBAND_W, or WRITE_DEADBAND_SHARE of it when that is more.
# Going to zero and a peak discharge are always written.
WRITE_DEADBAND_W = 50.0
WRITE_DEADBAND_SHARE = 0.03
# A setpoint that follows the house or charges from the grid goes up at most
# once per this many seconds; it comes down every cycle. Right after a write
# the setpoint is counted as what the battery does (see SETTLE_SECONDS); a
# meter that does not show it yet reads as more room, and raised on that it
# would go over the connection or quarter-hour limit, or feed the grid.
WRITE_UP_SECONDS = 20
# Charging on the sun it goes up every cycle: too much costs a little from
# the grid for a cycle. Just under a cycle, so a refresh between two cycles
# does not raise it a second time.
WRITE_UP_SOLAR_SECONDS = 8
# A setpoint that follows the sun or the house moves this share of the way
# to what is wanted per write, so a reading that lags the battery (its own
# meter is polled more slowly than the grid's) cannot make it swing. A step
# smaller than SMOOTH_FULL_STEP_W is taken whole.
SMOOTHING = 0.5
SMOOTH_FULL_STEP_W = 300.0
# Below this (W) a charge or discharge is not worth starting.
MIN_POWER_W = 30.0
# Seconds the battery stays at 0 W after it last charged before it may
# discharge, and the other way round. A peak discharge does not wait.
DIRECTION_SECONDS = 60
# For this long (s) after a write, and whenever the measured power is
# within FOLLOW_TOLERANCE of the setpoint, the setpoint is counted as what
# the battery does: its own meter lags, and may read the DC side, where the
# conversion losses make it read a few percent off the grid side.
SETTLE_SECONDS = 20
FOLLOW_TOLERANCE_W = 150.0
FOLLOW_TOLERANCE_SHARE = 0.15
# A small deficit is covered only once it has averaged the battery's
# minimum discharge power over this many cycles; once discharging, down to
# half of it. At a few tens of watts a battery mostly feeds its own losses.
DEFICIT_CYCLES = 6
# Charging on the sun follows the surplus averaged over this many cycles,
# not the one of a single cycle: a kettle switched on for ten seconds, or a
# cloud, does not stop it, and the start of a few tens of watts does not
# start it. It starts once that average reaches SOLAR_START_W and stops when
# it falls under half of it. Half a minute: longer goes on charging from the
# grid after a cloud, and shorter swings when the meter reads a cycle late.
SURPLUS_CYCLES = 3
SOLAR_START_W = 100.0
# A decision this soon (s) after the last sample replaces it instead of
# adding one: a refresh between two cycles (a trigger entity changed) does
# not make the average shorter.
SURPLUS_SAMPLE_SECONDS = 8
# A peak is answered once the need reaches this share of the battery's
# discharge power, not before. The need is what the house is over, spread
# over the rest of the quarter: left alone it grows as the quarter runs
# out, and many a peak (an oven heating up) is gone before it gets there.
# The other half of the battery's power is the margin for a house that
# draws still more, and for the cycles it takes the battery to answer.
# Once it answers it goes on until the need is gone.
PEAK_WAIT_SHARE = 0.5
# While it answers a peak, the discharge moves this share of the way to the
# need each cycle; the first answer is the whole need. The need is the
# meter's reading with the discharge added back, and the reading may be a
# cycle or two behind the setpoint (the meter itself, or the path its
# reading takes). Followed whole, a reading that had not dropped yet read
# as a larger need and more was ordered; then it had dropped by more than
# was added back and nothing was ordered: full power and nothing in turn,
# about once a minute, and a quarter that ended over the limit. At this
# share the swing dies out with a reading up to three cycles late.
PEAK_GAIN = 0.4
# A battery that held the quarter goes on counting as holding it for this
# many cycles in which the need reads as more than it can give. Right
# after its first answer the meter has not dropped yet, the answer is
# added back to a reading that does not hold it, and for a cycle or two
# the need reads as nearly twice what it is.
PEAK_COVER_GRACE_CYCLES = 3
# Charging from the grid takes what is free under the quarter-hour limit
# now, plus at most this much (W): the appliances after the battery need a
# minute or so to make room, and until they have, the house is over the
# limit by no more than this.
GRID_RAMP_W = 800.0
# A device keeps no watchdog, and one that restarted has forgotten its
# setpoint; the setpoint cannot always be read back either (the Anker SOLIX
# integration shows what was last written, not what the device holds). So
# the unchanged setpoint is written again on the signs that it was lost:
# * at once when the battery could be reached again after it could not;
# * every REWRITE_SECONDS while it does not do what it was told;
# * every REWRITE_FOLLOWED_SECONDS otherwise, as a backstop.
REWRITE_SECONDS = 300
REWRITE_FOLLOWED_SECONDS = 3600
# Where a sensor reads the device's own setpoint back, that is the answer
# instead: the setpoint is written again only when the device holds another
# one. Not before READBACK_SECONDS after a write (the sensor is polled), and
# every REWRITE_SECONDS after that while the device keeps another value (one
# that rounds or limits what it is given). Within READBACK_TOLERANCE_W, or
# the write deadband's share, it is the same setpoint.
READBACK_SECONDS = 60
READBACK_TOLERANCE_W = 20.0
# A battery that takes this much (W) less than it was offered, for this long
# (s), is tapering off near full: the rest is handed on to the appliances
# after it.
TAPER_MARGIN_W = 150.0
TAPER_SECONDS = 30
# Readings held this long (s) over a sensor dropout before the worst case is
# assumed (see ``readings``).
READING_HOLD_SECONDS = 60

# Why the battery does what it does: the state of its status sensor.
REASON_UNMANAGED = "unmanaged"              # EMS leaves it alone
REASON_UNAVAILABLE = "unavailable"          # no state of charge, or it cannot be commanded
REASON_HELD = "held"                        # EMS is not controlling: kept at 0 W
REASON_PEAK = "peak"                        # discharging for the quarter-hour peak
REASON_PEAK_WAIT = "peak_wait"              # over the limit, but it can still be made up later
REASON_RESTORING = "restoring"              # charging from the grid up to the reserve
REASON_RESTORING_CRITICAL = "restoring_critical"  # the same in the dear period, off the critical reserve
REASON_RESERVE_WAIT = "reserve_wait"        # under the reserve, waiting for the cheap period
REASON_CHARGING_SOLAR = "charging_solar"
REASON_CHARGING_GRID = "charging_grid"      # the mode charges it from the grid
REASON_CHARGING_ONCE = "charging_once"
REASON_DISCHARGING = "discharging"          # covering the house
REASON_FULL = "full"
REASON_AT_RESERVE = "at_reserve"            # the reserve is kept for a peak
REASON_ROOM_FOR_SUN = "room_for_sun"        # grid charge stopped: the sun is expected to fill it
REASON_IDLE = "idle"                        # nothing to take, nothing to give
REASON_SWITCH_DELAY = "switch_delay"        # waiting before changing direction
REASON_DISCHARGE_NOT_WORTH = "discharge_not_worth"  # grid power is cheaper than what is stored
REASON_CHARGE_NOT_WORTH = "charge_not_worth"        # storing costs more than it will save
REASON_KEPT_FOR_PEAK = "kept_for_peak"      # cheap period: kept for the dear one
REASON_HOUSE_OFF = "house_off"              # discharging for the house is switched off
REASON_BOOST = "boost"                      # discharging for a one-off charge that asked for it
REASON_GRID_UNKNOWN = "grid_unknown"        # no grid reading this cycle: what it was told stands
REASONS = [
    REASON_UNMANAGED, REASON_UNAVAILABLE, REASON_HELD, REASON_PEAK, REASON_PEAK_WAIT,
    REASON_RESTORING, REASON_RESTORING_CRITICAL,
    REASON_RESERVE_WAIT, REASON_CHARGING_SOLAR, REASON_CHARGING_GRID, REASON_CHARGING_ONCE,
    REASON_DISCHARGING, REASON_FULL, REASON_AT_RESERVE, REASON_ROOM_FOR_SUN, REASON_IDLE,
    REASON_SWITCH_DELAY, REASON_DISCHARGE_NOT_WORTH, REASON_CHARGE_NOT_WORTH,
    REASON_KEPT_FOR_PEAK, REASON_HOUSE_OFF, REASON_BOOST, REASON_GRID_UNKNOWN,
]

# Discharging for the house. The first three are about the cheap tariff
# period only (in the dear one the battery discharges with all of them);
# the names are from when the choice was called "discharge in the off-peak
# period", and are what is stored.
OFFPEAK_ALWAYS = "always"     # in both periods
OFFPEAK_SMART = "smart"       # cheap period: only what tomorrow's sun is expected to put back
OFFPEAK_NEVER = "never"       # only in the dear period: everything is kept for it
OFFPEAK_OFF = "off"           # in neither: the battery is there for the quarter-hour peak
OFFPEAK_CHOICES = [OFFPEAK_ALWAYS, OFFPEAK_SMART, OFFPEAK_NEVER, OFFPEAK_OFF]


def discharge_choices(dual_tariff: bool) -> list[str]:
    """The choices on offer: without a cheap period the two that are about
    it say nothing."""
    return list(OFFPEAK_CHOICES) if dual_tariff else [OFFPEAK_ALWAYS, OFFPEAK_OFF]


def discharge_choice(stored: str | None, dual_tariff: bool) -> str:
    """The choice in force: one that is not on offer runs as ``always``."""
    return stored if stored in discharge_choices(dual_tariff) else OFFPEAK_ALWAYS

# Round-trip efficiency (share) and wear per kWh discharged (currency per
# kWh; 0 leaves it out), unless configured.
DEFAULT_EFFICIENCY = 0.85
DEFAULT_CYCLE_COST = 0.0
DEFAULT_MIN_DISCHARGE_W = 100.0

# "Leave room for the sun": whether the forecast limits the grid charge.
ROOM_OFF = "off"
ROOM_ON = "on"
ROOM_CHOICES = [ROOM_OFF, ROOM_ON]


# A setpoint with a minimum under this (W) has no minimum worth the name:
# `partial_solar` is not offered for it.
PARTIAL_SOLAR_MIN_W = 200.0


# The modes that charge the battery from the grid above its reserve: the
# only ones a limit on that charge (leaving room for the sun) applies to.
GRID_CHARGE_MODES = (MODE_OFF_PEAK, MODE_FORCED)


def charges_from_grid(mode: str) -> bool:
    """Whether ``mode`` charges the battery from the grid above its reserve."""
    return mode in GRID_CHARGE_MODES


def modes_for(dual_tariff: bool, min_w: float) -> list[str]:
    """The modes on offer for a battery.

    ``off_peak`` needs a cheap tariff period. ``partial_solar`` (start on
    part of the minimum, take the rest from the grid) needs a minimum charge
    power: a battery that can charge at any power has nothing to top up.
    """
    modes = [MODE_FULL_SOLAR]
    if min_w >= PARTIAL_SOLAR_MIN_W:
        modes.insert(0, MODE_PARTIAL_SOLAR)
    if dual_tariff:
        modes.append(MODE_OFF_PEAK)
    return modes + [MODE_FORCED, MODE_UNMANAGED]


def effective_mode(mode: str, dual_tariff: bool, min_w: float) -> str:
    """The mode the battery is run in: one that is not on offer runs as
    ``full_solar``, which never charges from the grid on its own."""
    return mode if mode in modes_for(dual_tariff, min_w) else MODE_FULL_SOLAR


@dataclass
class BatteryInput:
    """A fully-resolved snapshot of the battery for one control cycle."""
    uid: str
    name: str
    mode: str
    priority: int
    # State of charge (%); None when the sensor is unavailable.
    soc: float | None
    # Measured power in each direction (W, both >= 0); None when unavailable.
    charge_w: float | None
    discharge_w: float | None
    max_charge_w: float
    max_discharge_w: float
    # The setpoint entity's own minimum and step (W).
    min_w: float = 0.0
    step_w: float = 1.0
    # False when the setpoint cannot be written this cycle.
    available: bool = True
    reserve_soc: float = DEFAULT_RESERVE_SOC
    floor_soc: float = DEFAULT_FLOOR_SOC
    full_soc: float = DEFAULT_FULL_SOC
    # The state of charge (%) at which it is charged from the grid in the
    # dear tariff period too (see ``critical_soc``). 0: never.
    critical_reserve_soc: float = 0.0
    # Averaged surplus (W) from which `partial_solar` starts.
    partial_min_excess_w: float = 0.0
    # "Leave room for the sun": the state of charge (%) up to which the mode
    # may charge from the grid. None: no limit.
    grid_soc_limit: float | None = None
    # A one-off charge is running: charged from the grid like `forced`.
    charge_once: bool = False
    # Round-trip efficiency (0-1) and wear per kWh discharged: what a stored
    # kWh costs, weighed against the prices in the context.
    efficiency: float = 1.0
    cycle_cost: float = 0.0
    # A deficit under this (W, averaged) is not discharged for. 0: no limit.
    min_discharge_w: float = 0.0
    # The state of charge (%) down to which it discharges for the house in
    # the cheap tariff period. None: as in the dear one, to the reserve.
    offpeak_floor_soc: float | None = None
    # The state of charge (%) down to which a boost may take it; never
    # under the reserve.
    boost_floor_soc: float | None = None
    # False: it does not discharge for the house, in either tariff period. A
    # quarter-hour peak is still answered, and a boost still runs.
    house_discharge: bool = True
    # The setpoint the device itself holds (W, signed as ``power_w``), where
    # a sensor reads it back. None: not read back, or not readable now.
    setpoint_w: float | None = None


@dataclass
class BatteryContext:
    """What the battery is decided on: the house around it, this cycle."""
    # Gross surplus (W, signed): the sun less the house, with the managed
    # appliances and the battery itself taken out. Negative: the house draws
    # more than the sun gives.
    surplus_w: float
    # What the managed appliances ahead of the battery in priority draw (W).
    ahead_w: float = 0.0
    # What the managed appliances after it draw (W).
    after_w: float = 0.0
    # What the managed appliances the battery may feed draw (W): those that
    # are not themselves a battery.
    feedable_w: float = 0.0
    # Grid import (W) the quarter-hour limits allow, for the whole house,
    # on the grid as it is without the battery. None: no demand feature.
    ceiling_w: float | None = None
    # The cheap tariff period is on. Always False on a single tariff.
    off_peak: bool = False
    dual_tariff: bool = False
    # How far (W) the house is over what the quarter still allows, once
    # nothing managed is left to cut. 0: no peak to answer.
    peak_need_w: float = 0.0
    # The meter as it reads, with what the battery itself charges, is over
    # what the quarter still allows: the charge stops. Not a peak to answer
    # by itself: the house alone may well fit (see ``peak_need_w``).
    meter_over: bool = False
    # The meter is over what the quarter still allows while a managed
    # appliance draws: ``peak_need_w`` and ``meter_over`` are then both
    # nothing (the appliances are cut first), but it is no moment to START
    # charging. The battery came on with a grid charge in a quarter the
    # car was being shed for. A charge that runs goes on: the appliances
    # are making room for it, which takes them a minute.
    quarter_over: bool = False
    # Set when EMS is not controlling (switched off, shutting down, the grid
    # measurement lost): the battery is kept at 0 W.
    hold: bool = False
    # False for a cycle without a grid reading (the meter dropped out): the
    # surplus is then an estimate that knows nothing of the house, and is
    # not acted on. Until the reading is lost for good (``hold``), what the
    # battery was last told stands.
    grid_known: bool = True
    # Prices per kWh, for weighing a stored kWh (see ``_worth``): what
    # import costs now, the dearest import price of the contract, and what
    # export pays now. None: nothing is weighed.
    cost_now: float | None = None
    cost_best: float | None = None
    gain_now: float | None = None
    # What the appliances draw (W) whose one-off charge asked for the
    # battery (a boost). Kept apart from ``feedable_w``: it is only
    # discharged for while the boost may run.
    boost_w: float = 0.0


@dataclass
class BatteryState:
    """Mutable runtime state of the battery, kept between cycles."""
    # The setpoint in force (W, signed); None when none was written yet.
    power_w: float | None = None
    written_at: datetime | None = None
    # The direction it last charged (+1) or discharged (-1) in, and the last
    # cycle it did (see DIRECTION_SECONDS).
    last_sign: int = 0
    active_at: datetime | None = None
    # The reserve is being restored from the grid (see RESTORE_HYSTERESIS_SOC).
    restoring: bool = False
    # Down at the critical reserve: charged off it in the dear period too.
    critical: bool = False
    # Discharged down to the reserve: no discharge until it is well above.
    at_reserve: bool = False
    # Discharged down to the floor for a peak: the same, for the floor.
    at_floor: bool = False
    # What it discharged in the meter's current quarter (watt-seconds): what
    # the appliances must not see (see ``hidden_ceiling_amps``).
    quarter: int | None = None
    discharged_ws: float = 0.0
    # The last real readings, held over a sensor dropout.
    seen_at: datetime | None = None
    seen_charge_w: float = 0.0
    seen_discharge_w: float = 0.0
    # Since when it has taken less than it was offered (see TAPER_SECONDS).
    under_since: datetime | None = None
    # In the cheap period, discharged down to what is kept for the dear one.
    at_keep: bool = False
    # The last deficits (W), for the minimum discharge power.
    deficits: deque = field(default_factory=lambda: deque(maxlen=DEFICIT_CYCLES))
    # The last surpluses (W) it could charge on, for charging on the sun.
    surpluses: deque = field(default_factory=lambda: deque(maxlen=SURPLUS_CYCLES))
    surplus_at: datetime | None = None
    # It could not be read or written: once it can again, the setpoint is
    # written again (see REWRITE_SECONDS).
    away: bool = False
    # How often in a row the setpoint was written again because the device
    # read back another one (see READBACK_SECONDS).
    readback_writes: int = 0
    # Answering a peak: it goes on until the need is gone (see PEAK_WAIT_SHARE).
    peaking: bool = False
    # What the energy above the reserve was bought for, on average (per kWh
    # going in): the export given up for the sun, the import price for what
    # came from the grid (see ``note_charge``). None: nothing is known of
    # it, and it counts as sun.
    stored_price: float | None = None

    def to_dict(self) -> dict:
        return {
            "restoring": self.restoring,
            "critical": self.critical,
            "at_reserve": self.at_reserve,
            "at_floor": self.at_floor,
            "quarter": self.quarter,
            "discharged_ws": round(self.discharged_ws, 1),
            "stored_price": None if self.stored_price is None else round(self.stored_price, 3),
        }

    @classmethod
    def from_dict(cls, raw: dict | None) -> "BatteryState":
        raw = raw if isinstance(raw, dict) else {}
        state = cls(
            restoring=bool(raw.get("restoring")),
            critical=bool(raw.get("critical")),
            at_reserve=bool(raw.get("at_reserve")),
            at_floor=bool(raw.get("at_floor")),
        )
        try:
            if raw.get("quarter") is not None:
                state.quarter = int(raw["quarter"])
                state.discharged_ws = max(0.0, float(raw.get("discharged_ws") or 0.0))
        except (TypeError, ValueError):
            state.quarter, state.discharged_ws = None, 0.0
        try:
            price = raw.get("stored_price")
            if price is not None and float(price) >= 0:
                state.stored_price = float(price)
        except (TypeError, ValueError):
            state.stored_price = None
        return state


@dataclass
class BatteryDecision:
    """What was decided for the battery this cycle, and why."""
    uid: str
    reason: str
    mode: str
    # The setpoint in force after this cycle (W, signed); None when EMS does
    # not command the battery.
    power_w: float | None = None
    # True when ``power_w`` has to be written to the device.
    write: bool = False
    # Charging power (W) the appliances after the battery must leave alone.
    claim_w: float = 0.0
    # The claim comes before every appliance, whatever the priority.
    first: bool = False
    # What EMS would set, while the battery is `unmanaged` (W, signed).
    would_w: float | None = None
    would_reason: str | None = None


def _follows(state: BatteryState, net_w: float, now: datetime) -> bool:
    """Whether the battery is taken to do what it was last told."""
    power = state.power_w
    if power is None:
        return False
    if state.written_at is not None and now - state.written_at < timedelta(seconds=SETTLE_SECONDS):
        return True
    return abs(net_w - power) <= max(FOLLOW_TOLERANCE_W, FOLLOW_TOLERANCE_SHARE * abs(power))


def readings(batt: BatteryInput, state: BatteryState, now: datetime) -> tuple[float, float]:
    """The battery's charge and discharge power (W) to count with.

    Where the battery does what it was told, the setpoint: right after a
    write its own meter still shows the old power (it is read less often
    than the grid's), and a meter on the DC side reads a few percent off
    what the battery takes from the grid. Taken at its word the error would
    feed back into the next setpoint and make it swing or drift. Where it
    clearly does something else (tapering off near full, another mode), the
    measured power.

    Over a short dropout of the readings the last ones are held. Past that
    the worst case for the appliances is assumed: no charging (so what it
    takes counts as house load), and a discharge as large as the last one
    seen or commanded (so none of it is taken for surplus).
    """
    if batt.charge_w is not None and batt.discharge_w is not None:
        state.seen_at = now
        state.seen_charge_w = max(0.0, batt.charge_w)
        state.seen_discharge_w = max(0.0, batt.discharge_w)
        if batt.mode != MODE_UNMANAGED and _follows(
            state, state.seen_charge_w - state.seen_discharge_w, now
        ):
            return max(0.0, state.power_w), max(0.0, -state.power_w)
        return state.seen_charge_w, state.seen_discharge_w
    if state.seen_at is not None and (
        now - state.seen_at <= timedelta(seconds=READING_HOLD_SECONDS)
    ):
        return state.seen_charge_w, state.seen_discharge_w
    commanded = max(0.0, -(state.power_w or 0.0))
    return 0.0, max(state.seen_discharge_w, commanded)


def note_discharge(state: BatteryState, quarter: int, discharge_w: float, seconds: float) -> None:
    """Add this cycle's discharge to what the meter's quarter was spared."""
    if state.quarter != quarter:
        state.quarter = quarter
        state.discharged_ws = 0.0
    state.discharged_ws += max(0.0, discharge_w) * seconds


def hidden_ceiling_amps(
    state: BatteryState, quarter: int, seconds_left: float, voltage: float
) -> float:
    """How much (A) lower a rest-of-quarter ceiling is without the battery.

    A ceiling is the average draw from now to the quarter's end that ends it
    at a limit. What the battery discharged this quarter is energy the meter
    did not count; spread over the time left, it is the room the appliances
    would not have had.
    """
    if state.quarter != quarter or voltage <= 0 or state.discharged_ws <= 0:
        return 0.0
    return state.discharged_ws / max(seconds_left, 1.0) / voltage


def peak_need_w(import_w: float, discharge_w: float, allowed_w: float | None,
                charge_w: float = 0.0) -> float:
    """How far (W) the house is over what the quarter still allows.

    ``import_w`` is the meter's reading; the discharge is added back, so the
    figure does not fall as the battery answers it. ``charge_w`` is what a
    battery EMS drives is charging: that is on the meter too, but it is not
    the house, and stopping it is all it takes. Left in, a house that fits
    under the limit reads as over it by the charge, and the battery would
    discharge its reserve for a peak that is not there.
    """
    if allowed_w is None:
        return 0.0
    return max(
        0.0, max(0.0, import_w - max(0.0, charge_w)) + max(0.0, discharge_w) - allowed_w
    )


def covers_peak(power_w: float | None, need_w: float, step_w: float = 1.0,
                within_w: float | None = None) -> bool:
    """Whether a discharge answers all of the peak need.

    Only then is the battery holding the quarter under the High limit, and
    may it hold back the High/Critical announcement as an appliance being
    cut does. A battery at its maximum (or its floor) with the house still
    over keeps discharging for the peak every cycle; were that to count,
    the announcement would wait for the whole quarter while the peak is set
    regardless. The discharge is rounded down to the setpoint's step, so
    one step short still counts as covering.

    ``within_w`` is what the battery can give while it answers a peak: a
    need within that is covered although the discharge is still on its way
    to it (see PEAK_GAIN).
    """
    if power_w is None or need_w <= 0:
        return False
    if within_w is not None and power_w < 0 and need_w <= within_w:
        return True
    return -power_w >= need_w - max(step_w, 1.0)


@dataclass(frozen=True)
class PeakHold:
    """Whether the battery holds the quarter this cycle (see :func:`peak_hold`)."""
    holds: bool
    # Cycles in a row the need read as more than the battery gives after it
    # held the quarter; None when it did not hold it.
    uncovered_cycles: int | None
    # What it can still give on top (W): load EMS can still take off the
    # meter, as an appliance it can cut. 0 when it does not hold it.
    spare_w: float = 0.0
    # It discharges for a need (helping), and that answers all of it.
    helping: bool = False
    covers: bool = False


def peak_hold(batt: BatteryInput, decision: BatteryDecision, need_w: float,
              uncovered_cycles: int | None) -> PeakHold:
    """Whether the battery holds the quarter under the High limit.

    Holding the quarter for the peak holds back its announcement, as an
    appliance being cut does, and counts as load EMS can still take off
    for the High and Critical flags themselves. A battery that cannot cover
    the whole need is not holding it, and the warning must go out. Above
    the reserve it covers the house, and a peak with it, under its ordinary
    `discharging`: that helps as much, and needs no hold (the meter is then
    under the limit, so nothing is announced).

    Waiting is holding it too: the battery has the power to make it up
    later, which is why it waits. And for PEAK_COVER_GRACE_CYCLES after it
    held the quarter, a need read on a meter that has yet to show its
    answer says nothing against that. ``uncovered_cycles`` is the count the
    previous cycle returned.
    """
    helping = need_w > 0 and (decision.power_w or 0.0) < 0
    covers = helping and covers_peak(
        decision.power_w, need_w, batt.step_w,
        batt.max_discharge_w if decision.reason == REASON_PEAK else None,
    )
    holds = (covers and decision.reason == REASON_PEAK) or (
        decision.reason == REASON_PEAK_WAIT
    )
    if holds:
        uncovered_cycles = 0
    elif (
        helping and decision.reason == REASON_PEAK
        and uncovered_cycles is not None
        and uncovered_cycles < PEAK_COVER_GRACE_CYCLES
    ):
        uncovered_cycles += 1
        holds = True
    else:
        uncovered_cycles = None
    spare_w = (
        max(0.0, batt.max_discharge_w + min(decision.power_w or 0.0, 0.0)) if holds else 0.0
    )
    return PeakHold(holds, uncovered_cycles, spare_w, helping, covers)


# The reasons the battery charges for: a charge EMS can stop when the house
# goes over what the quarter allows (load it can still take off the meter).
CHARGING_REASONS = (
    REASON_CHARGING_SOLAR, REASON_CHARGING_GRID, REASON_CHARGING_ONCE, REASON_RESTORING,
    REASON_RESTORING_CRITICAL,
)


def is_charging(decision: BatteryDecision) -> bool:
    """Whether the battery is charging this cycle by EMS's own decision."""
    return (decision.power_w or 0.0) > 0 and decision.reason in CHARGING_REASONS


def grid_soc_limit(full_soc: float, reserve_soc: float, capacity_kwh: float | None,
                   expected_kwh: float | None) -> float | None:
    """State of charge (%) up to which the mode may charge from the grid when
    room is left for the sun: full, less what the sun is expected to add,
    never under the reserve. None without a capacity or an estimate."""
    if not capacity_kwh or capacity_kwh <= 0 or expected_kwh is None:
        return None
    return max(reserve_soc, min(full_soc, full_soc - expected_kwh / capacity_kwh * 100.0))


def _quantise(value: float, step: float) -> float:
    """``value`` (>= 0) rounded down to the setpoint entity's step."""
    if step <= 0:
        return value
    return int(value / step + 1e-9) * step


def _sign(value: float | None) -> int:
    return 0 if not value else (1 if value > 0 else -1)


# Reasons whose setpoint is not smoothed: they are not following the sun or
# the house, but stop or answer something that cannot wait.
_IMMEDIATE = {
    REASON_HELD, REASON_PEAK, REASON_PEAK_WAIT, REASON_FULL, REASON_AT_RESERVE,
    REASON_ROOM_FOR_SUN,
    REASON_RESERVE_WAIT, REASON_SWITCH_DELAY, REASON_DISCHARGE_NOT_WORTH,
    REASON_CHARGE_NOT_WORTH, REASON_KEPT_FOR_PEAK, REASON_HOUSE_OFF,
}


def _smooth(batt: BatteryInput, state: BatteryState, target: float, reason: str) -> float:
    """Move a following setpoint part of the way (see SMOOTHING)."""
    previous = state.power_w
    if reason in _IMMEDIATE or previous is None:
        return target
    delta = target - previous
    if abs(delta) <= SMOOTH_FULL_STEP_W:
        return target
    value = previous + SMOOTHING * delta
    if (previous and _sign(value) != _sign(previous)) or abs(value) < MIN_POWER_W:
        # Past zero: stop first.
        return 0.0
    return _sign(value) * _quantise(abs(value), batt.step_w)


def note_charge(
    batt: BatteryInput, state: BatteryState, ctx: BatteryContext, charge_w: float,
    seconds: float, capacity_kwh: float | None,
) -> None:
    """Keep the average price of what is stored above the reserve.

    What the battery charges this cycle is bought at a price: the sun at
    what exporting it pays now, and what the sun does not cover at what
    importing costs now. The sun's part is the surplus the battery is
    entitled to, after the appliances ahead of it. That price is mixed into
    the average, weighted by the energy: what is above the reserve already,
    and what this cycle adds.

    Only above the reserve: the reserve is restored from the grid and kept
    for the quarter-hour peak, which is never weighed. Down at the reserve
    there is nothing left of what was bought, and the average starts again.
    Discharging takes energy out at the average and leaves it as it is.

    Without prices, a capacity or a state of charge nothing is kept.
    """
    if (
        ctx.cost_now is None or ctx.gain_now is None or batt.soc is None
        or not capacity_kwh or capacity_kwh <= 0
    ):
        return
    held_kwh = (batt.soc - batt.reserve_soc) / 100.0 * capacity_kwh
    if held_kwh <= 0:
        state.stored_price = None
        return
    if charge_w <= 0 or seconds <= 0 or not ctx.grid_known:
        return
    ahead_w = 0.0 if batt.mode == MODE_UNMANAGED else ctx.ahead_w
    sun_w = min(charge_w, max(0.0, ctx.surplus_w - ahead_w))
    price = (sun_w * ctx.gain_now + (charge_w - sun_w) * ctx.cost_now) / charge_w
    added_kwh = charge_w * seconds / 3_600_000.0
    before = state.stored_price if state.stored_price is not None else ctx.gain_now
    state.stored_price = (before * held_kwh + price * added_kwh) / (held_kwh + added_kwh)


def _cost_out(batt: BatteryInput, price_in: float) -> float:
    """What a kWh out costs that was bought for ``price_in`` going in:
    through the round-trip losses, plus the wear."""
    efficiency = batt.efficiency if 0 < batt.efficiency <= 1 else 1.0
    return price_in / efficiency + batt.cycle_cost


def stored_cost(
    batt: BatteryInput, ctx: BatteryContext, state: BatteryState | None = None
) -> float | None:
    """What a kWh out of the battery costs: what it was bought for (see
    ``note_charge``), through the round-trip losses, plus the wear. Where
    nothing is known of what is stored it counts as sun: the export income
    given up now. None without prices."""
    if ctx.cost_now is None or ctx.gain_now is None:
        return None
    price = ctx.gain_now
    if state is not None and state.stored_price is not None:
        price = state.stored_price
    return _cost_out(batt, price)


def _worth(batt: BatteryInput, ctx: BatteryContext,
           state: BatteryState | None = None) -> tuple[bool, bool, bool]:
    """Whether discharging, charging on the sun and charging from the grid
    in the cheap period pay, on the prices of this cycle.

    * Discharging: importing now costs at least what the stored kWh did,
      whatever it was bought from (``stored_cost``). In the dear period of
      a dual tariff it pays whatever it was bought for: that is spent, and
      there is no dearer moment to keep it for. Held back it would stay in
      a full battery, with no room for the sun to bring the average down.
      Only the wear still counts: that is paid when it comes out.
    * The sun: a kWh of it stored (the export given up now, through the
      losses, plus the wear) costs less than importing one at the dearest
      price. That is about the next kWh, not about what is stored already.
    * The grid: buying it now, through the losses and with the wear, is
      cheaper than buying at the dearest price later.

    Without prices everything pays.
    """
    cost = stored_cost(batt, ctx, state)
    if cost is None:
        return True, True, True
    efficiency = batt.efficiency if 0 < batt.efficiency <= 1 else 1.0
    best = ctx.cost_best if ctx.cost_best is not None else ctx.cost_now
    dearest = (
        ctx.dual_tariff and not ctx.off_peak
        and ctx.cost_now >= best and ctx.cost_now > batt.cycle_cost
    )
    return (
        ctx.cost_now >= cost or dearest,
        # The wear is per kWh that comes out, as in ``stored_cost``: taken
        # per kWh that goes in it weighed (1 - efficiency) too much.
        _cost_out(batt, ctx.gain_now) < best,
        ctx.cost_now / efficiency + batt.cycle_cost < best,
    )


def critical_soc(batt: BatteryInput) -> float:
    """The critical reserve (%) in force; 0 when none is set.

    Never nearer to the reserve than where restoring starts: closer, the
    dear period would restore the reserve as the cheap one does.
    """
    if batt.critical_reserve_soc <= 0:
        return 0.0
    return max(0.0, min(batt.critical_reserve_soc, batt.reserve_soc - RESTORE_HYSTERESIS_SOC))


def _wanted(batt: BatteryInput, state: BatteryState, ctx: BatteryContext,
            now: datetime) -> tuple[float, str, bool]:
    """The power the rules ask for (signed W), why, and whether it comes first."""
    soc = batt.soc
    below = soc < batt.reserve_soc
    if soc >= batt.reserve_soc:
        state.restoring = False
    elif soc < batt.reserve_soc - RESTORE_HYSTERESIS_SOC or soc <= batt.floor_soc:
        state.restoring = True
    critical = critical_soc(batt)
    if critical <= 0 or soc >= min(critical + CRITICAL_BAND_SOC, batt.reserve_soc):
        state.critical = False
    elif soc <= critical:
        state.critical = True
    if soc <= batt.reserve_soc:
        state.at_reserve = True
    elif soc >= batt.reserve_soc + RESUME_HYSTERESIS_SOC:
        state.at_reserve = False
    if soc <= batt.floor_soc:
        state.at_floor = True
    elif soc >= batt.floor_soc + RESUME_HYSTERESIS_SOC:
        state.at_floor = False

    if batt.offpeak_floor_soc is not None:
        if soc <= batt.offpeak_floor_soc:
            state.at_keep = True
        elif soc >= batt.offpeak_floor_soc + RESUME_HYSTERESIS_SOC:
            state.at_keep = False
    else:
        state.at_keep = False

    # What the house draws beyond the sun, with the appliances the battery
    # may feed: the most it ever discharges.
    deficit = max(0.0, ctx.feedable_w - ctx.surplus_w)
    state.deficits.append(deficit)
    mode = batt.mode
    worth_discharge, worth_solar, worth_grid = _worth(batt, ctx, state)
    # The cheap-period charge of `off_peak` is the one charge that is a
    # calculation; `forced` and a one-off charge are asked for as they are.
    unworthy_grid = (
        mode == MODE_OFF_PEAK and ctx.off_peak and not batt.charge_once and not worth_grid
    )
    entitled = not unworthy_grid and (
        batt.charge_once or mode == MODE_FORCED or (mode == MODE_OFF_PEAK and ctx.off_peak)
    )
    boost = ctx.boost_w > 0 and soc > max(
        batt.reserve_soc, batt.boost_floor_soc if batt.boost_floor_soc is not None else 0.0
    )
    dear = ctx.dual_tariff and not ctx.off_peak
    restore_now = state.critical if dear else state.restoring
    can_charge = soc < batt.full_soc
    limit = batt.full_soc if batt.grid_soc_limit is None else min(batt.full_soc, batt.grid_soc_limit)
    # A one-off charge is asked for on purpose: it charges past the room
    # left for the sun.
    grid_charge = can_charge and (
        restore_now or (entitled and (batt.charge_once or soc < limit))
    )

    # ---- a peak: the reserve is there for it --------------------------------
    peak, peak_waits = 0.0, False
    if ctx.peak_need_w <= 0:
        state.peaking = False
    elif not state.at_floor:
        if state.peaking or ctx.peak_need_w >= PEAK_WAIT_SHARE * batt.max_discharge_w:
            answering = state.peaking and (state.power_w or 0.0) < 0
            state.peaking = True
            peak = min(ctx.peak_need_w, deficit, batt.max_discharge_w)
            if answering:
                before = -state.power_w
                peak = before + PEAK_GAIN * (peak - before)
        else:
            # It can still be made up later, if it is still there then.
            peak_waits = True

    # ---- charging -----------------------------------------------------------
    solar_room = ctx.surplus_w - (0.0 if below else ctx.ahead_w)
    if state.surpluses and state.surplus_at is not None and (
        now - state.surplus_at < timedelta(seconds=SURPLUS_SAMPLE_SECONDS)
    ):
        state.surpluses[-1] = solar_room
    else:
        state.surpluses.append(solar_room)
        state.surplus_at = now
    charge = 0.0
    # Not while the house is over the limit, alone or with what the battery
    # charges: charging would add to the peak.
    starting_over = ctx.quarter_over and (state.power_w or 0.0) <= 0
    if can_charge and ctx.peak_need_w <= 0 and not ctx.meter_over and not starting_over:
        if grid_charge:
            if ctx.ceiling_w is None:
                charge = batt.max_charge_w
            else:
                # Its room under the limit, but no more than is free right
                # now plus a step: the appliances it comes before are cut on
                # a plan that takes a minute or so (see GRID_RAMP_W).
                free_now = ctx.surplus_w + ctx.ceiling_w - ctx.ahead_w - ctx.after_w
                charge = min(solar_room + ctx.ceiling_w, max(free_now, 0.0) + GRID_RAMP_W)
        elif not worth_solar and not below:
            # Exporting it pays more than storing it will save.
            charge = 0.0
        else:
            # On the average (see SURPLUS_CYCLES): started at
            # SOLAR_START_W, kept down to half of it.
            room = sum(state.surpluses) / len(state.surpluses)
            charging = (state.power_w or 0.0) > 0
            if room >= (SOLAR_START_W / 2 if charging else SOLAR_START_W):
                charge = room
            if mode == MODE_PARTIAL_SOLAR and batt.min_w > 0 and (
                room >= max(batt.partial_min_excess_w, MIN_POWER_W)
            ):
                # Start on part of the minimum; the rest comes from the grid.
                charge = max(charge, batt.min_w)
        charge = _quantise(min(max(charge, 0.0), batt.max_charge_w), batt.step_w)
        if charge < max(batt.min_w, MIN_POWER_W):
            charge = 0.0
    if charge > 0:
        if restore_now:
            return charge, REASON_RESTORING_CRITICAL if dear else REASON_RESTORING, True
        if grid_charge:
            reason = REASON_CHARGING_ONCE if batt.charge_once else REASON_CHARGING_GRID
            return charge, reason, below
        return charge, REASON_CHARGING_SOLAR, below

    # ---- discharging --------------------------------------------------------
    # Not while the mode is charging it from the grid: what it gave the house
    # now it would buy back a moment later.
    house, held_back = 0.0, None
    if boost:
        # Asked for by hand: no weighing, and the car's draw is covered too.
        house = min(deficit + ctx.boost_w, batt.max_discharge_w)
    elif not state.at_reserve and not entitled and not restore_now and deficit >= MIN_POWER_W:
        if not batt.house_discharge:
            held_back = REASON_HOUSE_OFF
        elif not worth_discharge:
            held_back = REASON_DISCHARGE_NOT_WORTH
        elif ctx.off_peak and state.at_keep:
            held_back = REASON_KEPT_FOR_PEAK
        elif batt.min_discharge_w > 0 and (
            sum(state.deficits) / len(state.deficits)
            < batt.min_discharge_w * (0.5 if (state.power_w or 0.0) < 0 else 1.0)
        ):
            # Too small to be worth running for.
            held_back = REASON_IDLE
        else:
            house = min(deficit, batt.max_discharge_w)
    discharge = _quantise(max(peak, house), batt.step_w)
    if discharge >= MIN_POWER_W:
        if peak >= house:
            return -discharge, REASON_PEAK, False
        return -discharge, (REASON_BOOST if boost else REASON_DISCHARGING), False

    # ---- nothing to do: say why ---------------------------------------------
    if peak_waits:
        return 0.0, REASON_PEAK_WAIT, below
    if held_back not in (None, REASON_IDLE):
        # The house draws and the battery holds back: that is the news,
        # also when it is full.
        return 0.0, held_back, below
    if not can_charge:
        return 0.0, REASON_FULL, False
    if entitled and not batt.charge_once and soc >= limit:
        return 0.0, REASON_ROOM_FOR_SUN, False
    if state.restoring and not restore_now:
        return 0.0, REASON_RESERVE_WAIT, True
    if held_back is not None:
        return 0.0, held_back, below
    if state.at_reserve and deficit >= MIN_POWER_W:
        return 0.0, REASON_AT_RESERVE, below
    if (unworthy_grid or (not worth_solar and not below)) and solar_room >= MIN_POWER_W:
        return 0.0, REASON_CHARGE_NOT_WORTH, below
    if unworthy_grid:
        return 0.0, REASON_CHARGE_NOT_WORTH, below
    return 0.0, REASON_IDLE, below


def _gate(batt: BatteryInput, state: BatteryState, target: float, reason: str,
          now: datetime) -> tuple[float, bool, str]:
    """The setpoint in force after the write rules, and whether to write it."""
    # Too soon to turn round: it stays at 0 W until it has not charged (or
    # discharged) for DIRECTION_SECONDS. Counted from the last cycle it did,
    # not from the last write, so a passing cloud cannot flip it back and
    # forth.
    sign = _sign(target)
    if sign and state.last_sign and sign != state.last_sign and reason != REASON_PEAK and (
        state.active_at is not None
        and now - state.active_at < timedelta(seconds=DIRECTION_SECONDS)
    ):
        target, reason = 0.0, REASON_SWITCH_DELAY
    else:
        target = _smooth(batt, state, target, reason)
    previous = state.power_w
    if previous is None:
        return target, True, reason
    if target == previous:
        if state.written_at is None:
            return target, True, reason
        if batt.setpoint_w is not None:
            # The device says what it holds: that settles it.
            if abs(batt.setpoint_w - previous) <= max(
                READBACK_TOLERANCE_W, WRITE_DEADBAND_SHARE * abs(previous), batt.step_w / 2
            ):
                state.readback_writes = 0
                return target, False, reason
            every = REWRITE_SECONDS if state.readback_writes else READBACK_SECONDS
            due = now - state.written_at >= timedelta(seconds=every)
            if due:
                state.readback_writes += 1
            return target, due, reason
        followed = (
            batt.charge_w is not None and batt.discharge_w is not None
            and _follows(state, batt.charge_w - batt.discharge_w, now)
        )
        every = REWRITE_FOLLOWED_SECONDS if followed else REWRITE_SECONDS
        return target, now - state.written_at >= timedelta(seconds=every), reason
    urgent = (
        target == 0.0 or previous == 0.0 or _sign(target) != _sign(previous)
        or reason in (REASON_PEAK, REASON_HELD)
    )
    if not urgent:
        if abs(target - previous) < max(WRITE_DEADBAND_W, WRITE_DEADBAND_SHARE * abs(previous)):
            return previous, False, reason
        # Up at most once per WRITE_UP_SECONDS (on the sun: every cycle);
        # down at once.
        wait = WRITE_UP_SOLAR_SECONDS if reason == REASON_CHARGING_SOLAR else WRITE_UP_SECONDS
        if abs(target) > abs(previous) and state.written_at is not None and (
            now - state.written_at < timedelta(seconds=wait)
        ):
            return previous, False, reason
    return target, True, reason


def decide(batt: BatteryInput, state: BatteryState, ctx: BatteryContext,
           now: datetime) -> BatteryDecision:
    """Decide the battery's power for this cycle. Mutates ``state``.

    Call :func:`readings` first, with the same ``state``: the claim handed to
    the appliances rests on what the battery was last seen to take.
    """
    if batt.mode == MODE_UNMANAGED:
        # Left alone: what it takes counts as house load, and nothing is
        # written. What EMS would do is still worked out, on a copy, so the
        # status can show it before the battery is handed over.
        decision = BatteryDecision(
            batt.uid, REASON_UNMANAGED, batt.mode,
            claim_w=state.seen_charge_w if state.seen_at is not None else 0.0,
            first=True,
        )
        if batt.soc is not None:
            shadow = decide(
                replace(batt, mode=MODE_FULL_SOLAR),
                replace(
                    state,
                    deficits=deque(state.deficits, maxlen=DEFICIT_CYCLES),
                    surpluses=deque(state.surpluses, maxlen=SURPLUS_CYCLES),
                ),
                ctx, now,
            )
            decision.would_w, decision.would_reason = shadow.power_w, shadow.reason
        return decision

    if ctx.hold:
        target, reason, first = 0.0, REASON_HELD, False
    elif not ctx.grid_known:
        return BatteryDecision(
            batt.uid, REASON_GRID_UNKNOWN, batt.mode, power_w=state.power_w,
            claim_w=max(0.0, state.power_w or 0.0), first=True,
        )
    elif batt.soc is None:
        # Nothing is known about it: what it was last told stands.
        state.away = True
        return BatteryDecision(
            batt.uid, REASON_UNAVAILABLE, batt.mode, power_w=state.power_w,
            claim_w=max(0.0, state.power_w or 0.0), first=True,
        )
    elif batt.charge_w is None or batt.discharge_w is None:
        # What it does cannot be read: a new setpoint would rest on a guess,
        # and the next one on the error of that. What it was told stands.
        state.away = True
        return BatteryDecision(
            batt.uid, REASON_UNAVAILABLE, batt.mode, power_w=state.power_w,
            claim_w=max(0.0, state.power_w or 0.0), first=True,
        )
    else:
        target, reason, first = _wanted(batt, state, ctx, now)

    if not batt.available:
        # It cannot be written: what was last written stands.
        state.away = True
        return BatteryDecision(
            batt.uid, REASON_UNAVAILABLE, batt.mode, power_w=state.power_w,
            claim_w=max(0.0, state.power_w or 0.0), first=True,
        )
    if state.away:
        # Back after it could not be reached: it may have restarted.
        state.away = False
        state.written_at = None
    power, write, reason = _gate(batt, state, target, reason, now)
    if write:
        state.power_w = power
        state.written_at = now
    if power:
        state.last_sign = _sign(power)
        state.active_at = now

    claim = max(0.0, power)
    if claim > 0 and state.seen_at is not None and state.seen_charge_w < claim - TAPER_MARGIN_W:
        if state.under_since is None:
            state.under_since = now
        if now - state.under_since >= timedelta(seconds=TAPER_SECONDS):
            # It takes less than it was offered (nearly full): hand the rest on.
            claim = state.seen_charge_w + TAPER_MARGIN_W
    else:
        state.under_since = None
    return BatteryDecision(
        batt.uid, reason, batt.mode, power_w=power, write=write, claim_w=claim, first=first,
    )
