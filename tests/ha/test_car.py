"""The connected-car sensor: the name is shown and another name is a swap."""
from homeassistant.const import STATE_UNKNOWN
from homeassistant.helpers import entity_registry as er

from .conftest import make_entry, run_cycles, set_sources, setup

CAR = "sensor.connected_car"
SOC = "sensor.connected_car_battery"


def _status_attributes(hass, entry):
    (uid,) = entry.subentries
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", "energy_management_system", f"energy_management_system_{uid}_status"
    )
    return hass.states.get(entity_id).attributes


async def test_car_is_shown_and_a_swap_drops_the_held_state_of_charge(hass, freezer, calls):
    set_sources(hass, plug="on", plug_power=1380)
    hass.states.async_set(CAR, "Megane")
    hass.states.async_set(SOC, "63")
    entry = make_entry("forced", ev_soc_sensor=SOC, ev_car_sensor=CAR)
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)
    (state,) = coordinator.appliance_states.values()
    assert _status_attributes(hass, entry)["car"] == "Megane"
    assert state.last_soc == 63.0

    # The car's cloud sensor drops out: the state of charge and the car are held.
    hass.states.async_set(SOC, STATE_UNKNOWN)
    hass.states.async_set(CAR, STATE_UNKNOWN)
    await run_cycles(hass, freezer, calls, 2)
    assert _status_attributes(hass, entry)["car"] == "Megane"
    assert state.last_soc == 63.0

    # Another car, with the plug never reported as disconnected: the
    # Megane's 63 % does not stand in for the X1.
    hass.states.async_set(CAR, "X1")
    await run_cycles(hass, freezer, calls, 2)
    assert _status_attributes(hass, entry)["car"] == "X1"
    assert state.last_soc is None
    assert state.last_car == "X1"
    entries = [e for e in coordinator.decision_log.entries if e.get("car")]
    assert [e["car"] for e in entries][-2:] == ["Megane", "X1"]


async def test_without_a_car_sensor_there_is_no_car(hass, freezer, calls):
    set_sources(hass, plug="on", plug_power=1380)
    entry = make_entry("forced")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    assert _status_attributes(hass, entry)["car"] is None
