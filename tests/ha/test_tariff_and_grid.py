"""Sensors that flip or drop out: the tariff latch and the lost grid reading."""
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import issue_registry as ir

from custom_components.energy_management_system.const import DOMAIN

from .conftest import GRID, PLUG, TARIFF, make_entry, run_cycles, set_sources, setup


async def _night_charge(hass, freezer, calls):
    """An off_peak appliance running in off-peak hours, importing."""
    set_sources(hass, grid=1900, house=1900, peak=False, plug="on", plug_power=1380)
    coordinator = await setup(hass, make_entry("off_peak"))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    return coordinator


async def test_tariff_blip_does_not_stop_a_night_charge(hass, freezer, calls):
    # The sensor reads "peak" for 20 s (a restart of its source) and comes
    # back: under TARIFF_CONFIRM_SECONDS, so nothing is switched.
    await _night_charge(hass, freezer, calls)
    hass.states.async_set(TARIFF, "on")
    await run_cycles(hass, freezer, calls, 2)
    hass.states.async_set(TARIFF, "off")
    await run_cycles(hass, freezer, calls, 6)
    assert calls.all == []


async def test_real_tariff_change_stops_a_night_charge(hass, freezer, calls):
    coordinator = await _night_charge(hass, freezer, calls)
    hass.states.async_set(TARIFF, "on")
    await run_cycles(hass, freezer, calls, 8)
    assert calls.all == [("turn_off", PLUG)]


async def test_unavailable_tariff_sensor_keeps_its_last_value(hass, freezer, calls):
    await _night_charge(hass, freezer, calls)
    hass.states.async_set(TARIFF, STATE_UNAVAILABLE)
    await run_cycles(hass, freezer, calls, 30)          # 5 minutes
    assert calls.all == []


async def test_lost_grid_reading_starts_nothing(hass, freezer, calls):
    # No surplus, the plug is off. The grid sensor goes unavailable; after a
    # minute the reading counts as lost. The sun then comes out, but without
    # a grid reading there is no surplus to see: nothing is started until
    # the reading is back.
    set_sources(hass, grid=500, solar=0, house=500)
    coordinator = await setup(hass, make_entry("full_solar"))
    await run_cycles(hass, freezer, calls, 3)
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 8)           # past GRID_LOST_SECONDS
    assert coordinator.data["measurement_lost"] is True
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=6000, house=500)
    await run_cycles(hass, freezer, calls, 40)
    assert calls.all == []

    set_sources(hass, grid=-5500, solar=6000, house=500)
    await run_cycles(hass, freezer, calls, 40)
    assert calls.all == [("turn_on", PLUG)]
    assert coordinator.data["active_appliances"] == ["Plug"]


async def test_a_short_gap_in_the_grid_reading_neither_starts_nor_stops(hass, freezer, calls):
    """For the first minute without a reading no estimate is made: the
    appliances are offered what they draw now. A plug running on the sun
    stays on, and one that is off stays off, whatever the panels read."""
    set_sources(hass, grid=-200, solar=2000, house=420, plug="on", plug_power=1380)
    coordinator = await setup(hass, make_entry("full_solar"))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=0, house=420, plug="on", plug_power=1380)
    await run_cycles(hass, freezer, calls, 4)
    assert coordinator.data["measurement_lost"] is False
    assert calls.all == []


async def test_grid_power_starts_nothing_in_a_short_gap_either(hass, freezer, calls):
    """A mode that runs on grid power waits for the reading too: without it
    the house seems to draw nothing."""
    set_sources(hass, grid=500, solar=0, house=500)
    entry = make_entry("unmanaged")
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 1)
    mode = next(
        s.entity_id for s in hass.states.async_all("select") if s.entity_id.endswith("_mode")
    )
    await hass.services.async_call(
        "select", "select_option", {"entity_id": mode, "option": "forced"}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 3)
    assert coordinator.data["measurement_lost"] is False
    assert calls.all == []

    set_sources(hass, grid=500, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 2)
    assert calls.all == [("turn_on", PLUG)]


async def test_an_entry_without_a_grid_sensor_starts_nothing_and_says_why(
    hass, freezer, calls
):
    """An entry from before the grid sensor was required ran on solar minus
    house load. That estimate is gone: nothing is started, and a repair asks
    for a grid sensor. The house load sensor it still names is not read."""
    set_sources(hass, solar=6000, house=500)
    coordinator = await setup(hass, make_entry(
        "full_solar", entry_data={"grid_export_sensor": None, "house_load_sensor": "sensor.house"},
    ))
    await run_cycles(hass, freezer, calls, 40)
    assert coordinator.data["measurement_lost"] is True
    assert calls.all == []
    assert [
        issue.translation_key for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue.translation_key == "no_grid_sensor"
    ] == ["no_grid_sensor"]


def test_the_grid_sensor_is_required_in_the_set_up_form():
    import voluptuous as vol
    from custom_components.energy_management_system.config_flow import _global_schema

    markers = {str(marker): marker for marker in _global_schema(None).schema}
    assert isinstance(markers["grid_export_sensor"], vol.Required)
    assert "house_load_sensor" not in markers


BACK = "grid measurement is back"


async def test_short_gap_in_the_grid_reading_is_not_reported(hass, freezer, calls, caplog):
    # The reading misses a few cycles, shorter than GRID_LOST_SECONDS. No loss
    # was reported, so its return is not reported either.
    set_sources(hass, grid=500, solar=0, house=500)
    coordinator = await setup(hass, make_entry("full_solar"))
    await run_cycles(hass, freezer, calls, 3)
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 2)
    assert coordinator.data["measurement_lost"] is False
    set_sources(hass, grid=500, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 3)
    assert BACK not in caplog.text


async def test_return_of_a_lost_grid_reading_is_reported_once(hass, freezer, calls, caplog):
    set_sources(hass, grid=500, solar=0, house=500)
    coordinator = await setup(hass, make_entry("full_solar"))
    await run_cycles(hass, freezer, calls, 3)
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 8)
    assert coordinator.data["measurement_lost"] is True
    set_sources(hass, grid=500, solar=0, house=500)
    await run_cycles(hass, freezer, calls, 3)
    assert caplog.text.count(BACK) == 1
