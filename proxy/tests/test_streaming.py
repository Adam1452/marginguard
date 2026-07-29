import json
from decimal import Decimal

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.core.loop_detector import hash_arguments
from marginguard.main import app
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import ProxiedRequest

SSE_BODY = (
    b'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}\n\n'
    b'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{"content":"Hello"},"finish_reason":null}]}\n\n'
    b'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
    b'data: {"id":"chatcmpl-1","object":"chat.completion.chunk","choices":[],'
    b'"usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}\n\n'
    b"data: [DONE]\n\n"
)


def _latest_row() -> ProxiedRequest:
    with SessionLocal() as session:
        return session.query(ProxiedRequest).order_by(ProxiedRequest.occurred_at.desc()).first()


@respx.mock
def test_streaming_response_is_forwarded_unmodified_and_usage_is_tallied():
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200, content=SSE_BODY, headers={"content-type": "text/event-stream"}
        )
    )

    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
            },
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_stream",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    assert response.status_code == 200
    assert response.content == SSE_BODY

    forwarded_body = json.loads(route.calls.last.request.content)
    assert forwarded_body["stream_options"]["include_usage"] is True

    row = _latest_row()
    assert row.customer_id == "cust_stream"
    assert row.feature == "chat_reply"
    assert row.input_tokens == 20
    assert row.output_tokens == 10
    # 20 input @ $0.00015/1k + 10 output @ $0.0006/1k
    assert row.cost_usd == Decimal("20") / 1000 * Decimal("0.00015") + Decimal("10") / 1000 * Decimal("0.0006")


@respx.mock
def test_streaming_request_that_already_sets_stream_options_is_left_alone():
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, content=SSE_BODY, headers={"content-type": "text/event-stream"})
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
                "stream": True,
                "stream_options": {"include_usage": True},
            },
            headers={"Authorization": "Bearer sk-test"},
        )

    forwarded_body = json.loads(route.calls.last.request.content)
    assert forwarded_body["stream_options"] == {"include_usage": True}


TOOL_CALL_SSE_BODY = (
    b'data: {"id":"chatcmpl-2","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"call_1",'
    b'"type":"function","function":{"name":"search_web","arguments":""}}]},"finish_reason":null}]}\n\n'
    b'data: {"id":"chatcmpl-2","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"query\\": "}}]},'
    b'"finish_reason":null}]}\n\n'
    b'data: {"id":"chatcmpl-2","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"asyncio bug\\"}"}}]},'
    b'"finish_reason":null}]}\n\n'
    b'data: {"id":"chatcmpl-2","object":"chat.completion.chunk","choices":'
    b'[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}\n\n'
    b'data: {"id":"chatcmpl-2","object":"chat.completion.chunk","choices":[],'
    b'"usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}\n\n'
    b"data: [DONE]\n\n"
)


@respx.mock
def test_streaming_tool_calls_are_reassembled_from_fragments_and_stored():
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, content=TOOL_CALL_SSE_BODY, headers={"content-type": "text/event-stream"})
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "search for the asyncio bug"}],
                "stream": True,
            },
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_stream_tools",
                "X-MarginGuard-Feature": "research_agent",
            },
        )

    row = _latest_row()
    assert row.tool_calls == [
        {"name": "search_web", "args_hash": hash_arguments({"query": "asyncio bug"})}
    ]
