"""Reload: the runtime state survives, the appliance is not disturbed."""
from custom_components.energy_management_system.const import DOMAIN

from .conftest import make_entry, run_cycles, set_sources, setup


async def test_reload_keeps_the_runtime_state(hass, freezer, calls):
    set_sources(hass, grid=-2000, solar=4000, house=2000)
    entry = make_entry("full_solar")
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 30)
    assert calls.all == [("turn_on", "switch.plug")]
    (uid, state), = coordinator.appliance_states.items()
    switched_at = state.last_change

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    reloaded = hass.data[DOMAIN][entry.entry_id]
    assert reloaded is not coordinator
    await run_cycles(hass, freezer, calls, 3)
    assert reloaded.appliance_states[uid].is_on is True
    assert reloaded.appliance_states[uid].last_change == switched_at
    assert calls.all == [("turn_on", "switch.plug")]


async def test_auto_switching_off_commands_nothing(hass, freezer, calls):
    set_sources(hass)
    coordinator = await setup(hass, make_entry("forced", auto_switching=False))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    await coordinator.async_set_auto_switching(True)
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == [("turn_on", "switch.plug")]
