"""Fixtures for the tests that run the integration inside Home Assistant.

These need ``pytest-homeassistant-custom-component`` (see
``tests/ha/requirements.txt``). Without it the directory is not collected
(``tests/conftest.py``), so ``python -m pytest tests`` keeps working with
pytest alone.
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
    mock_component,
)

from custom_components.energy_management_system.const import DOMAIN

GRID = "sensor.grid"
SOLAR = "sensor.solar"
TARIFF = "binary_sensor.peak_tariff"
PLUG = "switch.plug"
PLUG_POWER = "sensor.plug_power"

CYCLE = timedelta(seconds=10)


@pytest.fixture(autouse=True)
def _enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load the integration from custom_components/."""


@pytest.fixture(autouse=True)
def _no_frontend(hass: HomeAssistant):
    """Stand in for the frontend, which is not installed in the test run.

    The integration depends on it for the dashboard card only; the card's
    registration is patched out and the dependency counts as set up.
    """
    for component in ("http", "frontend", "websocket_api"):
        mock_component(hass, component)
    with patch(
        "custom_components.energy_management_system.async_setup_card",
        AsyncMock(),
    ):
        yield


def set_power(hass: HomeAssistant, entity_id: str, watts: float | str) -> None:
    hass.states.async_set(
        entity_id, str(watts), {"device_class": "power", "unit_of_measurement": "W"}
    )


def set_sources(
    hass: HomeAssistant, *, grid=500.0, solar=0.0, house=500.0, peak=True,
    plug="off", plug_power=0.0,
) -> None:
    """A whole house: every source the entry below reads.

    ``house`` is what the house draws, for the reader: EMS has no sensor for
    it and works it out from the grid and what it manages.
    """
    set_power(hass, GRID, grid)
    set_power(hass, SOLAR, solar)
    hass.states.async_set(TARIFF, "on" if peak else "off")
    hass.states.async_set(PLUG, plug)
    set_power(hass, PLUG_POWER, plug_power)


class Calls:
    """The switch commands EMS sent, in order: ``[("turn_on", "switch.plug")]``.

    Read off the bus, so it does not matter who handles the service (the
    integration's own switch platform registers the real ``switch`` services,
    which do nothing for an entity that is only a state here). A command
    also moves the entity's state, as a real switch would.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._calls: list[tuple[str, str]] = []
        # The services must exist before the integration is set up.
        async_mock_service(hass, "switch", "turn_on")
        async_mock_service(hass, "switch", "turn_off")

        @callback
        def _on_call(event) -> None:
            if event.data.get("domain") != "switch":
                return
            entity_ids = event.data.get("service_data", {}).get("entity_id")
            for entity_id in [entity_ids] if isinstance(entity_ids, str) else entity_ids or []:
                service = event.data["service"]
                self._calls.append((service, entity_id))
                hass.states.async_set(entity_id, "on" if service == "turn_on" else "off")

        hass.bus.async_listen(EVENT_CALL_SERVICE, _on_call)

    @property
    def all(self) -> list[tuple[str, str]]:
        return list(self._calls)


@pytest.fixture
def calls(hass: HomeAssistant) -> Calls:
    return Calls(hass)


def make_entry(
    mode: str = "forced", *, auto_switching: bool = True, entry_data: dict | None = None,
    **appliance,
) -> MockConfigEntry:
    """An entry with one on/off appliance of 6 A on ``switch.plug``."""
    data = {
        "name": "Plug",
        "entity_id": PLUG,
        "power_sensor": PLUG_POWER,
        "fixed_current": 6.0,
        "priority": 100,
        "runtime_mode": mode,
        "hysteresis_on_off_seconds": 0,
    }
    data.update(appliance)
    return MockConfigEntry(
        domain=DOMAIN,
        title="EMS",
        data={
            "grid_export_sensor": GRID,
            "solar_production_sensor": SOLAR,
            "peak_tariff_sensor": TARIFF,
            **(entry_data or {}),
        },
        options={"auto_switching": auto_switching},
        subentries_data=[
            ConfigSubentryData(
                data=data, subentry_type="appliance", title="Plug", unique_id=None
            )
        ],
    )


def form_input(result: dict, values: dict) -> dict:
    """``values`` as the form in ``result`` sends them: in its sections."""
    out: dict = {}
    for marker, field in result["data_schema"].schema.items():
        name = str(marker)
        if isinstance(field, section):
            keys = {str(key) for key in field.schema.schema}
            out[name] = {key: value for key, value in values.items() if key in keys}
        elif name in values:
            out[name] = values[name]
    assert set(values) == {
        key for name, value in out.items()
        for key in (value if isinstance(value, dict) else [name])
    }
    return out


def form_values(result: dict) -> dict:
    """What the form in ``result`` is filled in with, sections and all."""
    out: dict = {}

    def add(schema) -> None:
        for marker, field in schema.schema.items():
            if isinstance(field, section):
                add(field.schema)
            elif marker.default is not vol.UNDEFINED:
                out[str(marker)] = marker.default()
            else:
                out[str(marker)] = (marker.description or {}).get("suggested_value")

    add(result["data_schema"])
    return out


async def setup(hass: HomeAssistant, entry: MockConfigEntry):
    """Set the entry up and return its control coordinator."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


async def run_cycles(hass: HomeAssistant, freezer, calls: Calls, n: int = 1) -> None:
    """Let ``n`` control cycles pass."""
    for _ in range(n):
        freezer.tick(CYCLE)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
