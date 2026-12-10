import random

import pytest

from voiceops.worker.retry import CircuitBreaker, backoff_seconds


def test_backoff_is_bounded_and_grows():
    rng = random.Random(7)
    for attempt in range(1, 12):
        ceiling = min(120.0, 2.0 * 2 ** (attempt - 1))
        samples = [backoff_seconds(attempt, 2.0, 120.0, rng) for _ in range(200)]
        assert min(samples) >= 1
        assert max(samples) <= round(ceiling)
    # Full jitter spreads retries: later attempts have a much wider spread than early ones.
    early = {backoff_seconds(1, 2.0, 120.0, rng) for _ in range(200)}
    late = {backoff_seconds(8, 2.0, 120.0, rng) for _ in range(200)}
    assert len(late) > len(early)


def test_backoff_floor_configurable():
    assert backoff_seconds(1, 0.0, 10.0, random.Random(1), floor=0) == 0


def test_circuit_breaker_opens_half_opens_and_closes():
    now = [100.0]
    cb = CircuitBreaker(threshold=3, base_pause=5.0, max_pause=60.0, clock=lambda: now[0])
    assert cb.state == "closed"
    assert not cb.record_failure()
    assert not cb.record_failure()
    assert cb.record_failure()
    assert cb.state == "open"
    assert cb.seconds_until_half_open() == pytest.approx(5.0)
    now[0] += 5.0
    assert cb.state == "half_open"
    assert cb.record_failure()  # failure while half-open re-opens with a doubled pause
    assert cb.state == "open"
    assert cb.seconds_until_half_open() == pytest.approx(10.0)
    now[0] += 10.0
    assert cb.state == "half_open"
    cb.record_success()
    assert cb.state == "closed"


def test_failures_while_open_do_not_extend_the_pause():
    """Regression: in-flight messages failing after the circuit opened, or several
    concurrent failures during a half-open probe, used to double the pause once each
    (30 -> 60 -> 120 s within a millisecond), delaying recovery long after the database
    was back. Found in a real PostgreSQL outage drill."""
    now = [0.0]
    cb = CircuitBreaker(threshold=2, base_pause=15.0, max_pause=60.0, clock=lambda: now[0])
    cb.record_failure()
    assert cb.record_failure()
    for _ in range(10):  # stragglers that were already in flight
        assert not cb.record_failure()
    assert cb.seconds_until_half_open() == pytest.approx(15.0)
    now[0] += 15.0
    assert cb.state == "half_open"
    assert cb.record_failure()  # the probe fails: one doubling
    assert not cb.record_failure()  # concurrent failure in the same instant: no further doubling
    assert not cb.record_failure()
    assert cb.seconds_until_half_open() == pytest.approx(30.0)
    now[0] += 30.0
    assert cb.record_failure()
    now[0] += 60.0
    assert cb.record_failure()
    assert cb.seconds_until_half_open() == pytest.approx(60.0)  # capped


def test_success_resets_failure_count():
    cb = CircuitBreaker(threshold=2)
    cb.record_failure()
    cb.record_success()
    assert not cb.record_failure()
    assert cb.state == "closed"


@pytest.mark.parametrize("attempt", [0, -1])
def test_backoff_handles_nonpositive_attempt(attempt):
    assert backoff_seconds(attempt, 2.0, 120.0, random.Random(1)) >= 1
