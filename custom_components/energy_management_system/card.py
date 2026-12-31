"""The EMS dashboard cards: served by the integration, with their data API.

The cards (``www/ems-card.js``, ``www/ems-flow-card.js`` and the six in
``www/ems-more-cards.js``) are loaded into
every frontend page through ``add_extra_js_url``, so installing the
integration is all it takes — there is no dashboard resource to add. They
need no configuration either: the ``layout`` command below tells them which
entities belong to an EMS entry, by their registry ids, so renamed entities
keep working.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.loader import async_get_integration
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN, CONF_NAME, CONF_PRIORITY, CONF_ENTITY_ID, CONF_FIXED_AMPS, CONF_FIXED_CURRENT,
    CONF_POWER_SENSOR, CONF_EV_SOC_SENSOR, CONF_CONNECTED_SENSOR,
    CONF_PEAK_TARIFF_SENSOR, DEFAULT_PRIORITY, get_appliances, get_battery,
    CONF_BATTERY_SOC_SENSOR, CONF_SOLAR_PRODUCTION, CONF_GRID_EXPORT, CONF_VOLTAGE,
    DEFAULT_VOLTAGE, CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR,
    CONF_DEMAND_POWER_CONSUMED_SENSOR,
)
from . import ems_core

_WWW = Path(__file__).parent / "www"
# url -> file, for every card the integration ships.
CARD_FILES = {
    f"/{DOMAIN}/ems-card.js": _WWW / "ems-card.js",
    f"/{DOMAIN}/ems-flow-card.js": _WWW / "ems-flow-card.js",
    f"/{DOMAIN}/ems-more-cards.js": _WWW / "ems-more-cards.js",
}
_SETUP_FLAG = f"{DOMAIN}_card_registered"

# (key the card uses, entity domain, unique-id suffix) of the entry-wide
# entities. The suffixes are the ones the platforms build their unique ids on.
_ENTRY_ENTITIES = (
    ("status", "sensor", "status"),
    ("spare_amps", "sensor", "spare_amps"),
    ("spare_power", "sensor", "spare_kw"),
    ("managed_amps", "sensor", "managed_consumption_amps"),
    ("managed_power", "sensor", "managed_consumption_power"),
    ("estimate", "sensor", "estimate"),
    ("month_max", "sensor", "month_max"),
    ("high_limit", "sensor", "high_limit"),
    ("critical_limit", "sensor", "critical_limit"),
    ("shed_limit", "sensor", "shed_limit"),
    ("projected_ceiling", "sensor", "projected_ceiling"),
    ("peak_ceiling", "sensor", "peak_ceiling"),
    ("max_power_to_peak", "sensor", "max_power_to_peak"),
    ("demand_high", "binary_sensor", "high"),
    ("demand_critical", "binary_sensor", "critical"),
    ("auto_switching", "switch", "auto_switching"),
)
# The same per appliance (suffix on the appliance's subentry id).
_APPLIANCE_ENTITIES = (
    ("status", "sensor", "status"),
    ("mode", "select", "mode"),
    ("not_consuming", "binary_sensor", "not_consuming"),
    ("force_charging", "binary_sensor", "force_charging"),
    ("force_charge_below", "number", "force_charge_below_soc"),
    ("charge_once", "select", "charge_once"),
)
# The home battery's entities (suffix on its subentry id).
_BATTERY_ENTITIES = (
    ("status", "sensor", "battery_status"),
    ("mode", "select", "battery_mode"),
    ("charge_once", "select", "charge_once"),
    ("reserve", "number", "battery_reserve_soc"),
    ("critical_reserve", "number", "battery_critical_soc"),
    ("room_for_sun", "select", "battery_room_for_sun"),
    ("expected_sun", "sensor", "battery_expected_sun"),
    ("offpeak_discharge", "select", "battery_offpeak_discharge"),
    ("boost_floor", "number", "battery_boost_soc"),
)
# The appliance's own (configured) entities the card shows.
_APPLIANCE_SOURCES = (
    ("switch", CONF_ENTITY_ID),
    ("setpoint", CONF_FIXED_AMPS),
    ("power", CONF_POWER_SENSOR),
    ("soc", CONF_EV_SOC_SENSOR),
    ("connected", CONF_CONNECTED_SENSOR),
)


async def async_setup_card(hass: HomeAssistant) -> None:
    """Serve the card and register its commands; once per Home Assistant run."""
    if hass.data.get(_SETUP_FLAG):
        return
    hass.data[_SETUP_FLAG] = True

    await hass.http.async_register_static_paths([
        StaticPathConfig(url, str(path), cache_headers=False)
        for url, path in CARD_FILES.items()
    ])
    # The version in the URL makes browsers fetch a card again after an
    # update instead of running a cached copy against a newer backend.
    integration = await async_get_integration(hass, DOMAIN)
    for url in CARD_FILES:
        frontend.add_extra_js_url(hass, f"{url}?v={integration.version}")

    websocket_api.async_register_command(hass, ws_layout)
    websocket_api.async_register_command(hass, ws_activity)
    websocket_api.async_register_command(hass, ws_forecast)


def _registered(ent_reg: er.EntityRegistry, specs, owner_id: str) -> dict[str, str]:
    """key -> entity_id for the entities of one owner that exist."""
    found = {}
    for key, domain, suffix in specs:
        entity_id = ent_reg.async_get_entity_id(domain, DOMAIN, f"{DOMAIN}_{owner_id}_{suffix}")
        if entity_id:
            found[key] = entity_id
    return found


def build_layout(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Every loaded EMS entry with its entities and appliances."""
    ent_reg = er.async_get(hass)
    entries = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id not in hass.data.get(DOMAIN, {}):
            continue
        appliances = []
        for app in get_appliances(entry):
            entities = _registered(ent_reg, _APPLIANCE_ENTITIES, app["subentry_id"])
            for key, conf_key in _APPLIANCE_SOURCES:
                if app.get(conf_key):
                    entities[key] = app[conf_key]
            appliances.append({
                "id": app["subentry_id"],
                "name": app.get(CONF_NAME),
                "priority": app.get(CONF_PRIORITY, DEFAULT_PRIORITY),
                # An on/off appliance: no setpoint entity, a stated current.
                "fixed_current": (
                    None if app.get(CONF_FIXED_AMPS) else app.get(CONF_FIXED_CURRENT)
                ),
                "entities": entities,
            })
        appliances.sort(key=lambda a: (a["priority"], a["name"] or ""))
        battery = None
        batt = get_battery(entry)
        if batt is not None:
            entities = _registered(ent_reg, _BATTERY_ENTITIES, batt["subentry_id"])
            if batt.get(CONF_BATTERY_SOC_SENSOR):
                entities["soc"] = batt[CONF_BATTERY_SOC_SENSOR]
            battery = {
                "id": batt["subentry_id"],
                "name": batt.get(CONF_NAME),
                "priority": batt.get(CONF_PRIORITY, DEFAULT_PRIORITY),
                "entities": entities,
            }
        config = {**entry.data, **entry.options}
        entries.append({
            "entry_id": entry.entry_id,
            "title": entry.title,
            "modes": ems_core.modes_for(bool(config.get(CONF_PEAK_TARIFF_SENSOR))),
            # The meter's own sensors, for the flow card: what the panels
            # produce and what the house takes from the grid (+) or gives (-).
            "sources": {
                key: config[conf_key]
                for key, conf_key in (
                    ("solar", CONF_SOLAR_PRODUCTION), ("grid", CONF_GRID_EXPORT),
                    ("voltage", CONF_VOLTAGE),
                    # The meter's running average of the quarter and its
                    # power, for the quarter and month-peak cards: their
                    # history is the meter's, not EMS's.
                    ("quarter_average", CONF_DEMAND_POWER_CURRENT_PEAK_SENSOR),
                    ("power", CONF_DEMAND_POWER_CONSUMED_SENSOR),
                )
                if config.get(conf_key)
            },
            # For an appliance without a power sensor: its current times the
            # voltage, this one where no voltage sensor is configured.
            "voltage": DEFAULT_VOLTAGE,
            "entities": _registered(ent_reg, _ENTRY_ENTITIES, entry.entry_id),
            "appliances": appliances,
            "battery": battery,
        })
    return entries


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/layout"})
@callback
def ws_layout(hass: HomeAssistant, connection, msg) -> None:
    """Which entities make up each EMS entry (for the card)."""
    connection.send_result(msg["id"], {"entries": build_layout(hass)})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/activity",
    vol.Required("entry_id"): str,
    vol.Optional("limit", default=10): vol.All(int, vol.Range(min=1, max=300)),
})
@callback
def ws_activity(hass: HomeAssistant, connection, msg) -> None:
    """The newest decision-log entries and the open repairs issues."""
    coordinator = hass.data.get(DOMAIN, {}).get(msg["entry_id"])
    if coordinator is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown EMS entry")
        return
    newest = list(coordinator.decision_log.entries)[-msg["limit"]:]
    connection.send_result(msg["id"], {
        "log": [
            {**entry, "time": entry["time"].isoformat()} for entry in reversed(newest)
        ],
        "issues": [
            {"key": key, **placeholders}
            for key, placeholders in coordinator.issues.active_details
        ],
    })


def build_forecast(sun, local_now) -> dict[str, Any]:
    """Today's solar forecast against what came, hour by hour.

    ``sun`` is the entry's ``SunPlanner`` (None while it has none). The
    hours are the ones with sun in the forecast; an hour's forecast is the
    one that stood when the hour began (see ``ForecastAccuracy``).
    """
    if sun is None:
        return {"available": False, "hours": []}
    today = local_now.date().isoformat()
    hours = [
        {
            "hour": hour,
            "forecast_wh": round(record.get("forecast", 0.0)),
            "actual_wh": round(record.get("actual", 0.0)),
            # Seconds of the hour that were measured: under a full hour the
            # production is of part of it.
            "seen": round(record.get("seen", 0.0)),
        }
        for hour, record in sorted((sun.accuracy.hourly.get(today) or {}).items())
    ]
    share = sun.share or {}
    return {
        "available": True,
        "day": today,
        "hour": local_now.hour,
        "hours": hours,
        # Produced ÷ forecast over the last finished hours, or None.
        "today": sun.today,
        "share": share.get("share"),
        "share_learned": bool(share.get("learned")),
        "typical": share.get("typical"),
        "days": share.get("days"),
    }


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/forecast",
    vol.Required("entry_id"): str,
})
@callback
def ws_forecast(hass: HomeAssistant, connection, msg) -> None:
    """Today's solar forecast against the production, per hour."""
    coordinator = hass.data.get(DOMAIN, {}).get(msg["entry_id"])
    if coordinator is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "Unknown EMS entry")
        return
    connection.send_result(msg["id"], build_forecast(coordinator.sun, dt_util.now()))
