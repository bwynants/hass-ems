"""Presets for home batteries: which entity of a known integration is what.

A preset is data, not code. Given the battery's device in Home Assistant it
looks the entities up and fills in the battery form; the user checks and
confirms. Entities are found by the unique id the integration gives them,
never by name: names are translated and can be changed.

A preset says what its integration looked like when it was written. When an
entity is no longer found, the form is simply left empty there.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_BATTERY_SOC_SENSOR, CONF_BATTERY_CHARGE_POWER_SENSOR,
    CONF_BATTERY_DISCHARGE_POWER_SENSOR, CONF_BATTERY_POWER_ENTITY,
    CONF_BATTERY_DIRECTION_ENTITY, CONF_BATTERY_DIRECTION_CHARGE,
    CONF_BATTERY_DIRECTION_DISCHARGE, CONF_BATTERY_CONTROL_ENTITY,
    CONF_BATTERY_CONTROL_OPTION, CONF_BATTERY_RELEASE_OPTION,
    CONF_BATTERY_CAPACITY_KWH, CONF_BATTERY_MAX_CHARGE_W, CONF_BATTERY_MAX_DISCHARGE_W,
    CONF_BATTERY_FLOOR_SOC, CONF_BATTERY_FULL_SOC, CONF_BATTERY_INVERT_READBACK,
    CONF_BATTERY_CHARGE_ENERGY_SENSOR, CONF_BATTERY_DISCHARGE_ENERGY_SENSOR,
)

PRESET_MANUAL = "manual"
PRESET_ANKER_SOLARBANK_MAX_AC = "anker_solarbank_max_ac"

# Per preset:
#   integration  the domain whose device is asked for
#   unique_id    how that integration builds an entity's unique id from its
#                config entry id and the entity's key
#   entities     battery field -> (entity domain, the integration's key)
#   optional     the same, for entities a device may not have: filled in
#                when found, not reported as missing otherwise
#   read         battery field -> (entity domain, key): a number taken from
#                that entity's state, where it has one
#   values       battery field -> value: fixed for this device
PRESETS: dict[str, dict] = {
    # Anker SOLIX Solarbank Max AC through anker-charging/ha-anker-solix-official
    # (in use on a device with its 1.6.0). The setpoint and the direction
    # only exist while the operating mode is third-party control, the
    # direction has to be chosen before a setpoint is taken, and the
    # setpoint's own maximum is not always what the battery may do on its
    # circuit: hence the maxima below, the factory defaults. 3500 W discharge needs a dedicated
    # circuit and is unlocked in the Anker app.
    PRESET_ANKER_SOLARBANK_MAX_AC: {
        "integration": "anker_solix_official",
        "unique_id": "{entry_id}_{key}",
        "entities": {
            CONF_BATTERY_SOC_SENSOR: ("sensor", "battery_soc"),
            CONF_BATTERY_CHARGE_POWER_SENSOR: ("sensor", "battery_charging_power"),
            CONF_BATTERY_DISCHARGE_POWER_SENSOR: ("sensor", "battery_discharging_power"),
            CONF_BATTERY_POWER_ENTITY: ("number", "battery_power_setpoint"),
            CONF_BATTERY_DIRECTION_ENTITY: ("select", "battery_power_direction"),
            CONF_BATTERY_CONTROL_ENTITY: ("select", "operating_mode"),
        },
        # Its lifetime counters, for learning the efficiency.
        "optional": {
            CONF_BATTERY_CHARGE_ENERGY_SENSOR: ("sensor", "cumulative_charge_energy"),
            CONF_BATTERY_DISCHARGE_ENERGY_SENSOR: ("sensor", "cumulative_discharge_energy"),
        },
        "read": {
            CONF_BATTERY_CAPACITY_KWH: ("sensor", "rated_energy"),
            CONF_BATTERY_FLOOR_SOC: ("number", "discharge_limit_soc"),
            CONF_BATTERY_FULL_SOC: ("number", "charging_limit_soc"),
        },
        "values": {
            CONF_BATTERY_DIRECTION_CHARGE: "charge",
            CONF_BATTERY_DIRECTION_DISCHARGE: "discharge",
            CONF_BATTERY_CONTROL_OPTION: "third_party_control",
            CONF_BATTERY_RELEASE_OPTION: "self_consumption",
            CONF_BATTERY_MAX_CHARGE_W: 3000.0,
            CONF_BATTERY_MAX_DISCHARGE_W: 800.0,
            # Register 10071 is positive while discharging.
            CONF_BATTERY_INVERT_READBACK: True,
        },
    },
}


def resolve(hass: HomeAssistant, preset_id: str, device_id: str) -> tuple[dict, list[str]]:
    """Fill in the battery form from a preset and a device.

    Returns ``(data, missing)``: the fields found, and the battery fields
    whose entity the device does not have (any more).
    """
    preset = PRESETS[preset_id]
    ent_reg = er.async_get(hass)
    by_key: dict[tuple[str, str], str] = {}
    for entry in er.async_entries_for_device(ent_reg, device_id, include_disabled_entities=True):
        if entry.platform != preset["integration"] or not entry.config_entry_id:
            continue
        for wanted in (
            *preset["entities"].values(), *preset.get("optional", {}).values(),
            *preset.get("read", {}).values(),
        ):
            unique_id = preset["unique_id"].format(entry_id=entry.config_entry_id, key=wanted[1])
            if entry.domain == wanted[0] and entry.unique_id == unique_id:
                by_key[wanted] = entry.entity_id
    data: dict = dict(preset.get("values", {}))
    missing: list[str] = []
    for field, wanted in preset["entities"].items():
        if wanted in by_key:
            data[field] = by_key[wanted]
        else:
            missing.append(field)
    for field, wanted in preset.get("optional", {}).items():
        if wanted in by_key:
            data[field] = by_key[wanted]
    for field, wanted in preset.get("read", {}).items():
        state = hass.states.get(by_key.get(wanted, ""))
        try:
            value = float(state.state) if state is not None else None
        except (TypeError, ValueError):
            value = None
        if value is not None and value > 0:
            data[field] = value
    return data, missing
