import hashlib
import json
import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func

from marginguard.storage.db import SessionLocal
from marginguard.storage.models import LoopActionTaken, LoopDetection, ProxiedRequest, RequestStatus

logger = logging.getLogger(__name__)

# Requests that never reached the provider never incurred real spend.
_NON_SPENDING_STATUSES = (RequestStatus.BLOCKED_BUDGET, RequestStatus.BLOCKED_LOOP)


def hash_arguments(arguments) -> str:
    """Stable hash for a tool call's arguments, independent of key order."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            pass
    canonical = json.dumps(arguments, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class ToolCallRecord:
    name: str
    args_hash: str


@dataclass(frozen=True)
class LoopDecision:
    is_loop: bool
    tool_name: str | None = None
    repeat_count: int = 0


class LoopDetector:
    """In-memory sliding window of recent tool calls, per (customer_id, feature).

    A request is only ever blocked because *previous* responses for this
    customer/feature already show the same tool called with the same
    arguments `threshold` times within `window_seconds` — a request's own
    tool calls aren't known until its response comes back, so the check
    always looks backward, the same way budget enforcement does.
    """

    def __init__(self, threshold: int, window_seconds: int):
        self._threshold = threshold
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        # (customer_id, feature) -> [(tool_name, args_hash, monotonic_ts), ...]
        self._calls: dict[tuple[str, str], list[tuple[str, str, float]]] = defaultdict(list)

    def _prune(self, key: tuple[str, str], now: float) -> None:
        cutoff = now - self._window_seconds
        self._calls[key] = [c for c in self._calls[key] if c[2] >= cutoff]

    def record(self, *, customer_id: str, feature: str, tool_calls: list[ToolCallRecord]) -> None:
        if not tool_calls:
            return
        now = time.monotonic()
        key = (customer_id, feature)
        with self._lock:
            self._prune(key, now)
            for call in tool_calls:
                self._calls[key].append((call.name, call.args_hash, now))

    def check(self, *, customer_id: str, feature: str) -> LoopDecision:
        now = time.monotonic()
        key = (customer_id, feature)
        with self._lock:
            self._prune(key, now)
            counts: dict[tuple[str, str], int] = defaultdict(int)
            for tool_name, args_hash, _ts in self._calls[key]:
                counts[(tool_name, args_hash)] += 1
            for (tool_name, _args_hash), count in counts.items():
                if count >= self._threshold:
                    return LoopDecision(is_loop=True, tool_name=tool_name, repeat_count=count)
        return LoopDecision(is_loop=False)

    def reset(self, *, customer_id: str, feature: str) -> None:
        """Clear the window once a loop is stopped, so the next legitimate
        call isn't immediately re-flagged against stale history."""
        with self._lock:
            self._calls.pop((customer_id, feature), None)


def log_loop_detection(
    *,
    customer_id: str | None,
    feature: str,
    tool_name: str,
    repeat_count: int,
    window_seconds: int,
    action_taken: LoopActionTaken,
) -> None:
    # Never let a logging failure take down the proxied request.
    try:
        with SessionLocal() as session:
            cost_before_stop = (
                session.query(func.sum(ProxiedRequest.cost_usd))
                .filter(
                    ProxiedRequest.customer_id == customer_id,
                    ProxiedRequest.feature == feature,
                    ProxiedRequest.status.notin_(_NON_SPENDING_STATUSES),
                )
                .scalar()
            )
            session.add(
                LoopDetection(
                    customer_id=customer_id,
                    feature=feature,
                    tool_name=tool_name,
                    repeat_count=repeat_count,
                    window_seconds=window_seconds,
                    cost_before_stop=cost_before_stop or Decimal("0"),
                    occurred_at=datetime.now(timezone.utc),
                    action_taken=action_taken,
                )
            )
            session.commit()
    except Exception:
        logger.exception("Failed to log loop detection to local storage")


def loop_blocked_error_body(decision: LoopDecision) -> dict:
    """OpenAI-compatible error shape, so client SDKs get something catchable."""
    return {
        "error": {
            "message": (
                f"MarginGuard: agent loop detected — tool '{decision.tool_name}' was called with identical "
                f"arguments {decision.repeat_count} times. Request blocked to prevent runaway spend."
            ),
            "type": "loop_detected",
            "param": None,
            "code": "marginguard_loop_detected",
        }
    }
