"""US dollars per million tokens, from the Claude pricing page on 2026-12-23.

Haiku 5.5 costs more for prompts over 100,000 tokens. Prompts here stay far below that.
"""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.llm.transport import LLMConfigError, Usage

_MILLION = Decimal(1_000_000)


class Price(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal  # 5 minute cache

    def cost(self, usage: Usage) -> Decimal:
        return (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_read_tokens * self.cache_read
            + usage.cache_write_tokens * self.cache_write
        ) / _MILLION

    def worst_case(self, input_tokens: int, max_output_tokens: int) -> Decimal:
        """All input written to the cache (the dearest input rate) and every output token used."""
        return (input_tokens * self.cache_write + max_output_tokens * self.output) / _MILLION


def _price(input_: str, output: str, cache_read: str, cache_write: str) -> Price:
    return Price(
        input=Decimal(input_),
        output=Decimal(output),
        cache_read=Decimal(cache_read),
        cache_write=Decimal(cache_write),
    )


PRICES = {
    "claude-opus-5-6": _price("4", "20", "0.20", "5"),
    "claude-sonnet-5-6": _price("2", "10", "0.10", "2.50"),
    "claude-haiku-5-5": _price("0.10", "0.50", "0.01", "0.125"),
}


def price_for(model: str) -> Price:
    """A model without a price cannot be budgeted, so it cannot be used."""
    try:
        return PRICES[model]
    except KeyError:
        known = ", ".join(sorted(PRICES))
        raise LLMConfigError(
            f"No price for model {model!r}. Known models: {known}. Add it to app/llm/prices.py."
        ) from None
