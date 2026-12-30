import asyncio
import random
import time
from enum import Enum
from threading import Lock
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    HALF_OPEN = "HALF_OPEN"
    OPEN = "OPEN"


class CircuitBreakerOpenError(Exception):
    """Lanzada cuando el cortocircuito está abierto."""


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, recovery_timeout: float = 15.0) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: float | None = None
        self._lock = Lock()

    @property
    def state(self) -> CircuitState:
        with self._lock:
            if (
                self._state == CircuitState.OPEN
                and self._opened_at is not None
                and (time.monotonic() - self._opened_at) >= self.recovery_timeout
            ):
                self._state = CircuitState.HALF_OPEN
            return self._state

    @property
    def numeric_state(self) -> int:
        st = self.state
        if st == CircuitState.CLOSED:
            return 0
        if st == CircuitState.HALF_OPEN:
            return 1
        return 2

    def allow_request(self) -> bool:
        return self.state != CircuitState.OPEN

    def record_success(self) -> None:
        with self._lock:
            self._failure_count = 0
            self._opened_at = None
            self._state = CircuitState.CLOSED

    def record_failure(self) -> None:
        with self._lock:
            self._failure_count += 1
            if self._state == CircuitState.HALF_OPEN or self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                self._opened_at = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self._failure_count = 0
            self._opened_at = None
            self._state = CircuitState.CLOSED


async def call_with_resilience(
    operation: Callable[[], Awaitable[T]],
    circuit_breaker: CircuitBreaker,
    max_retries: int = 3,
    backoff_base: float = 0.25,
) -> T:
    """
    Ejecuta una llamada remota protegida por Circuit Breaker y reintentos con
    backoff exponencial + jitter (C8, E4).
    """
    if not circuit_breaker.allow_request():
        raise CircuitBreakerOpenError("Cortocircuito abierto hacia la dependencia remota.")

    last_exc: Exception | None = None
    for attempt in range(max_retries):
        try:
            result = await operation()
            circuit_breaker.record_success()
            return result
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries - 1:
                delay = backoff_base * (2**attempt) + random.uniform(0.0, backoff_base)
                await asyncio.sleep(delay)

    circuit_breaker.record_failure()
    assert last_exc is not None
    raise last_exc
