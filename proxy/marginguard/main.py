import asyncio
import contextlib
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
from marginguard.core.duplicate_detector import (
    DuplicateDetector,
    duplicate_blocked_error_body,
    hash_request_body,
)
from marginguard.core.loop_detector import (
    LoopDetector,
    ToolCallRecord,
    hash_arguments,
    log_loop_detection,
    loop_blocked_error_body,
)
from marginguard.core.model_router import ModelRouter
from marginguard.core.output_limiter import OutputLimiter
from marginguard.core.revenue_config import RevenueConfig
from marginguard.internal import router as internal_router
from marginguard.storage.db import SessionLocal, init_db
from marginguard.storage.models import LoopActionTaken, ProxiedRequest, Provider, RequestStatus
from marginguard.telemetry.sender import telemetry_loop

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    init_db()
    app.state.http_client = httpx.AsyncClient()
    app.state.budget_enforcer = BudgetEnforcer(settings.marginguard_budgets_file)
    app.state.loop_detector = LoopDetector(
        threshold=settings.marginguard_loop_threshold,
        window_seconds=settings.marginguard_loop_window_seconds,
    )
    app.state.duplicate_detector = DuplicateDetector(window_seconds=settings.marginguard_duplicate_window_seconds)
    app.state.revenue_config = RevenueConfig(settings.marginguard_customers_file)
    app.state.output_limiter = OutputLimiter(settings.marginguard_output_limits_file)
    app.state.model_router = ModelRouter(settings.marginguard_routing_file)

    app.state.telemetry_task = None
    if settings.marginguard_telemetry_enabled:
        if not settings.marginguard_hosted_api_key:
            logger.warning(
                "MARGINGUARD_TELEMETRY_ENABLED is true but MARGINGUARD_HOSTED_API_KEY is empty; "
                "telemetry will not be sent. Sign up for the hosted dashboard to get a key."
            )
        else:
            app.state.telemetry_task = asyncio.create_task(
                telemetry_loop(
                    app.state.http_client,
                    settings.marginguard_hosted_api_base,
                    settings.marginguard_hosted_api_key,
                    settings.marginguard_telemetry_interval_seconds,
                )
            )

    yield

    if app.state.telemetry_task is not None:
        app.state.telemetry_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await app.state.telemetry_task
    await app.state.http_client.aclose()


app = FastAPI(title="MarginGuard Proxy", lifespan=_lifespan)
app.include_router(internal_router)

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
    tool_calls: list[ToolCallRecord] | None = None,
    requested_model: str | None = None,
    output_limit_applied: bool = False,
) -> None:
    # Never let a logging failure take down the proxied request: this runs
    # after the response has already been sent (or is being sent) to the caller.
    try:
        input_tokens = (usage or {}).get("prompt_tokens") or 0
        output_tokens = (usage or {}).get("completion_tokens") or 0
        cost_usd = calculate_cost(model, input_tokens, output_tokens)
        tool_calls_json = (
            [{"name": t.name, "args_hash": t.args_hash} for t in tool_calls] if tool_calls else None
        )

        with SessionLocal() as session:
            session.add(
                ProxiedRequest(
                    customer_id=metadata["customer_id"],
                    feature=metadata["feature"],
                    plan=metadata["plan"],
                    provider=Provider.OPENAI,
                    model=model,
                    requested_model=requested_model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd,
                    latency_ms=latency_ms,
                    output_limit_applied=output_limit_applied,
                    tool_calls=tool_calls_json,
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


def _extract_tool_calls(parsed_response: dict) -> list[ToolCallRecord]:
    choices = parsed_response.get("choices") or []
    if not choices:
        return []
    message = choices[0].get("message") or {}
    records = []
    for tool_call in message.get("tool_calls") or []:
        function = tool_call.get("function") or {}
        name = function.get("name")
        if not name:
            continue
        records.append(ToolCallRecord(name=name, args_hash=hash_arguments(function.get("arguments"))))
    return records


def _parse_tool_calls_from_sse_buffer(buffer: bytes) -> list[ToolCallRecord]:
    # Streaming tool calls arrive as fragments keyed by index: the name
    # typically appears once (on the first fragment for that index) and
    # `arguments` accumulates piece by piece across subsequent chunks.
    accumulated: dict[int, dict] = {}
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
        choices = event.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        for tool_call in delta.get("tool_calls") or []:
            index = tool_call.get("index", 0)
            entry = accumulated.setdefault(index, {"name": None, "arguments": ""})
            function = tool_call.get("function") or {}
            if function.get("name"):
                entry["name"] = function["name"]
            if function.get("arguments"):
                entry["arguments"] += function["arguments"]

    return [
        ToolCallRecord(name=entry["name"], args_hash=hash_arguments(entry["arguments"]))
        for entry in accumulated.values()
        if entry["name"]
    ]


async def _stream_and_log(
    upstream_response: httpx.Response,
    model: str,
    metadata: dict,
    start: float,
    loop_detector: LoopDetector,
    requested_model: str | None = None,
    output_limit_applied: bool = False,
):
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
        tool_calls = _parse_tool_calls_from_sse_buffer(buffer) if 200 <= status_code < 300 else []
        if metadata["customer_id"] and tool_calls:
            loop_detector.record(customer_id=metadata["customer_id"], feature=metadata["feature"], tool_calls=tool_calls)
        error_detail = None if 200 <= status_code < 300 else buffer.decode(errors="replace")[:2000]
        _persist_request(
            model=model,
            metadata=metadata,
            usage=usage,
            latency_ms=latency_ms,
            status=_status_for(status_code),
            error_detail=error_detail,
            tool_calls=tool_calls,
            requested_model=requested_model,
            output_limit_applied=output_limit_applied,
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

    customer_id = metadata["customer_id"]
    feature = metadata["feature"]
    start = time.perf_counter()

    # Detection below only ever acts on *past* signal (prior duplicate bodies,
    # prior tool calls from earlier responses) for this customer/feature — it
    # never depends on this request's own not-yet-known outcome. Cheapest
    # check first: duplicate detection is a pure in-memory hash lookup, loop
    # detection is an in-memory window scan, budget enforcement needs a DB query.
    if customer_id:
        duplicate_detector: DuplicateDetector = request.app.state.duplicate_detector
        body_hash = hash_request_body(customer_id=customer_id, model=model, messages=parsed_body.get("messages", []))
        dup_decision = duplicate_detector.check_and_record(customer_id=customer_id, body_hash=body_hash)
        if dup_decision.is_duplicate:
            logger.warning(
                "Duplicate/retry-storm request detected: customer_id=%s feature=%s count_in_window=%s",
                customer_id,
                feature,
                dup_decision.count_in_window,
            )
            if settings.marginguard_duplicate_block_enabled:
                latency_ms = int((time.perf_counter() - start) * 1000)
                _persist_request(
                    model=model,
                    metadata=metadata,
                    usage=None,
                    latency_ms=latency_ms,
                    status=RequestStatus.ERROR,
                    error_detail=(
                        f"MarginGuard: blocked as a likely duplicate/retry-storm request "
                        f"({dup_decision.count_in_window} identical requests within "
                        f"{settings.marginguard_duplicate_window_seconds}s)."
                    ),
                )
                return Response(
                    content=json.dumps(duplicate_blocked_error_body(dup_decision)),
                    status_code=429,
                    media_type="application/json",
                )

        loop_detector: LoopDetector = request.app.state.loop_detector
        loop_decision = loop_detector.check(customer_id=customer_id, feature=feature)
        if loop_decision.is_loop:
            latency_ms = int((time.perf_counter() - start) * 1000)
            log_loop_detection(
                customer_id=customer_id,
                feature=feature,
                tool_name=loop_decision.tool_name,
                repeat_count=loop_decision.repeat_count,
                window_seconds=settings.marginguard_loop_window_seconds,
                action_taken=LoopActionTaken.STOPPED,
            )
            loop_detector.reset(customer_id=customer_id, feature=feature)
            _persist_request(
                model=model,
                metadata=metadata,
                usage=None,
                latency_ms=latency_ms,
                status=RequestStatus.BLOCKED_LOOP,
                error_detail=(
                    f"Blocked: tool '{loop_decision.tool_name}' called with identical arguments "
                    f"{loop_decision.repeat_count} times within {settings.marginguard_loop_window_seconds}s."
                ),
            )
            return Response(
                content=json.dumps(loop_blocked_error_body(loop_decision)),
                status_code=429,
                media_type="application/json",
            )

    budget_enforcer: BudgetEnforcer = request.app.state.budget_enforcer
    decision = budget_enforcer.check(customer_id=customer_id, feature=feature)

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

    # Model routing: swap the model for this feature, if a rule is configured.
    # Independent of budget status — applies to every request for the feature.
    requested_model = None
    model_router: ModelRouter = request.app.state.model_router
    routed_model = model_router.route_for(feature)
    if routed_model is not None and routed_model != model:
        requested_model = model
        model = routed_model
        parsed_body["model"] = routed_model
        body_modified = True

    # Output token limiting: a founder-configured per-feature ceiling on
    # max_tokens, independent of (and stacked with) any budget-driven
    # REDUCE_OUTPUT cap above — whichever is more restrictive wins.
    output_limit_applied = False
    output_limiter: OutputLimiter = request.app.state.output_limiter
    configured_output_limit = output_limiter.limit_for(feature)
    if configured_output_limit is not None:
        current_max = parsed_body.get("max_tokens")
        if current_max is None or current_max > configured_output_limit:
            parsed_body["max_tokens"] = configured_output_limit
            body_modified = True
            output_limit_applied = True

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
            _stream_and_log(
                upstream_response,
                model,
                metadata,
                start,
                request.app.state.loop_detector,
                requested_model=requested_model,
                output_limit_applied=output_limit_applied,
            ),
            status_code=upstream_response.status_code,
            headers=_filter_headers(upstream_response.headers),
        )

    body = await upstream_response.aread()
    await upstream_response.aclose()
    latency_ms = int((time.perf_counter() - start) * 1000)

    usage = None
    error_detail = None
    tool_calls: list[ToolCallRecord] = []
    if 200 <= upstream_response.status_code < 300:
        try:
            parsed_response = json.loads(body)
            usage = parsed_response.get("usage")
            tool_calls = _extract_tool_calls(parsed_response)
        except ValueError:
            usage = None
    else:
        error_detail = body.decode(errors="replace")[:2000]

    if customer_id and tool_calls:
        request.app.state.loop_detector.record(customer_id=customer_id, feature=feature, tool_calls=tool_calls)

    _persist_request(
        model=model,
        metadata=metadata,
        usage=usage,
        latency_ms=latency_ms,
        status=_status_for(upstream_response.status_code),
        error_detail=error_detail,
        tool_calls=tool_calls,
        requested_model=requested_model,
        output_limit_applied=output_limit_applied,
    )

    return Response(
        content=body,
        status_code=upstream_response.status_code,
        headers=_filter_headers(upstream_response.headers),
    )
