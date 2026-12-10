"""Failure taxonomy for the worker.

* ``TransientError`` - may succeed on retry (DB unavailable, lock timeout, dependency hiccup).
* ``PermanentError`` - retrying cannot help (invalid message, unsupported schema version).

Unclassified exceptions are treated as transient but still bounded by the attempt limit,
so a code bug ends in the DLQ instead of looping forever.
"""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError


class TransientError(Exception):
    pass


class PermanentError(Exception):
    pass


class SimulatedTransientFailure(TransientError):
    pass


class SimulatedPermanentFailure(PermanentError):
    pass


class SimulatedDatabaseOutage(TransientError):
    pass


def is_infrastructure_error(exc: BaseException) -> bool:
    """Errors that suggest a systemic outage (used by the worker's circuit breaker)."""
    if isinstance(exc, SimulatedDatabaseOutage | OperationalError | PoolTimeoutError):
        return True
    return isinstance(exc, DBAPIError) and bool(exc.connection_invalidated)


def classify_error(exc: BaseException) -> str:
    if isinstance(exc, PermanentError):
        return "permanent"
    return "transient"
