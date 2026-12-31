"""The home battery inside Home Assistant: read, decided, written.

The decisions themselves are tested in ``tests/test_battery.py``; this is the
wiring: the grid reading with the battery taken out, the budget the
appliances are left, and the commands that reach the battery's entities.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_management_system.const import DOMAIN
from custom_components.energy_management_system.ems_core import replay

from .conftest import (
    GRID, PLUG, PLUG_POWER, SOLAR, TARIFF, form_input, form_values, run_cycles, set_power, set_sources, setup,
)

SOC = "sensor.batt_soc"
CHARGE = "sensor.batt_charge"
DISCHARGE = "sensor.batt_discharge"
POWER = "number.batt_power"
DIRECTION = "select.batt_direction"
CONTROL = "select.batt_mode"


class BatteryCalls:
    """What EMS wrote to the battery's entities, in order, read off the bus.

    A write also moves the entity's state, as the device would.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.all: list[tuple[str, object]] = []

        @callback
        def _on_call(event) -> None:
            data = event.data.get("service_data", {})
            entity_id = data.get("entity_id")
            if event.data.get("service") == "set_value" and entity_id == POWER:
                self.all.append((entity_id, float(data["value"])))
                state = hass.states.get(POWER)
                hass.states.async_set(POWER, str(data["value"]), state.attributes)
            elif event.data.get("service") == "select_option" and entity_id in (DIRECTION, CONTROL):
                self.all.append((entity_id, data["option"]))
                state = hass.states.get(entity_id)
                hass.states.async_set(entity_id, data["option"], state.attributes)

        hass.bus.async_listen(EVENT_CALL_SERVICE, _on_call)

    @property
    def power(self) -> list[float]:
        return [value for entity_id, value in self.all if entity_id == POWER]


@pytest.fixture
def batt_calls(hass: HomeAssistant) -> BatteryCalls:
    return BatteryCalls(hass)


def set_battery(hass: HomeAssistant, *, soc=50.0, charge=0.0, discharge=0.0, signed=True) -> None:
    hass.states.async_set(SOC, str(soc), {"unit_of_measurement": "%"})
    set_power(hass, CHARGE, charge)
    set_power(hass, DISCHARGE, discharge)
    if hass.states.get(POWER) is None:
        hass.states.async_set(
            POWER, "0", {"min": -3500 if signed else 0, "max": 3500, "step": 1}
        )
    if hass.states.get(DIRECTION) is None:
        hass.states.async_set(DIRECTION, "charge", {"options": ["charge", "discharge"]})
    if hass.states.get(CONTROL) is None:
        hass.states.async_set(
            CONTROL, "self_consumption", {"options": ["self_consumption", "third_party"]}
        )


def make_entry(
    battery_mode: str | None = "full_solar", *, plug_mode: str = "full_solar",
    auto_switching: bool = True, battery_priority: int = 50, plug: dict | None = None,
    entry_data: dict | None = None, **battery,
) -> MockConfigEntry:
    """One on/off plug of 6 A (priority 100) and a battery."""
    batt = {
        "name": "Battery",
        "priority": battery_priority,
        "soc_sensor": SOC,
        "charge_power_sensor": CHARGE,
        "discharge_power_sensor": DISCHARGE,
        "power_entity": POWER,
        "capacity_kwh": 7.0,
        "floor_soc": 5,
        "full_soc": 100,
        "reserve_soc": 20,
    }
    if battery_mode is not None:
        batt["runtime_mode"] = battery_mode
    batt.update(battery)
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
                data={
                    "name": "Plug", "entity_id": PLUG, "power_sensor": PLUG_POWER,
                    "fixed_current": 6.0, "priority": 100, "runtime_mode": plug_mode,
                    "hysteresis_on_off_seconds": 0,
                    **(plug or {}),
                },
                subentry_type="appliance", title="Plug", unique_id=None,
            ),
            ConfigSubentryData(
                data=batt, subentry_type="battery", title="Battery", unique_id=None,
            ),
        ],
    )


def battery_entity(hass: HomeAssistant, entry: MockConfigEntry, domain: str, suffix: str) -> str:
    uid = next(
        s.subentry_id for s in entry.subentries.values() if s.subentry_type == "battery"
    )
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{DOMAIN}_{uid}_{suffix}")
    assert entity_id, f"no {domain} entity for {suffix}"
    return entity_id


async def test_battery_takes_the_sun_before_an_appliance_after_it(
    hass, freezer, calls, batt_calls
):
    """2 kW of surplus: the battery (priority 50) takes it, the plug (100) stays off."""
    set_sources(hass, grid=-2000.0, solar=3000.0, house=1000.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry())
    await run_cycles(hass, freezer, calls, 1)
    # The first cycle of control tells it to take the 2 kW.
    assert batt_calls.power == [2000.0]

    # It does: the meter reads zero and its own meter 2 kW. What is left for
    # the appliances is nothing, and the setpoint stands.
    set_sources(hass, grid=0.0, solar=3000.0, house=1000.0)
    set_battery(hass, charge=2000.0)
    await run_cycles(hass, freezer, calls, 4)
    assert batt_calls.power[-1] == 2000.0
    assert calls.all == []
    assert coordinator.data["excess_amps"] == pytest.approx(0.0, abs=0.01)
    assert coordinator.battery_data["reason"] == "charging_solar"


async def test_an_appliance_ahead_of_the_battery_gets_the_sun_first(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=-2000.0, solar=3000.0, house=1000.0)
    set_battery(hass)
    await setup(hass, make_entry(battery_priority=150))
    await run_cycles(hass, freezer, calls, 2)

    assert ("turn_on", PLUG) in calls.all


async def test_below_the_reserve_the_battery_comes_before_everything(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=-2000.0, solar=3000.0, house=1000.0)
    set_battery(hass, soc=10.0)
    coordinator = await setup(hass, make_entry(battery_priority=150))
    await run_cycles(hass, freezer, calls, 1)
    # It does: the meter reads zero and its own meter 2 kW.
    set_sources(hass, grid=0.0, solar=3000.0, house=1000.0)
    set_battery(hass, soc=10.0, charge=2000.0)
    await run_cycles(hass, freezer, calls, 2)

    assert batt_calls.power[-1] == 2000.0
    assert calls.all == []
    assert coordinator.battery_data["first"] is True


async def test_discharge_for_the_house_is_not_surplus(hass, freezer, calls, batt_calls):
    """The battery covers 900 W of house load; the appliances still see a deficit."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry())
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == -900.0

    set_sources(hass, grid=0.0, solar=0.0, house=900.0)
    set_battery(hass, discharge=900.0)
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == -900.0
    assert coordinator.data["excess_amps"] == pytest.approx(-900.0 / 230.0, abs=0.01)
    assert calls.all == []


async def test_the_battery_never_feeds_a_car(hass, freezer, calls, batt_calls):
    """A running charger on grid power: only the house's own 300 W is covered."""
    set_sources(hass, grid=1680.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass)
    hass.states.async_set("sensor.car_soc", "40", {"unit_of_measurement": "%"})
    await setup(hass, make_entry(plug_mode="forced", plug={"ev_soc_sensor": "sensor.car_soc"}))
    await run_cycles(hass, freezer, calls, 2)

    assert batt_calls.power[-1] == -300.0


async def test_an_unreachable_charger_is_not_surplus_for_the_battery(
    hass, freezer, calls, batt_calls
):
    """A charger drops off the network: its last draw is not sun to charge on.

    EMS keeps counting what an unreachable appliance last drew, so it does
    not vanish from the appliances' budget. The battery must not take that
    held draw for surplus: with no sun it would charge from the grid.
    """
    hass.states.async_set("sensor.car_soc", "40", {"unit_of_measurement": "%"})
    set_sources(hass, grid=1680.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass)
    coordinator = await setup(
        hass, make_entry(plug_mode="forced", plug={"ev_soc_sensor": "sensor.car_soc"})
    )
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == -300.0

    # The charger's switch and meter go unavailable; the car is no longer
    # drawing, so the meter reads only the house.
    set_sources(hass, grid=300.0, solar=0.0, house=300.0, plug="unavailable",
                plug_power="unavailable")
    set_battery(hass, discharge=300.0)
    await run_cycles(hass, freezer, calls, 6)

    assert all(power <= 0 for power in batt_calls.power)
    assert coordinator.battery_data["reason"] != "charging_solar"


async def test_the_battery_feeds_an_appliance_that_is_not_a_battery(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=1680.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass)
    await setup(hass, make_entry(plug_mode="forced"))
    await run_cycles(hass, freezer, calls, 2)

    assert batt_calls.power[-1] == -1680.0


async def test_the_reserve_is_kept(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, soc=20.0)
    coordinator = await setup(hass, make_entry())
    await run_cycles(hass, freezer, calls, 2)

    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["reason"] == "at_reserve"


async def test_a_new_battery_is_unmanaged_and_only_counted_with(
    hass, freezer, calls, batt_calls
):
    """No mode chosen yet: nothing is written, its charging is house load, and
    the status says what EMS would do."""
    set_sources(hass, grid=0.0, solar=3000.0, house=1000.0)
    set_battery(hass, charge=2000.0)
    entry = make_entry(battery_mode=None)
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)

    assert batt_calls.all == []
    assert coordinator.data["excess_amps"] == pytest.approx(0.0, abs=0.01)
    status = hass.states.get(battery_entity(hass, entry, "sensor", "battery_status"))
    assert status.state == "unmanaged"
    assert status.attributes["would_power"] == 2000
    assert status.attributes["would_reason"] == "charging_solar"
    mode = hass.states.get(battery_entity(hass, entry, "select", "battery_mode"))
    assert mode.state == "unmanaged"
    assert "partial_solar" not in mode.attributes["options"]


async def test_auto_switching_off_stops_the_battery(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=-2000.0, solar=3000.0, house=1000.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(auto_switching=False))
    await run_cycles(hass, freezer, calls, 2)

    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["reason"] == "held"


async def test_unloading_stops_the_battery(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=-2000.0, solar=3000.0, house=1000.0)
    set_battery(hass)
    entry = make_entry()
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 1)
    # It does: the meter reads zero and its own meter 2 kW.
    set_sources(hass, grid=0.0, solar=3000.0, house=1000.0)
    set_battery(hass, charge=2000.0)
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == 2000.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert batt_calls.power[-1] == 0.0


async def test_a_direction_select_is_turned_with_the_power_at_zero(
    hass, freezer, calls, batt_calls
):
    """The operating mode first; a cycle later the power to zero, then the
    direction, then the power."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    await setup(hass, make_entry(
        direction_entity=DIRECTION, direction_charge="charge",
        direction_discharge="discharge", control_entity=CONTROL,
        control_option="third_party",
    ))
    await run_cycles(hass, freezer, calls, 3)

    assert batt_calls.all[:4] == [
        (CONTROL, "third_party"),
        (POWER, 0.0), (DIRECTION, "discharge"), (POWER, 900.0),
    ]


async def test_a_direction_that_moved_without_ems_is_chosen_again_at_once(
    hass, freezer, calls, batt_calls
):
    """The Anker SOLIX integration keeps the direction in memory only: a
    reload puts it back on "charge", and the 900 W discharge in force then
    charges at 900 W. EMS must not wait for the next scheduled write."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    await setup(hass, _direction_battery())
    await run_cycles(hass, freezer, calls, 3)
    assert batt_calls.all[-2:] == [(DIRECTION, "discharge"), (POWER, 900.0)]
    # It discharges: the meter reads 0.
    set_sources(hass, grid=0.0, solar=0.0, house=900.0)
    set_battery(hass, discharge=900.0, signed=False)
    await run_cycles(hass, freezer, calls, 2)
    written = len(batt_calls.all)
    assert batt_calls.all[-1] == (POWER, 900.0)

    # The integration is reloaded: its select reads "charge" again.
    hass.states.async_set(DIRECTION, "charge", hass.states.get(DIRECTION).attributes)
    await run_cycles(hass, freezer, calls, 1)

    assert batt_calls.all[written:] == [
        (POWER, 0.0), (DIRECTION, "discharge"), (POWER, 900.0),
    ]

    # Back as it was: nothing more is written for it.
    await run_cycles(hass, freezer, calls, 2)
    assert len(batt_calls.all) == written + 3


def _direction_battery(**battery) -> MockConfigEntry:
    return make_entry(
        direction_entity=DIRECTION, direction_charge="charge",
        direction_discharge="discharge", control_entity=CONTROL,
        control_option="third_party", **battery,
    )


async def test_a_setpoint_with_a_maximum_per_direction_caps_each_apart(
    hass, freezer, calls, batt_calls
):
    """The Anker SOLIX setpoint: its maximum is the selected direction's,
    and both are attributes. Charging is capped at its own limit, not
    discharging with it."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    hass.states.async_set(POWER, "0", {
        "min": 0, "max": 2474, "step": 1,
        "max_charge_power": 2474, "max_discharge_power": 3500,
    })
    coordinator = await setup(hass, _direction_battery())
    await run_cycles(hass, freezer, calls, 2)

    assert coordinator.battery_data["max_charge_w"] == 2474
    assert coordinator.battery_data["max_discharge_w"] == 3500


async def test_without_attributes_the_maximum_seen_per_direction_is_kept(
    hass, freezer, calls, batt_calls
):
    """A setpoint whose maximum follows the direction select, without
    attributes for it: the maximum seen in each direction holds for it."""
    maxima = {"charge": 2474, "discharge": 3500}

    @callback
    def _follow_direction(event) -> None:
        data = event.data.get("service_data", {})
        if event.data.get("service") == "select_option" and data.get("entity_id") == DIRECTION:
            state = hass.states.get(POWER)
            hass.states.async_set(
                POWER, state.state, {**state.attributes, "max": maxima[data["option"]]}
            )

    hass.bus.async_listen(EVENT_CALL_SERVICE, _follow_direction)
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    hass.states.async_set(POWER, "0", {"min": 0, "max": 2474, "step": 1})
    coordinator = await setup(hass, _direction_battery())
    # It is set to charge (2474 W) at first, and turned to discharge (3500 W).
    await run_cycles(hass, freezer, calls, 4)

    assert hass.states.get(DIRECTION).state == "discharge"
    assert coordinator.battery_data["max_discharge_w"] == 3500
    assert coordinator.battery_data["max_charge_w"] == 2474


async def test_setting_the_reserve_is_applied_without_a_reload(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, soc=30.0)
    entry = make_entry()
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == -900.0

    reserve = battery_entity(hass, entry, "number", "battery_reserve_soc")
    await hass.services.async_call(
        "number", "set_value", {"entity_id": reserve, "value": 40}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == 0.0
    assert coordinator.battery_data["reserve_soc"] == 40
    assert hass.data[DOMAIN][entry.entry_id] is coordinator


async def test_the_critical_reserve_charges_in_the_peak_period(
    hass, freezer, calls, batt_calls
):
    """Off by default; set, it is applied without a reload."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, soc=14.0)
    entry = make_entry()
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    critical = battery_entity(hass, entry, "number", "battery_critical_soc")
    assert float(hass.states.get(critical).state) == 0
    assert coordinator.battery_data["reason"] == "reserve_wait"

    await hass.services.async_call(
        "number", "set_value", {"entity_id": critical, "value": 15}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 2)
    assert coordinator.battery_data["reason"] == "restoring_critical"
    assert batt_calls.power[-1] > 0
    status = hass.states.get(battery_entity(hass, entry, "sensor", "battery_status"))
    assert status.state == "restoring_critical"
    assert status.attributes["critical_reserve"] == 15


# ---- the quarter-hour peak --------------------------------------------------

AVERAGE = "sensor.quarter_average"
POWER_NOW = "sensor.power_now"
MONTH_MAX = "sensor.month_max"
DEMAND = {
    "demand_power_current_peak_sensor": AVERAGE,
    "demand_power_consumed_sensor": POWER_NOW,
    "demand_month_max_sensor": MONTH_MAX,
}


def set_demand(hass: HomeAssistant, average: float, power: float, month_max: float) -> None:
    for entity_id, value in ((AVERAGE, average), (POWER_NOW, power), (MONTH_MAX, month_max)):
        hass.states.async_set(
            entity_id, str(value), {"device_class": "power", "unit_of_measurement": "kW"}
        )


async def test_the_margins_that_were_settings_are_fixed_and_what_is_stored_is_ignored(
    hass, freezer, calls, batt_calls
):
    """Up to 0.17 the shed and the aim margin were settings. Month peak
    5.0 kW and the default High margin of 0.4: High is 4.6 kW, and both
    limits are 0.1 kW under it, whatever the entry still holds."""
    set_sources(hass)
    set_demand(hass, 1.0, 1.0, 5.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(entry_data={
        **DEMAND, "peak_shed_safety": 0.5, "peak_aim_safety": 0.3,
    }))
    await run_cycles(hass, freezer, calls, 2)
    demand = coordinator._demand_data()
    assert demand["high_limit"] == pytest.approx(4.6)
    assert demand["shed_limit"] == pytest.approx(4.5)
    assert demand["aim_limit"] == pytest.approx(4.5)


# The battery in the peak tests below gives 1800 W at most: the house is
# 1 kW over, and a peak is answered from half the battery's power on.
async def run_following(
    hass, freezer, calls, batt_calls, n: int, house: float, *, soc: float = 12.0,
    lag: bool = False,
) -> None:
    """``n`` cycles of a house drawing ``house`` W in which the battery gives
    what it was last told: the meter reads that much lower, and so does its
    own sensor, unless that ``lag``s a cycle behind."""
    before = 0.0
    for _ in range(n):
        given = max(0.0, -batt_calls.power[-1]) if batt_calls.power else 0.0
        set_sources(hass, grid=house - given, solar=0.0, house=house)
        set_demand(hass, 3.0, (house - given) / 1000.0, 5.0)
        set_battery(hass, soc=soc, discharge=before if lag else given)
        before = given
        await run_cycles(hass, freezer, calls, 1)


async def test_below_the_reserve_the_battery_answers_a_house_peak(
    hass, freezer, calls, batt_calls
):
    """Ten minutes in, 3.0 kW of the quarter used, month peak 5.0 kW: the
    High limit is 4.6 kW, which leaves 4.8 kW on average for the last five
    minutes. The house draws 5.8 kW and nothing managed runs: the battery
    gives the 1 kW too much, although it is under its reserve."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND, max_discharge_w=1800))
    await run_following(hass, freezer, calls, batt_calls, 3, 5800.0)   # now 10:10:00, 600 s in

    # Its first answer is the whole need as it stood at start-up (1.4 kW;
    # about 1 kW now); after that it moves part of the way to the need
    # each cycle.
    assert coordinator.battery_data["reason"] == "peak"
    assert -1450.0 <= batt_calls.power[-1] <= -950.0, batt_calls.power

    # It answers and the meter drops by what it gives: the need is still
    # judged on what the house draws, so it keeps giving: less each cycle,
    # as the average in this test stands still while the quarter runs out.
    await run_following(hass, freezer, calls, batt_calls, 4, 5800.0)
    assert all(power < 0 for power in batt_calls.power), batt_calls.power
    assert batt_calls.power == sorted(batt_calls.power), batt_calls.power
    assert coordinator.battery_data["reason"] == "peak"


async def test_a_peak_discharge_holds_while_the_power_sensor_lags_a_cycle(
    hass, freezer, calls, batt_calls
):
    """Seen on a Solarbank read over Modbus every 10 s: the cycle after the
    write the meter already reads 1 kW lower, but the battery's own sensor
    still says 0 W. Judged on that, the need was gone, the discharge was
    stopped, and the next cycle it came back: full power and nothing in turn."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND, max_discharge_w=1800))
    await run_following(hass, freezer, calls, batt_calls, 8, 5800.0, lag=True)

    assert coordinator.battery_data["reason"] == "peak"
    answers = batt_calls.power[batt_calls.power.index(next(p for p in batt_calls.power if p < 0)):]
    # It keeps answering, and with less as the quarter runs out: never
    # nothing in between.
    assert len(answers) >= 4 and all(power < 0 for power in answers), answers
    assert answers == sorted(answers), answers


async def test_a_peak_the_battery_can_make_up_later_is_waited_for_and_held(
    hass, freezer, calls, batt_calls
):
    """The house is 1 kW over and the battery can give 3.5 kW: it waits,
    and nothing is announced meanwhile, as when it discharges for it."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 3)

    assert coordinator.battery_data["reason"] == "peak_wait"
    assert coordinator.battery_data["peak_need_w"] > 0
    assert all(power == 0.0 for power in batt_calls.power)
    assert coordinator.data["peak_action_until"] is not None


async def test_a_grid_sensor_reading_zero_while_the_meter_is_gone_is_not_believed(
    hass, freezer, calls, batt_calls
):
    """The meter's power sensor drops out for a few cycles; the grid sensor
    is a template with ``| float(0)`` and reads 0 W. Believed, that is a
    surplus as large as what the car draws from the grid: the battery charged
    on it at night. It must keep what it was told, and the car stays put."""
    hass.states.async_set("sensor.car_soc", "40", {"unit_of_measurement": "%"})
    set_sources(hass, grid=3100.0, solar=0.0, house=3100.0, plug="on", plug_power=2800.0)
    set_demand(hass, 1.0, 3.1, 5.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(
        plug_mode="forced", plug={"ev_soc_sensor": "sensor.car_soc"}, entry_data=DEMAND,
    ))
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == -300.0
    written = len(batt_calls.power)

    set_sources(hass, grid=0.0, solar=0.0, house=0.0, plug="on", plug_power=2800.0)
    hass.states.async_set(POWER_NOW, "unavailable")
    set_battery(hass, discharge=300.0)
    await run_cycles(hass, freezer, calls, 3)

    assert len(batt_calls.power) == written
    assert coordinator.battery_data["reason"] == "grid_unknown"
    assert coordinator.data["measurement_lost"] is False

    # The meter is back: the battery decides on it again.
    set_sources(hass, grid=2800.0, solar=0.0, house=3100.0, plug="on", plug_power=2800.0)
    set_demand(hass, 1.0, 2.8, 5.0)
    await run_cycles(hass, freezer, calls, 2)
    assert coordinator.battery_data["reason"] != "grid_unknown"
    assert all(power <= 0 for power in batt_calls.power)


async def test_high_and_critical_stay_off_while_the_battery_holds_the_quarter(
    hass, freezer, calls, batt_calls
):
    """Seen on a device: the battery waited for a peak it could make up,
    then covered it, and Critical was on for seven minutes of that quarter.
    Only a managed appliance still drawing held the flags back; a battery
    with the power to answer did not."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND))
    demand = coordinator.demand_coordinator
    await run_cycles(hass, freezer, calls, 3)

    # Waiting: 1 kW over, 3.5 kW to give.
    assert coordinator.battery_data["reason"] == "peak_wait"
    assert coordinator.data["peak_sheddable"] is True
    assert coordinator.data["peak_sheddable_kw"] == pytest.approx(3.5)
    assert demand.data["estimate"] > demand.data["critical_limit"]
    assert (demand.data["high"], demand.data["critical"]) == (False, False)


async def test_high_latches_when_the_battery_cannot_cover_the_quarter(
    hass, freezer, calls, batt_calls
):
    # The same quarter with a battery of 500 W: it discharges, the house
    # is still over, and the flags come on as without a battery.
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND, max_discharge_w=500))
    await run_following(hass, freezer, calls, batt_calls, 3, 5800.0)

    assert coordinator.battery_data["reason"] == "peak"
    assert not coordinator.data.get("peak_sheddable")
    assert coordinator.demand_coordinator.data["high"] is True


@pytest.mark.parametrize(("max_discharge_w", "held"), [(1800, True), (500, False)])
async def test_only_a_battery_that_covers_the_peak_holds_the_announcement(
    hass, freezer, calls, batt_calls, max_discharge_w, held
):
    """The same quarter: the house is 1 kW over. A battery that gives all of
    it holds the quarter, and the announcement waits as for an appliance
    being cut. One that can give only 500 W discharges for the peak all the
    same, but holds nothing back: the warning goes out."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    entry = make_entry(entry_data=DEMAND, max_discharge_w=max_discharge_w)
    coordinator = await setup(hass, entry)
    await run_following(hass, freezer, calls, batt_calls, 3, 5800.0)

    assert coordinator.battery_data["reason"] == "peak"
    assert batt_calls.power[-1] < 0
    assert (coordinator.data["peak_action_until"] is not None) is held

    # The binary sensor is on either way; whether it holds the quarter is
    # in its attributes.
    state = hass.states.get(battery_entity(hass, entry, "binary_sensor", "battery_peak"))
    assert state.state == "on"
    assert state.attributes["covers_peak"] is held
    assert state.attributes["peak_need"] > 0


async def test_above_the_reserve_covering_the_house_prevents_the_peak_too(
    hass, freezer, calls, batt_calls
):
    """The same quarter with the battery half full: it covers the house, and
    the 1 kW too much with it, under its ordinary `discharging`. The binary
    sensor is on all the same; nothing is held, as nothing would be
    announced with the meter under the limit."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=50.0)
    entry = make_entry(entry_data=DEMAND)
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)

    assert coordinator.battery_data["reason"] == "discharging"
    assert batt_calls.power[-1] == -3500.0
    assert coordinator.data["peak_action_until"] is None
    state = hass.states.get(battery_entity(hass, entry, "binary_sensor", "battery_peak"))
    assert state.state == "on"
    assert state.attributes["covers_peak"] is True
    assert state.attributes["discharge_power"] == 0     # what the device reports


async def test_the_peak_binary_sensor_is_off_while_the_battery_covers_the_house(
    hass, freezer, calls, batt_calls
):
    """No peak: the battery covering the house above its reserve is not
    helping prevent one."""
    freezer.move_to(datetime(2026, 12, 14, 10, 4, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=0.0, solar=0.0, house=2300.0)
    set_demand(hass, 1.0, 0.0, 5.0)
    set_battery(hass, discharge=2300.0)
    entry = make_entry(entry_data=DEMAND)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)

    state = hass.states.get(battery_entity(hass, entry, "binary_sensor", "battery_peak"))
    assert state.state == "off"
    assert state.attributes["covers_peak"] is False


class _Lines:
    """A cycle recorder that keeps the records, as JSON would."""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def write(self, record: dict) -> None:
        self.records.append(json.loads(json.dumps(record)))


async def test_the_cycle_record_carries_the_battery_and_replays_it(
    hass, freezer, calls, batt_calls
):
    """With recording on, each cycle's line carries the battery's own call
    and the meter as it read; run again, the call decides the same."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND, max_discharge_w=1800))
    lines = _Lines()
    coordinator.cycle_recorder = lines
    await run_cycles(hass, freezer, calls, 3)

    with_battery = [r for r in lines.records if "battery" in r]
    assert with_battery and len(with_battery) == len(lines.records)
    last = with_battery[-1]["battery"]
    assert last["meter_w"] == 5800.0
    assert last["result"]["reason"] == "peak"
    assert last["context"]["peak_need_w"] > 0
    for record in with_battery:
        assert replay.replay_battery(record) == record["battery"]["result"]


async def test_no_peak_discharge_while_an_appliance_can_still_be_cut(
    hass, freezer, calls, batt_calls
):
    """The same quarter with the plug running on grid power: the appliance is
    cut first, and only then does the battery step in."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=4420.0, plug="on", plug_power=1380.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=12.0)
    coordinator = await setup(hass, make_entry(plug_mode="forced", entry_data=DEMAND, max_discharge_w=1800))

    # The first cycle (run by the set-up): the plug still draws, so there is
    # no peak for the battery to answer.
    assert coordinator.battery_data["peak_need_w"] == 0
    assert coordinator.battery_data["reason"] == "reserve_wait"

    await run_cycles(hass, freezer, calls, 3)
    assert ("turn_off", PLUG) in calls.all
    assert coordinator.battery_data["reason"] == "peak"
    assert batt_calls.power[-1] < 0


async def test_what_the_battery_charges_is_load_that_can_still_be_shed(
    hass, freezer, calls, batt_calls
):
    """The demand side is told what EMS can still take off the meter: the
    plug's 1380 W and the 1000 W the battery charges."""
    set_sources(hass, grid=2380.0, solar=0.0, house=0.0, plug="on", plug_power=1380.0)
    set_battery(hass, charge=1000.0)
    coordinator = await setup(hass, make_entry(plug_mode="forced"))

    assert coordinator.data["peak_sheddable_kw"] == pytest.approx(2.38, abs=0.01)


async def test_what_an_unmanaged_battery_charges_is_not_ems_to_shed(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=2380.0, solar=0.0, house=0.0, plug="on", plug_power=1380.0)
    set_battery(hass, charge=1000.0)
    coordinator = await setup(hass, make_entry(None, plug_mode="forced"))

    assert coordinator.data["peak_sheddable_kw"] == pytest.approx(1.38, abs=0.01)


async def test_a_charging_battery_is_load_left_to_shed(hass, freezer, calls, batt_calls):
    """Nothing but the battery runs: the demand side still hears there is
    load EMS can take off, and High is held back as for an appliance."""
    set_sources(hass, grid=-2000.0, solar=3000.0, house=1000.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry())
    await run_cycles(hass, freezer, calls, 1)

    assert batt_calls.power == [2000.0]
    assert calls.all == []
    assert coordinator.data["peak_sheddable"] is True


async def test_an_unmanaged_battery_charging_is_not_load_left_to_shed(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=0.0, solar=3000.0, house=1000.0)
    set_battery(hass, charge=2000.0)
    coordinator = await setup(hass, make_entry(None))
    await run_cycles(hass, freezer, calls, 1)

    assert coordinator.data["peak_sheddable"] is False


async def test_in_a_peak_the_charge_is_stopped_and_nothing_is_left_to_shed(
    hass, freezer, calls, batt_calls
):
    """A battery charging from the grid, and the house over what the quarter
    allows: the charge is not started. What is left to take off is not a
    charge, but the battery itself: it waits with 3.5 kW for 1.4 kW too
    much, and holds the flags as long as it does."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5800.0, solar=0.0, house=5800.0)
    set_demand(hass, 3.0, 5.8, 5.0)
    set_battery(hass, soc=60.0)
    coordinator = await setup(hass, make_entry("forced", entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 2)

    assert coordinator.battery_data["peak_need_w"] > 0
    assert not [p for p in batt_calls.power if p > 0]
    assert coordinator.battery_data["reason"] == "peak_wait"
    # Critical latched in the first cycle, before the battery was seen to
    # wait; held by it, the flag is released again.
    assert coordinator.data["peak_sheddable"] is True
    assert coordinator.data["peak_sheddable_kw"] == pytest.approx(3.5)
    assert coordinator.demand_coordinator.data["critical"] is False


async def test_a_house_that_fits_without_the_charge_is_not_a_peak(
    hass, freezer, calls, batt_calls
):
    """The battery charges 2.4 kW from the grid and the house draws 3 kW:
    5.4 kW on the meter against some 4.8 kW allowed. The house alone fits,
    so the charge stops and nothing is discharged. The need used to be read
    off the meter with the charge in it, and the battery (800 W, so half of
    that is soon reached) discharged for a peak that was its own charging."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=5400.0, solar=0.0, house=3000.0)
    set_demand(hass, 3.0, 5.4, 5.0)
    set_battery(hass, soc=60.0, charge=2400.0)
    coordinator = await setup(
        hass, make_entry("forced", entry_data=DEMAND, max_discharge_w=800)
    )
    await run_cycles(hass, freezer, calls, 1)

    assert coordinator.battery_data["peak_need_w"] == 0
    assert batt_calls.power and batt_calls.power[0] == 0.0
    assert not [p for p in batt_calls.power if p < 0]

    # With the charge off the meter it charges on, in the room that is left.
    set_sources(hass, grid=3000.0, solar=0.0, house=3000.0)
    set_demand(hass, 3.0, 3.0, 5.0)
    set_battery(hass, soc=60.0)
    await run_cycles(hass, freezer, calls, 2)

    assert not [p for p in batt_calls.power if p < 0]
    assert 0 < batt_calls.power[-1] < 2400.0


async def test_no_grid_charge_is_started_while_an_appliance_is_cut_for_the_quarter(
    hass, freezer, calls, batt_calls
):
    """The plug draws and the meter is over what the quarter allows: the
    plug is what gets cut, so there is no peak for the battery. It used to
    come on with a grid charge in the room the house alone leaves, on top
    of the quarter the plug was about to be shed for."""
    freezer.move_to(datetime(2026, 12, 14, 10, 9, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=4380.0, solar=0.0, house=3000.0, plug="on", plug_power=1380.0)
    set_demand(hass, 3.1, 4.38, 5.0)
    set_battery(hass, soc=60.0)
    coordinator = await setup(hass, make_entry("forced", plug_mode="forced", entry_data=DEMAND))

    assert coordinator.battery_data["peak_need_w"] == 0
    assert coordinator.battery_data["power_w"] == 0
    await run_cycles(hass, freezer, calls, 1)
    assert coordinator.battery_data["power_w"] == 0
    assert not [p for p in batt_calls.power if p > 0]

    # The plug is off and the house fits: now it charges.
    set_sources(hass, grid=3000.0, solar=0.0, house=3000.0)
    set_demand(hass, 3.1, 3.0, 5.0)
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] > 0


async def test_what_the_battery_discharged_is_not_room_for_the_appliances(
    hass, freezer, calls, batt_calls
):
    """Above the reserve the battery covers the house; the ceilings the
    appliances are judged on are lowered by what it gave this quarter."""
    freezer.move_to(datetime(2026, 12, 14, 10, 4, 30, tzinfo=timezone.utc))
    set_sources(hass, grid=0.0, solar=0.0, house=2300.0)
    set_demand(hass, 1.0, 0.0, 5.0)
    set_battery(hass, discharge=2300.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 3)

    now = datetime(2026, 12, 14, 10, 5, 0, tzinfo=timezone.utc)
    ceil = coordinator._ceilings(now, 230.0)              # noqa: SLF001
    real = coordinator._demand_amps("projected_ceiling", 230.0)   # noqa: SLF001
    state = coordinator.battery_state
    assert state.discharged_ws > 0
    hidden = state.discharged_ws / ceil["seconds_left"] / 230.0
    assert ceil["proj"] == pytest.approx(real - hidden)
    assert ceil["peak"] == coordinator._demand_amps("high_limit", 230.0)   # noqa: SLF001


async def test_the_discharge_is_spread_over_the_time_the_ceiling_was_worked_out_for(
    hass, freezer, calls, batt_calls
):
    """Hogeheide, 21 December 2026, 23:00. The ceilings then came from a
    demand side on its own timer, up to a cycle earlier; in a refresh
    between two cycles they still come from the last reading. Both they and
    what the battery gave are spread over the time left, which seconds
    before the end of a quarter differs by half between the two. Taken at
    different moments the ceiling came out at -69 A and a car was cut in a
    quarter that ended well under its limit."""
    freezer.move_to(datetime(2026, 12, 14, 10, 14, 20, tzinfo=timezone.utc))
    set_sources(hass, grid=0.0, solar=0.0, house=2300.0)
    set_demand(hass, 1.0, 0.0, 5.0)
    set_battery(hass, discharge=2300.0)
    coordinator = await setup(hass, make_entry(entry_data=DEMAND))
    await run_cycles(hass, freezer, calls, 3)            # to 10:14:50, 10 s left

    real = coordinator._demand_amps("projected_ceiling", 230.0)   # noqa: SLF001
    state = coordinator.battery_state
    assert state.discharged_ws > 0
    # Six seconds on, with the demand side's figures of 10:14:50.
    now = datetime(2026, 12, 14, 10, 14, 56, tzinfo=timezone.utc)
    ceil = coordinator._ceilings(now, 230.0)             # noqa: SLF001
    assert ceil["seconds_left"] == 4
    assert ceil["proj"] == pytest.approx(real - state.discharged_ws / 10 / 230.0)


# ---- leave room for the sun -------------------------------------------------

async def _choose_mode(hass, freezer, calls, entry, mode: str) -> None:
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": battery_entity(hass, entry, "select", "battery_mode"), "option": mode},
        blocking=True,
    )
    await run_cycles(hass, freezer, calls, 1)


async def test_room_for_the_sun_is_hidden_unless_the_mode_charges_from_the_grid(
    hass, freezer, calls, batt_calls
):
    """The choice only applies to a charge from the grid: hidden in
    `full_solar`, shown in `off_peak` and `forced`."""
    set_sources(hass)
    set_battery(hass)
    entry = make_entry("full_solar")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 1)
    reg = er.async_get(hass)
    room = battery_entity(hass, entry, "select", "battery_room_for_sun")
    assert reg.async_get(room).hidden_by == er.RegistryEntryHider.INTEGRATION

    await _choose_mode(hass, freezer, calls, entry, "off_peak")
    assert reg.async_get(room).hidden_by is None
    await _choose_mode(hass, freezer, calls, entry, "forced")
    assert reg.async_get(room).hidden_by is None
    await _choose_mode(hass, freezer, calls, entry, "unmanaged")
    assert reg.async_get(room).hidden_by == er.RegistryEntryHider.INTEGRATION


async def test_room_for_the_sun_hidden_by_the_user_stays_hidden(
    hass, freezer, calls, batt_calls
):
    set_sources(hass)
    set_battery(hass)
    entry = make_entry("full_solar")
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 1)
    reg = er.async_get(hass)
    room = battery_entity(hass, entry, "select", "battery_room_for_sun")
    reg.async_update_entity(room, hidden_by=er.RegistryEntryHider.USER)

    await _choose_mode(hass, freezer, calls, entry, "off_peak")
    assert reg.async_get(room).hidden_by == er.RegistryEntryHider.USER


# ---- setting it up ----------------------------------------------------------

async def test_adding_a_battery_asks_which_option_is_which(hass, calls):
    """The second step offers the options of the battery's own selects."""
    from .conftest import make_entry as plain_entry

    set_sources(hass)
    set_battery(hass, signed=False)
    entry = plain_entry("full_solar")
    await setup(hass, entry)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "battery"), context={"source": "user"}
    )
    assert result["step_id"] == "user"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"preset": "manual"}
    )
    assert result["step_id"] == "entities"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], form_input(result, {
        "name": "Battery", "priority": 10, "soc_sensor": SOC,
        "charge_power_sensor": CHARGE, "discharge_power_sensor": DISCHARGE,
        "power_entity": POWER, "direction_entity": DIRECTION, "control_entity": CONTROL,
        "capacity_kwh": 7.0, "floor_soc": 10, "full_soc": 100,
    }))
    assert result["step_id"] == "device"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {
        "direction_charge": "charge", "direction_discharge": "discharge",
        "control_option": "third_party", "release_option": "self_consumption",
    })
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    battery = next(s for s in entry.subentries.values() if s.subentry_type == "battery")
    assert battery.data["control_option"] == "third_party"
    assert battery.data["release_option"] == "self_consumption"
    assert battery.data["direction_discharge"] == "discharge"
    assert "max_charge_w" not in battery.data

    # One battery only.
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "battery"), context={"source": "user"}
    )
    assert (result["type"], result["reason"]) == ("abort", "single_battery")


async def test_a_battery_with_a_signed_setpoint_needs_no_second_step(hass, calls):
    from .conftest import make_entry as plain_entry

    set_sources(hass)
    set_battery(hass)
    entry = plain_entry("full_solar")
    await setup(hass, entry)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "battery"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"preset": "manual"}
    )
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], form_input(result, {
        "name": "Battery", "priority": 10, "soc_sensor": SOC,
        "charge_power_sensor": CHARGE, "power_entity": POWER,
    }))
    assert result["type"] == "create_entry"


async def test_reconfiguring_a_battery_drops_what_was_cleared(hass, freezer, calls, batt_calls):
    set_sources(hass)
    set_battery(hass, signed=False)
    entry = make_entry(
        direction_entity=DIRECTION, direction_charge="charge",
        direction_discharge="discharge",
    )
    await setup(hass, entry)
    battery = next(s for s in entry.subentries.values() if s.subentry_type == "battery")

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "battery"),
        context={"source": "reconfigure", "subentry_id": battery.subentry_id},
    )
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], form_input(result, {
        "name": "Battery", "priority": 10, "soc_sensor": SOC,
        "charge_power_sensor": CHARGE, "power_entity": POWER,
    }))
    assert result["type"] == "abort"
    await hass.async_block_till_done()

    battery = next(s for s in entry.subentries.values() if s.subentry_type == "battery")
    assert "direction_entity" not in battery.data
    assert "direction_discharge" not in battery.data
    assert "discharge_power_sensor" not in battery.data
    # Runtime settings are not part of the form and are kept.
    assert battery.data["runtime_mode"] == "full_solar"
    assert battery.data["reserve_soc"] == 20


# ---- what a stored kWh is worth, the cheap period, a boost -------------------

async def test_no_discharge_when_the_stored_kwh_costs_more_than_grid_power(
    hass, freezer, calls, batt_calls
):
    """With 50 cents of wear per kWh a stored kWh costs more than the 40 cents
    of the peak price: the battery leaves the house on the grid."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(cycle_cost=0.5))
    await run_cycles(hass, freezer, calls, 2)

    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["reason"] == "discharge_not_worth"
    assert coordinator.battery_data["stored_cost"] == pytest.approx(0.10 / 0.85 + 0.5, abs=0.001)


async def test_what_was_charged_from_the_grid_is_not_given_back_for_less(
    hass, freezer, calls, batt_calls
):
    """`forced` charges the battery from the grid in the cheap period, at 20
    cents. Back in `full_solar` that kWh costs 0.20 / 0.85 = 23.5 out of the
    battery: not given to the house in the cheap period (20), and given in
    the dear one (40). It used to count as sun, at 11.8, in both."""
    set_sources(hass, grid=4400.0, solar=0.0, house=900.0, peak=False)
    set_battery(hass, soc=20.2, charge=3500.0)
    entry = make_entry("forced")
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 12)
    assert coordinator.battery_data["reason"] == "charging_grid"
    assert coordinator.battery_state.stored_price == pytest.approx(0.20, abs=0.005)

    await _choose_mode(hass, freezer, calls, entry, "full_solar")
    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=False)
    set_battery(hass, soc=60.0)
    await run_cycles(hass, freezer, calls, 8)
    assert coordinator.battery_data["reason"] == "discharge_not_worth"
    assert coordinator.battery_data["stored_cost"] == pytest.approx(0.20 / 0.85, abs=0.006)
    assert not [p for p in batt_calls.power if p < 0]

    # Kept over a reload, to the cent.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.battery_state.stored_price == pytest.approx(0.20, abs=0.006)

    # The dear period: it pays, and the battery covers the house.
    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=True)
    await run_cycles(hass, freezer, calls, 12)
    assert coordinator.battery_data["reason"] == "discharging"
    assert batt_calls.power[-1] < 0


async def test_nothing_is_discharged_in_the_cheap_period_when_set_to_never(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=False)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(offpeak_discharge="never"))
    await run_cycles(hass, freezer, calls, 2)
    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["reason"] == "kept_for_peak"

    # The dear period: it discharges as before.
    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=True)
    await run_cycles(hass, freezer, calls, 6)
    assert batt_calls.power[-1] < 0
    assert coordinator.battery_data["reason"] == "discharging"


async def test_set_to_off_nothing_is_discharged_for_the_house_in_either_period(
    hass, freezer, calls, batt_calls
):
    """The battery is there for the quarter-hour peak alone: it does not
    discharge in the dear period either, and still charges on the sun."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=True)
    set_battery(hass)
    entry = make_entry(offpeak_discharge="off")
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 6)
    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["reason"] == "house_off"

    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=False)
    await run_cycles(hass, freezer, calls, 6)
    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["reason"] == "house_off"

    set_sources(hass, grid=-1500.0, solar=2400.0, house=900.0, peak=True)
    await run_cycles(hass, freezer, calls, 8)
    assert batt_calls.power[-1] > 0
    assert coordinator.battery_data["reason"] == "charging_solar"

    select = hass.states.get(battery_entity(hass, entry, "select", "battery_offpeak_discharge"))
    assert select.state == "off"
    assert select.attributes["options"] == ["always", "smart", "never", "off"]


async def test_on_a_single_tariff_the_choice_is_always_or_off(hass, freezer, calls, batt_calls):
    """Without a cheap period the two choices about it say nothing: they
    are not offered, and one that is still stored runs as always."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass)
    entry = make_entry(offpeak_discharge="never", entry_data={"peak_tariff_sensor": None})
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 6)
    entity_id = battery_entity(hass, entry, "select", "battery_offpeak_discharge")
    select = hass.states.get(entity_id)
    assert select.attributes["options"] == ["always", "off"]
    assert select.state == "always"
    assert batt_calls.power[-1] < 0

    await hass.services.async_call(
        "select", "select_option", {"entity_id": entity_id, "option": "off"}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 6)
    assert hass.states.get(entity_id).state == "off"
    assert batt_calls.power[-1] == 0.0
    assert coordinator.battery_data["reason"] == "house_off"


async def test_smart_keeps_everything_while_there_is_no_forecast(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0, peak=False)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(offpeak_discharge="smart"))
    await run_cycles(hass, freezer, calls, 2)

    assert set(batt_calls.power) == {0.0}
    assert coordinator.battery_data["offpeak_floor_soc"] == 100


async def test_a_boost_lets_the_battery_discharge_for_the_car_until_its_level(
    hass, freezer, calls, batt_calls
):
    """Charge once, with the battery: the car's 1380 W is covered with the
    house's 300 W, and the car sees what the battery gives. At the boost
    level the charge goes on from the grid and the battery is back to the
    house alone."""
    set_sources(hass, grid=1680.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass)
    hass.states.async_set("sensor.car_soc", "40", {"unit_of_measurement": "%"})
    entry = make_entry(plug_mode="forced", plug={"ev_soc_sensor": "sensor.car_soc"}, boost_soc=40)
    coordinator = await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.power[-1] == -300.0

    once = "select.plug_charge_once"
    assert "now_battery" in hass.states.get(once).attributes["options"]
    await hass.services.async_call(
        "select", "select_option", {"entity_id": once, "option": "now_battery"}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 8)
    assert batt_calls.power[-1] == -1680.0
    assert coordinator.battery_data["reason"] == "boost"
    assert coordinator.battery_data["boost"] is True

    # The battery follows: the meter reads zero, and what it gives is room
    # for the car, not hidden from it.
    set_sources(hass, grid=0.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass, discharge=1680.0)
    await run_cycles(hass, freezer, calls, 2)
    assert coordinator.data["excess_amps"] == pytest.approx(1380.0 / 230.0, abs=0.05)

    # Down to the boost level: the charge goes on, without the battery.
    set_battery(hass, soc=40.0, discharge=1680.0)
    await run_cycles(hass, freezer, calls, 1)
    # The battery gives the house's 300 W again; the car's 1380 W come
    # from the grid.
    set_sources(hass, grid=1380.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass, soc=40.0, discharge=300.0)
    await run_cycles(hass, freezer, calls, 8)
    assert hass.states.get(once).state == "now"
    assert coordinator.battery_data["boost"] is False
    assert batt_calls.power[-1] == -300.0


async def test_a_boost_survives_a_reload(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=1680.0, solar=0.0, house=300.0, plug="on", plug_power=1380.0)
    set_battery(hass)
    entry = make_entry(plug_mode="off_peak", plug={"is_battery": True}, boost_soc=40)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 2)
    once = "select.plug_charge_once"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": once, "option": "now_battery"}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 4)
    assert hass.states.get(once).attributes["phase"] == "active"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await run_cycles(hass, freezer, calls, 4)
    assert hass.states.get(once).state == "now_battery"
    assert hass.data[DOMAIN][entry.entry_id].battery_data["boost"] is True


async def test_a_boost_is_not_offered_for_the_battery_itself(hass, freezer, calls, batt_calls):
    set_sources(hass)
    set_battery(hass)
    entry = make_entry()
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 1)

    own = hass.states.get(battery_entity(hass, entry, "select", "charge_once"))
    assert "now_battery" not in own.attributes["options"]
    boost = hass.states.get(battery_entity(hass, entry, "number", "battery_boost_soc"))
    # Unset, the boost level is the reserve.
    assert float(boost.state) == 20.0


# ---- taking a battery over and giving it back -------------------------------

ANKERLIKE = dict(
    direction_entity=DIRECTION, direction_charge="charge", direction_discharge="discharge",
    control_entity=CONTROL, control_option="third_party", release_option="self_consumption",
)


def hide_setpoint_outside_third_party(hass: HomeAssistant) -> None:
    """A device whose setpoint and direction only exist in the mode that
    obeys them (the Anker): unavailable now, and they follow the mode."""
    for entity_id in (POWER, DIRECTION):
        hass.states.async_set(entity_id, "unavailable", hass.states.get(entity_id).attributes)

    @callback
    def _on_call(event) -> None:
        data = event.data.get("service_data", {})
        if event.data.get("service") != "select_option" or data.get("entity_id") != CONTROL:
            return
        there = data["option"] == "third_party"
        hass.states.async_set(
            POWER, "0" if there else "unavailable", hass.states.get(POWER).attributes
        )
        hass.states.async_set(
            DIRECTION, "charge" if there else "unavailable",
            hass.states.get(DIRECTION).attributes,
        )

    hass.bus.async_listen(EVENT_CALL_SERVICE, _on_call)


async def test_a_battery_whose_setpoint_only_exists_in_its_control_mode_is_taken_over(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    hide_setpoint_outside_third_party(hass)
    coordinator = await setup(hass, make_entry(**ANKERLIKE))
    await run_cycles(hass, freezer, calls, 3)

    assert batt_calls.all[:4] == [
        (CONTROL, "third_party"),
        (POWER, 0.0), (DIRECTION, "discharge"), (POWER, 900.0),
    ]
    assert coordinator.battery_data["reason"] == "discharging"


async def test_the_direction_is_chosen_before_a_setpoint_of_zero(
    hass, freezer, calls, batt_calls
):
    """Nothing to do (at the reserve): 0 W is still written with a direction,
    because a setpoint without one may be dropped."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, soc=20.0, signed=False)
    await setup(hass, make_entry(**ANKERLIKE))
    await run_cycles(hass, freezer, calls, 3)

    assert batt_calls.all[:4] == [
        (CONTROL, "third_party"), (POWER, 0.0), (DIRECTION, "charge"), (POWER, 0.0),
    ]


async def test_a_battery_in_its_own_mode_is_left_there_while_ems_does_not_control(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    await setup(hass, make_entry(auto_switching=False, **ANKERLIKE))
    await run_cycles(hass, freezer, calls, 3)

    assert batt_calls.all == []


async def test_setting_the_mode_to_unmanaged_gives_the_battery_back(
    hass, freezer, calls, batt_calls
):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    entry = make_entry(**ANKERLIKE)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)
    assert batt_calls.power[-1] == 900.0

    mode = battery_entity(hass, entry, "select", "battery_mode")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": mode, "option": "unmanaged"}, blocking=True
    )
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.all[-2:] == [(POWER, 0.0), (CONTROL, "self_consumption")]

    # And it is left alone from there on.
    before = len(batt_calls.all)
    await run_cycles(hass, freezer, calls, 3)
    assert len(batt_calls.all) == before


async def test_a_new_battery_is_not_touched_while_unmanaged(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    await setup(hass, make_entry(battery_mode=None, **ANKERLIKE))
    await run_cycles(hass, freezer, calls, 3)

    assert batt_calls.all == []


async def test_a_removed_battery_is_given_back(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    entry = make_entry(**ANKERLIKE)
    await setup(hass, entry)
    await run_cycles(hass, freezer, calls, 3)
    assert batt_calls.power[-1] == 900.0

    battery = next(s for s in entry.subentries.values() if s.subentry_type == "battery")
    hass.config_entries.async_remove_subentry(entry, battery.subentry_id)
    await hass.async_block_till_done()
    await run_cycles(hass, freezer, calls, 3)

    assert batt_calls.all[-1] == (CONTROL, "self_consumption")
    assert (POWER, 0.0) in batt_calls.all[-4:]
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.battery_data is None
    assert coordinator._battery_taken is False        # noqa: SLF001


async def test_a_setpoint_in_kilowatts_and_an_inverted_one(hass, freezer, calls, batt_calls):
    """A signed setpoint in kW on which a positive value discharges."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass)
    hass.states.async_set(
        POWER, "0", {"min": -3.5, "max": 3.5, "step": 0.1, "unit_of_measurement": "kW"}
    )
    coordinator = await setup(hass, make_entry(invert_setpoint=True))
    await run_cycles(hass, freezer, calls, 2)

    assert batt_calls.power[-1] == pytest.approx(0.9)
    assert coordinator.battery_data["max_discharge_w"] == 3500.0
    assert coordinator.battery_data["power_w"] == -900


async def test_a_single_sensor_that_is_negative_while_charging(hass, freezer, calls, batt_calls):
    set_sources(hass, grid=0.0, solar=3000.0, house=1000.0)
    set_battery(hass, charge=-2000.0)
    coordinator = await setup(
        hass, make_entry(battery_mode=None, discharge_power_sensor=None, invert_sensor=True)
    )
    await run_cycles(hass, freezer, calls, 2)

    assert coordinator.battery_data["charge_w"] == 2000
    assert coordinator.battery_data["discharge_w"] == 0


# ---- the Anker preset -------------------------------------------------------

async def test_the_anker_preset_fills_in_the_form_from_the_device(hass, calls):
    """The entities are found by the unique ids the Anker integration gives
    them, whatever they are called; one that is not there is named."""
    from homeassistant.helpers import device_registry as dr

    from .conftest import make_entry as plain_entry

    set_sources(hass)
    entry = plain_entry("full_solar")
    await setup(hass, entry)

    anker = MockConfigEntry(domain="anker_solix_official", title="Anker")
    anker.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=anker.entry_id, identifiers={("anker_solix_official", "sn1")},
        name="Solarbank",
    )
    ent_reg = er.async_get(hass)
    found = {}
    for domain, key, state in (
        ("sensor", "battery_soc", "55"),
        ("sensor", "battery_charging_power", "0"),
        ("sensor", "battery_discharging_power", "0"),
        ("sensor", "rated_energy", "7.0"),
        ("sensor", "cumulative_charge_energy", "1.3"),
        ("select", "battery_power_direction", "charge"),
        ("select", "operating_mode", "self_consumption"),
        ("number", "discharge_limit_soc", "10"),
        ("number", "charging_limit_soc", "100"),
        # The setpoint is left out: not found.
    ):
        registered = ent_reg.async_get_or_create(
            domain, "anker_solix_official", f"{anker.entry_id}_{key}",
            config_entry=anker, device_id=device.id,
            suggested_object_id=f"een_andere_naam_{key}",
        )
        found[key] = registered.entity_id
        attributes = {}
        if key == "operating_mode":
            attributes = {"options": ["self_consumption", "third_party_control", "tou_mode"]}
        if key == "battery_power_direction":
            attributes = {"options": ["charge", "discharge"]}
        hass.states.async_set(registered.entity_id, state, attributes)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "battery"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"preset": "anker_solarbank_max_ac"}
    )
    assert result["step_id"] == "preset"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"device": device.id}
    )
    assert result["step_id"] == "entities"
    assert result["description_placeholders"]["missing"] == "power_entity"
    defaults = form_values(result)
    assert defaults["soc_sensor"] == found["battery_soc"]
    assert defaults["charge_power_sensor"] == found["battery_charging_power"]
    assert defaults["discharge_power_sensor"] == found["battery_discharging_power"]
    assert defaults["direction_entity"] == found["battery_power_direction"]
    assert defaults["control_entity"] == found["operating_mode"]
    # Optional entities: the one the device has is filled in, the one it
    # lacks (the discharge counter) is not asked for.
    assert defaults["charge_energy_sensor"] == found["cumulative_charge_energy"]
    assert defaults.get("discharge_energy_sensor") is None
    assert defaults["invert_readback"] is True
    assert defaults["capacity_kwh"] == 7.0
    assert defaults["floor_soc"] == 10.0
    assert defaults["max_discharge_w"] == 800.0

    set_battery(hass)
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], form_input(result, {
        "name": "Solarbank", "priority": 10, "soc_sensor": found["battery_soc"],
        "charge_power_sensor": found["battery_charging_power"],
        "discharge_power_sensor": found["battery_discharging_power"],
        "power_entity": POWER, "direction_entity": found["battery_power_direction"],
        "control_entity": found["operating_mode"], "max_discharge_w": 800.0,
    }))
    assert result["step_id"] == "device"
    suggested = {
        str(marker): (
            marker.default() if marker.default is not vol_undefined()
            else (marker.description or {}).get("suggested_value")
        )
        for marker in result["data_schema"].schema
    }
    assert suggested == {
        "direction_charge": "charge", "direction_discharge": "discharge",
        "control_option": "third_party_control", "release_option": "self_consumption",
    }


def vol_undefined():
    import voluptuous as vol
    return vol.UNDEFINED


async def _reconfigure(hass, entry, change):
    """Open the battery's form, apply ``change`` to it and send it."""
    battery = next(s for s in entry.subentries.values() if s.subentry_type == "battery")
    flows = hass.config_entries.subentries
    result = await flows.async_init(
        (entry.entry_id, "battery"),
        context={"source": "reconfigure", "subentry_id": battery.subentry_id},
    )
    values = {k: v for k, v in form_values(result).items() if v is not None}
    change(values)
    result = await flows.async_configure(result["flow_id"], form_input(result, values))
    await hass.async_block_till_done()
    return result, values, lambda: entry.subentries[battery.subentry_id].data


def _selects(hass):
    hass.states.async_set(DIRECTION, "charge", {"options": ["charge", "discharge"]})
    hass.states.async_set(CONTROL, "own", {"options": ["own", "remote", "manual"]})


SELECTS = dict(
    direction_entity=DIRECTION, direction_charge="charge", direction_discharge="discharge",
    control_entity=CONTROL, control_option="remote", release_option="own",
)


async def test_reconfiguring_asks_the_options_in_the_same_form(hass, calls, batt_calls):
    set_sources(hass)
    set_battery(hass, signed=False)
    _selects(hass)
    entry = make_entry(**SELECTS)
    await setup(hass, entry)

    result, values, data = await _reconfigure(
        hass, entry, lambda v: v.update(capacity_kwh=9.0, control_option="manual")
    )
    assert {k: values[k] for k in SELECTS} == {**SELECTS, "control_option": "manual"}
    assert result["type"] == "abort"            # done: no second step
    assert data()["capacity_kwh"] == 9.0
    assert {k: data()[k] for k in SELECTS} == {**SELECTS, "control_option": "manual"}

    # The one that may be empty can be cleared here; a select that goes takes
    # its options along.
    result, _, data = await _reconfigure(hass, entry, lambda v: v.pop("release_option"))
    assert result["type"] == "abort"
    assert "release_option" not in data()
    result, _, data = await _reconfigure(hass, entry, lambda v: v.pop("direction_entity"))
    assert result["type"] == "abort"
    assert not {"direction_entity", "direction_charge", "direction_discharge"} & set(data())


async def test_reconfiguring_to_another_select_asks_its_options(hass, calls, batt_calls):
    set_sources(hass)
    set_battery(hass, signed=False)
    _selects(hass)
    hass.states.async_set("select.other", "in", {"options": ["in", "out"]})
    entry = make_entry(**SELECTS)
    await setup(hass, entry)
    result, _, data = await _reconfigure(
        hass, entry, lambda v: v.update(direction_entity="select.other")
    )
    assert result["step_id"] == "device"
    # The old names do not exist on the new select: to be picked.
    assert form_values(result)["direction_charge"] is None
    assert form_values(result)["control_option"] == "remote"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {
        "direction_charge": "in", "direction_discharge": "out",
        "control_option": "remote", "release_option": "own",
    })
    assert result["type"] == "abort"
    await hass.async_block_till_done()
    assert (data()["direction_charge"], data()["direction_discharge"]) == ("in", "out")


# ---- a sensor that reads the device's own setpoint back -----------------------

READBACK = "sensor.batt_setpoint_readback"


def set_readback(hass: HomeAssistant, watts: float | None) -> None:
    hass.states.async_set(
        READBACK, "unavailable" if watts is None else str(watts),
        {"unit_of_measurement": "W", "device_class": "power"},
    )


async def test_a_readback_sensor_decides_when_the_setpoint_is_written_again(
    hass, freezer, calls, batt_calls
):
    """The Anker's register is positive while discharging. While the device
    reads back what EMS wrote nothing is written again; once it reads back
    0 W (it restarted) the 900 W discharge is written again within minutes."""
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, signed=False)
    set_readback(hass, 0.0)
    coordinator = await setup(hass, _direction_battery(
        setpoint_readback_sensor=READBACK, invert_readback=True,
    ))
    await run_cycles(hass, freezer, calls, 3)
    assert batt_calls.all[-1] == (POWER, 900.0)
    set_sources(hass, grid=0.0, solar=0.0, house=900.0)
    set_battery(hass, discharge=900.0, signed=False)
    set_readback(hass, 900.0)
    await run_cycles(hass, freezer, calls, 2)
    assert coordinator.battery_data["setpoint_readback_w"] == -900.0
    written = len(batt_calls.all)

    # The device holds it: not one write.
    await run_cycles(hass, freezer, calls, 12)
    assert len(batt_calls.all) == written

    # It restarted and holds 0 W, and so gives nothing: the meter reads 900.
    set_readback(hass, 0.0)
    set_sources(hass, grid=900.0, solar=0.0, house=900.0)
    set_battery(hass, discharge=0.0, signed=False)
    await run_cycles(hass, freezer, calls, 2)
    assert batt_calls.all[written:] == [(POWER, 900.0)]


# ---- the efficiency, learnt from the battery's own counters --------------------

CHARGED = "sensor.batt_charged_total"
DISCHARGED = "sensor.batt_discharged_total"


def set_counters(hass: HomeAssistant, charged: float, discharged: float, unit: str = "kWh") -> None:
    for entity_id, value in ((CHARGED, charged), (DISCHARGED, discharged)):
        hass.states.async_set(
            entity_id, str(value), {"unit_of_measurement": unit, "device_class": "energy"}
        )


async def test_the_efficiency_is_learnt_from_the_counters_and_used(
    hass, freezer, calls, batt_calls
):
    """7 kWh battery: once it has charged 21 kWh the efficiency comes from
    its counters (here 90 %), and that is what a stored kWh is priced on."""
    set_sources(hass)
    set_battery(hass)
    set_counters(hass, 100.0, 80.0)
    coordinator = await setup(hass, make_entry(
        charge_energy_sensor=CHARGED, discharge_energy_sensor=DISCHARGED, efficiency=85,
    ))
    await run_cycles(hass, freezer, calls, 2)
    data = coordinator.battery_data
    assert (data["efficiency"], data["efficiency_learned"]) == (0.85, None)
    assert data["efficiency_needed_kwh"] == 21.0

    # In Wh, to check the unit is read: 22 kWh in, 19.8 kWh out.
    set_counters(hass, 122000.0, 99800.0, unit="Wh")
    await run_cycles(hass, freezer, calls, 2)
    data = coordinator.battery_data
    assert data["efficiency_learned"] == pytest.approx(0.9)
    assert data["efficiency"] == pytest.approx(0.9)
    assert coordinator._state_snapshot()["battery"]["efficiency"]["learned"] == 0.9
    entry = coordinator.entry
    status = hass.states.get(battery_entity(hass, entry, "sensor", "battery_status"))
    assert status.attributes["efficiency"] == 90.0
    assert status.attributes["efficiency_learned"] is True


async def test_without_counters_the_configured_efficiency_stands(
    hass, freezer, calls, batt_calls
):
    set_sources(hass)
    set_battery(hass)
    coordinator = await setup(hass, make_entry(efficiency=80))
    await run_cycles(hass, freezer, calls, 2)
    data = coordinator.battery_data
    assert (data["efficiency"], data["efficiency_learned"]) == (0.8, None)
    assert data["efficiency_needed_kwh"] is None
