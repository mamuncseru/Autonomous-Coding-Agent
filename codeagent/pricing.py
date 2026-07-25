"""What a run cost.

Cache tokens are the whole game in an agentic loop: the conversation is re-sent every
turn, so by the tenth turn almost all of the input is a cache read at a tenth of the
price — and `usage.input_tokens` on its own is only the *uncached remainder*. Billing a
run off that field is how agent costs get under-reported by an order of magnitude.
"""

from __future__ import annotations

from dataclasses import dataclass

from codeagent.model import Usage

#: Cache writes cost 1.25x base input at the default 5-minute TTL; cache reads cost
#: 0.1x. Both are properties of the API, not of a particular model.
CACHE_WRITE_MULTIPLIER = 1.25
CACHE_READ_MULTIPLIER = 0.10


@dataclass(frozen=True)
class Pricing:
    """US dollars per million tokens."""

    input_per_mtok: float
    output_per_mtok: float


#: Current list prices. A model missing from this table costs an honest `None` rather
#: than a confident zero.
PRICING: dict[str, Pricing] = {
    "claude-fable-5": Pricing(10.00, 50.00),
    "claude-mythos-5": Pricing(10.00, 50.00),
    "claude-opus-5": Pricing(5.00, 25.00),
    "claude-opus-4-8": Pricing(5.00, 25.00),
    "claude-opus-4-7": Pricing(5.00, 25.00),
    "claude-opus-4-6": Pricing(5.00, 25.00),
    "claude-sonnet-5": Pricing(3.00, 15.00),
    "claude-sonnet-4-6": Pricing(3.00, 15.00),
    "claude-haiku-4-5": Pricing(1.00, 5.00),
}


def pricing_for(model: str) -> Pricing | None:
    return PRICING.get(model)


def estimate_cost(usage: Usage, model: str) -> float | None:
    """Cost in USD, or `None` when the model's price is unknown."""
    price = pricing_for(model)
    if price is None:
        return None

    input_cost = (
        usage.input_tokens
        + usage.cache_creation_input_tokens * CACHE_WRITE_MULTIPLIER
        + usage.cache_read_input_tokens * CACHE_READ_MULTIPLIER
    ) * price.input_per_mtok
    output_cost = usage.output_tokens * price.output_per_mtok
    return (input_cost + output_cost) / 1_000_000


def format_cost(cost: float | None) -> str:
    if cost is None:
        return "unknown"
    if cost < 0.01:
        return f"${cost:.4f}"
    return f"${cost:.2f}"
