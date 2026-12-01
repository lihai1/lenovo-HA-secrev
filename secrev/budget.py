"""BudgetTracker — hard stop, three mechanisms (Req. 6, ADR-0011):

1. reserve(): worst-case pre-dispatch check; refuses (None) or clamps max_tokens.
2. clamp: returned max_tokens is what the remaining budget affords.
3. meter(): streaming callback; returns False to abort the stream at the threshold.

Charge uses provider-reported usage when present, else the conservative estimate.
With zero prices every path runs identical code (exercised in tests at non-zero prices).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .providers.base import Usage

_CHARS_PER_TOKEN = 3  # deliberately conservative (SPEC §8)
MIN_USEFUL_TOKENS = 256


class BudgetExhausted(Exception):
    """No affordable dispatch remains; finalize the accepted partial report."""


@dataclass(frozen=True)
class Reservation:
    max_tokens: int
    worst_case_cost: float
    est_prompt_tokens: int
    est_prompt_cost: float


class BudgetTracker:
    def __init__(
        self,
        budget: float,
        price_in_per_mtok: float = 0.0,
        price_out_per_mtok: float = 0.0,
        configured_max_tokens: int = 2048,
    ) -> None:
        self.budget = budget
        self.price_in = price_in_per_mtok
        self.price_out = price_out_per_mtok
        self.configured_max_tokens = configured_max_tokens
        self.spent = 0.0
        self._active_prompt_cost = 0.0
        self._streamed_tokens = 0
        self._reservation: Reservation | None = None

    # -- estimation ----------------------------------------------------------

    @staticmethod
    def est_tokens(chars: int) -> int:
        return math.ceil(chars / _CHARS_PER_TOKEN)

    def cost_in(self, tokens: int) -> float:
        return tokens * self.price_in / 1_000_000

    def cost_out(self, tokens: int) -> float:
        return tokens * self.price_out / 1_000_000

    @property
    def remaining(self) -> float:
        return max(0.0, self.budget - self.spent)

    # -- mechanism 1+2: reserve and clamp -------------------------------------

    def reserve(self, prompt_chars: int, *, input_token_bound: int | None = None) -> Reservation | None:
        """None = even MIN_USEFUL_TOKENS of output is unaffordable → stop, no dispatch."""
        est_prompt = input_token_bound if input_token_bound is not None else self.est_tokens(prompt_chars)
        prompt_cost = self.cost_in(est_prompt)
        if self.price_out > 0:
            affordable_out = math.floor((self.remaining - prompt_cost) / (self.price_out / 1_000_000))
        else:
            affordable_out = self.configured_max_tokens
        if affordable_out < MIN_USEFUL_TOKENS:
            return None
        max_tokens = min(self.configured_max_tokens, affordable_out)
        worst = prompt_cost + self.cost_out(max_tokens)
        if self.spent + worst > self.budget:
            return None
        self._active_prompt_cost = prompt_cost
        self._streamed_tokens = 0
        self._reservation = Reservation(max_tokens, worst, est_prompt, prompt_cost)
        return self._reservation

    # -- mechanism 3: stream meter --------------------------------------------

    def meter(self, n_new_tokens: int) -> bool:
        """on_token callback: False aborts the stream (budget reached)."""
        self._streamed_tokens += n_new_tokens
        if self.price_out <= 0 and self.price_in <= 0:
            return True
        running = self.spent + self._active_prompt_cost + self.cost_out(self._streamed_tokens)
        return running < self.budget

    # -- accounting ------------------------------------------------------------

    def release_unbilled(self) -> float:
        """Release a reservation only when the provider confirms no billing applies."""
        return self.charge(Usage(0, 0), prompt_chars=0)

    def charge_uncertain(self) -> float:
        """A failed/aborted call may be billed. Hold its entire approved reservation."""
        amount = self._reservation.worst_case_cost if self._reservation else 0.0
        self.spent += amount
        self._reservation = None
        self._active_prompt_cost = 0.0
        self._streamed_tokens = 0
        return amount

    def charge(self, usage: Usage, prompt_chars: int) -> float:
        """Charge actual usage when reported; conservative estimate otherwise."""
        if usage.estimated:
            if self._reservation is not None:
                return self.charge_uncertain()
            est_prompt = self.est_tokens(prompt_chars)
            amount = self.cost_in(est_prompt) + self.cost_out(usage.completion_tokens)
        else:
            amount = self.cost_in(usage.prompt_tokens) + self.cost_out(usage.completion_tokens)
        self.spent += amount
        self._active_prompt_cost = 0.0
        self._streamed_tokens = 0
        self._reservation = None
        return amount
