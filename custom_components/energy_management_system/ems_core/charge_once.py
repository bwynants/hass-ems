"""Charge once: a one-off charge on grid power, then back to the mode — pure.

The chosen mode is never touched. While a one-off charge is active the
appliance is driven as ``forced`` (see ``optimizer.charge_once_active``), the
way the car-SoC rule does it; when it ends the appliance is simply run in its
own mode again.

Two ways to ask for one:

* ``now``: charge at once;
* ``next_off_peak``: wait for the cheap tariff period, charge during it, and
  stop when it ends.

``step`` is called once per control cycle and moves the charge through its
phases. Everything that ends a charge is decided here, so the shell only has
to persist the state and show the outcome.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .const import MODE_UNMANAGED, NOT_CONSUMING_AMPS

# What the user asks for.
OFF = "off"
NOW = "now"
NEXT_OFF_PEAK = "next_off_peak"
# Like ``now``, and the home battery may discharge for this appliance while
# it lasts (a boost): the one exception to "the battery never charges a
# car", asked for by hand each time.
NOW_BATTERY = "now_battery"
CHOICES = (OFF, NOW, NOW_BATTERY, NEXT_OFF_PEAK)

# Where a requested charge stands.
PHASE_IDLE = "idle"        # nothing asked
PHASE_WAITING = "waiting"  # asked, not started: no cheap tariff yet, or no car
PHASE_ACTIVE = "active"    # charging as `forced`
PHASE_PAUSED = "paused"    # started, but the tariff period is unknown right now
PHASES = (PHASE_IDLE, PHASE_WAITING, PHASE_ACTIVE, PHASE_PAUSED)

# What happened on a step, for the log. The ``END_*`` ones end the charge.
EVENT_STARTED = "started"
EVENT_PAUSED = "paused"
EVENT_RESUMED = "resumed"
END_LEVEL = "level_reached"
END_UNPLUGGED = "unplugged"
END_STOPPED_DRAWING = "stopped_drawing"
END_CAR_SWAP = "car_swap"
END_TIME_LIMIT = "time_limit"
END_OFF_PEAK_OVER = "off_peak_over"
END_UNMANAGED = "unmanaged"
END_NO_TARIFF = "no_tariff"
END_EVENTS = (
    END_LEVEL, END_UNPLUGGED, END_STOPPED_DRAWING, END_CAR_SWAP, END_TIME_LIMIT,
    END_OFF_PEAK_OVER, END_UNMANAGED, END_NO_TARIFF,
)

# The state of charge (%) a one-off charge runs up to, and the longest it
# lasts (hours; 0 = no limit), unless the user sets other values.
DEFAULT_STOP_SOC = 100
DEFAULT_MAX_HOURS = 8
# An appliance that drew power during the charge and then draws nothing for
# this long, while EMS has it switched on, is done: a car that stops at its
# own charge limit never reaches the level set here.
IDLE_END_SECONDS = 300


def choices_for(dual_tariff: bool, battery: bool = False) -> list[str]:
    """The choices on offer: ``next_off_peak`` only with a cheap tariff
    period, ``now_battery`` only with a home battery to draw on."""
    return [
        c for c in CHOICES
        if (dual_tariff or c != NEXT_OFF_PEAK) and (battery or c != NOW_BATTERY)
    ]


@dataclass
class ChargeOnce:
    """One appliance's one-off charge. Persisted between cycles and restarts."""
    choice: str = OFF
    phase: str = PHASE_IDLE
    # When charging first started; the time limit counts from here.
    started_at: datetime | None = None
    # The appliance has drawn power since the charge started.
    drew: bool = False
    # Since when it has drawn nothing after having drawn (see IDLE_END_SECONDS).
    idle_since: datetime | None = None
    # The car that was plugged in when the charge started, where known.
    car: str | None = None

    @property
    def active(self) -> bool:
        """True while the appliance is to be driven as ``forced``."""
        return self.phase == PHASE_ACTIVE

    @property
    def boost(self) -> bool:
        """True while the home battery may discharge for this appliance."""
        return self.choice == NOW_BATTERY and self.phase == PHASE_ACTIVE

    def request(self, choice: str) -> None:
        """The user picked ``choice``: start over from it."""
        self.clear()
        if choice in (NOW, NOW_BATTERY, NEXT_OFF_PEAK):
            self.choice = choice
            self.phase = PHASE_WAITING

    def clear(self) -> None:
        self.choice = OFF
        self.phase = PHASE_IDLE
        self.started_at = None
        self.drew = False
        self.idle_since = None
        self.car = None

    def to_dict(self) -> dict:
        return {
            "choice": self.choice,
            "phase": self.phase,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "drew": self.drew,
            "car": self.car,
        }

    @classmethod
    def from_dict(cls, raw: dict, parse_dt) -> "ChargeOnce":
        """Rebuild from ``to_dict``; anything unexpected reads as no charge.

        ``idle_since`` is not kept: after a restart the idle time counts
        again, so a charge can end a little later, never sooner.
        """
        choice = raw.get("choice")
        phase = raw.get("phase")
        if choice not in (NOW, NOW_BATTERY, NEXT_OFF_PEAK) or phase not in PHASES or phase == PHASE_IDLE:
            return cls()
        car = raw.get("car")
        return cls(
            choice=choice,
            phase=phase,
            started_at=parse_dt(raw["started_at"]) if raw.get("started_at") else None,
            drew=bool(raw.get("drew")),
            car=car if isinstance(car, str) else None,
        )


def step(
    state: ChargeOnce,
    *,
    now: datetime,
    mode: str,
    dual_tariff: bool,
    off_peak: bool | None,
    connected: bool | None,
    soc: float | None = None,
    stop_soc: float | None = None,
    car: str | None = None,
    max_hours: float = DEFAULT_MAX_HOURS,
    switched_on: bool = False,
    drawing_amps: float | None = None,
) -> str | None:
    """Move the charge one cycle on; returns what happened, or None.

    * ``off_peak``: the believed tariff period; None while it is unknown (the
      tariff sensor has been unavailable too long). Only ``next_off_peak``
      reads it.
    * ``connected``: False only when the appliance is known to be unplugged;
      None when that is unknown, which ends nothing.
    * ``soc`` / ``stop_soc``: the car's state of charge and the level to stop
      at; either None (no car sensor, or no reading) ends nothing.
    * ``switched_on``: EMS has the appliance on and can reach it.
    * ``drawing_amps``: its live measured draw; None without a live reading.

    Mutates ``state``. After an ``END_*`` event the state is cleared.
    """
    if state.choice == OFF:
        if state.phase != PHASE_IDLE:
            state.clear()
        return None

    def end(event: str) -> str:
        state.clear()
        return event

    # EMS keeps its hands off an unmanaged appliance: it could switch it on,
    # but would not switch it off again afterwards.
    if mode == MODE_UNMANAGED:
        return end(END_UNMANAGED)
    timed = state.choice == NEXT_OFF_PEAK
    if timed and not dual_tariff:
        return end(END_NO_TARIFF)

    started = state.phase in (PHASE_ACTIVE, PHASE_PAUSED)
    if started:
        if connected is False:
            return end(END_UNPLUGGED)
        if car is not None and state.car is not None and car != state.car:
            return end(END_CAR_SWAP)
        if (
            max_hours and max_hours > 0 and state.started_at is not None
            and (now - state.started_at).total_seconds() >= max_hours * 3600
        ):
            return end(END_TIME_LIMIT)
    if timed and started and off_peak is False:
        return end(END_OFF_PEAK_OVER)

    # Whether it may charge this cycle.
    if timed and off_peak is None:
        if state.phase == PHASE_ACTIVE:
            state.phase = PHASE_PAUSED
            state.idle_since = None
            return EVENT_PAUSED
        return None
    if timed and not off_peak:
        return None                      # still waiting for the cheap period
    if not started and connected is False:
        return None                      # waiting for the car

    # At or over the level already: nothing to do, also before a start.
    if soc is not None and stop_soc is not None and soc >= stop_soc:
        return end(END_LEVEL)

    if state.phase != PHASE_ACTIVE:
        event = EVENT_RESUMED if state.phase == PHASE_PAUSED else EVENT_STARTED
        state.phase = PHASE_ACTIVE
        if state.started_at is None:
            state.started_at = now
        if car is not None:
            state.car = car
        return event

    if car is not None and state.car is None:
        state.car = car
    # Done by the car's own account: it drew, and now it draws nothing.
    if drawing_amps is None or not switched_on:
        state.idle_since = None
    elif drawing_amps >= NOT_CONSUMING_AMPS:
        state.drew = True
        state.idle_since = None
    elif state.drew:
        if state.idle_since is None:
            state.idle_since = now
        elif (now - state.idle_since).total_seconds() >= IDLE_END_SECONDS:
            return end(END_STOPPED_DRAWING)
    return None
