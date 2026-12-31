"""An appliance switched through a climate entity, whose state is its mode."""
from __future__ import annotations

from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import callback
from pytest_homeassistant_custom_component.common import async_mock_service

from .conftest import make_entry, run_cycles, set_sources, setup

HEAT_PUMP = "climate.heat_pump"


async def test_a_climate_entity_is_switched_on_and_off_once(hass, freezer, calls):
    sent = []
    async_mock_service(hass, "climate", "turn_on")
    async_mock_service(hass, "climate", "turn_off")

    @callback
    def _on_call(event) -> None:
        if event.data.get("domain") == "climate":
            sent.append(event.data["service"])
            hass.states.async_set(HEAT_PUMP, "heat" if sent[-1] == "turn_on" else "off")

    hass.bus.async_listen(EVENT_CALL_SERVICE, _on_call)
    hass.states.async_set(HEAT_PUMP, "off")
    set_sources(hass, grid=-3000, solar=3500, house=500)
    coordinator = await setup(hass, make_entry("full_solar", entity_id=HEAT_PUMP))
    await run_cycles(hass, freezer, calls, 6)
    assert sent == ["turn_on"]
    assert len(coordinator.data["active_appliances"]) == 1

    # The sun is gone: it reads "heat", which is on, so it is switched off.
    set_sources(hass, grid=1880, solar=0, house=500, plug_power=1380)
    await run_cycles(hass, freezer, calls, 60)
    assert sent == ["turn_on", "turn_off"]
    assert coordinator.data["active_appliances"] == []
