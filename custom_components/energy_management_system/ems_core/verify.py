"""Did the appliance do what it was told? — pure bookkeeping.

A service call that returns without an error only says the command was
accepted. The shell tells the verifier what it expects an entity to read
after each cycle (``expect``) and, at the start of the next cycles, what the
entity really reads (``check``). An entity that still disagrees after a
settle time is a mismatch; a run of them becomes a repairs issue.
"""
from __future__ import annotations

SWITCH = "switch"
SETPOINT = "setpoint"


def _matches(expected, actual, tolerance: float) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return bool(expected) == bool(actual)
    return abs(float(expected) - float(actual)) <= tolerance


class CommandVerifier:
    """Expected entity values per (appliance uid, kind), and how they fared."""

    def __init__(self) -> None:
        # (uid, kind) -> (expected value, since when it is expected)
        self._expected: dict = {}
        # (uid, kind) -> consecutive mismatches
        self._mismatches: dict = {}
        # (uid, kind) -> (expected, actual) of the last mismatch
        self._last: dict = {}

    def expect(self, uid: str, kind: str, value, now) -> None:
        """Note what the entity should read from now on.

        An unchanged expectation keeps its clock: the control loop repeats a
        command every cycle while the entity disagrees, and restarting the
        settle time each time would never reach a verdict.
        """
        key = (uid, kind)
        current = self._expected.get(key)
        if current is None or current[0] != value:
            self._expected[key] = (value, now)

    def forget(self, uid: str, kind: str) -> None:
        """Drop one expectation and its history (nothing is commanded)."""
        key = (uid, kind)
        self._expected.pop(key, None)
        self._mismatches.pop(key, None)
        self._last.pop(key, None)

    def clear(self) -> None:
        """Drop everything (the controller is not commanding)."""
        self._expected.clear()
        self._mismatches.clear()
        self._last.clear()

    def prune(self, uids) -> None:
        """Forget appliances that are no longer managed."""
        keep = set(uids)
        for key in [k for k in self._expected if k[0] not in keep]:
            self.forget(*key)

    def check(self, uid: str, kind: str, actual, now, after_seconds: float,
              tolerance: float = 0.0):
        """Compare the entity's reading with what is expected.

        True: it matches (the run of mismatches ends). False: it still
        disagrees ``after_seconds`` after the expectation was set — counted,
        and the settle time starts again for the next verdict. None: nothing
        expected, the reading is unknown, or it is too early to judge.
        """
        key = (uid, kind)
        current = self._expected.get(key)
        if current is None or actual is None:
            return None
        expected, since = current
        if _matches(expected, actual, tolerance):
            self._mismatches.pop(key, None)
            self._last.pop(key, None)
            return True
        if (now - since).total_seconds() < after_seconds:
            return None
        self._mismatches[key] = self._mismatches.get(key, 0) + 1
        self._last[key] = (expected, actual)
        self._expected[key] = (expected, now)
        return False

    def failing(self, threshold: int) -> dict:
        """(uid, kind) -> (expected, actual) for runs of ``threshold`` mismatches."""
        return {
            key: self._last[key]
            for key, count in self._mismatches.items()
            if count >= threshold
        }
