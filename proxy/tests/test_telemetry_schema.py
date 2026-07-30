import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus
from marginguard.telemetry.schema import ALLOWED_TELEMETRY_FIELDS, build_telemetry_payload


def _sentinel(label: str) -> str:
    return f"SENTINEL-SECRET-{label}-{uuid.uuid4().hex}"


def _real_row(**overrides) -> ProxiedRequest:
    defaults = dict(
        customer_id="cust_1",
        feature="chat_reply",
        plan="pro",
        provider=Provider.OPENAI,
        model="gpt-4o-mini",
        input_tokens=10,
        output_tokens=5,
        cost_usd=Decimal("0.012345"),
        latency_ms=120,
        tool_calls=[{"name": _sentinel("tool-name"), "args_hash": _sentinel("args-hash")}],
        status=RequestStatus.OK,
        error_detail=_sentinel("error-detail-may-echo-upstream-content"),
        occurred_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    row = ProxiedRequest(**defaults)
    row.id = uuid.UUID("00000000-0000-0000-0000-000000000000")
    row.telemetry_sent_at = None
    return row


class _FutureRow:
    """Stands in for a `requests` row after a hypothetical future schema
    change: every field currently allowed, PLUS invented fields that don't
    exist on ProxiedRequest today (a raw prompt kept for debugging, a
    customer email, an API key, full message content). If
    build_telemetry_payload ever started reading a row's full attribute set
    instead of only the allow-list, this is what would catch it.
    """

    def __init__(self):
        for field in ALLOWED_TELEMETRY_FIELDS:
            setattr(self, field, f"value-for-{field}")
        self.raw_prompt = _sentinel("raw-prompt")
        self.raw_response = _sentinel("raw-response")
        self.system_prompt = _sentinel("system-prompt")
        self.messages = [{"role": "user", "content": _sentinel("message-content")}]
        self.customer_email = _sentinel("customer-email")
        self.api_key = _sentinel("api-key")
        self.ip_address = _sentinel("ip-address")
        self.id = _sentinel("row-id")


def test_payload_contains_exactly_the_allowed_fields_and_nothing_else():
    payload = build_telemetry_payload(_real_row())
    assert set(payload.keys()) == ALLOWED_TELEMETRY_FIELDS


def test_payload_never_contains_id_tool_calls_or_error_detail_values():
    row = _real_row()
    payload = build_telemetry_payload(row)
    serialized = json.dumps(payload)

    assert str(row.id) not in serialized
    assert row.error_detail not in serialized
    for call in row.tool_calls:
        assert call["name"] not in serialized
        assert call["args_hash"] not in serialized


def test_every_current_requests_table_column_not_on_the_allow_list_is_excluded():
    """Ground truth against the live ORM schema, not just our own assumptions
    about what fields exist."""
    model_columns = {c.name for c in ProxiedRequest.__table__.columns}

    assert ALLOWED_TELEMETRY_FIELDS.issubset(model_columns), (
        "ALLOWED_TELEMETRY_FIELDS references a field that doesn't exist on "
        "ProxiedRequest — check for a typo in telemetry/schema.py."
    )

    excluded_fields = model_columns - ALLOWED_TELEMETRY_FIELDS
    assert excluded_fields, (
        "Every column on ProxiedRequest is allow-listed — that means this "
        "test can no longer prove anything is actually excluded."
    )

    row = _real_row()
    payload = build_telemetry_payload(row)
    for field in excluded_fields:
        assert field not in payload


def test_a_hypothetical_future_field_added_to_requests_can_never_leak():
    """Simulates 'someone adds a field to `requests` later and forgets to
    exclude it' (the exact scenario called out in the plan's §5.4). Because
    build_telemetry_payload only ever reads attributes named in
    ALLOWED_TELEMETRY_FIELDS, this holds structurally — not because anyone
    remembered to update a blocklist.
    """
    row = _FutureRow()
    payload = build_telemetry_payload(row)
    serialized = json.dumps(payload)

    assert set(payload.keys()) == ALLOWED_TELEMETRY_FIELDS
    for leaked_candidate in (
        row.raw_prompt,
        row.raw_response,
        row.system_prompt,
        row.customer_email,
        row.api_key,
        row.ip_address,
        row.id,
    ):
        assert leaked_candidate not in serialized
    assert "message-content" not in serialized


def test_build_telemetry_payload_never_reads_attributes_outside_the_allow_list():
    """The strongest version of the guarantee: instrument attribute access
    itself and prove the function never even touches a disallowed name,
    rather than only checking the output afterward.
    """
    accessed: list[str] = []

    class _Instrumented:
        def __getattribute__(self, name):
            if not name.startswith("_"):
                accessed.append(name)
            return object.__getattribute__(self, name)

    row = _Instrumented()
    for field in ALLOWED_TELEMETRY_FIELDS:
        setattr(row, field, f"value-for-{field}")
    row.raw_prompt = _sentinel("raw-prompt")
    row.error_detail = _sentinel("error-detail")

    build_telemetry_payload(row)

    assert "raw_prompt" not in accessed
    assert "error_detail" not in accessed
    assert set(accessed) == ALLOWED_TELEMETRY_FIELDS


def test_allow_list_field_names_contain_no_content_bearing_keywords():
    """Defense against someone editing schema.py itself and carelessly
    adding a dangerous field straight into the allow-list — the exact
    carelessness scenario the plan doc's §5.4 comment calls out.
    """
    suspicious_keywords = (
        "prompt",
        "message",
        "content",
        "response",
        "argument",
        "text",
        "body",
        "raw",
        "email",
        "key",
        "ip_",
    )
    for field in ALLOWED_TELEMETRY_FIELDS:
        for keyword in suspicious_keywords:
            assert keyword not in field, f"{field!r} contains suspicious keyword {keyword!r}"


def test_allow_list_matches_the_plan_exactly():
    assert ALLOWED_TELEMETRY_FIELDS == {
        "customer_id",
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


def test_serialization_produces_json_safe_primitives():
    row = _real_row()
    payload = build_telemetry_payload(row)

    json.dumps(payload)  # must not raise
    assert payload["cost_usd"] == "0.012345"
    assert payload["status"] == "OK"
    assert payload["provider"] == "OPENAI"
    assert payload["occurred_at"] == "2026-01-01T00:00:00+00:00"
    assert payload["input_tokens"] == 10
    assert payload["customer_id"] == "cust_1"


def test_null_customer_and_plan_are_preserved_not_dropped():
    row = _real_row(customer_id=None, plan=None)
    payload = build_telemetry_payload(row)
    assert payload["customer_id"] is None
    assert payload["plan"] is None
