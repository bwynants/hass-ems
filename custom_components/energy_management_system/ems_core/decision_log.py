"""The decision log: what changed for each appliance, and when — pure.

One entry per *change* of an appliance's on/off state, reason or setpoint,
not one per control cycle: a steady appliance writes nothing, so the last
few hundred entries reach back hours rather than minutes.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict

from .const import DECISION_LOG_MAXLEN
from .models import ApplianceDecision


def _round(value, digits: int = 2):
    return None if value is None else round(value, digits)


def decision_dict(decision: ApplianceDecision) -> dict:
    """A decision as plain, rounded data (for entity state and diagnostics)."""
    data = asdict(decision)
    for key in ("setpoint", "draw", "available"):
        data[key] = _round(data[key])
    return data


class DecisionLog:
    """Ring buffer of decision changes, plus each appliance's current one."""

    def __init__(self, maxlen: int = DECISION_LOG_MAXLEN) -> None:
        self.entries: deque = deque(maxlen=maxlen)
        # uid -> the decision in force (as a dict, with ``since``).
        self.current: dict[str, dict] = {}

    def record(
        self, decisions, names: dict[str, str], now,
        cars: dict[str, str | None] | None = None,
    ) -> dict[str, dict]:
        """Take this cycle's decisions; log the ones that changed.

        ``cars`` maps uid -> the car plugged in (EV chargers with a car
        sensor). It is carried in the decision, and another car is a change
        worth an entry even when nothing else moved.

        Returns the current decision per uid. ``since`` is when the on/off
        state or the reason last changed (a setpoint that moves under the
        same reason is logged but does not restart it). An appliance that is
        no longer decided on (removed) drops out of ``current``.
        """
        seen = set()
        for decision in decisions:
            seen.add(decision.uid)
            data = decision_dict(decision)
            if cars is not None:
                data["car"] = cars.get(decision.uid)
            previous = self.current.get(decision.uid)
            same_state = (
                previous is not None
                and previous["on"] == data["on"]
                and previous["reason"] == data["reason"]
            )
            data["since"] = previous["since"] if same_state else now
            if (
                not same_state
                or previous["setpoint"] != data["setpoint"]
                or previous.get("car") != data["car"]
            ):
                self.entries.append({
                    "time": now,
                    "appliance": names.get(decision.uid, decision.uid),
                    **{k: v for k, v in data.items() if k not in ("since", "wait_seconds")},
                })
            self.current[decision.uid] = data
        for uid in set(self.current) - seen:
            del self.current[uid]
        return self.current
