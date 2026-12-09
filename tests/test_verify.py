"""Tests for command verification (did the entity follow the command?)."""
from datetime import datetime, timedelta

from ems_core import CommandVerifier
from ems_core.verify import SWITCH, SETPOINT

T0 = datetime(2026, 7, 1, 8, 0, 0)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def test_nothing_expected_gives_no_verdict():
    v = CommandVerifier()
    assert v.check("a", SWITCH, True, T0, 30) is None
    assert v.failing(1) == {}


def test_match_is_true_at_once():
    v = CommandVerifier()
    v.expect("a", SWITCH, True, T0)
    assert v.check("a", SWITCH, True, at(1), 30) is True


def test_mismatch_waits_for_the_settle_time():
    v = CommandVerifier()
    v.expect("a", SWITCH, True, T0)
    assert v.check("a", SWITCH, False, at(10), 30) is None
    assert v.check("a", SWITCH, False, at(20), 30) is None
    assert v.check("a", SWITCH, False, at(30), 30) is False


def test_repeating_the_same_expectation_keeps_the_clock():
    v = CommandVerifier()
    for i in range(4):
        v.expect("a", SWITCH, True, at(10 * i))
    assert v.check("a", SWITCH, False, at(30), 30) is False


def test_a_run_of_mismatches_becomes_failing_and_a_match_ends_it():
    v = CommandVerifier()
    v.expect("a", SETPOINT, 10.0, T0)
    verdicts = [v.check("a", SETPOINT, 16.0, at(s), 30, 0.25) for s in range(10, 100, 10)]
    # One verdict per settle time: at 30, 60 and 90 s.
    assert verdicts.count(False) == 3
    assert v.failing(3) == {("a", SETPOINT): (10.0, 16.0)}
    assert v.failing(4) == {}
    assert v.check("a", SETPOINT, 10.0, at(100), 30, 0.25) is True
    assert v.failing(1) == {}


def test_setpoint_tolerance():
    v = CommandVerifier()
    v.expect("a", SETPOINT, 9.5, T0)
    assert v.check("a", SETPOINT, 9.7, at(60), 30, 0.25) is True
    assert v.check("a", SETPOINT, 9.0, at(60), 30, 0.25) is False


def test_a_new_expectation_restarts_the_clock_but_not_the_count():
    v = CommandVerifier()
    v.expect("a", SETPOINT, 10.0, T0)
    assert v.check("a", SETPOINT, 16.0, at(30), 30) is False
    v.expect("a", SETPOINT, 12.0, at(30))
    assert v.check("a", SETPOINT, 16.0, at(40), 30) is None
    assert v.check("a", SETPOINT, 16.0, at(60), 30) is False
    assert v.failing(2) == {("a", SETPOINT): (12.0, 16.0)}


def test_unknown_reading_gives_no_verdict():
    v = CommandVerifier()
    v.expect("a", SETPOINT, 10.0, T0)
    assert v.check("a", SETPOINT, None, at(600), 30) is None


def test_forget_prune_and_clear():
    v = CommandVerifier()
    for uid in ("a", "b"):
        v.expect(uid, SWITCH, True, T0)
        v.check(uid, SWITCH, False, at(30), 30)
    assert set(v.failing(1)) == {("a", SWITCH), ("b", SWITCH)}
    v.forget("a", SWITCH)
    assert set(v.failing(1)) == {("b", SWITCH)}
    v.prune(["a"])
    assert v.failing(1) == {}
    v.expect("a", SWITCH, True, T0)
    v.clear()
    assert v.check("a", SWITCH, False, at(60), 30) is None
