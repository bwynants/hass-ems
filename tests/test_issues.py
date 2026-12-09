"""Tests for the repairs-issue bookkeeping (pure)."""
from datetime import datetime, timedelta, timezone

from ems_core import count_failures, overdue

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def test_overdue_only_after_the_wait():
    since: dict = {}
    assert overdue(since, ["sensor.grid"], at(0), 180) == []
    assert overdue(since, ["sensor.grid"], at(170), 180) == []
    assert overdue(since, ["sensor.grid"], at(180), 180) == ["sensor.grid"]


def test_overdue_clock_restarts_after_a_recovery():
    since: dict = {}
    overdue(since, ["sensor.grid"], at(0), 180)
    # Back for one cycle: forgotten, so the next dropout starts from zero.
    assert overdue(since, [], at(100), 180) == []
    assert since == {}
    assert overdue(since, ["sensor.grid"], at(110), 180) == []
    assert overdue(since, ["sensor.grid"], at(280), 180) == []
    assert overdue(since, ["sensor.grid"], at(290), 180) == ["sensor.grid"]


def test_overdue_tracks_each_entity_on_its_own_clock():
    since: dict = {}
    overdue(since, ["sensor.a"], at(0), 180)
    assert overdue(since, ["sensor.a", "sensor.b"], at(100), 180) == []
    assert overdue(since, ["sensor.a", "sensor.b"], at(200), 180) == ["sensor.a"]
    assert overdue(since, ["sensor.b", "sensor.a"], at(300), 180) == ["sensor.b", "sensor.a"]


def test_overdue_ignores_duplicates():
    since: dict = {}
    overdue(since, ["sensor.a", "sensor.a"], at(0), 180)
    assert overdue(since, ["sensor.a", "sensor.a"], at(180), 180) == ["sensor.a"]


def test_failures_need_the_threshold_in_a_row():
    counts: dict = {}
    assert count_failures(counts, {"car": False}, 3) == set()
    assert count_failures(counts, {"car": False}, 3) == set()
    assert count_failures(counts, {"car": False}, 3) == {"car"}
    assert counts == {"car": 3}


def test_a_success_resets_the_run():
    counts: dict = {}
    count_failures(counts, {"car": False}, 3)
    count_failures(counts, {"car": False}, 3)
    assert count_failures(counts, {"car": True}, 3) == set()
    assert counts == {}
    assert count_failures(counts, {"car": False}, 3) == set()


def test_a_cycle_without_a_command_keeps_the_count():
    counts: dict = {}
    for _ in range(3):
        count_failures(counts, {"car": False}, 3)
    # Nothing sent this cycle: the issue stands, the count does not move.
    assert count_failures(counts, {}, 3) == {"car"}
    assert counts == {"car": 3}
    assert count_failures(counts, {"car": True}, 3) == set()


def test_failures_are_counted_per_appliance():
    counts: dict = {}
    for _ in range(3):
        failing = count_failures(counts, {"car": False, "boiler": True}, 3)
    assert failing == {"car"}
