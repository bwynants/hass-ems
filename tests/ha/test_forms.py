"""The set-up forms: their sections, what they store, and their texts."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import section

from custom_components.energy_management_system import config_flow as cf

from .conftest import form_input, form_values, make_entry, set_sources, setup

COMPONENT = Path(cf.__file__).parent
FORMS = [
    (cf._global_schema, cf._GLOBAL_SECTIONS, "config/step/user"),
    (cf._global_schema, cf._GLOBAL_SECTIONS, "options/step/user"),
    (cf._appliance_schema, cf._APPLIANCE_SECTIONS, "config_subentries/appliance/step/user"),
    (cf._appliance_schema, cf._APPLIANCE_SECTIONS,
     "config_subentries/appliance/step/reconfigure_basic"),
    (cf._battery_schema, cf._BATTERY_SECTIONS, "config_subentries/battery/step/entities"),
    (cf._battery_schema, cf._BATTERY_SECTIONS, "config_subentries/battery/step/reconfigure"),
]


@pytest.mark.parametrize(("build", "sections", "path"), FORMS)
def test_every_field_is_in_the_form_once_and_has_its_text(build, sections, path):
    schema = build(None)
    if path.endswith("battery/step/reconfigure"):
        # The option names of the battery's selects are in this form too.
        schema = schema.extend({
            vol.Optional(key): str for keys in cf._BATTERY_OPTION_KEYS.values() for key in keys
        })
    flat = [str(marker) for marker in schema.schema]
    form = cf._sectioned(schema, sections).schema
    loose = [str(m) for m, field in form.items() if not isinstance(field, section)]
    folded = {
        str(m): [str(k) for k in field.schema.schema]
        for m, field in form.items() if isinstance(field, section)
    }
    shown = loose + [key for keys in folded.values() for key in keys]
    assert sorted(shown) == sorted(flat)
    assert not set(sections) & set(flat)        # a section is no field
    for name in ("strings.json", "translations/en.json", "translations/nl.json"):
        texts = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
        for part in path.split("/"):
            texts = texts[part]
        assert set(texts["data"]) == set(loose)
        assert set(texts.get("data_description", {})) <= set(loose)
        assert list(texts["sections"]) == list(folded)
        for key, keys in folded.items():
            assert texts["sections"][key]["name"]
            assert set(texts["sections"][key]["data"]) == set(keys)
            assert set(texts["sections"][key].get("data_description", {})) <= set(keys)


def test_every_connection_type_has_its_text():
    for name in ("strings.json", "translations/en.json", "translations/nl.json"):
        texts = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
        assert set(texts["selector"]["connection_type"]["options"]) == set(cf.CONNECTION_FACTORS)


def test_a_section_is_open_only_while_something_in_it_must_be_filled_in():
    def folded(current):
        form = cf._sectioned(cf._battery_schema(current), cf._BATTERY_SECTIONS).schema
        return {str(m): f.options["collapsed"] for m, f in form.items() if isinstance(f, section)}

    assert folded(None) == {"control": False, "limits": True, "cost": True}
    assert folded({"power_entity": "number.x"})["control"] is True


async def test_the_general_form_stores_flat_and_saving_it_unchanged_changes_nothing(hass, calls):
    set_sources(hass)
    entry = make_entry("unmanaged", entry_data={
        "voltage": "sensor.volt", "cost_peak": "sensor.price", "main_fuse_amps": 25.0,
        "connection_type": "three_230",
        "peak_high_safety": 0.7,
    })
    await setup(hass, entry)
    before = dict(entry.data)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    filled = {k: v for k, v in form_values(result).items() if v is not None}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], form_input(result, filled)
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert {k: entry.data[k] for k in before} == before
    assert not any(isinstance(value, dict) for value in entry.data.values())

    # Cleared, each in a section of its own.
    for key in ("voltage", "cost_peak", "main_fuse_amps"):
        del filled[key]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], form_input(result, filled)
    )
    await hass.async_block_till_done()
    assert not {"voltage", "cost_peak", "main_fuse_amps"} & set(entry.data)
    assert entry.data["peak_high_safety"] == 0.7


async def test_the_set_up_form_stores_flat(hass, calls):
    set_sources(hass)
    result = await hass.config_entries.flow.async_init(cf.DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], form_input(result, {
        "grid_export_sensor": "sensor.grid", "solar_production_sensor": "sensor.solar",
        "peak_tariff_sensor": "binary_sensor.peak_tariff",
    }))
    assert result["type"] == "create_entry"
    assert result["data"]["peak_tariff_sensor"] == "binary_sensor.peak_tariff"
    assert result["data"]["peak_high_safety"] == cf.DEFAULT_PEAK_HIGH_SAFETY
    assert not set(cf._GLOBAL_SECTIONS) & set(result["data"])


async def test_an_appliance_is_added_and_an_error_keeps_what_was_filled_in(hass, calls):
    set_sources(hass)
    entry = make_entry("unmanaged")
    await setup(hass, entry)
    flows = hass.config_entries.subentries
    result = await flows.async_init((entry.entry_id, "appliance"), context={"source": "user"})
    values = {
        "name": "Charger", "entity_id": "switch.charger", "priority": 10,
        "idle_off_at_peak": False, "connected_sensor": "binary_sensor.car",
        "averaging_window_seconds": 60,
    }
    result = await flows.async_configure(result["flow_id"], form_input(result, values))
    assert result["errors"] == {"base": "setpoint_or_current"}
    kept = form_values(result)
    assert {key: kept[key] for key in values} == values

    result = await flows.async_configure(
        result["flow_id"], form_input(result, {**values, "fixed_current": 6.0})
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    stored = next(s.data for s in entry.subentries.values() if s.title == "Charger")
    assert {key: stored[key] for key in values} == values
    assert not set(cf._APPLIANCE_SECTIONS) & set(stored)


async def test_an_appliance_field_cleared_in_a_section_stays_cleared_over_an_error(hass, calls):
    set_sources(hass)
    entry = make_entry("full_solar", connected_sensor="binary_sensor.car",
                       partial_min_excess_amps=2.0)
    await setup(hass, entry)
    (uid,) = entry.subentries
    flows = hass.config_entries.subentries
    result = await flows.async_init(
        (entry.entry_id, "appliance"), context={"source": "reconfigure", "subentry_id": uid}
    )
    values = {k: v for k, v in form_values(result).items() if v is not None}
    assert values["connected_sensor"] == "binary_sensor.car"
    del values["connected_sensor"], values["fixed_current"]
    result = await flows.async_configure(result["flow_id"], form_input(result, values))
    assert result["errors"] == {"base": "setpoint_or_current"}
    assert form_values(result)["connected_sensor"] is None

    result = await flows.async_configure(
        result["flow_id"], form_input(result, {**values, "fixed_current": 6.0})
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    data = entry.subentries[uid].data
    assert "connected_sensor" not in data
    assert data["partial_min_excess_amps"] == 2.0
    # Not in the form, so kept.
    assert data["runtime_mode"] == "full_solar"
