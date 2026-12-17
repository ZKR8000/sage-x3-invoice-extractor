"""What a model call costs. Prices are in US dollars per million tokens and come from
configuration, because they change and depend on the contract."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

_MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    input_per_million: Decimal
    output_per_million: Decimal

    def of(self, input_tokens: int, output_tokens: int) -> Decimal:
        return (
            self.input_per_million * input_tokens + self.output_per_million * output_tokens
        ) / _MILLION


@dataclass(frozen=True)
class Usage:
    """One model call, as it is recorded with the document."""

    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    seconds: float
