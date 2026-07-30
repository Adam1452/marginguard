import json
from decimal import Decimal

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.config import settings
from marginguard.main import app
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import ProxiedRequest


def _mock_response(model: str) -> dict:
    return {
        "id": "chatcmpl-abc",
        "object": "chat.completion",
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 1000, "total_tokens": 2000},
    }


def _latest_row(customer_id: str) -> ProxiedRequest:
    with SessionLocal() as session:
        return (
            session.query(ProxiedRequest)
            .filter(ProxiedRequest.customer_id == customer_id)
            .order_by(ProxiedRequest.occurred_at.desc())
            .first()
        )


def _write_routes(tmp_path, monkeypatch, text):
    path = tmp_path / "routing.yaml"
    path.write_text(text)
    monkeypatch.setattr(settings, "marginguard_routing_file", str(path))


@respx.mock
def test_model_is_swapped_for_configured_feature(tmp_path, monkeypatch):
    _write_routes(
        tmp_path,
        monkeypatch,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
        """,
    )
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_mock_response("gpt-4o-mini"))
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_routed",
                "X-MarginGuard-Feature": "document_summary",
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["model"] == "gpt-4o-mini"

    row = _latest_row("cust_routed")
    assert row.model == "gpt-4o-mini"
    assert row.requested_model == "gpt-4o"


@respx.mock
def test_cost_is_calculated_on_the_routed_model_not_the_requested_one(tmp_path, monkeypatch):
    _write_routes(
        tmp_path,
        monkeypatch,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
        """,
    )
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_mock_response("gpt-4o-mini"))
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_routed_cost",
                "X-MarginGuard-Feature": "document_summary",
            },
        )

    row = _latest_row("cust_routed_cost")
    # 1000 input @ $0.00015/1k + 1000 output @ $0.0006/1k (gpt-4o-mini rates,
    # not gpt-4o's) — proves cost is computed on what was actually billed.
    assert row.cost_usd == Decimal("1000") / 1000 * Decimal("0.00015") + Decimal("1000") / 1000 * Decimal("0.0006")


@respx.mock
def test_no_routing_for_unconfigured_feature(tmp_path, monkeypatch):
    """False-positive guard: a feature with no configured rule must never
    have its model swapped or requested_model set."""
    _write_routes(
        tmp_path,
        monkeypatch,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
        """,
    )
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_mock_response("gpt-4o"))
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_unrouted",
                "X-MarginGuard-Feature": "chat_reply",  # not in routing.yaml
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["model"] == "gpt-4o"

    row = _latest_row("cust_unrouted")
    assert row.model == "gpt-4o"
    assert row.requested_model is None


@respx.mock
def test_no_op_when_requested_model_already_matches_the_route(tmp_path, monkeypatch):
    """False-positive guard: if the caller already asked for the routed
    model, this must not be logged as a routing event."""
    _write_routes(
        tmp_path,
        monkeypatch,
        """
        routing:
          - feature: document_summary
            model: gpt-4o-mini
        """,
    )
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_mock_response("gpt-4o-mini"))
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_already_matching",
                "X-MarginGuard-Feature": "document_summary",
            },
        )

    row = _latest_row("cust_already_matching")
    assert row.model == "gpt-4o-mini"
    assert row.requested_model is None  # nothing actually changed


@respx.mock
def test_no_routing_file_never_swaps_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "marginguard_routing_file", str(tmp_path / "does_not_exist.yaml"))
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_mock_response("gpt-4o"))
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_no_routing_file",
                "X-MarginGuard-Feature": "document_summary",
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["model"] == "gpt-4o"
    row = _latest_row("cust_no_routing_file")
    assert row.requested_model is None
