import time

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.main import app

CHAT_COMPLETION_RESPONSE = {
    "id": "chatcmpl-test123",
    "object": "chat.completion",
    "model": "gpt-4o-mini",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hello from OpenAI."},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 14},
}


@respx.mock
def test_proxy_returns_upstream_response_unmodified_with_acceptable_latency():
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=CHAT_COMPLETION_RESPONSE)
    )

    payload = {
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": "Hello"}],
    }

    with TestClient(app) as client:
        start = time.perf_counter()
        response = client.post(
            "/v1/chat/completions",
            json=payload,
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "user_481",
                "X-MarginGuard-Feature": "test",
            },
        )
        elapsed_ms = (time.perf_counter() - start) * 1000

    assert route.called
    assert response.status_code == 200
    assert response.json() == CHAT_COMPLETION_RESPONSE

    forwarded_request = route.calls.last.request
    assert forwarded_request.headers["authorization"] == "Bearer sk-test"
    assert "x-marginguard-customer-id" not in forwarded_request.headers
    assert "x-marginguard-feature" not in forwarded_request.headers

    # Mocked upstream, so any latency here is purely proxy overhead, not network time.
    assert elapsed_ms < 200
