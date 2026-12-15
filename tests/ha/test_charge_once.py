"""Charge once: asked for with the select, it runs the appliance and ends."""
from homeassistant.helpers import entity_registry as er

from custom_components.energy_management_system.const import DOMAIN, TARIFF_CONFIRM_SECONDS

from .conftest import PLUG, TARIFF, make_entry, run_cycles, set_sources, setup

# Cycles for a change of tariff period to be believed, and acted on.
TARIFF_CYCLES = TARIFF_CONFIRM_SECONDS // 10 + 3


def _entity(hass, entry, domain, suffix):
    (uid,) = entry.subentries
    return er.async_get(hass).async_get_entity_id(
        domain, DOMAIN, f"{DOMAIN}_{uid}_{suffix}"
    )


def _select(hass, entry):
    return hass.states.get(_entity(hass, entry, "select", "charge_once"))


async def _choose(hass, entry, option, suffix="charge_once"):
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": _entity(hass, entry, "select", suffix), "option": option},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_now_runs_the_appliance_and_off_puts_it_back(hass, freezer, calls):
    # No sun, everything imported: a partial_solar plug stays off.
    set_sources(hass, grid=500, house=500)
    entry = make_entry("partial_solar")
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == []
    assert _select(hass, entry).state == "off"

    await _choose(hass, entry, "now")
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == [("turn_on", PLUG)]
    assert _select(hass, entry).state == "now"
    assert _select(hass, entry).attributes["phase"] == "active"
    (uid,) = entry.subentries
    assert coordinator.data["decisions"][uid]["reason"] == "charge_once"
    # The mode itself was never touched.
    assert coordinator.appliance_mode(uid) == "partial_solar"

    await _choose(hass, entry, "off")
    await run_cycles(hass, freezer, calls, 3)
    assert calls.all == [("turn_on", PLUG), ("turn_off", PLUG)]
    assert _select(hass, entry).state == "off"


async def test_next_off_peak_waits_for_the_cheap_period_and_ends_with_it(hass, freezer, calls):
    set_sources(hass, grid=500, house=500, peak=True)
    entry = make_entry("partial_solar")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    await _choose(hass, entry, "next_off_peak")
    await run_cycles(hass, freezer, calls, 5)
    assert calls.all == []
    assert _select(hass, entry).attributes["phase"] == "waiting"

    hass.states.async_set(TARIFF, "off")
    await run_cycles(hass, freezer, calls, TARIFF_CYCLES)
    assert calls.all == [("turn_on", PLUG)]
    assert _select(hass, entry).attributes["phase"] == "active"

    hass.states.async_set(TARIFF, "on")
    await run_cycles(hass, freezer, calls, TARIFF_CYCLES)
    assert calls.all == [("turn_on", PLUG), ("turn_off", PLUG)]
    assert _select(hass, entry).state == "off"
    assert _select(hass, entry).attributes["phase"] == "idle"


async def test_a_requested_charge_survives_a_reload(hass, freezer, calls):
    set_sources(hass, grid=500, house=500, peak=True)
    entry = make_entry("partial_solar")
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    await _choose(hass, entry, "next_off_peak")

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    reloaded = hass.data[DOMAIN][entry.entry_id]
    assert reloaded is not coordinator
    await run_cycles(hass, freezer, calls, 2)
    assert _select(hass, entry).state == "next_off_peak"
    assert _select(hass, entry).attributes["phase"] == "waiting"
    assert calls.all == []


async def test_a_mode_chosen_by_hand_ends_the_charge(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("partial_solar")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    await _choose(hass, entry, "now")
    await run_cycles(hass, freezer, calls, 3)
    assert _select(hass, entry).state == "now"

    await _choose(hass, entry, "full_solar", suffix="mode")
    await run_cycles(hass, freezer, calls, 3)
    assert _select(hass, entry).state == "off"
    assert calls.all == [("turn_on", PLUG), ("turn_off", PLUG)]


async def test_an_unmanaged_appliance_is_not_charged_once(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("unmanaged")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    await _choose(hass, entry, "now")
    await run_cycles(hass, freezer, calls, 3)
    assert _select(hass, entry).state == "off"
    assert calls.all == []


async def test_next_off_peak_is_not_offered_on_a_single_tariff(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("partial_solar", entry_data={"peak_tariff_sensor": None})
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    assert _select(hass, entry).attributes["options"] == ["off", "now"]


async def test_the_settings_are_kept(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    hass.states.async_set("sensor.car_battery", "50")
    entry = make_entry("partial_solar", ev_soc_sensor="sensor.car_battery")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    for suffix, value in (("charge_once_soc", 80), ("charge_once_hours", 4)):
        entity_id = _entity(hass, entry, "number", suffix)
        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True,
        )
        await hass.async_block_till_done()
        assert float(hass.states.get(entity_id).state) == value
    (subentry,) = entry.subentries.values()
    assert subentry.data["charge_once_soc"] == 80
    assert subentry.data["charge_once_hours"] == 4
