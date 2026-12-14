"""Tests for the tariff latch and the meter-quarter offset."""
from datetime import datetime, timedelta

from ems_core import TariffLatch, quarter_reset_offset, modes_for, mode_for
from ems_core.const import (
    MODES, MODE_OFF_PEAK, MODE_PARTIAL_SOLAR,
    TARIFF_CONFIRM_SECONDS, TARIFF_HOLD_SECONDS, QUARTER_OFFSET_MAX_SECONDS,
)

T0 = datetime(2026, 12, 12, 18, 0, 0)


def _at(seconds):
    return T0 + timedelta(seconds=seconds)


def test_first_reading_is_believed_at_once():
    latch = TariffLatch()
    assert latch.update(False, T0) is False


def test_nothing_known_counts_as_peak():
    assert TariffLatch().update(None, T0) is True


def test_one_cycle_flip_is_not_believed():
    # Off-peak, one reading of "peak" while Home Assistant stops, then back.
    latch = TariffLatch()
    latch.update(False, T0)
    assert latch.update(True, _at(10)) is False
    assert latch.update(False, _at(20)) is False
    # The confirmation starts over: 20 s of "peak" later is still not it.
    assert latch.update(True, _at(30)) is False
    assert latch.update(True, _at(50)) is False


def test_a_change_that_lasts_is_believed_after_the_confirmation():
    latch = TariffLatch()
    latch.update(False, T0)
    assert latch.update(True, _at(10)) is False
    assert latch.update(True, _at(10 + TARIFF_CONFIRM_SECONDS - 1)) is False
    assert latch.update(True, _at(10 + TARIFF_CONFIRM_SECONDS)) is True
    assert latch.note == "changed"


def test_unavailable_sensor_keeps_the_last_value_for_a_while():
    latch = TariffLatch()
    latch.update(False, T0)
    assert latch.update(None, _at(10)) is False
    assert latch.note == "held"
    assert latch.update(None, _at(TARIFF_HOLD_SECONDS - 1)) is False
    assert latch.update(None, _at(TARIFF_HOLD_SECONDS)) is True
    assert latch.note == "expired"
    # Back: believed at once, there is nothing to compare it with.
    assert latch.update(False, _at(TARIFF_HOLD_SECONDS + 10)) is False


def test_dropout_does_not_confirm_a_pending_change():
    latch = TariffLatch()
    latch.update(False, T0)
    latch.update(True, _at(10))
    latch.update(None, _at(20))
    assert latch.update(True, _at(10 + TARIFF_CONFIRM_SECONDS)) is False


# ---- the meter's quarter -----------------------------------------------------

BOUNDARY = 1_797_000_300.0      # a multiple of 900


def test_reset_fifteen_seconds_late_is_an_offset_of_fifteen():
    # Read 1.2 s after the reset, at 4.1 kW: the average already holds 5 W.
    reading = 4.1 * 1.2 / 900
    offset = quarter_reset_offset(3.63, reading, BOUNDARY + 16.2, 4.1)
    assert abs(offset - 15.0) < 0.1


def test_reset_before_the_boundary_is_a_negative_offset():
    offset = quarter_reset_offset(3.6, 0.0, BOUNDARY - 5.0, 3.0)
    assert abs(offset + 5.0) < 0.1


def test_no_reset_no_offset():
    assert quarter_reset_offset(1.20, 1.25, BOUNDARY + 300, 3.0) is None
    assert quarter_reset_offset(None, 0.01, BOUNDARY + 15, 3.0) is None


def test_drop_far_from_a_boundary_is_not_a_quarter():
    late = BOUNDARY + QUARTER_OFFSET_MAX_SECONDS + 60
    assert quarter_reset_offset(2.0, 0.0, late, 3.0) is None


# ---- a single tariff ---------------------------------------------------------

def test_off_peak_mode_is_offered_only_with_a_cheap_period():
    assert MODE_OFF_PEAK in modes_for(True)
    single = modes_for(False)
    assert MODE_OFF_PEAK not in single
    assert single == [m for m in MODES if m != MODE_OFF_PEAK]


def test_off_peak_appliance_on_a_single_tariff_follows_the_surplus():
    assert mode_for(MODE_OFF_PEAK, False) == MODE_PARTIAL_SOLAR
    assert mode_for(MODE_OFF_PEAK, True) == MODE_OFF_PEAK


def test_other_modes_do_not_depend_on_the_tariff():
    for mode in modes_for(False):
        assert mode_for(mode, False) == mode
        assert mode_for(mode, True) == mode
