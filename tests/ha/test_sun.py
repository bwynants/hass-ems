"""The battery's sun plan follows how today's sun has gone so far."""
from datetime import datetime, timedelta

import pytest
from homeassistant.util import dt as dt_util

from custom_components.energy_management_system.ems_core import HourProfile
from custom_components.energy_management_system.sun import SunPlanner


def _planner(hass, produced_share: float | None):
    """A planner at 11:00 on a day forecast at 4 kW from 8 to 16 h, over a
    house that draws 1 kW. ``produced_share`` is what the panels gave of the
    forecast in the three hours behind it; None leaves them unobserved."""
    tz = dt_util.get_default_time_zone()
    day = datetime(2026, 6, 2, tzinfo=tz)
    solar = {dt_util.as_utc(day.replace(hour=h)): 4000.0 for h in range(8, 17)}
    planner = SunPlanner(hass, "test")
    for weekday in range(7):
        for hour in range(24):
            planner.house.buckets[(weekday, hour)] = [1000.0, 4]
    planner.accuracy.note_forecast(day.replace(hour=5), solar)
    if produced_share is not None:
        for hour in (8, 9, 10):
            for step in range(360):
                planner.accuracy.observe(
                    day.replace(hour=hour) + timedelta(seconds=10 * step),
                    4000.0 * produced_share, 10,
                )
    now = day.replace(hour=11)
    planner.forecast_now = solar
    planner.share = planner.accuracy.summary(now.date())
    planner.today = planner.accuracy.today_ratio(now)
    return planner, now


async def test_without_a_ratio_the_learned_share_stands(hass):
    planner, now = _planner(hass, None)
    plan = planner.battery_plan(now, 5.0, 10.0, 50.0, 100.0)
    assert plan["today_ratio"] is None and plan["share_today"] == plan["share"] == 0.7
    # Six hours of 0.7 × 4 − 1 kW.
    assert plan["expected_kwh"] == pytest.approx(6 * 1.8)
    assert {hour["share"] for hour in plan["hours"]} == {0.7}


async def test_a_dull_morning_lowers_what_the_afternoon_is_counted_for(hass):
    planner, now = _planner(hass, 0.3)
    plan = planner.battery_plan(now, 5.0, 10.0, 50.0, 100.0)
    assert plan["today_ratio"] == 0.3 and plan["share_today"] == 0.5
    assert plan["share"] == 0.7                       # the learned share itself
    # Six hours of 0.5 × 4 − 1 kW: under 6 kWh where 10.8 was counted on.
    assert plan["expected_kwh"] == pytest.approx(6 * 1.0)


async def test_a_bright_morning_raises_it_to_at_most_the_forecast(hass):
    planner, now = _planner(hass, 1.6)
    plan = planner.battery_plan(now, 5.0, 10.0, 50.0, 100.0)
    assert plan["share_today"] == 1.0
    assert plan["expected_kwh"] == pytest.approx(6 * 3.0)
