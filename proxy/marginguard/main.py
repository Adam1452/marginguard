import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from starlette.datastructures import Headers

from marginguard.config import settings
from marginguard.core.budget_enforcer import (
    REDUCED_MAX_TOKENS,
    BudgetEnforcer,
    budget_exceeded_error_body,
)
from marginguard.core.cost_calculator import calculate_cost
from marginguard.storage.db import SessionLocal, init_db
from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    init_db()
    app.state.http_client = httpx.AsyncClient()
    app.state.budget_enforcer = BudgetEnforcer(settings.marginguard_budgets_file)
    yield
    await app.state.http_client.aclose()


app = FastAPI(title="MarginGuard Proxy", lifespan=_lifespan)

# Headers that must never be forwarded as-is: hop-by-hop headers that only
# make sense for the original connection, plus our own metadata headers,
# which are for MarginGuard's use and are not part of the OpenAI API surface.
_DO_NOT_FORWARD_PREFIXES = ("x-marginguard-",)
_DO_NOT_FORWARD_HEADERS = {"host", "content-length", "connection", "keep-alive", "transfer-encoding"}


def _filter_headers(headers) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.items()
        if key.lower() not in _DO_NOT_FORWARD_HEADERS
        and not key.lower().startswith(_DO_NOT_FORWARD_PREFIXES)
    }


def _extract_metadata(headers: Headers) -> dict[str, str | None]:
    return {
        "customer_id": headers.get("x-marginguard-customer-id"),
        "feature": headers.get("x-marginguard-feature") or "unlabeled",
        "plan": headers.get("x-marginguard-plan"),
    }


def _status_for(status_code: int) -> RequestStatus:
    return RequestStatus.OK if 200 <= status_code < 300 else RequestStatus.ERROR


def _persist_request(
    *,
    model: str,
    metadata: dict[str, str | None],
    usage: dict | None,
    latency_ms: int,
    status: RequestStatus,
    error_detail: str | None,
) -> None:
    # Never let a logging failure take down the proxied request: this runs
    # after the response has already been sent (or is being sent) to the caller.
    try:
        input_tokens = (usage or {}).get("prompt_tokens") or 0
        output_tokens = (usage or {}).get("completion_tokens") or 0
        cost_usd = calculate_cost(model, input_tokens, output_tokens)

        with SessionLocal() as session:
            session.add(
                ProxiedRequest(
                    customer_id=metadata["customer_id"],
                    feature=metadata["feature"],
                    plan=metadata["plan"],
                    provider=Provider.OPENAI,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd,
                    latency_ms=latency_ms,
                    status=status,
                    error_detail=error_detail,
                    occurred_at=datetime.now(timezone.utc),
                )
            )
            session.commit()
    except Exception:
        logger.exception("Failed to persist proxied request to local storage")


def _parse_usage_from_sse_buffer(buffer: bytes) -> dict | None:
    for line in buffer.split(b"\n\n"):
        if not line.startswith(b"data:"):
            continue
        data = line[len(b"data:"):].strip()
        if data == b"[DONE]":
            continue
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if event.get("usage"):
            return event["usage"]
    return None


async def _stream_and_log(upstream_response: httpx.Response, model: str, metadata: dict, start: float):
    buffer = b""
    try:
        async for chunk in upstream_response.aiter_raw():
            yield chunk
            buffer += chunk
    finally:
        await upstream_response.aclose()
        latency_ms = int((time.perf_counter() - start) * 1000)
        status_code = upstream_response.status_code
        usage = _parse_usage_from_sse_buffer(buffer)
        error_detail = None if 200 <= status_code < 300 else buffer.decode(errors="replace")[:2000]
        _persist_request(
            model=model,
            metadata=metadata,
            usage=usage,
            latency_ms=latency_ms,
            status=_status_for(status_code),
            error_detail=error_detail,
        )


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    raw_body = await request.body()
    headers = _filter_headers(request.headers)
    metadata = _extract_metadata(request.headers)

    try:
        parsed_body = json.loads(raw_body)
    except ValueError:
        parsed_body = {}

    model = parsed_body.get("model", "unknown")
    is_streaming = bool(parsed_body.get("stream"))

    start = time.perf_counter()
    budget_enforcer: BudgetEnforcer = request.app.state.budget_enforcer
    decision = budget_enforcer.check(customer_id=metadata["customer_id"], feature=metadata["feature"])

    if decision.alert:
        logger.warning(
            "Budget alert: threshold=%s%% action=%s customer_id=%s feature=%s spend=$%s",
            decision.threshold,
            decision.action,
            metadata["customer_id"],
            metadata["feature"],
            decision.current_spend,
        )

    if decision.action == "BLOCK":
        latency_ms = int((time.perf_counter() - start) * 1000)
        _persist_request(
            model=model,
            metadata=metadata,
            usage=None,
            latency_ms=latency_ms,
            status=RequestStatus.BLOCKED_BUDGET,
            error_detail=(
                f"Blocked by budget policy at {decision.threshold}% threshold "
                f"({decision.rule.scope.value if decision.rule else '?'} scope)."
            ),
        )
        return Response(
            content=json.dumps(budget_exceeded_error_body(decision)),
            status_code=429,
            media_type="application/json",
        )

    body_modified = False
    if decision.action == "REDUCE_OUTPUT":
        current_max = parsed_body.get("max_tokens")
        if current_max is None or current_max > REDUCED_MAX_TOKENS:
            parsed_body["max_tokens"] = REDUCED_MAX_TOKENS
            body_modified = True

    if is_streaming and not parsed_body.get("stream_options", {}).get("include_usage"):
        # This is the only way to get real usage numbers out of a streaming
        # response — the client still sees its normal stream of chunks, plus
        # one extra standard usage chunk before [DONE], which any OpenAI SDK
        # already knows how to ignore if it doesn't look for it.
        parsed_body["stream_options"] = {**parsed_body.get("stream_options", {}), "include_usage": True}
        body_modified = True

    forward_body = json.dumps(parsed_body).encode() if body_modified else raw_body

    http_client: httpx.AsyncClient = request.app.state.http_client
    upstream_request = http_client.build_request(
        "POST",
        f"{settings.openai_api_base}/v1/chat/completions",
        headers=headers,
        content=forward_body,
    )
    upstream_response = await http_client.send(upstream_request, stream=True)

    if is_streaming:
        return StreamingResponse(
            _stream_and_log(upstream_response, model, metadata, start),
            status_code=upstream_response.status_code,
            headers=_filter_headers(upstream_response.headers),
        )

    body = await upstream_response.aread()
    await upstream_response.aclose()
    latency_ms = int((time.perf_counter() - start) * 1000)

    usage = None
    error_detail = None
    if 200 <= upstream_response.status_code < 300:
        try:
            usage = json.loads(body).get("usage")
        except ValueError:
            usage = None
    else:
        error_detail = body.decode(errors="replace")[:2000]

    _persist_request(
        model=model,
        metadata=metadata,
        usage=usage,
        latency_ms=latency_ms,
        status=_status_for(upstream_response.status_code),
        error_detail=error_detail,
    )

    return Response(
        content=body,
        status_code=upstream_response.status_code,
        headers=_filter_headers(upstream_response.headers),
    )
