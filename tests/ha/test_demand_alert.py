"""The High / Critical announcement carries what a person has to do."""
from datetime import datetime, timezone

from homeassistant.helpers import entity_registry as er

from .conftest import make_entry, run_cycles, set_sources, setup

AVERAGE = "sensor.quarter_average"
POWER = "sensor.power_now"
MONTH_MAX = "sensor.month_max"


async def test_alert_says_how_much_power_is_left_and_how_much_is_too_much(hass, freezer, calls):
    # Ten minutes into a quarter at an average of 4.5 kW, drawing 6 kW, month
    # peak 5.0 kW, and nothing EMS could switch off. The quarter is heading
    # for 6.5 kW: Critical.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=6000, house=6000)
    for entity_id, value in ((AVERAGE, 4.5), (POWER, 6.0), (MONTH_MAX, 5.0)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )
    entry = make_entry("unmanaged", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER,
        "demand_month_max_sensor": MONTH_MAX,
    })
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 9)           # to 10:11:00

    entity_id = er.async_get(hass).async_get_entity_id(
        "event", "energy_management_system",
        f"energy_management_system_{entry.entry_id}_demand_alert",
    )
    attrs = hass.states.get(entity_id).attributes
    assert attrs["event_type"] in ("high", "critical")
    assert attrs["month_max"] == 5.0
    assert attrs["power"] == 6.0
    # 0.5 kW of quarter average left over the last minutes: under 2 kW of
    # draw, so about 4 kW has to go.
    assert 1.0 < attrs["room"] < 2.0
    assert round(attrs["power"] - attrs["room"], 2) == attrs["reduce_by"]


async def test_critical_is_announced_once_the_shed_has_nothing_left_to_do(hass, freezer, calls):
    # The same quarter with a managed plug running. Critical: the plug is
    # shed, and while that is happening nothing is announced. After it the
    # house alone is still over the limit: now it is announced, instead of
    # being held for as long as Critical lasts.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=6000, house=6000, plug="on", plug_power=1380)
    for entity_id, value in ((AVERAGE, 4.5), (POWER, 6.0), (MONTH_MAX, 5.0)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )
    entry = make_entry("forced", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER,
        "demand_month_max_sensor": MONTH_MAX,
    })
    await setup(hass, entry)
    entity_id = er.async_get(hass).async_get_entity_id(
        "event", "energy_management_system",
        f"energy_management_system_{entry.entry_id}_demand_alert",
    )
    for _ in range(24):                                  # to 10:13:30
        await run_cycles(hass, freezer, calls, 1)
        if ("turn_off", "switch.plug") in calls.all:
            # The plug is off: its power sensor follows.
            hass.states.async_set(
                "sensor.plug_power", "0", {"device_class": "power", "unit_of_measurement": "W"}
            )
    assert ("turn_off", "switch.plug") in calls.all
    assert hass.states.get(entity_id).attributes["event_type"] in ("high", "critical")
