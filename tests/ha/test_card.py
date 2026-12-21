"""The dashboard cards' data: which entities, and the forecast per hour."""
from datetime import datetime, timezone

from custom_components.energy_management_system import card

from .conftest import make_entry, set_sources, setup

AVERAGE = "sensor.quarter_average"
POWER_NOW = "sensor.power_now"
MONTH_MAX = "sensor.month_max"


async def test_the_layout_names_the_meters_own_sensors(hass, calls):
    """The quarter and month-peak cards draw the meter's running average:
    its history is the meter's, not EMS's."""
    set_sources(hass)
    for entity_id in (AVERAGE, POWER_NOW, MONTH_MAX):
        hass.states.async_set(entity_id, "1.0", {"unit_of_measurement": "kW"})
    await setup(hass, make_entry("forced", entry_data={
        "demand_power_current_peak_sensor": AVERAGE,
        "demand_power_consumed_sensor": POWER_NOW,
        "demand_month_max_sensor": MONTH_MAX,
    }))
    (entry,) = card.build_layout(hass)
    assert entry["sources"]["quarter_average"] == AVERAGE
    assert entry["sources"]["power"] == POWER_NOW
    assert entry["sources"]["grid"] == "sensor.grid"


async def test_without_demand_sensors_the_layout_leaves_them_out(hass, calls):
    set_sources(hass)
    await setup(hass, make_entry("forced"))
    (entry,) = card.build_layout(hass)
    assert "quarter_average" not in entry["sources"]


async def test_the_forecast_of_today_per_hour(hass, calls):
    set_sources(hass)
    coordinator = await setup(hass, make_entry("forced"))
    now = datetime(2026, 12, 21, 13, 30, tzinfo=timezone.utc)
    assert card.build_forecast(None, now) == {"available": False, "hours": []}

    sun = coordinator.sun
    sun.accuracy.hourly = {
        "2026-12-21": {
            11: {"forecast": 700.4, "actual": 380.2, "seen": 3600.0},
            10: {"forecast": 420.0, "actual": 300.0, "seen": 3600.0},
        },
        "2026-12-20": {12: {"forecast": 900.0, "actual": 100.0, "seen": 3600.0}},
    }
    sun.today = {"ratio": 0.61, "hours": 2}
    sun.share = {"share": 0.55, "learned": True, "typical": 0.8, "days": 14}
    data = card.build_forecast(sun, now)
    assert data["available"] and data["day"] == "2026-12-21" and data["hour"] == 13
    assert data["hours"] == [
        {"hour": 10, "forecast_wh": 420, "actual_wh": 300, "seen": 3600},
        {"hour": 11, "forecast_wh": 700, "actual_wh": 380, "seen": 3600},
    ]
    assert data["today"] == {"ratio": 0.61, "hours": 2}
    assert (data["share"], data["share_learned"], data["days"]) == (0.55, True, 14)
