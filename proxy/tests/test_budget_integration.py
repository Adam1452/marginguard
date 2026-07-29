import json
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.config import settings
from marginguard.main import app
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus

MOCK_RESPONSE = {
    "id": "chatcmpl-abc",
    "object": "chat.completion",
    "model": "gpt-4o-mini",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


def _seed_spend(customer_id: str, cost_usd: str) -> None:
    with SessionLocal() as session:
        session.add(
            ProxiedRequest(
                customer_id=customer_id,
                feature="chat_reply",
                provider=Provider.OPENAI,
                model="gpt-4o-mini",
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(cost_usd),
                latency_ms=0,
                status=RequestStatus.OK,
                occurred_at=datetime.now(timezone.utc),
            )
        )
        session.commit()


def _latest_row() -> ProxiedRequest:
    with SessionLocal() as session:
        return session.query(ProxiedRequest).order_by(ProxiedRequest.occurred_at.desc()).first()


@respx.mock
def test_budget_block_returns_openai_compatible_error_and_does_not_call_upstream(tmp_path, monkeypatch):
    budgets_path = tmp_path / "budgets.yaml"
    budgets_path.write_text(
        """
        budgets:
          - scope: customer
            scope_id: cust_blocked
            period: monthly
            max_cost_usd: 1.00
            policy_100: BLOCK
        """
    )
    monkeypatch.setattr(settings, "marginguard_budgets_file", str(budgets_path))
    _seed_spend("cust_blocked", "5.00")

    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_blocked",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    assert not route.called
    assert response.status_code == 429
    body = response.json()
    assert body["error"]["code"] == "marginguard_budget_exceeded"
    assert body["error"]["type"] == "budget_exceeded"
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]

    row = _latest_row()
    assert row.customer_id == "cust_blocked"
    assert row.status == RequestStatus.BLOCKED_BUDGET
    assert row.cost_usd == Decimal("0")


@respx.mock
def test_reduce_output_policy_caps_max_tokens_on_forwarded_request(tmp_path, monkeypatch):
    budgets_path = tmp_path / "budgets.yaml"
    budgets_path.write_text(
        """
        budgets:
          - scope: customer
            scope_id: cust_reduce
            period: monthly
            max_cost_usd: 1.00
            policy_90: REDUCE_OUTPUT
            policy_100: ALLOW_WITH_ALERT
        """
    )
    monkeypatch.setattr(settings, "marginguard_budgets_file", str(budgets_path))
    _seed_spend("cust_reduce", "0.95")  # 95% -> 90% threshold

    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 4000,
            },
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_reduce",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    assert response.status_code == 200
    forwarded_body = json.loads(route.calls.last.request.content)
    assert forwarded_body["max_tokens"] == 256

    row = _latest_row()
    assert row.status == RequestStatus.OK
