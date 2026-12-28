"""Settings from the form to the decision: the connection's own limit,
full-rate charging in the cheap hours by day, and what an appliance that
draws nothing does at a peak."""
from datetime import datetime, timezone

import pytest

from .conftest import PLUG, form_input, make_entry, run_cycles, set_sources, setup
from .test_battery import batt_calls, set_battery  # noqa: F401
from .test_battery import make_entry as make_battery_entry

AMPS = "number.charger_amps"
NOON = datetime(2026, 12, 27, 11, 3, 0, tzinfo=timezone.utc)


async def test_a_plug_is_not_started_over_the_connection_limit(hass, freezer, calls):
    # 1.5 kW in the house and a plug of 6 A (1.4 kW), on a 2.5 kW limit.
    set_sources(hass, grid=1500)
    await setup(hass, make_entry("forced", entry_data={"connection_limit_kw": 2.5}))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    set_sources(hass, grid=500)
    await run_cycles(hass, freezer, calls, 2)
    assert calls.all == [("turn_on", PLUG)]


async def test_a_running_plug_is_switched_off_over_the_connection_limit(hass, freezer, calls):
    set_sources(hass, grid=2880, plug="on", plug_power=1380)
    await setup(hass, make_entry("forced", entry_data={"connection_limit_kw": 2.5}))
    await run_cycles(hass, freezer, calls, 5)
    assert calls.all == [("turn_off", PLUG)]


async def test_a_battery_charges_from_the_grid_within_the_connection_limit(
    hass, freezer, calls, batt_calls  # noqa: F811
):
    # 1.5 kW in the house on a 2 kW limit leaves 500 W; without the demand
    # sensors nothing else bounds the charge.
    set_sources(hass, grid=1500, house=1500)
    set_battery(hass)
    await setup(hass, make_battery_entry(
        "forced", plug_mode="unmanaged", entry_data={"connection_limit_kw": 2.0},
    ))
    await run_cycles(hass, freezer, calls, 2)
    assert 0 < max(batt_calls.power) <= 500


async def test_the_connection_limit_can_be_set_and_cleared(hass, freezer, calls):
    set_sources(hass)
    entry = make_entry("unmanaged")
    await setup(hass, entry)
    form = {
        "grid_export_sensor": "sensor.grid", "solar_production_sensor": "sensor.solar",
        "peak_tariff_sensor": "binary_sensor.peak_tariff",
    }
    for given, stored in (({"connection_limit_kw": 9.2}, 9.2), ({}, None)):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], form_input(result, {**form, **given})
        )
        await hass.async_block_till_done()
        assert result["type"] == "create_entry"
        assert entry.data.get("connection_limit_kw") == stored


async def _off_peak_setpoints(hass, freezer, calls, **appliance):
    """The setpoints written for an `off_peak` charger on a sunny Sunday."""
    freezer.move_to(NOON)

    def draw(amps):
        """The car takes its setpoint, beside 300 W of house and the sun."""
        set_sources(hass, grid=300 + amps * 230 - 1400, solar=1400, peak=False,
                    plug="on", plug_power=amps * 230)
        hass.states.async_set(AMPS, str(amps), {"min": 6, "max": 32, "step": 0.1})

    draw(6.0)
    for entity_id, value in (("average", 0.4), ("power", 0.3), ("month_max", 4.0)):
        hass.states.async_set(
            f"sensor.{entity_id}", str(value),
            {"device_class": "power", "unit_of_measurement": "kW"},
        )
    written = []

    async def set_value(call):
        written.append(float(call.data["value"]))
        draw(written[-1])

    entry = make_entry("off_peak", entry_data={
        "demand_power_current_peak_sensor": "sensor.average",
        "demand_power_consumed_sensor": "sensor.power",
        "demand_month_max_sensor": "sensor.month_max",
    }, fixed_amps=AMPS, **appliance)
    await setup(hass, entry)
    hass.services.async_register("number", "set_value", set_value)
    await run_cycles(hass, freezer, calls, 24)
    assert calls.all == []      # on all along
    return written


async def test_off_peak_by_day_stays_at_the_minimum_by_default(hass, freezer, calls):
    written = await _off_peak_setpoints(hass, freezer, calls)
    assert max(written, default=6.0) == 6.0


async def test_off_peak_by_day_charges_at_full_rate_when_set(hass, freezer, calls):
    written = await _off_peak_setpoints(hass, freezer, calls, off_peak_full_by_day=True)
    assert max(written) > 10.0


@pytest.mark.parametrize(("setting", "commands"), [
    ({}, [("turn_off", PLUG)]),
    ({"idle_off_at_peak": True}, [("turn_off", PLUG)]),
    ({"idle_off_at_peak": False}, []),
])
async def test_an_idle_plug_at_a_peak(hass, freezer, calls, setting, commands):
    # The house alone is at 6 kW against a month peak of 4 kW.
    freezer.move_to(datetime(2026, 12, 27, 11, 8, 0, tzinfo=timezone.utc))
    set_sources(hass, grid=6000, house=6000, plug="on", plug_power=0)
    for entity_id, value in (("average", 3.0), ("power", 6.0), ("month_max", 4.0)):
        hass.states.async_set(
            f"sensor.{entity_id}", str(value),
            {"device_class": "power", "unit_of_measurement": "kW"},
        )
    await setup(hass, make_entry("forced", entry_data={
        "demand_power_current_peak_sensor": "sensor.average",
        "demand_power_consumed_sensor": "sensor.power",
        "demand_month_max_sensor": "sensor.month_max",
    }, **setting))
    await run_cycles(hass, freezer, calls, 12)
    assert calls.all == commands
