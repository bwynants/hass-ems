"""A house whose meter is late and whose two loops are out of step.

The other tests move the clock a control cycle at a time and let every
sensor follow at once. A real house does neither: the demand side runs
some seconds after the controller, and the meter shows what happened a
cycle or two ago. The faults that cost money were all in that gap.

``House`` moves the clock a second at a time. It keeps the truth (what the
house and the plug really draw, and the quarter average that makes) and
shows the sensors that truth ``lag`` seconds late. ``phase`` is how many
seconds after the controller the demand side runs.

With ``battery`` (the battery's settings) the house has a home battery as
well. It does what its setpoint says from the next second on; its own
power sensors are as late as the meter.

``check`` holds the rules that must be true whatever the timing.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .conftest import GRID, PLUG, PLUG_POWER, make_entry, set_power, set_sources, setup
from .test_battery import POWER as BATTERY_SETPOINT
from .test_battery import BatteryCalls, set_battery
from .test_battery import make_entry as make_battery_entry

AVERAGE = "sensor.quarter_average"
POWER = "sensor.power_now"
MONTH_MAX = "sensor.month_max"

QUARTER = 900
SECOND = timedelta(seconds=1)

# Every phase of the demand side against the controller that differs in
# kind (with it, just after, halfway, just before), and a meter that is
# on time, one cycle late and two cycles late.
PHASES = (0, 1, 4, 7, 9)
LAGS = (0, 10, 20)


@dataclass
class Sample:
    """What was true in one second, and what EMS made of it."""

    at: datetime
    seconds_done: int
    house_kw: float
    plug_on: bool
    power_kw: float            # what the meter really measured
    average_kw: float          # the quarter's running average, really
    discharged_kws: float      # what the battery gave this quarter, really
    battery_kw: float          # what it took (+) or gave (-) in this second
    high: bool
    critical: bool
    control_ran: bool = False
    demand_ran: bool = False
    demand_first: bool = False     # both ran, the demand side before the controller
    ceilings: dict | None = None   # what the controller judged on, if it ran


@dataclass
class House:
    hass: object
    freezer: object
    calls: object
    phase: int = 0
    lag: int = 0
    month_max: float = 3.67
    high_safety: float = 0.3
    critical_safety: float = 0.2
    plug_kw: float = 1.38
    mode: str = "forced"
    battery: dict | None = None
    soc: float = 12.0

    house_kw: float = 0.0
    samples: list[Sample] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._energy_kws = 0.0
        self._discharged_kws = 0.0
        if self.battery is not None:
            self._battery_calls = BatteryCalls(self.hass)
        self._shown: deque = deque(maxlen=self.lag + 1)
        self._control_ran = False
        self._demand_ran = False
        self._demand_first = False
        self._ceilings = None

    # ---- the limits, as EMS derives them ------------------------------------
    @property
    def high_limit(self) -> float:
        return self.month_max - self.high_safety

    @property
    def critical_limit(self) -> float:
        return self.month_max - self.critical_safety

    @property
    def shed_limit(self) -> float:
        return self.high_limit - 0.1

    # ---- set-up --------------------------------------------------------------
    async def start(self, at: datetime, *, house_kw: float, plug_on: bool = True) -> None:
        """Start EMS at ``at``, in a quarter that ran at this load so far."""
        self.freezer.move_to(at)
        self.house_kw = house_kw
        power = house_kw + (self.plug_kw if plug_on else 0.0)
        seconds_done = int(at.timestamp()) % QUARTER
        self._energy_kws = power * seconds_done
        # The meter has shown this load for as long as it is late.
        for back in range(self.lag, -1, -1):
            self._shown.append(
                (power, power * max(seconds_done - back, 0) / QUARTER, plug_on, 0.0)
            )
        # No sun, peak tariff: the plug runs because it is forced.
        set_sources(self.hass, plug="on" if plug_on else "off")
        self._show()

        entry_data = {
            "demand_power_current_peak_sensor": AVERAGE,
            "demand_power_consumed_sensor": POWER,
            "demand_month_max_sensor": MONTH_MAX,
            "minimal_peak_warning": 2.5,
            "peak_high_safety": self.high_safety,
            "peak_critical_safety": self.critical_safety,
        }
        if self.battery is None:
            entry = make_entry(self.mode, entry_data=entry_data)
        else:
            entry = make_battery_entry(
                plug_mode=self.mode, entry_data=entry_data, **self.battery
            )
        self.control = await setup(self.hass, entry)
        self.demand = self.control.demand_coordinator
        registry = er.async_get(self.hass)
        self._flags = [
            registry.async_get_entity_id(
                "binary_sensor", "energy_management_system",
                f"energy_management_system_{entry.entry_id}_{key}",
            )
            for key in ("high", "critical")
        ]
        assert all(self._flags)
        self._watch()
        # Home Assistant starts each loop at a random point within its
        # second. Fixed here, the controller first: with ``phase`` 0 the
        # demand side runs right behind it, in the same second.
        self.control._microsecond = 0.1
        self.demand._microsecond = 0.2
        self.control._schedule_refresh()
        self.demand._schedule_refresh()
        if self.phase:
            # Put the demand side ``phase`` seconds behind: a refresh
            # restarts its timer from that moment.
            await self.run(self.phase)
            await self.demand.async_refresh()

    def _watch(self) -> None:
        """Note when each loop runs, and what ceilings the controller used."""
        control_update = self.control._async_update_data
        demand_update = self.demand._async_update_data
        ceilings = self.control._ceilings

        async def control_ran():
            self._control_ran = True
            return await control_update()

        async def demand_ran():
            self._demand_ran = True
            self._demand_first = not self._control_ran
            return await demand_update()

        def note_ceilings(now, voltage):
            result = ceilings(now, voltage)
            self._ceilings = {**result, "voltage": voltage}
            return result

        self.control._async_update_data = control_ran
        self.demand._async_update_data = demand_ran
        self.control._ceilings = note_ceilings

    # ---- time ----------------------------------------------------------------
    async def run(self, seconds: int, *, house_kw: float | None = None) -> None:
        """Let ``seconds`` pass, with the house at ``house_kw`` from now on."""
        if house_kw is not None:
            self.house_kw = house_kw
        for _ in range(seconds):
            await self._second()

    async def _second(self) -> None:
        # One second of real consumption, at the state the plug is in.
        plug_on = self.hass.states.get(PLUG).state == "on"
        battery_kw = self._battery_kw()
        power = self.house_kw + (self.plug_kw if plug_on else 0.0) + battery_kw
        self.freezer.tick(SECOND)
        now = dt_util.utcnow()
        seconds_done = int(now.timestamp()) % QUARTER
        if seconds_done == 0:
            self._energy_kws = self._discharged_kws = 0.0
        else:
            # The meter counts what comes in, not what goes out.
            self._energy_kws += max(power, 0.0)
            self._discharged_kws += max(-battery_kw, 0.0)
        self._shown.append((power, self._energy_kws / QUARTER, plug_on, battery_kw))
        self._show()

        self._control_ran = self._demand_ran = self._demand_first = False
        self._ceilings = None
        async_fire_time_changed(self.hass, now)
        await self.hass.async_block_till_done()
        high, critical = (self.hass.states.get(f).state == "on" for f in self._flags)
        self.samples.append(Sample(
            at=now, seconds_done=seconds_done, house_kw=self.house_kw,
            plug_on=self.hass.states.get(PLUG).state == "on",
            power_kw=power, average_kw=self._energy_kws / QUARTER,
            discharged_kws=self._discharged_kws, battery_kw=battery_kw,
            high=high, critical=critical,
            control_ran=self._control_ran, demand_ran=self._demand_ran,
            demand_first=self._control_ran and self._demand_first,
            ceilings=self._ceilings,
        ))

    def _battery_kw(self) -> float:
        """What the battery takes (+) or gives (-), as its setpoint says."""
        if self.battery is None:
            return 0.0
        state = self.hass.states.get(BATTERY_SETPOINT)
        watts = float(state.state) if state is not None else 0.0
        limit = float(self.battery.get("max_discharge_w", 3500))
        return max(watts, -limit) / 1000.0

    def _show(self) -> None:
        """Put on the sensors what was true ``lag`` seconds ago."""
        power, average, plug_on, battery_kw = self._shown[0]
        if self.battery is not None:
            set_battery(
                self.hass, soc=self.soc,
                charge=round(max(battery_kw, 0.0) * 1000),
                discharge=round(max(-battery_kw, 0.0) * 1000),
            )
        plug_w = self.plug_kw * 1000 if plug_on else 0.0
        set_power(self.hass, GRID, round(power * 1000))
        set_power(self.hass, PLUG_POWER, round(plug_w))
        for entity_id, value in (
            (AVERAGE, average), (POWER, power), (MONTH_MAX, self.month_max),
        ):
            self.hass.states.async_set(
                entity_id, str(round(value, 3)),
                {"device_class": "power", "unit_of_measurement": "kW"},
            )

    # ---- reading the run back ------------------------------------------------
    def quarter_ends(self) -> list[float]:
        """The average each quarter really ended at."""
        return [
            before.average_kw
            for before, after in zip(self.samples, self.samples[1:])
            if after.seconds_done == 0
        ]

    def shed_at(self) -> datetime | None:
        """When the plug went off."""
        for before, after in zip(self.samples, self.samples[1:]):
            if before.plug_on and not after.plug_on:
                return after.at
        return None

    def flags_seen(self) -> list[tuple[datetime, str]]:
        """The first second each flag was on."""
        seen = []
        for key in ("high", "critical"):
            first = next((s.at for s in self.samples if getattr(s, key)), None)
            if first is not None:
                seen.append((first, key))
        return seen

    def describe(self) -> str:
        return f"phase {self.phase} s, meter {self.lag} s late"


# ---- the rules ---------------------------------------------------------------

def loops_are_out_of_step(house: House) -> None:
    """The harness itself: the demand side runs ``phase`` s after the controller."""
    control = [s.at for s in house.samples if s.control_ran]
    demand = [s.at for s in house.samples if s.demand_ran]
    assert len(control) > 3 and len(demand) > 3, house.describe()
    last_control = control[-1]
    after = [d for d in demand if d >= last_control - timedelta(seconds=10)]
    gaps = {int((d - last_control).total_seconds()) % 10 for d in after}
    assert gaps == {house.phase}, f"{house.describe()}: demand runs {gaps} s after control"
    assert not any(s.demand_first for s in house.samples[house.phase + 11:]), (
        f"{house.describe()}: the demand side ran before the controller in its second"
    )


def no_flag_in_a_quarter_that_was_saved(house: House) -> None:
    """High and Critical say: this quarter is lost unless you act.

    A quarter that ended under the High limit with nobody acting was not
    lost, so neither flag may have been on in it.
    """
    ends = house.quarter_ends()
    assert ends, "the run did not reach the end of a quarter"
    assert max(ends) < house.high_limit, (
        f"{house.describe()}: the quarter ended at {max(ends):.3f} kW, "
        f"over High ({house.high_limit:.2f}); the scenario is not a saved quarter"
    )
    assert house.flags_seen() == [], (
        f"{house.describe()}: {house.flags_seen()} in a quarter that ended at "
        f"{max(ends):.3f} kW, under High ({house.high_limit:.2f}); "
        f"plug shed at {house.shed_at()}"
    )


def ceilings_follow_the_meter(
    house: House, *, since: datetime, slack_seconds: int = 20,
) -> None:
    """The ceiling the controller judges on was true a moment ago.

    For every control cycle: the shed and High ceilings must lie between
    the lowest and highest value they really had in the time the reading
    can be old (the meter's lag, the demand side's cycle, and
    ``slack_seconds`` for rounding and the quarter's edge). A ceiling
    outside that band was never true: it comes from mixing two moments.

    Judged from ``since``: until EMS has seen the meter's average drop back
    once, it does not know how late the meter is (it keeps that across
    restarts, so this is the first quarter after installing only).
    """
    def true_amps(sample: Sample, limit: float, voltage: float) -> float:
        left = max(QUARTER - sample.seconds_done, 1)
        kw = max((limit - sample.average_kw) * QUARTER / left, 0.0)
        # What the battery gave is room the appliances would not have had.
        kw -= sample.discharged_kws / left
        return kw * 1000 / voltage

    window = house.lag + 10 + slack_seconds
    wrong = []
    for index, sample in enumerate(house.samples):
        c = sample.ceilings
        if not c or not c["current"] or sample.at < since:
            continue
        # Each moment in its own quarter: to EMS a meter that is late is a
        # meter whose quarter starts late, so just after the clock's quarter
        # has turned it still, and rightly, judges on the one before.
        recent = house.samples[max(index - window, 0): index + 1]
        for key, limit in (("proj", house.shed_limit), ("high_proj", house.high_limit)):
            if c[key] is None:
                continue
            values = [true_amps(s, limit, c["voltage"]) for s in recent]
            low, high = min(values) - 0.5, max(values) + 0.5
            if not low <= c[key] <= high:
                wrong.append(
                    f"{sample.at:%H:%M:%S} {key} {c[key]:.1f} A, "
                    f"really between {low:.1f} and {high:.1f} A"
                )
    assert not wrong, f"{house.describe()}: " + "; ".join(wrong[:5])


def a_lost_quarter_is_announced(house: House, *, within_seconds: int) -> None:
    """A quarter the house alone takes over Critical must raise the flag."""
    ends = house.quarter_ends()
    assert ends and max(ends) >= house.critical_limit, (
        f"{house.describe()}: the quarter ended at {max(ends or [0]):.3f} kW, "
        f"not over Critical ({house.critical_limit:.2f})"
    )
    seen = dict((key, at) for at, key in house.flags_seen())
    assert "critical" in seen, f"{house.describe()}: Critical never came on"
    shed = house.shed_at()
    assert shed is not None, f"{house.describe()}: the plug was never shed"
    late = (seen["critical"] - shed).total_seconds()
    assert late <= within_seconds, (
        f"{house.describe()}: Critical came {late:.0f} s after the shed, "
        f"more than {within_seconds} s"
    )


def the_quarter_ends_under_high(house: House) -> None:
    """What peak protection is for: no quarter over the High limit."""
    ends = house.quarter_ends()
    assert ends, "the run did not reach the end of a quarter"
    assert max(ends) < house.high_limit, (
        f"{house.describe()}: a quarter ended at {max(ends):.3f} kW, "
        f"over High ({house.high_limit:.2f})"
    )


def no_flag(house: House) -> None:
    assert house.flags_seen() == [], f"{house.describe()}: {house.flags_seen()}"


def a_quarter_over_high_is_announced(house: House) -> None:
    """A quarter that ends over High with all EMS has given: High was on."""
    ends = house.quarter_ends()
    assert ends and ends[0] >= house.high_limit, (
        f"{house.describe()}: the quarter ended at {(ends or [0])[0]:.3f} kW, "
        f"not over High ({house.high_limit:.2f})"
    )
    first_end = next(s.at for s in house.samples if s.seconds_done == 0)
    assert any(s.high for s in house.samples if s.at < first_end), (
        f"{house.describe()}: High never came on in a quarter that ended at "
        f"{ends[0]:.3f} kW"
    )


def the_discharge_does_not_swing(house: House) -> None:
    """Once the battery answers a peak it keeps answering it.

    In each quarter, for as long as the house draws the same: no second
    without discharge after the first one with.
    """
    quarter = load = None
    answering = False
    for sample in house.samples:
        # The meter's quarter, as EMS has it: late by the meter's lag.
        key = (int(sample.at.timestamp()) - house.lag - 1) // QUARTER
        if (key, sample.house_kw) != (quarter, load):
            quarter, load, answering = key, sample.house_kw, False
        if sample.battery_kw < 0:
            answering = True
        elif answering:
            raise AssertionError(
                f"{house.describe()}: the discharge fell back to nothing at {sample.at:%H:%M:%S}"
            )
