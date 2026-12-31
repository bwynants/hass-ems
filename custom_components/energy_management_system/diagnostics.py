"""Diagnostics download for an EMS config entry.

Settings → Devices & services → Energy Management System → ⋮ → Download
diagnostics. Holds what is needed to see why the controller did what it did:
the configuration, the last cycle's result, each appliance's current decision
and runtime state, the decision log, and the source entities as the
controller saw them. Nothing here is secret (names, entity ids and
readings), so nothing is redacted.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN, get_appliances, get_battery


def _plain(value: Any) -> Any:
    """Make a value JSON-safe: datetimes to ISO strings, containers walked."""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset, deque)):
        return [_plain(item) for item in value]
    return value


def _entity_snapshot(hass: HomeAssistant, entity_id: str) -> dict:
    state = hass.states.get(entity_id)
    if state is None:
        return {"state": None}
    return {
        "state": state.state,
        "unit": state.attributes.get("unit_of_measurement"),
        "last_changed": state.last_changed.isoformat(),
        "last_reported": state.last_reported.isoformat(),
    }


def _entity_ids(value: Any) -> set[str]:
    """Every string in a config structure that looks like an entity id."""
    found: set[str] = set()
    if isinstance(value, str):
        domain, _, object_id = value.partition(".")
        if domain and object_id and " " not in value and "/" not in value:
            found.add(value)
    elif isinstance(value, dict):
        for item in value.values():
            found |= _entity_ids(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            found |= _entity_ids(item)
    return found


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    demand = coordinator.demand_coordinator
    appliances = get_appliances(entry)
    names = {app["subentry_id"]: app.get("name") for app in appliances}

    # The last cycle's result, without the appliance configs (listed apart).
    data = {k: v for k, v in (coordinator.data or {}).items() if k != "appliances"}

    states = {}
    for uid, state in coordinator.appliance_states.items():
        raw = asdict(state)
        # The averaging history is up to an hour of samples; its size and the
        # latest value say enough.
        history = raw.pop("excess_history", None) or []
        raw["excess_history_samples"] = len(history)
        raw["excess_history_last"] = history[-1] if history else None
        states[names.get(uid) or uid] = raw

    config = {"data": dict(entry.data), "options": dict(entry.options)}
    battery = get_battery(entry)
    sources = sorted(_entity_ids(config) | _entity_ids(appliances) | _entity_ids(battery))

    return _plain({
        "config": config,
        "appliances": appliances,
        "control": {
            "started": coordinator._control_started,
            "last_update_success": coordinator.last_update_success,
            "result": data,
        },
        "demand": getattr(demand, "data", None),
        "appliance_states": states,
        "decision_log": list(coordinator.decision_log.entries),
        "solar_forecast": coordinator.sun.diagnostics() if coordinator.sun else None,
        "battery": {
            "config": battery,
            "state": asdict(coordinator.battery_state),
            "result": coordinator.battery_data,
        },
        "charge_once": {
            uid: state.to_dict() for uid, state in coordinator.charge_once.items()
        },
        "issues": sorted(coordinator.issues.active),
        "source_entities": {
            entity_id: _entity_snapshot(hass, entity_id) for entity_id in sources
        },
    })
