"""The High / Critical announcement carries what a person has to do."""
from datetime import datetime, timezone

import pytest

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


async def test_a_shed_is_not_judged_before_the_meter_has_seen_it(hass, freezer, calls):
    # Hogeheide, 21 December 2026, 22:41. Month peak 3.67 kW (High 3.37,
    # Critical 3.47). A plug of 1.38 kW runs in a quiet house; then 1.6 kW
    # comes on in the house. The plug is shed in time: the house alone ends
    # the quarter under High. The meter shows the plug for one more cycle,
    # though, and on that reading the quarter ends over Critical. Neither
    # flag may come on for it.
    freezer.move_to(datetime(2026, 12, 14, 10, 8, 0, tzinfo=timezone.utc))
    set_sources(hass, grid=3000, house=1620, plug="on", plug_power=1380)

    def meter(average: float, power: float) -> None:
        for entity_id, value in ((AVERAGE, average), (POWER, power), (MONTH_MAX, 3.67)):
            hass.states.async_set(
                entity_id, str(round(value, 3)),
                {"device_class": "power", "unit_of_measurement": "kW"},
            )

    average, power = 1.6, 3.0
    meter(average, power)
    entry = make_entry("forced", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER,
        "demand_month_max_sensor": MONTH_MAX,
        "minimal_peak_warning": 2.5,
        "peak_high_safety": 0.3,
        "peak_critical_safety": 0.2,
    })
    await setup(hass, entry)
    registry = er.async_get(hass)
    flags = [
        registry.async_get_entity_id(
            "binary_sensor", "energy_management_system",
            f"energy_management_system_{entry.entry_id}_{key}",
        )
        for key in ("high", "critical")
    ]
    assert all(flags)

    seen_on = []
    off_for = 0
    for cycle in range(40):                              # to 10:14:40
        await run_cycles(hass, freezer, calls, 1)
        seen_on += [f for f in flags if hass.states.get(f).state == "on"]
        average += power * 10 / 900
        if cycle == 11:                                  # 10:10:00
            power = 4.6
            set_sources(hass, grid=4600, house=3220, plug="on", plug_power=1380)
        if ("turn_off", "switch.plug") in calls.all:
            off_for += 1
        if off_for == 2:
            # One cycle after the plug went off, the meter follows.
            power = 3.22
            set_sources(hass, grid=3220, house=3220, plug="off", plug_power=0)
        meter(average, power)

    assert ("turn_off", "switch.plug") in calls.all
    assert seen_on == []


async def test_measuring_gives_the_room_and_touches_no_flag(hass, freezer, calls):
    # The demand side works in two steps. The first reads the meter and
    # works out what the quarter has left; the flags, and everything else
    # with a memory, belong to the second.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=6000, house=6000)
    for entity_id, value in ((AVERAGE, 4.5), (POWER, 6.0), (MONTH_MAX, 5.0)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )
    coordinator = await setup(hass, make_entry("unmanaged", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER,
        "demand_month_max_sensor": MONTH_MAX,
    }))
    await run_cycles(hass, freezer, calls, 3)            # to 10:10:00
    demand = coordinator.demand_coordinator
    assert demand.data["high"] is True
    published = dict(demand.data)

    reading = demand._measure()                          # noqa: SLF001
    assert (reading.room.high, reading.room.critical) == (False, False)
    assert reading.room.estimate > reading.room.critical_limit
    assert reading.seconds_done == 600
    assert reading.room.high_ceiling == pytest.approx(published["high_ceiling"])
    assert reading.room.high_ceiling == pytest.approx(0.3)
    # Nothing was judged or published by it.
    assert demand._high_on is True                       # noqa: SLF001
    assert demand.data == published


async def test_a_plug_whose_sensor_never_drops_does_not_hold_high_back(hass, freezer, calls):
    # After a shed the flags wait for the meter, and longer while the
    # plug's own sensor still reads the load. A sensor that is stuck reads
    # it for ever: after a minute High comes all the same. Month peak
    # 3.67 kW (High 3.37); the house alone ends the quarter at 3.4 kW.
    freezer.move_to(datetime(2026, 12, 14, 10, 8, 0, tzinfo=timezone.utc))
    set_sources(hass, grid=3000, house=1620, plug="on", plug_power=1380)

    def meter(average: float, power: float) -> None:
        for entity_id, value in ((AVERAGE, average), (POWER, power), (MONTH_MAX, 3.67)):
            hass.states.async_set(
                entity_id, str(round(value, 3)),
                {"device_class": "power", "unit_of_measurement": "kW"},
            )

    average, power = 1.6, 3.0
    meter(average, power)
    coordinator = await setup(hass, make_entry("forced", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER,
        "demand_month_max_sensor": MONTH_MAX,
        "minimal_peak_warning": 2.5,
        "peak_high_safety": 0.3,
        "peak_critical_safety": 0.2,
    }))
    demand = coordinator.demand_coordinator
    cycles_after_shed = 0
    for cycle in range(40):                              # to 10:14:40
        await run_cycles(hass, freezer, calls, 1)
        average += power * 10 / 900
        if cycle == 11:                                  # 10:10:00
            power = 5.58
            set_sources(hass, grid=5580, house=4200, plug="on", plug_power=1380)
        if ("turn_off", "switch.plug") in calls.all:
            if demand.data["high"]:
                break
            cycles_after_shed += 1
            # The meter follows; the plug's own sensor does not.
            power = 4.2
            set_sources(hass, grid=4200, house=4200, plug="off", plug_power=1380)
        meter(average, power)

    assert ("turn_off", "switch.plug") in calls.all
    assert demand.data["high"] is True
    assert demand.data["critical"] is False
    # Held for the minute, not let go after the 20 s of a plug without a sensor.
    assert 5 <= cycles_after_shed <= 7, cycles_after_shed
