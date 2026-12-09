"""Cycle recording: one JSON line per control cycle, for the replay tests.

Opt-in (the ``record_cycles`` option). Each line is a self-contained record
of what the decision core received and decided (see ``ems_core.replay``);
lines copied out of the file into ``tests/scenarios/`` become regression
tests. Writes go through a queue to a writer thread, so the event loop never
waits on the disk, and the file rotates so it cannot fill the config share.
"""
from __future__ import annotations

import json
import logging
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from queue import SimpleQueue

CYCLE_LOG_FILENAME = "ems_cycles.jsonl"
# A line is roughly 1–2 kB per appliance; at one line per 10 s this keeps a
# few days for a typical installation.
_MAX_BYTES = 10_000_000
_BACKUPS = 3


class CycleRecorder:
    """Writes cycle records to a rotating JSON-lines file."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._logger = logging.Logger("ems_cycles", level=logging.INFO)
        self._listener: QueueListener | None = None
        self._queue_handler: QueueHandler | None = None

    def start(self) -> None:
        """Open the file and start the writer thread (blocking: run in an executor)."""
        if self._listener is not None:
            return
        file_handler = RotatingFileHandler(
            self._path, maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        queue: SimpleQueue = SimpleQueue()
        self._listener = QueueListener(queue, file_handler)
        self._listener.start()
        self._queue_handler = QueueHandler(queue)
        self._logger.addHandler(self._queue_handler)

    def stop(self) -> None:
        """Flush and close (blocking: run in an executor)."""
        if self._queue_handler is not None:
            self._logger.removeHandler(self._queue_handler)
            self._queue_handler = None
        if self._listener is not None:
            self._listener.stop()
            for handler in self._listener.handlers:
                handler.close()
            self._listener = None

    def write(self, record: dict) -> None:
        """Queue one record; never raises into the control cycle."""
        if self._queue_handler is None:
            return
        try:
            self._logger.info(json.dumps(record, separators=(",", ":")))
        except (TypeError, ValueError):
            logging.getLogger(__name__).exception("could not serialise a cycle record")
