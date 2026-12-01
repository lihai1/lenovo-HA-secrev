"""RetryPolicy — 429/5xx/connect/timeout retry with backoff + jitter (Req. 5, SPEC §3.8).

The provider raises typed ProviderError; this policy decides. Budget is re-checked
before every retry so a retry can never overspend (ADR-0011).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import TypeVar

from .providers.base import ChatResponse, ProviderError

T = TypeVar("T")


class RetryPolicy:
    def __init__(
        self,
        max_attempts: int = 5,
        base_s: float = 1.0,
        cap_s: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.max_attempts = max_attempts
        self.base_s = base_s
        self.cap_s = cap_s
        self._sleep = sleep
        self._rng = rng or random.Random()

    def call(
        self,
        fn: Callable[[], ChatResponse],
        on_retry: Callable[[int, ProviderError, float], None] | None = None,
        can_afford: Callable[[], bool] = lambda: True,
    ) -> ChatResponse:
        last: ProviderError | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                return fn()
            except ProviderError as e:
                last = e
                if not e.retryable or attempt == self.max_attempts:
                    raise
                if e.retry_after is not None:
                    wait = e.retry_after
                elif e.status == 429:
                    wait = self._rate_limit_wait(attempt)
                else:
                    wait = self._jittered(attempt)
                if not can_afford():
                    raise ProviderError(f"budget exhausted before retry: {e}", status=e.status, retryable=False) from e
                if on_retry is not None:
                    on_retry(attempt, e, wait)
                self._sleep(wait)
        raise last  # pragma: no cover - unreachable

    def _jittered(self, attempt: int) -> float:
        raw = min(self.cap_s, self.base_s * (2 ** (attempt - 1)))
        return self._rng.uniform(0, raw)  # full jitter

    def _rate_limit_wait(self, attempt: int) -> float:
        """429 without Retry-After: rate windows are typically per-minute, so
        second-scale backoff burns all attempts before the window resets.
        Scale linearly toward the cap with a floor that keeps early retries cheap."""
        raw = min(self.cap_s, 15.0 * attempt)
        return self._rng.uniform(5.0, raw)
