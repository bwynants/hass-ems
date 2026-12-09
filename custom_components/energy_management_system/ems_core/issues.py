"""Bookkeeping behind the repairs issues — pure, stdlib only.

The shell decides *what* a problem is (an entity that is unavailable, a
service call that raised); these helpers decide *when* it has lasted long
enough to be worth a repairs issue, so a blip never raises one.
"""
from __future__ import annotations

from collections.abc import Iterable


def overdue(since: dict, missing: Iterable[str], now, after_seconds: float) -> list[str]:
    """The ids in ``missing`` that have been missing for ``after_seconds``.

    ``since`` maps id -> when it was first seen missing and is updated in
    place: an id that is no longer missing is dropped (so its clock restarts
    if it goes missing again), a new one is stamped ``now``. The result keeps
    the order of ``missing``.
    """
    current = list(dict.fromkeys(missing))
    for gone in set(since) - set(current):
        del since[gone]
    result = []
    for key in current:
        first = since.setdefault(key, now)
        if (now - first).total_seconds() >= after_seconds:
            result.append(key)
    return result


def count_failures(counts: dict, outcomes: dict, threshold: int) -> set:
    """The ids whose last ``threshold`` commands all failed.

    ``outcomes`` maps id -> True (a command went out fine) / False (it
    failed) for the ids commanded this cycle; ``counts`` holds the running
    number of consecutive failures and is updated in place. An id that was
    not commanded this cycle keeps its count: no news is not a success.
    """
    for key, ok in outcomes.items():
        if ok:
            counts.pop(key, None)
        else:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count >= threshold}
