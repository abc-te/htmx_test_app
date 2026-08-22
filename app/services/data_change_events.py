from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Condition
from time import time


@dataclass(frozen=True)
class DataChangeEvent:
    sequence: int
    table_id: int
    changed_by: int
    occurred_at: float


class DataChangeEvents:
    def __init__(self):
        self._condition = Condition()
        self._sequence = 0
        self._events: deque[DataChangeEvent] = deque(maxlen=500)

    def current_sequence(self) -> int:
        with self._condition:
            return self._sequence

    def publish(self, table_id: int, changed_by: int) -> None:
        with self._condition:
            self._sequence += 1
            self._events.append(DataChangeEvent(self._sequence, table_id, changed_by, time()))
            self._condition.notify_all()

    def wait_after(self, sequence: int, timeout: float = 20) -> list[DataChangeEvent]:
        with self._condition:
            if self._sequence <= sequence:
                self._condition.wait(timeout)
            return [event for event in self._events if event.sequence > sequence]


data_change_events = DataChangeEvents()
