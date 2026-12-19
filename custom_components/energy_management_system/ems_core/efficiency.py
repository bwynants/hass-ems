"""The battery's round-trip efficiency, learnt from its own energy counters.

What goes in comes back out, stays in the battery, or is lost. Over a
window, with the device's lifetime counters for charging and discharging:

    efficiency = (discharged + stored + lost standing by) / charged

* ``stored`` is the change in state of charge over the window, times the
  capacity.
* ``lost standing by`` is what the state of charge dropped while the battery
  did nothing. That is the device's own consumption, not a conversion loss:
  it is there whether a kWh is stored or not, so it does not belong in what
  storing a kWh costs (``battery._worth``). In winter, with the battery only
  a peak reserve, it is nearly all there is.

A figure is only given once the battery has charged MIN_CAPACITIES times its
capacity in the window: before that the state of charge (whole percents of a
nominal capacity) and the counters (tenths of a kWh) are too coarse. After
WINDOW_CAPACITIES the window starts again, so an old error does not stay in
for good; the last figure stands until the new window has one.
"""
from __future__ import annotations

from dataclasses import dataclass

# The window gives a figure once this many capacities were charged in it, and
# starts again after this many.
MIN_CAPACITIES = 3.0
WINDOW_CAPACITIES = 10.0
# A figure outside this is a counter or a capacity that is wrong, not an
# efficiency: it is not taken.
PLAUSIBLE = (0.5, 1.02)
# The battery does nothing under this (W), charging and discharging alike.
IDLE_W = 20.0
# A step in the state of charge larger than this (%) while idle is the
# device correcting its estimate, not consumption.
IDLE_STEP_SOC = 2.0
# A counter that goes back by more than this (kWh) was reset or replaced.
RESET_KWH = 0.05


@dataclass
class Efficiency:
    """The window's start, what was lost standing by since, and the result."""
    charge0: float | None = None
    discharge0: float | None = None
    soc0: float | None = None
    # State of charge (%) lost while idle since the window started, net.
    idle_soc: float = 0.0
    # The efficiency learnt (0-1); None until a window has given one.
    learned: float | None = None
    # Not kept over a restart: the state of charge of the last cycle.
    last_soc: float | None = None

    def to_dict(self) -> dict:
        return {
            "charge0": self.charge0, "discharge0": self.discharge0, "soc0": self.soc0,
            "idle_soc": round(self.idle_soc, 1),
            "learned": None if self.learned is None else round(self.learned, 3),
        }

    @classmethod
    def from_dict(cls, raw: dict | None) -> "Efficiency":
        raw = raw if isinstance(raw, dict) else {}

        def number(key: str) -> float | None:
            try:
                return None if raw.get(key) is None else float(raw[key])
            except (TypeError, ValueError):
                return None

        learned = number("learned")
        if learned is not None and not PLAUSIBLE[0] <= learned <= 1.0:
            learned = None
        return cls(
            charge0=number("charge0"), discharge0=number("discharge0"), soc0=number("soc0"),
            idle_soc=number("idle_soc") or 0.0, learned=learned,
        )

    def _start(self, charge_kwh: float, discharge_kwh: float, soc: float) -> None:
        self.charge0, self.discharge0, self.soc0 = charge_kwh, discharge_kwh, soc
        self.idle_soc = 0.0

    def charged_kwh(self, charge_kwh: float | None) -> float | None:
        """What was charged in the window so far."""
        if charge_kwh is None or self.charge0 is None:
            return None
        return max(0.0, charge_kwh - self.charge0)

    def standby_kwh(self, capacity_kwh: float | None) -> float | None:
        """What was lost standing by in the window so far."""
        if not capacity_kwh or self.charge0 is None:
            return None
        return self.idle_soc / 100.0 * capacity_kwh

    def update(
        self, charge_kwh: float | None, discharge_kwh: float | None, soc: float | None,
        capacity_kwh: float | None, idle: bool,
    ) -> None:
        """Take this cycle's counters, state of charge and whether it is idle."""
        if (
            charge_kwh is None or discharge_kwh is None or soc is None
            or not capacity_kwh or capacity_kwh <= 0
        ):
            self.last_soc = None
            return
        if (
            self.charge0 is None or self.discharge0 is None or self.soc0 is None
            or charge_kwh < self.charge0 - RESET_KWH
            or discharge_kwh < self.discharge0 - RESET_KWH
        ):
            self._start(charge_kwh, discharge_kwh, soc)
            self.last_soc = soc
            return
        if idle and self.last_soc is not None and abs(soc - self.last_soc) <= IDLE_STEP_SOC:
            # Net: a reading that flickers between two percents adds nothing.
            self.idle_soc += self.last_soc - soc
        self.last_soc = soc

        charged = charge_kwh - self.charge0
        if charged < MIN_CAPACITIES * capacity_kwh:
            return
        kept = (soc - self.soc0 + self.idle_soc) / 100.0 * capacity_kwh
        value = (discharge_kwh - self.discharge0 + kept) / charged
        if PLAUSIBLE[0] <= value <= PLAUSIBLE[1]:
            self.learned = min(1.0, value)
        if charged >= WINDOW_CAPACITIES * capacity_kwh:
            self._start(charge_kwh, discharge_kwh, soc)
