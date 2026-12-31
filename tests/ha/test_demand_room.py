"""The room under the month peak: the sensor a person reads once High is on."""
from datetime import datetime, timezone

from homeassistant.helpers import entity_registry as er

from .conftest import make_entry, run_cycles, set_sources, setup

AVERAGE = "sensor.quarter_average"
POWER = "sensor.power_now"
MONTH_MAX = "sensor.month_max"


async def test_room_under_the_month_peak(hass, freezer, calls):
    # Ten minutes into a quarter: 3.6 kW average so far, 5.4 kW drawn now,
    # month peak 5.0 kW. 4.2 kW may still be drawn; 1.2 kW is too much.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5400, house=5400)
    for entity_id, value in ((AVERAGE, 3.6), (POWER, 5.4), (MONTH_MAX, 5.0)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )
    entry = make_entry("unmanaged", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER,
        "demand_month_max_sensor": MONTH_MAX,
    })
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)          # now 10:10:00, 600 s in

    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", "energy_management_system",
        f"energy_management_system_{entry.entry_id}_peak_ceiling",
    )
    state = hass.states.get(entity_id)
    assert float(state.state) == 4.2
    assert state.attributes["power"] == 5.4
    assert state.attributes["reduce_by"] == 1.2
    # 300 s left with room for 4.2 kW: at 5.4 kW that lasts 233 s.
    assert state.attributes["seconds_to_act"] == 233
    assert state.attributes["month_max"] == 5.0

    # Back to a draw that fits: nothing to do, so no time to do it in.
    hass.states.async_set(
        POWER, "3.0", {"device_class": "power", "unit_of_measurement": "kW"}
    )
    await run_cycles(hass, freezer, calls, 1)
    state = hass.states.get(entity_id)
    assert state.attributes["reduce_by"] == 0
    assert state.attributes["seconds_to_act"] is None
