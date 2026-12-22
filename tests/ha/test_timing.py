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


def known_to_fail(when, reason: str) -> list:
    """The matrix, with the cases ``when(phase, lag)`` marked as a known fault.

    Strict: a case that starts to pass has to be taken off the list.
    """
    return [
        pytest.param(
            phase, lag, id=f"phase{phase}-lag{lag}",
            marks=[pytest.mark.xfail(strict=True, reason=reason)] if when(phase, lag) else [],
        )
        for phase, lag in MATRIX
    ]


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
SHED_MATRIX = known_to_fail(
    lambda phase, lag: (phase, lag) == (0, 20), "meter as late as the settle time"
)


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


# ---- with a home battery ------------------------------------------------------
# Month peak 5.0 kW: High 4.7, shed limit 4.6. The battery is under its
# reserve, so it only answers a peak, and it gives 1.8 kW at most. The
# plug is off (it waits for sun there is none of).

def battery_house(hass, freezer, calls, phase, lag, **battery) -> House:
    return House(
        hass, freezer, calls, phase=phase, lag=lag, month_max=5.0, mode="full_solar",
        battery={"max_discharge_w": 1800, **battery},
    )


async def held_quarter(hass, freezer, calls, phase, lag) -> House:
    # 4.5 kW all along; at 10:25 the house goes to 5.8 kW, about 1 kW more
    # than the quarter has room for. The battery can cover that. In the
    # second quarter of the run: by then EMS knows how late the meter is.
    house = battery_house(hass, freezer, calls, phase, lag)
    await house.start(at(8), house_kw=4.5, plug_on=False)
    await house.run(1020 - phase)
    await house.run(330, house_kw=5.8)                   # past 10:30
    return house


# The demand side sees the new load before the controller has had a cycle
# to say that the battery will answer it: High and Critical are on for one
# cycle. Only with both loops in the same second and the meter on time
# does the controller come first.
QUIET_MATRIX = known_to_fail(
    lambda phase, lag: (phase, lag) != (0, 0),
    "judged before the controller has answered with the battery",
)


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_the_battery_holds_the_quarter(hass, freezer, calls, phase, lag):
    # With the meter and the battery's own sensors a cycle or more late,
    # the controller sees its own discharge two cycles after ordering it.
    # It ordered more, then saw too much and ordered nothing: full power
    # and nothing in turn, about once a minute, and a quarter over High.
    house = await held_quarter(hass, freezer, calls, phase, lag)
    timing.the_quarter_ends_under_high(house)
    timing.the_discharge_does_not_swing(house)


@pytest.mark.parametrize(("phase", "lag"), QUIET_MATRIX)
async def test_a_quarter_the_battery_holds_raises_no_flag(hass, freezer, calls, phase, lag):
    house = await held_quarter(hass, freezer, calls, phase, lag)
    timing.no_flag(house)


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_a_quarter_the_battery_cannot_hold_is_announced(hass, freezer, calls, phase, lag):
    # The same quarter with a battery of 500 W: it gives what it has, and
    # the quarter still ends over High.
    house = battery_house(hass, freezer, calls, phase, lag, max_discharge_w=500)
    await house.start(at(8), house_kw=4.5, plug_on=False)
    await house.run(120 - phase)
    await house.run(330, house_kw=5.8)
    timing.a_quarter_over_high_is_announced(house)


@pytest.mark.parametrize(("phase", "lag"), MATRIX, ids=IDS)
async def test_the_ceilings_with_a_battery_are_the_meters(hass, freezer, calls, phase, lag):
    # Hogeheide, 21 December 2026, 23:00: the battery discharges for a
    # peak through the end of a quarter. What it gave is taken off the
    # ceilings; taken off over another time left than the ceilings were
    # worked out for, the ceiling came out at -69 A.
    house = battery_house(hass, freezer, calls, phase, lag)
    await house.start(at(8), house_kw=4.5, plug_on=False)
    await house.run(120)
    await house.run(1260, house_kw=5.8)                  # to 10:31
    assert max(s.discharged_kws for s in house.samples) > 100, house.describe()
    timing.ceilings_follow_the_meter(house, since=at(16))
