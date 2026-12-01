"""Contract tests: budget hard stop (Req. 6, ADR-0011) + retry with backoff (Req. 5)."""

from __future__ import annotations

import pytest

from secrev.budget import BudgetTracker
from secrev.providers.base import ChatResponse, ProviderError, Usage
from secrev.retry import RetryPolicy

# --- budget: reserve / clamp / refuse ---------------------------------------


def test_reserve_refuses_when_even_min_tokens_unaffordable() -> None:
    b = BudgetTracker(budget=0.0001, price_out_per_mtok=1.0, configured_max_tokens=2048)
    assert b.reserve(prompt_chars=300) is None  # 256 tokens would cost $0.000256 > $0.0001


def test_reserve_clamps_max_tokens_to_remaining_budget() -> None:
    # $1 budget, $1/mtok output → 1_000_000 tokens affordable, clamp to configured
    b = BudgetTracker(budget=1.0, price_out_per_mtok=1.0, configured_max_tokens=2048)
    r = b.reserve(prompt_chars=0)
    assert r is not None and r.max_tokens == 2048


def test_reserve_partial_clamp() -> None:
    # spent 0.4 of 1.0; prompt cost 0 → 600k tokens affordable → clamp 2048? no:
    # remaining 0.6 → 600_000 tokens > 2048 → still configured cap
    b = BudgetTracker(budget=1.0, price_out_per_mtok=1.0, configured_max_tokens=2048)
    b.spent = 0.4
    r = b.reserve(prompt_chars=0)
    assert r is not None and r.max_tokens == 2048
    # tighter: remaining 0.0006 → 600 tokens affordable
    b.spent = 0.9994
    r = b.reserve(prompt_chars=0)
    assert r is not None and r.max_tokens == 600


def test_reserve_refuses_after_spent() -> None:
    b = BudgetTracker(budget=1.0, price_out_per_mtok=1.0, configured_max_tokens=2048)
    b.spent = 0.9999  # remaining 0.0001 → 100 tokens < 256 min
    assert b.reserve(prompt_chars=0) is None


def test_zero_prices_always_reserve() -> None:
    b = BudgetTracker(budget=0.0, configured_max_tokens=2048)
    r = b.reserve(prompt_chars=100_000)
    assert r is not None and r.max_tokens == 2048


# --- budget: stream meter abort ----------------------------------------------


def test_meter_aborts_at_threshold() -> None:
    b = BudgetTracker(budget=0.001, price_out_per_mtok=1.0, configured_max_tokens=2048)
    r = b.reserve(prompt_chars=0)
    assert r is not None and r.max_tokens == 1000  # clamped: 1000 tokens = full budget
    assert b.meter(500) is True  # 500 tokens = $0.0005 < $0.001
    assert b.meter(400) is True  # 900 tokens = $0.0009 < $0.001
    assert b.meter(200) is False  # 1100 tokens = $0.0011 >= budget


def test_meter_aborts_when_prompt_ate_the_budget() -> None:
    b = BudgetTracker(budget=0.002, price_in_per_mtok=1.0, price_out_per_mtok=1.0)
    r = b.reserve(prompt_chars=3000)  # est 1000 tokens in → $0.001 prompt
    assert r is not None and r.max_tokens == 1000
    assert b.meter(999) is True  # $0.001999 < budget
    assert b.meter(1) is False  # exactly at budget → abort (never exceed)


def test_meter_zero_prices_never_aborts() -> None:
    b = BudgetTracker(budget=0.0)
    b.reserve(prompt_chars=5000)
    assert b.meter(10**9) is True


# --- budget: charge -----------------------------------------------------------


def test_charge_reported_usage() -> None:
    b = BudgetTracker(budget=1.0, price_in_per_mtok=2.0, price_out_per_mtok=5.0)
    amount = b.charge(Usage(1000, 200), prompt_chars=0)
    assert amount == pytest.approx(1000 * 2 / 1e6 + 200 * 5 / 1e6)
    assert b.spent == amount


def test_charge_estimated_usage_is_conservative() -> None:
    b = BudgetTracker(budget=1.0, price_in_per_mtok=2.0, price_out_per_mtok=0.0)
    # estimated usage: prompt charged from chars (3000 chars → 1000 tokens → $0.002)
    amount = b.charge(Usage(0, 0, estimated=True), prompt_chars=3000)
    assert amount == pytest.approx(0.002)


# --- retry policy --------------------------------------------------------------


class Flaky:
    def __init__(self, faults: list[ProviderError], response: ChatResponse | None = None) -> None:
        self.faults = list(faults)
        self.response = response or ChatResponse(text="ok")
        self.calls = 0

    def __call__(self) -> ChatResponse:
        self.calls += 1
        if self.faults:
            raise self.faults.pop(0)
        return self.response


@pytest.fixture
def no_sleep() -> list[float]:
    waits: list[float] = []
    policy = RetryPolicy(sleep=waits.append, rng=__import__("random").Random(42))
    return _Both(waits, policy)


class _Both:
    def __init__(self, waits: list[float], policy: RetryPolicy) -> None:
        self.waits = waits
        self.policy = policy


def test_retry_honors_retry_after(no_sleep: _Both) -> None:
    flaky = Flaky([ProviderError("429", status=429, retry_after=4.0, retryable=True)])
    resp = no_sleep.policy.call(flaky)
    assert resp.text == "ok"
    assert no_sleep.waits == [4.0]
    assert flaky.calls == 2


def test_retry_jittered_backoff(no_sleep: _Both) -> None:
    flaky = Flaky(
        [
            ProviderError("503", status=503, retryable=True),
            ProviderError("500", status=500, retryable=True),
        ]
    )
    resp = no_sleep.policy.call(flaky)
    assert resp.text == "ok"
    assert len(no_sleep.waits) == 2
    assert all(0 <= w <= 30 for w in no_sleep.waits)


def test_retry_exhaustion_raises(no_sleep: _Both) -> None:
    flaky = Flaky([ProviderError("429", status=429, retryable=True)] * 5)
    with pytest.raises(ProviderError):
        no_sleep.policy.call(flaky)
    assert flaky.calls == 5
    assert len(no_sleep.waits) == 4


def test_non_retryable_raises_immediately(no_sleep: _Both) -> None:
    flaky = Flaky([ProviderError("400 bad request", status=400, retryable=False)])
    with pytest.raises(ProviderError):
        no_sleep.policy.call(flaky)
    assert flaky.calls == 1
    assert no_sleep.waits == []


def test_retry_stops_when_budget_gone(no_sleep: _Both) -> None:
    flaky = Flaky([ProviderError("429", status=429, retryable=True)])
    with pytest.raises(ProviderError, match="budget exhausted"):
        no_sleep.policy.call(flaky, can_afford=lambda: False)
    assert flaky.calls == 1
    assert no_sleep.waits == []


def test_on_retry_callback_fires(no_sleep: _Both) -> None:
    events: list[tuple[int, int, float]] = []
    flaky = Flaky([ProviderError("429", status=429, retry_after=1.0, retryable=True)])
    no_sleep.policy.call(flaky, on_retry=lambda a, e, w: events.append((a, e.status, w)))
    assert events == [(1, 429, 1.0)]


def test_retry_429_without_retry_after_uses_scaled_window(no_sleep: _Both) -> None:
    """Free-tier rate windows are per-minute; 429 backoff must exceed second-scale waits."""
    flaky = Flaky([ProviderError("429", status=429, retryable=True)] * 3)
    resp = no_sleep.policy.call(flaky)
    assert resp.text == "ok"
    assert len(no_sleep.waits) == 3
    # every wait has a floor of 5s — plainly above the 1s exponential used for 5xx
    assert all(5.0 <= w <= 30.0 for w in no_sleep.waits)
    # first wait is distinctly larger than the second-scale 5xx backoff
    flaky5xx = Flaky([ProviderError("503", status=503, retryable=True)])
    waits5xx: list[float] = []
    policy5xx = RetryPolicy(sleep=waits5xx.append, rng=__import__("random").Random(42))
    policy5xx.call(flaky5xx)
    assert min(no_sleep.waits) > max(waits5xx)


def test_retry_429_retry_after_still_honored(no_sleep: _Both) -> None:
    """An explicit Retry-After beats the scaled 429 window."""
    flaky = Flaky([ProviderError("429", status=429, retry_after=42.0, retryable=True)])
    no_sleep.policy.call(flaky)
    assert no_sleep.waits == [42.0]
