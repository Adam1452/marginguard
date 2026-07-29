import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.config import settings
from marginguard.main import app

MOCK_RESPONSE = {
    "id": "chatcmpl-abc",
    "object": "chat.completion",
    "model": "gpt-4o-mini",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


@respx.mock
def test_duplicate_burst_is_logged_but_still_forwarded_by_default(caplog):
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    payload = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
    headers = {
        "Authorization": "Bearer sk-test",
        "X-MarginGuard-Customer-Id": "cust_dup_default",
        "X-MarginGuard-Feature": "chat_reply",
    }

    with caplog.at_level("WARNING"):
        with TestClient(app) as client:
            statuses = [client.post("/v1/chat/completions", json=payload, headers=headers).status_code for _ in range(3)]

    assert statuses == [200, 200, 200]
    assert any("Duplicate/retry-storm request detected" in message for message in caplog.messages)


@respx.mock
def test_duplicate_burst_is_blocked_when_block_is_enabled(monkeypatch):
    monkeypatch.setattr(settings, "marginguard_duplicate_block_enabled", True)
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    payload = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]}
    headers = {
        "Authorization": "Bearer sk-test",
        "X-MarginGuard-Customer-Id": "cust_dup_blocked",
        "X-MarginGuard-Feature": "chat_reply",
    }

    with TestClient(app) as client:
        first = client.post("/v1/chat/completions", json=payload, headers=headers)
        second = client.post("/v1/chat/completions", json=payload, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "marginguard_duplicate_request"
    assert route.call_count == 1


@respx.mock
def test_different_bodies_from_same_customer_are_not_flagged(monkeypatch):
    monkeypatch.setattr(settings, "marginguard_duplicate_block_enabled", True)
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    headers = {
        "Authorization": "Bearer sk-test",
        "X-MarginGuard-Customer-Id": "cust_dup_varied",
        "X-MarginGuard-Feature": "chat_reply",
    }

    with TestClient(app) as client:
        statuses = [
            client.post(
                "/v1/chat/completions",
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": f"message {i}"}]},
                headers=headers,
            ).status_code
            for i in range(3)
        ]

    assert statuses == [200, 200, 200]
