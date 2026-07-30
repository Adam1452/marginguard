"""The telemetry allow-list — the trust contract for MarginGuard's optional
hosted dashboard integration (§5.4 of the project plan).

Telemetry is off by default. If a founder turns it on, this module is the
ONLY thing that decides what leaves their machine. The guarantee it makes is
structural, not a matter of remembering to keep this file up to date:

  build_telemetry_payload() below reads a row's attributes one at a time,
  by name, and the only names it will ever ask for are the ones listed in
  ALLOWED_TELEMETRY_FIELDS. It never inspects a row's full attribute set
  (no __dict__, no vars(), no SQLAlchemy introspection of "everything this
  object has"). A field that isn't named in ALLOWED_TELEMETRY_FIELDS is not
  filtered out — it is simply never looked at, no matter what it's called
  or when it was added to the `requests` table.

That means the only way a new field (a raw prompt kept for debugging, a
customer's email address, anything) could ever leak through this code is if
someone deliberately typed its name into ALLOWED_TELEMETRY_FIELDS below. It
can't happen by omission elsewhere in the codebase.

tests/test_telemetry_schema.py proves this by constructing rows — including
one simulating a future schema change with fields that don't exist yet —
containing sentinel "secret" values, and asserting none of them can reach
the constructed payload.
"""

import enum
from datetime import datetime
from decimal import Decimal
from typing import Any

# Every field a proxied-request event sends to the hosted dashboard, and
# nothing else. Compare against storage/models.py's ProxiedRequest: notably
# absent are `id`, `tool_calls`, and `error_detail` — error_detail in
# particular can contain an echoed fragment of an upstream error response
# and must never be sent.
ALLOWED_TELEMETRY_FIELDS = frozenset(
    {
        "customer_id",  # opaque string, the founder's own ID scheme
        "feature",
        "plan",
        "provider",
        "model",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "latency_ms",
        "status",
        "occurred_at",
    }
)


def _serialize(value: Any) -> Any:
    """JSON-safe conversion for the handful of types requests rows actually
    hold. Anything not covered here is passed through as-is."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def build_telemetry_payload(row: Any) -> dict:
    """Build the exact outgoing payload for one event.

    `row` only needs to support attribute access for the names in
    ALLOWED_TELEMETRY_FIELDS — a real ProxiedRequest satisfies this, but so
    does any duck-typed stand-in. This function iterates ONLY over
    ALLOWED_TELEMETRY_FIELDS; that loop is the entire trust boundary.
    """
    return {field: _serialize(getattr(row, field)) for field in ALLOWED_TELEMETRY_FIELDS}
