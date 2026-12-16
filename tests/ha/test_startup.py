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
