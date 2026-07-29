import json
import logging
from decimal import Decimal
from importlib import resources

import pytest

from marginguard.core.cost_calculator import calculate_cost

_RATES_RAW = json.loads(
    resources.files("marginguard.pricing").joinpath("rates.json").read_text(),
    parse_float=Decimal,
)
FLAT_RATES = {**_RATES_RAW["openai"], **_RATES_RAW["anthropic"]}
ALL_MODELS = list(FLAT_RATES)


@pytest.mark.parametrize("model", ALL_MODELS)
def test_cost_matches_published_rate_for_1000_tokens(model):
    cost = calculate_cost(model, input_tokens=1000, output_tokens=1000)
    expected = FLAT_RATES[model]["input_per_1k"] + FLAT_RATES[model]["output_per_1k"]
    assert cost == expected
    assert isinstance(cost, Decimal)


@pytest.mark.parametrize("model", ALL_MODELS)
def test_zero_tokens_costs_nothing(model):
    cost = calculate_cost(model, input_tokens=0, output_tokens=0)
    assert cost == Decimal("0")
    assert isinstance(cost, Decimal)


def test_single_token_is_not_rounded_to_zero():
    rates = FLAT_RATES["gpt-4o-mini"]
    cost = calculate_cost("gpt-4o-mini", input_tokens=1, output_tokens=0)
    expected = (Decimal(1) / 1000) * rates["input_per_1k"]
    assert cost == expected
    assert cost > Decimal("0")


def test_unknown_model_falls_back_to_zero_with_a_warning_instead_of_crashing(caplog):
    with caplog.at_level(logging.WARNING, logger="marginguard.core.cost_calculator"):
        cost = calculate_cost("totally-unknown-model-xyz", input_tokens=1000, output_tokens=1000)

    assert cost == Decimal("0")
    assert isinstance(cost, Decimal)
    assert "totally-unknown-model-xyz" in caplog.text
    assert any(record.levelno == logging.WARNING for record in caplog.records)
