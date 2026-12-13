"""Grid sensors stale: a meter that is quiet on a flat load is not frozen."""
from datetime import timedelta

from pytest_homeassistant_custom_component.common import async_fire_time_changed
from homeassistant.util import dt as dt_util

from .conftest import GRID, make_entry, run_cycles, set_power, set_sources, setup

AVERAGE = "sensor.quarter_average"
POWER = "sensor.power_now"
MONTH_MAX = "sensor.month_max"
DEMAND = {
    "demand_power_current_peak_sensor": AVERAGE,
    "demand_power_consumed_sensor": POWER,
    "demand_month_max_sensor": MONTH_MAX,
}


def _kw(hass, entity_id, value):
    hass.states.async_set(
        entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
    )


async def _quiet_for(hass, freezer, minutes, average_moves):
    """Let time pass with the grid and power sensors silent."""
    for step in range(minutes * 6):
        freezer.tick(timedelta(seconds=10))
        if average_moves and step % 3 == 0:
            _kw(hass, AVERAGE, round(0.01 + step * 0.001, 3))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()


async def test_flat_load_with_a_moving_quarter_average_is_not_stale(hass, freezer, calls):
    # A steady 0.3 kW: the grid and power sensors write nothing for 12
    # minutes, the running average of the quarter keeps building up.
    set_sources(hass, grid=300, house=300)
    for entity_id, value in ((AVERAGE, 0.01), (POWER, 0.3), (MONTH_MAX, 5.0)):
        _kw(hass, entity_id, value)
    coordinator = await setup(hass, make_entry("unmanaged", entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 2)
    await _quiet_for(hass, freezer, 12, average_moves=True)
    assert coordinator.grid_stale is False


async def test_everything_silent_is_stale(hass, freezer, calls):
    set_sources(hass, grid=300, house=300)
    for entity_id, value in ((AVERAGE, 0.01), (POWER, 0.3), (MONTH_MAX, 5.0)):
        _kw(hass, entity_id, value)
    coordinator = await setup(hass, make_entry("unmanaged", entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 2)
    await _quiet_for(hass, freezer, 12, average_moves=False)
    assert coordinator.grid_stale is True
    # One report from the grid sensor and it is alive again.
    set_power(hass, GRID, 310)
    await run_cycles(hass, freezer, calls, 1)
    assert coordinator.grid_stale is False
