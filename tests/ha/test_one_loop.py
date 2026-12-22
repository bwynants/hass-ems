"""One loop: the quarter is measured, decided on and judged in one cycle.

The demand side has no timer of its own. The controller steps it, and the
cases below are the ones in which that could go wrong.
"""
from datetime import datetime, timezone
from unittest.mock import patch

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers.update_coordinator import UpdateFailed

from .conftest import make_entry, run_cycles, set_sources, setup

AVERAGE = "sensor.quarter_average"
POWER = "sensor.power_now"
MONTH_MAX = "sensor.month_max"
DEMAND = {
    "demand_power_current_peak_sensor": AVERAGE,
    "demand_power_consumed_sensor": POWER,
    "demand_month_max_sensor": MONTH_MAX,
}


def meter(hass, average: float, power: float, month_max: float = 5.0) -> None:
    for entity_id, value in ((AVERAGE, average), (POWER, power), (MONTH_MAX, month_max)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )


def count_judging(demand) -> list:
    """Every time the demand side judges, the controller's data it got."""
    seen = []
    judge = demand.async_judge

    async def counted(control_data):
        seen.append(control_data)
        return await judge(control_data)

    demand.async_judge = counted
    return seen


async def test_the_controller_decides_on_this_cycles_reading(hass, freezer, calls):
    # The ceilings the controller uses are of the reading taken in its own
    # cycle, not of one the demand side took some seconds before.
    freezer.move_to(datetime(2026, 12, 14, 10, 5, 0, tzinfo=timezone.utc))
    set_sources(hass, grid=2000, house=2000)
    meter(hass, 0.6, 2.0)
    coordinator = await setup(hass, make_entry("unmanaged", entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 2)            # to 10:05:20

    used = []
    ceilings = coordinator._ceilings                     # noqa: SLF001

    def note(now, voltage):
        used.append((coordinator._demand_data()["high_ceiling"], now))   # noqa: SLF001
        return ceilings(now, voltage)

    coordinator._ceilings = note                         # noqa: SLF001
    meter(hass, 1.2, 2.0)                                # the meter moves on
    await run_cycles(hass, freezer, calls, 1)            # 10:05:30, 570 s left

    high_ceiling, _ = used[-1]
    assert round(high_ceiling, 3) == round((4.6 - 1.2) * 900 / 570, 3)
    # And that is what is published at the end of the same cycle.
    assert coordinator.demand_coordinator.data["high_ceiling"] == high_ceiling
    assert coordinator.demand_coordinator.data["seconds_left"] == 570


async def test_a_refresh_between_two_cycles_judges_nothing(hass, freezer, calls):
    # A tariff entity changes, a mode is chosen: the controller decides
    # again at once. The announcements and the stale check count cycles of
    # ten seconds, so that refresh takes no reading and judges nothing.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=6000, house=6000)
    meter(hass, 4.5, 6.0)
    coordinator = await setup(hass, make_entry("unmanaged", entry_data=DEMAND))
    demand = coordinator.demand_coordinator
    await run_cycles(hass, freezer, calls, 3)
    judged = count_judging(demand)
    reading = demand.reading
    state = demand._alert_state                          # noqa: SLF001

    for _ in range(3):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert judged == []
    assert demand.reading is reading
    assert demand._alert_state is state                  # noqa: SLF001

    await run_cycles(hass, freezer, calls, 1)
    assert len(judged) == 1


async def test_a_control_cycle_that_fails_still_judges_the_quarter(hass, freezer, calls):
    # A plug EMS runs holds High back: it will be shed first. With the
    # controller failing nobody sheds it, and High must come.
    # Month peak 3.67 kW: High 3.37, Critical 3.47.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=3000, house=1620, plug="on", plug_power=1380)
    meter(hass, 1.9, 3.0, 3.67)
    coordinator = await setup(hass, make_entry("forced", entry_data={
        **DEMAND, "minimal_peak_warning": 2.5,
        "peak_high_safety": 0.3, "peak_critical_safety": 0.2,
    }))
    demand = coordinator.demand_coordinator
    await run_cycles(hass, freezer, calls, 3)            # to 10:10:00
    # 1.6 kW more in the house: the quarter is heading for 3.5 kW.
    set_sources(hass, grid=4600, house=3220, plug="on", plug_power=1380)
    meter(hass, 2.0, 4.6, 3.67)
    await run_cycles(hass, freezer, calls, 1)
    assert coordinator.data["peak_sheddable"] is True
    assert demand.data["estimate"] > demand.data["critical_limit"]
    assert demand.data["high"] is False

    judged = count_judging(demand)
    with patch.object(coordinator, "_cycle", side_effect=UpdateFailed("no")):
        await run_cycles(hass, freezer, calls, 2)
    assert coordinator.last_update_success is False
    assert judged == [None, None]
    assert demand.data["high"] is True


async def test_with_auto_switching_off_the_quarter_is_still_judged(hass, freezer, calls):
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=2000, house=2000)
    meter(hass, 1.0, 2.0)
    coordinator = await setup(
        hass, make_entry("forced", auto_switching=False, entry_data=DEMAND)
    )
    demand = coordinator.demand_coordinator
    await run_cycles(hass, freezer, calls, 3)            # to 10:10:00
    assert demand.data["high"] is False

    set_sources(hass, grid=6000, house=6000)
    meter(hass, 4.5, 6.0)
    await run_cycles(hass, freezer, calls, 1)
    assert demand.data["estimate"] > demand.data["critical_limit"]
    assert demand.data["high"] is True


async def test_nothing_is_judged_while_home_assistant_stops(hass, freezer, calls):
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=2000, house=2000)
    meter(hass, 1.0, 2.0)
    coordinator = await setup(hass, make_entry("unmanaged", entry_data=DEMAND))
    demand = coordinator.demand_coordinator
    await run_cycles(hass, freezer, calls, 2)
    judged = count_judging(demand)
    published = demand.data

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    # The sources vanish one by one, as they do in a shutdown.
    hass.states.async_remove(AVERAGE)
    hass.states.async_remove(MONTH_MAX)
    await run_cycles(hass, freezer, calls, 3)
    assert judged == []
    assert demand.data is published


async def test_a_refresh_just_after_the_quarter_turned_does_not_use_the_old_one(
    hass, freezer, calls
):
    # A refresh between two cycles decides on the last reading. Taken five
    # seconds before the quarter's end, its ceilings are the room of those
    # five seconds: tens of kW. Two seconds into the next quarter they say
    # nothing, and there is no projection yet.
    freezer.move_to(datetime(2026, 12, 14, 10, 14, 25, tzinfo=timezone.utc))
    set_sources(hass, grid=2000, house=2000)
    meter(hass, 1.9, 2.0)
    coordinator = await setup(hass, make_entry("unmanaged", entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 3)            # to 10:14:55
    assert coordinator.demand_coordinator.view["seconds_left"] == 5
    assert coordinator.demand_coordinator.view["projected_ceiling"] > 100

    used = []
    ceilings = coordinator._ceilings                     # noqa: SLF001

    def note(now, voltage):
        used.append(ceilings(now, voltage))
        return used[-1]

    coordinator._ceilings = note                         # noqa: SLF001
    freezer.tick(7)                                      # 10:15:02, no cycle
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert used and used[-1]["current"] is False
    assert used[-1]["proj"] is None and used[-1]["high_proj"] is None
    # The aim is the flat rate: 4.5 kW.
    assert used[-1]["aim"] == 4500 / 230
