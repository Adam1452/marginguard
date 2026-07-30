import json

import httpx
import respx
from fastapi.testclient import TestClient

from marginguard.config import settings
from marginguard.main import app
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import ProxiedRequest

MOCK_RESPONSE = {
    "id": "chatcmpl-abc",
    "object": "chat.completion",
    "model": "gpt-4o-mini",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


def _latest_row(customer_id: str) -> ProxiedRequest:
    with SessionLocal() as session:
        return (
            session.query(ProxiedRequest)
            .filter(ProxiedRequest.customer_id == customer_id)
            .order_by(ProxiedRequest.occurred_at.desc())
            .first()
        )


def _write_limits(tmp_path, monkeypatch, text):
    path = tmp_path / "output_limits.yaml"
    path.write_text(text)
    monkeypatch.setattr(settings, "marginguard_output_limits_file", str(path))


@respx.mock
def test_cap_applied_when_no_max_tokens_requested(tmp_path, monkeypatch):
    _write_limits(
        tmp_path,
        monkeypatch,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
        """,
    )
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_cap_no_max",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["max_tokens"] == 300

    row = _latest_row("cust_cap_no_max")
    assert row.output_limit_applied is True


@respx.mock
def test_cap_applied_when_requested_max_tokens_exceeds_limit(tmp_path, monkeypatch):
    _write_limits(
        tmp_path,
        monkeypatch,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
        """,
    )
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 5000,
            },
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_cap_over",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["max_tokens"] == 300

    row = _latest_row("cust_cap_over")
    assert row.output_limit_applied is True


@respx.mock
def test_cap_not_applied_when_requested_max_tokens_already_under_limit(tmp_path, monkeypatch):
    """False-positive guard: a caller who already asked for fewer tokens
    than the configured limit must not be flagged as capped."""
    _write_limits(
        tmp_path,
        monkeypatch,
        """
        output_limits:
          - feature: chat_reply
            max_output_tokens: 300
        """,
    )
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 100,
            },
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_cap_under",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert forwarded["max_tokens"] == 100  # untouched

    row = _latest_row("cust_cap_under")
    assert row.output_limit_applied is False


@respx.mock
def test_no_cap_for_unconfigured_feature(tmp_path, monkeypatch):
    """False-positive guard: a feature with no configured entry is never capped."""
    _write_limits(
        tmp_path,
        monkeypatch,
        """
        output_limits:
          - feature: document_summary
            max_output_tokens: 300
        """,
    )
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_cap_unconfigured",
                "X-MarginGuard-Feature": "chat_reply",  # not in output_limits.yaml
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert "max_tokens" not in forwarded

    row = _latest_row("cust_cap_unconfigured")
    assert row.output_limit_applied is False


@respx.mock
def test_no_output_limits_file_never_caps_anything(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "marginguard_output_limits_file", str(tmp_path / "does_not_exist.yaml"))
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=MOCK_RESPONSE)
    )

    with TestClient(app) as client:
        client.post(
            "/v1/chat/completions",
            json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
            headers={
                "Authorization": "Bearer sk-test",
                "X-MarginGuard-Customer-Id": "cust_no_limits_file",
                "X-MarginGuard-Feature": "chat_reply",
            },
        )

    forwarded = json.loads(route.calls.last.request.content)
    assert "max_tokens" not in forwarded
    row = _latest_row("cust_no_limits_file")
    assert row.output_limit_applied is False
