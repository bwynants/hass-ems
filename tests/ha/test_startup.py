"""Start-up: the warm-up wait and taking over what the appliances are doing."""
from homeassistant.const import STATE_UNAVAILABLE

from .conftest import GRID, PLUG, SOLAR, make_entry, run_cycles, set_power, set_sources, setup


async def test_forced_appliance_is_switched_on(hass, freezer, calls):
    set_sources(hass)
    await setup(hass, make_entry("forced"))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == [("turn_on", PLUG)]


async def test_running_appliance_is_taken_over_without_a_command(hass, freezer, calls):
    set_sources(hass, plug="on", plug_power=1380)
    coordinator = await setup(hass, make_entry("forced"))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    assert next(iter(coordinator.appliance_states.values())).is_on is True


async def test_warm_up_commands_nothing_until_the_sources_report(hass, freezer, calls):
    # The plug runs on solar; at start the grid sensor has not reported yet.
    # A blank reading looks like "no surplus": without the wait the plug was
    # switched off and, once the sensors arrived, on again.
    set_sources(hass, grid=STATE_UNAVAILABLE, solar=0, house=0, plug="on", plug_power=1380)
    coordinator = await setup(hass, make_entry("full_solar"))
    await run_cycles(hass, freezer, calls, 6)
    assert coordinator.data["warming_up"] is True
    assert GRID in coordinator.data["warming_up_waiting_on"]
    assert calls.all == []

    # The sources arrive: exporting 2 kW with the plug running. It stays on.
    set_sources(hass, grid=-2000, solar=4000, house=2000, plug="on", plug_power=1380)
    await run_cycles(hass, freezer, calls, 6)
    assert not coordinator.data.get("warming_up")
    assert calls.all == []


async def test_warm_up_gives_up_after_the_grace(hass, freezer, calls):
    # A source that never reports must not stall control for ever.
    set_sources(hass)
    hass.states.async_set(SOLAR, STATE_UNAVAILABLE)
    coordinator = await setup(hass, make_entry("forced"))
    await run_cycles(hass, freezer, calls, 10)
    assert calls.all == []
    await run_cycles(hass, freezer, calls, 10)          # past 180 s
    assert not coordinator.data.get("warming_up")
    assert calls.all == [("turn_on", PLUG)]


async def test_unmanaged_appliance_is_never_commanded(hass, freezer, calls):
    set_sources(hass, plug="on", plug_power=1380)
    await setup(hass, make_entry("unmanaged"))
    await run_cycles(hass, freezer, calls, 3)
    set_power(hass, GRID, 9000)
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []


async def test_setup_clears_what_the_removed_sun_hold_back_left_behind(hass, calls):
    from homeassistant.helpers import entity_registry as er

    set_sources(hass)
    hass.states.async_set("sensor.car_battery", "60")
    entry = make_entry(
        "forced", ev_soc_sensor="sensor.car_battery", sun_holdback="shadow",
        charge_target_soc=80, battery_capacity_kwh=60.0,
        battery_capacity_sensor="sensor.capacity", needed_by="input_datetime.needed",
    )
    entry.add_to_hass(hass)
    (uid,) = entry.subentries
    registry = er.async_get(hass)
    domain = "energy_management_system"
    for platform, suffix in (
        ("select", "sun_holdback"), ("number", "charge_target_soc"), ("sensor", "expected_sun"),
    ):
        registry.async_get_or_create(
            platform, domain, f"{domain}_{uid}_{suffix}",
            config_entry=entry, config_subentry_id=uid,
        )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for platform, suffix in (
        ("select", "sun_holdback"), ("number", "charge_target_soc"), ("sensor", "expected_sun"),
    ):
        assert registry.async_get_entity_id(platform, domain, f"{domain}_{uid}_{suffix}") is None
    data = entry.subentries[uid].data
    for key in ("sun_holdback", "charge_target_soc", "battery_capacity_kwh",
                "battery_capacity_sensor", "needed_by"):
        assert key not in data
    # What still exists is left alone.
    assert data["ev_soc_sensor"] == "sensor.car_battery"
    assert registry.async_get_entity_id(
        "number", domain, f"{domain}_{uid}_force_charge_below_soc"
    )


_AVERAGE = "sensor.quarter_average"
_MONTH_MAX = "sensor.month_max"
_DEMAND = {
    "demand_power_current_peak_sensor": _AVERAGE,
    "demand_month_max_sensor": _MONTH_MAX,
}


def _set_demand(hass, average, month_max) -> None:
    for entity_id, value in ((_AVERAGE, average), (_MONTH_MAX, month_max)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )


async def test_warm_up_waits_for_the_demand_sources(hass, freezer, calls):
    # Everything else has reported, the meter has not. Started now, the first
    # cycle ran without any peak ceiling: an off-peak charge was written down
    # to its minimum for a cycle, then ramped back.
    set_sources(hass)
    _set_demand(hass, STATE_UNAVAILABLE, STATE_UNAVAILABLE)
    coordinator = await setup(hass, make_entry("forced", entry_data=_DEMAND))
    await run_cycles(hass, freezer, calls, 3)
    assert coordinator.data["warming_up"] is True
    assert _AVERAGE in coordinator.data["warming_up_waiting_on"]
    assert calls.all == []

    _set_demand(hass, 0.5, 5.0)
    await run_cycles(hass, freezer, calls, 3)
    assert not coordinator.data.get("warming_up")
    assert coordinator.demand_coordinator.feature_active
    assert calls.all == [("turn_on", PLUG)]


async def test_warm_up_refreshes_the_demand_side_once_its_sources_report(hass, calls):
    # The meter reports between two demand refreshes: the first control cycle
    # after that must not run on the demand side's stale "not sourced" data.
    set_sources(hass)
    _set_demand(hass, STATE_UNAVAILABLE, STATE_UNAVAILABLE)
    coordinator = await setup(hass, make_entry("forced", entry_data=_DEMAND))
    assert not coordinator.demand_coordinator.feature_active

    _set_demand(hass, 0.5, 5.0)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.demand_coordinator.feature_active
    assert not coordinator.data.get("warming_up")


AMPS = "number.charger_amps"


def _set_amps(hass, value, low=6, high=32):
    hass.states.async_set(AMPS, str(value), {"min": low, "max": high, "step": 0.1})


async def test_setup_drops_the_stored_amps_beside_a_setpoint_entity(hass, calls):
    """An older form stored a minimum and maximum next to the "ampere to
    use" entity. The entity's own bounds replaced them, the form no longer
    shows them, and they were only read while the entity could not be."""
    set_sources(hass)
    _set_amps(hass, 6)
    entry = make_entry("forced", fixed_amps=AMPS, min_amps=6, max_amps=20)
    entry.add_to_hass(hass)
    (uid,) = entry.subentries
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    data = entry.subentries[uid].data
    assert "min_amps" not in data and "max_amps" not in data
    assert data["fixed_amps"] == AMPS


async def test_setup_keeps_the_stored_amps_of_an_on_off_appliance(hass, calls):
    # Without a setpoint entity they are all an old on/off appliance has.
    set_sources(hass)
    entry = make_entry("forced", fixed_current=None, min_amps=8, max_amps=8)
    entry.add_to_hass(hass)
    (uid,) = entry.subentries
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.subentries[uid].data["min_amps"] == 8


async def test_the_setpoint_bounds_stand_while_the_entity_cannot_be_read(hass, freezer, calls):
    """The charger drops off the network: its number entity is unavailable.
    The appliance keeps the bounds it had (6 to 32 A), not a stored 20 A
    and not the defaults, so it does not change size over a dropout."""
    from custom_components.energy_management_system import control
    from custom_components.energy_management_system.const import get_appliances

    set_sources(hass)
    _set_amps(hass, 6)
    entry = make_entry("unmanaged", fixed_amps=AMPS, min_amps=6, max_amps=20)
    coordinator = await setup(hass, entry)

    def bounds():
        inputs, _ = control.build_appliance_inputs(
            hass, get_appliances(entry), coordinator, 230.0
        )
        return inputs[0].min_amps, inputs[0].max_amps

    assert bounds() == (6.0, 32.0)
    hass.states.async_set(AMPS, STATE_UNAVAILABLE)
    assert bounds() == (6.0, 32.0)
    # Back with other bounds: those count.
    _set_amps(hass, 6, low=6, high=16)
    assert bounds() == (6.0, 16.0)
    # Never read: the defaults.
    coordinator.setpoint_bounds.clear()
    hass.states.async_set(AMPS, STATE_UNAVAILABLE)
    assert bounds() == (6, 16)
