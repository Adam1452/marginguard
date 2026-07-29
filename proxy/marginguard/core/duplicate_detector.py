import hashlib
import json
import threading
import time
from collections import defaultdict
from dataclasses import dataclass


def hash_request_body(*, customer_id: str, model: str, messages: list) -> str:
    canonical = json.dumps(
        {"customer_id": customer_id, "model": model, "messages": messages}, sort_keys=True, default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class DuplicateDecision:
    is_duplicate: bool
    count_in_window: int = 1


class DuplicateDetector:
    """In-memory sliding window of recent request-body hashes, per customer.

    Flags likely retry storms: the same customer sending byte-identical
    (model + messages) requests repeatedly within a short window. Detection
    always logs; blocking is opt-in per MARGINGUARD_DUPLICATE_BLOCK_ENABLED,
    since a legitimate client retrying a genuinely failed call looks
    identical to a retry storm from here.
    """

    def __init__(self, window_seconds: int):
        self._window_seconds = window_seconds
        self._lock = threading.Lock()
        self._requests: dict[str, list[tuple[str, float]]] = defaultdict(list)

    def _prune(self, customer_id: str, now: float) -> None:
        cutoff = now - self._window_seconds
        self._requests[customer_id] = [r for r in self._requests[customer_id] if r[1] >= cutoff]

    def check_and_record(self, *, customer_id: str, body_hash: str) -> DuplicateDecision:
        now = time.monotonic()
        with self._lock:
            self._prune(customer_id, now)
            prior_matches = sum(1 for h, _ts in self._requests[customer_id] if h == body_hash)
            self._requests[customer_id].append((body_hash, now))
        return DuplicateDecision(is_duplicate=prior_matches > 0, count_in_window=prior_matches + 1)


def duplicate_blocked_error_body(decision: DuplicateDecision) -> dict:
    """OpenAI-compatible error shape, so client SDKs get something catchable."""
    return {
        "error": {
            "message": (
                f"MarginGuard: likely duplicate/retry-storm request — {decision.count_in_window} identical "
                "requests from this customer within the configured window. Request blocked."
            ),
            "type": "duplicate_request",
            "param": None,
            "code": "marginguard_duplicate_request",
        }
    }
