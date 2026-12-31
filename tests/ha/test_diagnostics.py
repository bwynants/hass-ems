"""The diagnostics download."""
from __future__ import annotations

import json

from custom_components.energy_management_system.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import GRID, PLUG, PLUG_POWER, SOLAR, TARIFF, run_cycles, set_sources, setup
from .test_battery import (  # noqa: F401
    CHARGE, CONTROL, DIRECTION, DISCHARGE, POWER, SOC, batt_calls, make_entry, set_battery,
)


async def test_every_configured_entity_is_listed(hass, freezer, calls, batt_calls):  # noqa: F811
    set_sources(hass)
    set_battery(hass, soc=55.0)
    entry = make_entry(
        direction_entity=DIRECTION, direction_charge="charge",
        direction_discharge="discharge", control_entity=CONTROL,
        control_option="third_party",
    )
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)

    result = await async_get_config_entry_diagnostics(hass, entry)
    json.dumps(result)
    assert set(result["source_entities"]) == {
        GRID, SOLAR, TARIFF, PLUG, PLUG_POWER,
        SOC, CHARGE, DISCHARGE, POWER, DIRECTION, CONTROL,
    }
    assert result["source_entities"][SOC]["state"] == "55.0"


async def test_without_a_battery_it_is_made_too(hass, freezer, calls):
    from .conftest import make_entry as make_plug_entry

    set_sources(hass)
    entry = make_plug_entry("full_solar")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 1)
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert set(result["source_entities"]) == {GRID, SOLAR, TARIFF, PLUG, PLUG_POWER}
    assert result["battery"]["config"] is None
