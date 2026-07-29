import json
import logging
from decimal import Decimal
from importlib import resources

logger = logging.getLogger(__name__)


def _load_rates() -> dict[str, dict[str, Decimal]]:
    raw = resources.files("marginguard.pricing").joinpath("rates.json").read_text()
    data = json.loads(raw, parse_float=Decimal)
    rates: dict[str, dict[str, Decimal]] = {}
    for provider in ("openai", "anthropic"):
        rates.update(data[provider])
    return rates


_RATES = _load_rates()


def calculate_cost(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    """Cost in USD for a request, as a Decimal. Never a float — this is money."""
    model_rates = _RATES.get(model)
    if model_rates is None:
        logger.warning(
            "No pricing entry for model %r in rates.json; defaulting cost_usd to 0. "
            "Add this model to marginguard/pricing/rates.json for accurate cost tracking.",
            model,
        )
        return Decimal("0")

    input_cost = (Decimal(input_tokens) / 1000) * model_rates["input_per_1k"]
    output_cost = (Decimal(output_tokens) / 1000) * model_rates["output_per_1k"]
    return input_cost + output_cost
