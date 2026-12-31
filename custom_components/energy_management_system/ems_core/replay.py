"""Record a control cycle as plain data, and run it again — pure.

A *cycle record* holds everything one call of the decision core received
(the budget, the peak ceilings, the energy context, every appliance's input
and its runtime state as the call saw it) and what the core decided. The
shell writes one per cycle as a JSON line when recording is switched on;
``replay`` feeds a record back through the same function and ``diff`` says
where today's code decides differently.

With a home battery a record also carries the battery's own call (its
input, its state, the context it was given and what it decided) under
``"battery"``, and the meter as it really read; the grid in ``energy`` is the
one the appliances were shown, with the battery taken out.

Each record is self-contained: it carries the state it started from, so any
run of lines can be cut out of a recording and kept as a scenario, and a
difference is pinned to the cycle it first shows in. What replay cannot show
is how the house would have answered a different decision — the readings in
the next record are the ones that really happened.
"""
from __future__ import annotations

from collections import deque
from dataclasses import fields, is_dataclass
from datetime import datetime

from .const import (
    APPLIANCE_HISTORY_MAXLEN, CONTROLLER_UPDATE_INTERVAL,
    SETPOINT_UP_AVERAGING_SECONDS, PLAN_BASE_SECONDS,
)
from . import battery as _battery
from .models import ApplianceInput, ApplianceState, EnergyInput
from .optimizer import optimize, critical_shed

RECORD_VERSION = 1
KIND_OPTIMIZE = "optimize"
KIND_CRITICAL = "critical"
_DT = "__dt__"


def _plain(value):
    """A value as JSON-safe data; datetimes are tagged so they come back."""
    if isinstance(value, datetime):
        return {_DT: value.isoformat()}
    if isinstance(value, (list, tuple, deque)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    return value


def _unplain(value):
    if isinstance(value, dict):
        if set(value) == {_DT}:
            return datetime.fromisoformat(value[_DT])
        return {key: _unplain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_unplain(item) for item in value]
    return value


def _dump(obj) -> dict:
    assert is_dataclass(obj)
    return {f.name: _plain(getattr(obj, f.name)) for f in fields(obj)}


def _load(cls, data: dict):
    """Build ``cls`` from recorded data.

    Tolerant in both directions, so old recordings keep replaying as the
    dataclasses change: a recorded key the class no longer has is dropped,
    and a field the recording lacks takes the class default.
    """
    known = {f.name for f in fields(cls)}
    return cls(**{key: _unplain(item) for key, item in data.items() if key in known})


def _history_needed(app: ApplianceInput) -> int:
    """Samples of the averaging history a decision for ``app`` can read."""
    longest = max(
        app.averaging_window_seconds, SETPOINT_UP_AVERAGING_SECONDS,
        PLAN_BASE_SECONDS,
    )
    return max(1, int(longest / CONTROLLER_UPDATE_INTERVAL))


def _dump_appliances(appliances, states) -> list[dict]:
    out = []
    for app in appliances:
        state = states.get(app.uid) or ApplianceState()
        dumped = _dump(state)
        # Only the tail the averaging can reach: the full hour of samples
        # would make every line a hundred times longer for nothing.
        dumped["excess_history"] = dumped["excess_history"][-_history_needed(app):]
        out.append({"input": _dump(app), "state": dumped})
    return out


def snapshot_optimize(
    appliances, states, excess_amps, peak_amps, energy, now,
    hold_ramp=False, proj_amps=None, measurement_lost=False,
    aim_amps=None, high_proj_amps=None, quarter_offset=0.0,
    claim_priority=None, claim_amps=0.0, limit_amps=None, no_start=False,
) -> dict:
    """The inputs of an ``optimize`` call. Take it BEFORE the call (the call
    mutates ``states``) and after ``record_excess``."""
    return {
        "v": RECORD_VERSION,
        "kind": KIND_OPTIMIZE,
        "now": now.isoformat(),
        "excess_amps": excess_amps,
        "peak_amps": peak_amps,
        "proj_amps": proj_amps,
        "aim_amps": aim_amps,
        "high_proj_amps": high_proj_amps,
        "quarter_offset": quarter_offset,
        "claim_priority": claim_priority,
        "claim_amps": claim_amps,
        "limit_amps": limit_amps,
        "hold_ramp": bool(hold_ramp),
        "no_start": bool(no_start),
        "measurement_lost": bool(measurement_lost),
        "energy": _dump(energy),
        "appliances": _dump_appliances(appliances, states),
    }


def snapshot_critical(appliances, states, now, quarter_offset=0.0) -> dict:
    """The inputs of a ``critical_shed`` call; take it before the call."""
    return {
        "v": RECORD_VERSION,
        "kind": KIND_CRITICAL,
        "now": now.isoformat(),
        "quarter_offset": quarter_offset,
        "appliances": _dump_appliances(appliances, states),
    }


def result_dict(result) -> dict:
    """What a cycle decided, as comparable plain data.

    Works for both result types (an ``OptimizeResult`` has ``active``, a
    ``ShedResult`` has ``kept``). Kept to what is commanded and why: the
    budget numbers in a decision are explanation, not outcome.
    """
    active = result.active if hasattr(result, "active") else result.kept
    return {
        "active": list(active),
        "commands": [[cmd.uid, cmd.value] for cmd in result.fixed_amps_commands],
        "decisions": {
            d.uid: {"on": d.on, "reason": d.reason, "setpoint": d.setpoint}
            for d in result.decisions
        },
    }


def with_result(snapshot: dict, result) -> dict:
    """The finished record: the snapshot plus what was decided."""
    return {**snapshot, "result": result_dict(result)}


def restore(record: dict):
    """``(appliances, states)`` as the recorded call received them."""
    appliances, states = [], {}
    for entry in record["appliances"]:
        app = _load(ApplianceInput, entry["input"])
        raw = dict(entry.get("state") or {})
        history = raw.pop("excess_history", [])
        state = _load(ApplianceState, raw)
        state.excess_history = deque(history, maxlen=APPLIANCE_HISTORY_MAXLEN)
        appliances.append(app)
        states[app.uid] = state
    return appliances, states


def replay(record: dict) -> dict:
    """Run a recorded cycle through today's core; returns ``result_dict``."""
    appliances, states = restore(record)
    now = datetime.fromisoformat(record["now"])
    if record["kind"] == KIND_CRITICAL:
        return result_dict(critical_shed(
            appliances, states, now,
            quarter_offset=record.get("quarter_offset", 0.0),
        ))
    return result_dict(optimize(
        appliances, states, record["excess_amps"], record.get("peak_amps"),
        _load(EnergyInput, record["energy"]), now,
        hold_ramp=record.get("hold_ramp", False),
        proj_amps=record.get("proj_amps"),
        aim_amps=record.get("aim_amps"),
        high_proj_amps=record.get("high_proj_amps"),
        quarter_offset=record.get("quarter_offset", 0.0),
        measurement_lost=record.get("measurement_lost", False),
        claim_priority=record.get("claim_priority"),
        claim_amps=record.get("claim_amps") or 0.0,
        limit_amps=record.get("limit_amps"),
        no_start=record.get("no_start", False),
    ))


def diff(expected: dict, actual: dict, names: dict | None = None) -> list[str]:
    """Human-readable differences between two ``result_dict`` values."""
    names = names or {}

    def label(uid):
        return names.get(uid, uid)

    out = []
    if expected.get("active") != actual.get("active"):
        out.append(
            f"active: recorded {[label(u) for u in expected.get('active', [])]}, "
            f"now {[label(u) for u in actual.get('active', [])]}"
        )
    exp_d, act_d = expected.get("decisions", {}), actual.get("decisions", {})
    for uid in sorted(set(exp_d) | set(act_d)):
        if exp_d.get(uid) != act_d.get(uid):
            out.append(f"{label(uid)}: recorded {exp_d.get(uid)}, now {act_d.get(uid)}")
    if expected.get("commands") != actual.get("commands"):
        out.append(
            f"setpoint writes: recorded {expected.get('commands')}, now {actual.get('commands')}"
        )
    return out


# ---- the home battery ------------------------------------------------------

def snapshot_battery(batt, state, ctx, now, meter_w=None) -> dict:
    """The inputs of a ``battery.decide`` call. Take it BEFORE the call (it
    mutates ``state``) and after ``battery.readings``. ``meter_w`` is the
    grid as the meter read it, the battery included."""
    return {
        "now": now.isoformat(),
        "meter_w": meter_w,
        "input": _dump(batt),
        "state": _dump(state),
        "context": _dump(ctx),
    }


def battery_result(decision) -> dict:
    """What the battery decision commanded and why, as comparable data."""
    return {
        "reason": decision.reason,
        "power_w": decision.power_w,
        "write": decision.write,
        "claim_w": round(decision.claim_w, 1),
        "first": decision.first,
    }


def with_battery(record: dict, snapshot: dict | None, decision) -> dict:
    """``record`` with the battery's call of the same cycle added."""
    if snapshot is None or decision is None:
        return record
    return {**record, "battery": {**snapshot, "result": battery_result(decision)}}


def restore_battery(record: dict):
    """``(input, state, context, now)`` of the recorded battery call, or None."""
    entry = record.get("battery")
    if not entry:
        return None
    raw = dict(entry.get("state") or {})
    deficits = raw.pop("deficits", [])
    surpluses = raw.pop("surpluses", [])
    state = _load(_battery.BatteryState, raw)
    state.deficits = deque(deficits, maxlen=_battery.DEFICIT_CYCLES)
    state.surpluses = deque(surpluses, maxlen=_battery.SURPLUS_CYCLES)
    return (
        _load(_battery.BatteryInput, entry["input"]),
        state,
        _load(_battery.BatteryContext, entry["context"]),
        datetime.fromisoformat(entry["now"]),
    )


def replay_battery(record: dict) -> dict | None:
    """Run a recorded battery call through today's core; None without one."""
    restored = restore_battery(record)
    if restored is None:
        return None
    batt, state, ctx, now = restored
    return battery_result(_battery.decide(batt, state, ctx, now))


def diff_battery(expected: dict | None, actual: dict | None) -> list[str]:
    """Human-readable differences between two ``battery_result`` values."""
    if expected == actual:
        return []
    return [f"battery: recorded {expected}, now {actual}"]


def record_names(record: dict) -> dict:
    """uid -> appliance name of a record, for readable diffs."""
    return {e["input"]["uid"]: e["input"].get("name", e["input"]["uid"])
            for e in record["appliances"]}
