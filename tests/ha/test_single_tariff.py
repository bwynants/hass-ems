"""A contract with a single tariff: no peak-tariff sensor is configured."""
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.energy_management_system.const import DOMAIN

from .conftest import PLUG, make_entry, run_cycles, set_sources, setup

SINGLE = {"peak_tariff_sensor": None}


def _mode_select(hass, entry):
    uid = next(iter(entry.subentries))
    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, f"{DOMAIN}_{uid}_mode"
    )
    return entity_id, hass.states.get(entity_id)


def _issues(hass):
    return [
        issue for (domain, _), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue.translation_key == "off_peak_single_tariff"
    ]


async def test_off_peak_appliance_does_not_charge_from_the_grid(hass, freezer, calls):
    # Running, no sun, everything imported. With a tariff sensor reading
    # off-peak this is a night charge that stays on (test_tariff_and_grid).
    # On a single tariff there is no cheap period: it follows the surplus,
    # there is none, it is switched off.
    set_sources(hass, grid=1900, house=1900, plug="on", plug_power=1380)
    coordinator = await setup(hass, make_entry("off_peak", entry_data=SINGLE))
    await run_cycles(hass, freezer, calls, 30)
    assert calls.all == [("turn_off", PLUG)]
    assert coordinator.data["active_appliances"] == []


async def test_off_peak_appliance_starts_on_its_surplus_threshold(hass, freezer, calls):
    # 3 A of surplus for a 6 A plug with a threshold of 2 A. That is under the
    # break-even the off-peak mode would compute from a night price (4.3 A),
    # and over the threshold of the surplus mode it is run in: it starts.
    set_sources(hass, grid=-690, solar=1190, house=500)
    entry = make_entry("off_peak", entry_data=SINGLE, partial_min_excess_amps=2.0)
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 30)
    assert calls.all == [("turn_on", PLUG)]
    assert coordinator.data["active_appliances"] == ["Plug"]


async def test_off_peak_appliance_is_shown_as_partial_solar_and_reported(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("off_peak", entry_data=SINGLE)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    _, state = _mode_select(hass, entry)
    assert state.state == "partial_solar"
    assert "off_peak" not in state.attributes["options"]
    issues = _issues(hass)
    assert len(issues) == 1
    assert issues[0].translation_placeholders == {"appliance": "Plug"}


async def test_choosing_another_mode_clears_the_report(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("off_peak", entry_data=SINGLE)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    entity_id, _ = _mode_select(hass, entry)
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": entity_id, "option": "full_solar"}, blocking=True,
    )
    await run_cycles(hass, freezer, calls, 2)
    assert _mode_select(hass, entry)[1].state == "full_solar"
    assert _issues(hass) == []


async def test_other_modes_are_not_reported_on_a_single_tariff(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("forced", entry_data=SINGLE)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    assert _mode_select(hass, entry)[1].state == "forced"
    assert _issues(hass) == []


async def test_with_a_tariff_sensor_off_peak_is_offered(hass, freezer, calls):
    set_sources(hass, grid=500, house=500)
    entry = make_entry("off_peak")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    _, state = _mode_select(hass, entry)
    assert state.state == "off_peak"
    assert "off_peak" in state.attributes["options"]
    assert _issues(hass) == []
