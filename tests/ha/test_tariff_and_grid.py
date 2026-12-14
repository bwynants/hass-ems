"""Sensors that flip or drop out: the tariff latch and the lost grid reading."""
from homeassistant.const import STATE_UNAVAILABLE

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
    # minute the reading counts as lost. The solar - house fallback then shows
    # a large surplus: it is not trusted, nothing is started until the grid
    # reading is back.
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
