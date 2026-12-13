"""Shutdown: nothing is decided or commanded once Home Assistant goes down."""
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_UNAVAILABLE
from homeassistant.core import CoreState

from .conftest import TARIFF, make_entry, run_cycles, set_sources, setup


async def _running_on_solar(hass, freezer, calls):
    """A plug running on a solar surplus, past its warm-up."""
    set_sources(hass, grid=-2000, solar=4000, house=2000, plug="on", plug_power=1380)
    coordinator = await setup(hass, make_entry("full_solar"))
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    return coordinator


def _house_torn_down(hass):
    """What the last cycle of a shutdown read: every source at 0 W."""
    set_sources(hass, grid=0, solar=0, house=0, plug="on", plug_power=0)


async def test_torn_down_house_switches_the_plug_off_without_the_guard(hass, freezer, calls):
    # The control case: the same picture while Home Assistant is running is
    # acted on. This is what the guard below must prevent.
    await _running_on_solar(hass, freezer, calls)
    _house_torn_down(hass)
    await run_cycles(hass, freezer, calls, 30)
    assert ("turn_off", "switch.plug") in calls.all


async def test_no_command_after_the_stop_event(hass, freezer, calls):
    coordinator = await _running_on_solar(hass, freezer, calls)
    before = coordinator.data
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    _house_torn_down(hass)
    await run_cycles(hass, freezer, calls, 30)
    assert calls.all == []
    assert coordinator.data == before


async def test_no_command_in_the_last_stage_of_the_shutdown(hass, freezer, calls):
    # After the final write the core state is "not running" and
    # hass.is_stopping is False again, while the update timer still fires:
    # that cycle read 0 W everywhere and acted on it at every restart
    # (hogeheide, 2026-12-12 18:14:06 and 18:29:34 local).
    await _running_on_solar(hass, freezer, calls)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.set_state(CoreState.not_running)
    assert not hass.is_stopping
    try:
        _house_torn_down(hass)
        await run_cycles(hass, freezer, calls, 30)
        assert calls.all == []
    finally:
        hass.set_state(CoreState.running)


async def test_tariff_change_during_shutdown_is_ignored(hass, freezer, calls):
    # A tariff sensor that collapses while its source is torn down is not a
    # change of tariff period.
    set_sources(hass, peak=False, plug="on", plug_power=1380)
    await setup(hass, make_entry("off_peak"))
    await run_cycles(hass, freezer, calls, 3)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.states.async_set(TARIFF, "on")
    await hass.async_block_till_done()
    hass.states.async_set(TARIFF, STATE_UNAVAILABLE)
    await run_cycles(hass, freezer, calls, 6)
    assert calls.all == []
