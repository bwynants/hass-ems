"""The battery's round-trip efficiency, learnt from its own energy counters."""
import pytest

from ems_core.efficiency import Efficiency, MIN_CAPACITIES, WINDOW_CAPACITIES

CAP = 7.0


def test_nothing_is_learnt_before_three_capacities_were_charged():
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=False)
    e.update(100.0 + MIN_CAPACITIES * CAP - 0.1, 80.0 + 17.0, 50.0, CAP, idle=False)
    assert e.learned is None
    assert e.charged_kwh(120.9) == pytest.approx(20.9)


def test_what_came_out_over_what_went_in():
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=False)
    e.update(125.0, 80.0 + 25.0 * 0.88, 50.0, CAP, idle=False)
    assert e.learned == pytest.approx(0.88)


def test_what_is_still_in_the_battery_counts_as_kept():
    """25 kWh in, 18.9 out and the battery 30 % fuller (2.1 kWh): 84 %."""
    e = Efficiency()
    e.update(100.0, 80.0, 40.0, CAP, idle=False)
    e.update(125.0, 98.9, 70.0, CAP, idle=False)
    assert e.learned == pytest.approx(0.84)


def test_what_it_loses_standing_by_is_not_a_conversion_loss():
    """A winter: 25 kWh in, 15 out, and 100 % of charge (7 kWh) lost a percent
    at a time while it did nothing. The conversion is still 88 %."""
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=True)
    soc = 50.0
    for _ in range(50):
        soc -= 1.0
        e.update(100.0, 80.0, soc, CAP, idle=True)      # standing by: 50 % lost
        soc += 1.0
        e.update(100.0, 80.0, soc, CAP, idle=False)     # charged back
    for _ in range(50):
        soc -= 1.0
        e.update(100.0, 80.0, soc, CAP, idle=True)
        soc += 1.0
        e.update(100.0, 80.0, soc, CAP, idle=False)
    assert e.standby_kwh(CAP) == pytest.approx(7.0)
    e.update(125.0, 95.0, 50.0, CAP, idle=False)
    assert e.learned == pytest.approx((15.0 + 7.0) / 25.0)


def test_a_reading_that_flickers_between_two_percents_adds_nothing():
    e = Efficiency()
    e.update(100.0, 80.0, 41.0, CAP, idle=True)
    for soc in (40.0, 41.0) * 20:
        e.update(100.0, 80.0, soc, CAP, idle=True)
    assert e.idle_soc == 0.0


def test_a_jump_in_the_state_of_charge_while_idle_is_not_consumption():
    e = Efficiency()
    e.update(100.0, 80.0, 60.0, CAP, idle=True)
    e.update(100.0, 80.0, 52.0, CAP, idle=True)     # the device corrects itself
    assert e.idle_soc == 0.0


def test_a_figure_that_cannot_be_an_efficiency_is_not_taken():
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=False)
    e.update(125.0, 120.0, 50.0, CAP, idle=False)       # 160 %
    assert e.learned is None
    e.update(126.0, 85.0, 50.0, CAP, idle=False)        # 19 %
    assert e.learned is None


def test_the_window_starts_again_and_the_last_figure_stands_meanwhile():
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=False)
    whole = WINDOW_CAPACITIES * CAP
    e.update(100.0 + whole, 80.0 + whole * 0.9, 50.0, CAP, idle=False)
    assert e.learned == pytest.approx(0.9)
    assert e.charged_kwh(100.0 + whole) == 0.0
    e.update(100.0 + whole + 5.0, 80.0 + whole * 0.9 + 1.0, 50.0, CAP, idle=False)
    assert e.learned == pytest.approx(0.9)


def test_a_counter_that_was_reset_starts_the_window_again():
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=False)
    e.update(110.0, 88.0, 50.0, CAP, idle=False)
    e.update(0.4, 0.2, 50.0, CAP, idle=False)
    assert (e.charge0, e.discharge0) == (0.4, 0.2)


def test_without_a_reading_or_a_capacity_nothing_happens():
    e = Efficiency()
    e.update(None, 80.0, 50.0, CAP, idle=False)
    e.update(100.0, 80.0, None, CAP, idle=False)
    e.update(100.0, 80.0, 50.0, None, idle=False)
    assert e.charge0 is None and e.learned is None


def test_it_survives_a_restart():
    e = Efficiency()
    e.update(100.0, 80.0, 50.0, CAP, idle=True)
    e.update(100.0, 80.0, 49.0, CAP, idle=True)
    e.update(125.0, 101.0, 49.0, CAP, idle=False)
    back = Efficiency.from_dict(e.to_dict())
    assert (back.charge0, back.discharge0, back.soc0, back.idle_soc) == (100.0, 80.0, 50.0, 1.0)
    assert back.learned == pytest.approx(e.learned, abs=0.001)
    assert Efficiency.from_dict({"learned": 7}).learned is None
    assert Efficiency.from_dict(None).charge0 is None
