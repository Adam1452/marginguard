from decimal import Decimal

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.main import app
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus

MOCK_RESPONSE = {
    "id": "chatcmpl-abc",
    "object": "chat.completion",
    "model": "gpt-4o-mini",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
}


def _latest_row() -> ProxiedRequest:
    with SessionLocal() as session:
        return session.query(ProxiedRequest).order_by(ProxiedRequest.occurred_at.desc()).first()


@respx.mock
def test_proxied_request_is_logged_locally_with_correct_cost_and_metadata():
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_1",
                "X-MarginGuard-Feature": "chat_reply",
                "X-MarginGuard-Plan": "pro",
            },
        )

    assert response.status_code == 200
    row = _latest_row()
    assert row is not None
    assert row.customer_id == "cust_1"
    assert row.feature == "chat_reply"
    assert row.plan == "pro"
    assert row.provider == Provider.OPENAI
    assert row.model == "gpt-4o-mini"
    assert row.input_tokens == 100
    assert row.output_tokens == 50
    assert row.status == RequestStatus.OK
    # 100 input tokens @ $0.00015/1k + 50 output tokens @ $0.0006/1k
    assert row.cost_usd == Decimal("0.000015") + Decimal("0.00003")


@respx.mock
def test_request_without_marginguard_headers_is_still_logged_as_unlabeled():
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer sk-test"},
        )

    assert response.status_code == 200
    row = _latest_row()
    assert row.customer_id is None
    assert row.feature == "unlabeled"
    assert row.plan is None


@respx.mock
def test_upstream_error_is_logged_with_error_status_and_zero_cost():
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(429, json={"error": {"message": "rate limited"}})
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={"Authorization": "Bearer sk-test"},
        )

    assert response.status_code == 429
    row = _latest_row()
    assert row.status == RequestStatus.ERROR
    assert row.input_tokens == 0
    assert row.output_tokens == 0
    assert row.cost_usd == Decimal("0")
    assert row.error_detail and "rate limited" in row.error_detail
