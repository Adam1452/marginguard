import json

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.main import app
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import LoopDetection, ProxiedRequest, RequestStatus


def _tool_call_response(query: str) -> dict:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "search_web", "arguments": json.dumps({"query": query})},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }


def _rows_for(customer_id: str) -> list[ProxiedRequest]:
    with SessionLocal() as session:
        return (
            session.query(ProxiedRequest)
            .filter(ProxiedRequest.customer_id == customer_id)
            .order_by(ProxiedRequest.occurred_at.asc())
            .all()
        )


def _loop_detections_for(customer_id: str) -> list[LoopDetection]:
    with SessionLocal() as session:
        return session.query(LoopDetection).filter(LoopDetection.customer_id == customer_id).all()


@respx.mock
def test_genuine_loop_same_tool_same_args_is_blocked_on_the_fifth_request():
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_tool_call_response("python asyncio bug"))
    )

    with TestClient(app) as client:
        statuses = []
        for i in range(5):
            response = client.post(
                "/v1/chat/completions",
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": f"turn {i}"}]},
                headers={
                    "Authorization": "Bearer sk-test",
                    "X-MarginGuard-Customer-Id": "cust_genuine_loop",
                    "X-MarginGuard-Feature": "research_agent",
                },
            )
            statuses.append(response.status_code)

    assert statuses == [200, 200, 200, 200, 429]
    assert response.json()["error"]["code"] == "marginguard_loop_detected"

    rows = _rows_for("cust_genuine_loop")
    assert [r.status for r in rows] == [RequestStatus.OK] * 4 + [RequestStatus.BLOCKED_LOOP]
    assert rows[-1].cost_usd == 0

    detections = _loop_detections_for("cust_genuine_loop")
    assert len(detections) == 1
    assert detections[0].tool_name == "search_web"
    assert detections[0].repeat_count == 4


@respx.mock
def test_same_tool_with_varying_arguments_is_never_flagged_as_a_loop():
    route = respx.post("https://api.openai.com/v1/chat/completions")

    def _dynamic(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        query = body["messages"][0]["content"]
        return httpx.Response(200, json=_tool_call_response(query))

    route.mock(side_effect=_dynamic)

    with TestClient(app) as client:
        statuses = []
        for i in range(10):
            response = client.post(
                "/v1/chat/completions",
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": f"distinct query {i}"}]},
                headers={
                    "Authorization": "Bearer sk-test",
                    "X-MarginGuard-Customer-Id": "cust_varied_loop",
                    "X-MarginGuard-Feature": "research_agent",
                },
            )
            statuses.append(response.status_code)

    assert statuses == [200] * 10
    assert _loop_detections_for("cust_varied_loop") == []


@respx.mock
def test_unlabeled_requests_are_never_subject_to_loop_detection():
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_tool_call_response("same query every time"))
    )

    with TestClient(app) as client:
        statuses = [
            client.post(
                "/v1/chat/completions",
                json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": f"turn {i}"}]},
                headers={"Authorization": "Bearer sk-test"},
            ).status_code
            for i in range(6)
        ]

    assert statuses == [200] * 6
