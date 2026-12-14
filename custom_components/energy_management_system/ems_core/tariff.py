"""The tariff period, as the controller believes it — pure.

The peak-tariff sensor is read every cycle, but a single reading is not
acted on: see TARIFF_HOLD_SECONDS and TARIFF_CONFIRM_SECONDS.
"""
from __future__ import annotations

from .const import (
    MODES, MODE_OFF_PEAK, MODE_PARTIAL_SOLAR,
    TARIFF_CONFIRM_SECONDS, TARIFF_HOLD_SECONDS,
)


class TariffLatch:
    """Peak hours or not, riding out dropouts and one-cycle flips.

    ``update`` takes the sensor's reading (True in peak hours, None while it
    is unavailable) and returns what to act on:

    * the first reading is believed at once;
    * an unavailable sensor keeps the last believed value for
      TARIFF_HOLD_SECONDS, after which it counts as peak hours (the
      conservative direction) until it reports again;
    * a reading that differs from the believed value is believed only once
      it has been read for TARIFF_CONFIRM_SECONDS without interruption.

    ``note`` says what happened on the last update, for the log: ``"held"``,
    ``"expired"``, ``"back"``, ``"changed"``, or None.
    """

    def __init__(self) -> None:
        self.value: bool | None = None      # the believed reading
        self._seen = None                   # when the sensor last reported
        self._pending = None                # (reading, since) not yet believed
        self._held = False
        self.note: str | None = None

    def update(self, reading: bool | None, now) -> bool:
        self.note = None
        if reading is None:
            self._pending = None
            if self.value is None:
                return True
            if (now - self._seen).total_seconds() < TARIFF_HOLD_SECONDS:
                if not self._held:
                    self._held = True
                    self.note = "held"
                return self.value
            self.value = None
            self.note = "expired"
            return True
        self._seen = now
        if self._held:
            self._held = False
            self.note = "back"
        if self.value is None:
            self.value = reading
            self._pending = None
        elif reading == self.value:
            self._pending = None
        else:
            if self._pending is None or self._pending[0] != reading:
                self._pending = (reading, now)
            if (now - self._pending[1]).total_seconds() >= TARIFF_CONFIRM_SECONDS:
                self.value = reading
                self._pending = None
                self.note = "changed"
        return self.value


def modes_for(dual_tariff: bool) -> list[str]:
    """The modes an appliance can be put in.

    ``off_peak`` waits for the cheap tariff period. On a single tariff there is
    none to wait for, so the mode is not offered.
    """
    if dual_tariff:
        return list(MODES)
    return [m for m in MODES if m != MODE_OFF_PEAK]


def mode_for(mode: str, dual_tariff: bool) -> str:
    """The mode an appliance is run in, given the one that is stored for it.

    An appliance left in ``off_peak`` on a single tariff follows the solar
    surplus (``partial_solar``): it never charges from the grid on its own
    because of a price that does not exist.
    """
    if not dual_tariff and mode == MODE_OFF_PEAK:
        return MODE_PARTIAL_SOLAR
    return mode
