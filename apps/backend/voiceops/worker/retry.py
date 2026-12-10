from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field


def backoff_seconds(attempt: int, base: float, cap: float, rng: random.Random | None = None, floor: int = 1) -> int:
    """Exponential backoff with *full jitter* (AWS Architecture Blog, 2015):
    sleep = uniform(0, min(cap, base * 2**(attempt-1))), floored at 1 s because the delay
    is applied as an SQS visibility timeout (integer seconds)."""
    r = rng or random
    ceiling = min(cap, base * (2 ** max(0, attempt - 1)))
    return max(floor, round(r.uniform(0, ceiling)))


@dataclass
class CircuitBreaker:
    """Pauses polling after consecutive infrastructure failures, so a database outage does
    not burn every queued message's attempt budget and flood the DLQ.

    closed -> (threshold consecutive infra failures) -> open (no polling for `pause`)
    open -> (pause elapsed) -> half_open (one message at a time)
    half_open -> success -> closed | failure -> open (pause doubles, capped)
    """

    threshold: int = 5
    base_pause: float = 15.0
    max_pause: float = 60.0
    _failures: int = 0
    _opened_until: float = 0.0
    _pause: float = 0.0
    clock: Callable[[], float] = time.monotonic
    _probe_in_flight: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_until == 0.0:
                return "closed"
            return "open" if self.clock() < self._opened_until else "half_open"

    def seconds_until_half_open(self) -> float:
        with self._lock:
            return max(0.0, self._opened_until - self.clock())

    def try_acquire_probe(self) -> bool:
        """In half-open state, admit exactly one probe until its result is recorded."""
        with self._lock:
            if self._probe_in_flight:
                return False
            self._probe_in_flight = True
            return True

    def release_probe(self) -> None:
        with self._lock:
            self._probe_in_flight = False

    def record_success(self) -> None:
        with self._lock:
            if self._opened_until != 0.0 and self.clock() < self._opened_until:
                return  # work started before the circuit opened is not evidence of recovery
            self._probe_in_flight = False
            self._failures = 0
            self._opened_until = 0.0
            self._pause = 0.0

    def record_failure(self) -> bool:
        """Returns True if this failure opened (or re-opened) the circuit.

        Failures reported while the circuit is already open come from messages that were
        in flight when it opened; they must not extend or double the pause, or a burst of
        them would push the next probe out to ``max_pause`` long after the dependency
        recovered.
        """
        with self._lock:
            now = self.clock()
            if self._opened_until != 0.0 and now < self._opened_until:
                return False
            self._probe_in_flight = False
            self._failures += 1
            half_open = self._opened_until != 0.0
            if half_open or self._failures >= self.threshold:
                self._pause = min(self.max_pause, self._pause * 2 if self._pause else self.base_pause)
                self._opened_until = now + self._pause
                return True
            return False
