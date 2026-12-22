"""The peak scenarios, with the loops out of step and the meter late.

Every scenario runs for each phase of the demand side against the
controller and each lag of the meter (see ``timing.py``), and is judged
on rules that must hold whatever the timing.
"""
from datetime import datetime, timezone

import pytest

from . import timing
from .timing import LAGS, PHASES, House

MATRIX = [(phase, lag) for lag in LAGS for phase in PHASES]
IDS = [f"phase{phase}-lag{lag}" for phase, lag in MATRIX]


def at(minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, 14, 10, minute, second, tzinfo=timezone.utc)


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_the_demand_side_runs_out_of_step(hass, freezer, calls, phase, lag):
    # The harness itself: the phase asked for is the phase that runs.
    house = House(hass, freezer, calls, phase=phase, lag=lag)
    await house.start(at(2), house_kw=0.5)
    await house.run(60)
    timing.loops_are_out_of_step(house)


# The settle time after a shed (SHED_SETTLE_SECONDS, 20 s) is as long as
# this meter is late: the demand side that runs in the controller's own
# second judges the last reading that still holds the plug, and High comes
# on in a quarter that ends under it. A meter later than 20 s fails here at
# every phase.
SHED_MATRIX = [
    pytest.param(
        phase, lag, id=f"phase{phase}-lag{lag}",
        marks=[pytest.mark.xfail(strict=True, reason="meter as late as the settle time")]
        if (phase, lag) == (0, 20) else [],
    )
    for phase, lag in MATRIX
]


@pytest.mark.parametrize(("phase", "lag"), SHED_MATRIX)
async def test_a_shed_in_time_raises_no_flag(hass, freezer, calls, phase, lag):
    # Hogeheide, 21 December 2026, 22:41. A plug of 1.38 kW in a house of
    # 1.62 kW; at 10:10 another 1.6 kW comes on in the house. The plug is
    # shed and the house alone ends the quarter under High.
    house = House(hass, freezer, calls, phase=phase, lag=lag)
    await house.start(at(8), house_kw=1.62)
    await house.run(120 - phase)
    await house.run(330, house_kw=3.22)                  # past 10:15
    assert house.shed_at() is not None, house.describe()
    timing.no_flag_in_a_quarter_that_was_saved(house)


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_a_quiet_quarter_raises_no_flag(hass, freezer, calls, phase, lag):
    # Nothing happens: the plug runs in a quiet house, into the next quarter.
    house = House(hass, freezer, calls, phase=phase, lag=lag)
    await house.start(at(8), house_kw=1.0)
    await house.run(600)                                 # to 10:18
    assert house.shed_at() is None, house.describe()
    timing.no_flag_in_a_quarter_that_was_saved(house)


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_the_ceilings_are_the_meters(hass, freezer, calls, phase, lag):
    # Across a quarter's end and with a load that comes and goes: the
    # ceilings the controller judges on are ones that were true.
    house = House(hass, freezer, calls, phase=phase, lag=lag)
    await house.start(at(8), house_kw=1.0)
    await house.run(660)                                 # to 10:19
    await house.run(240, house_kw=2.2)
    await house.run(480, house_kw=1.0)                   # to 10:31
    timing.ceilings_follow_the_meter(house, since=at(16))


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_a_quarter_the_house_loses_is_announced(hass, freezer, calls, phase, lag):
    # The house alone goes over Critical. The plug is shed, and once the
    # meter has seen that, Critical must come on: the settle time after a
    # shed may not swallow a real alarm.
    house = House(hass, freezer, calls, phase=phase, lag=lag)
    await house.start(at(8), house_kw=1.62)
    await house.run(120 - phase)
    await house.run(330, house_kw=5.5)
    timing.a_lost_quarter_is_announced(house, within_seconds=60)
