import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import respx

from marginguard.storage.db import SessionLocal, init_db
from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus, TelemetryQueue
from marginguard.telemetry.schema import ALLOWED_TELEMETRY_FIELDS
from marginguard.telemetry.sender import (
    _backoff_seconds,
    _drain_retry_queue,
    _send_new_events,
    run_telemetry_cycle,
)

init_db()

HOSTED_API_BASE = "https://api.marginguard.dev"
INGEST_URL = f"{HOSTED_API_BASE}/api/ingest/events/"
API_KEY = "mg_test_key"


@pytest.fixture(autouse=True)
def _isolate_pending_telemetry():
    # The test suite shares one DB file for the whole run (see conftest.py),
    # so other test modules leave behind ProxiedRequest rows with
    # telemetry_sent_at=None. _send_new_events deliberately has no other
    # scoping — it must pick up every unsent row in production — so it
    # would otherwise slurp up unrelated tests' rows too. Mark everything
    # pre-existing as already sent before each test in this file runs.
    with SessionLocal() as session:
        now = datetime.now(timezone.utc)
        session.query(ProxiedRequest).filter(ProxiedRequest.telemetry_sent_at.is_(None)).update(
            {"telemetry_sent_at": now}
        )
        session.commit()
    yield


def _log_row(*, customer_id="cust_1", cost_usd="0.01", telemetry_sent_at=None):
    with SessionLocal() as session:
        row = ProxiedRequest(
            customer_id=customer_id,
            feature="chat_reply",
            provider=Provider.OPENAI,
            model="gpt-4o-mini",
            input_tokens=10,
            output_tokens=5,
            cost_usd=Decimal(cost_usd),
            latency_ms=100,
            status=RequestStatus.OK,
            occurred_at=datetime.now(timezone.utc),
            telemetry_sent_at=telemetry_sent_at,
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row.id


def _queue_row(*, attempts=1, last_attempt_at=None, payload=None):
    with SessionLocal() as session:
        row = TelemetryQueue(
            payload=payload or {"customer_id": "cust_q", "cost_usd": "0.01"},
            attempts=attempts,
            last_attempt_at=last_attempt_at,
            created_at=datetime.now(timezone.utc),
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        return row.id


@pytest.mark.asyncio
@respx.mock
async def test_send_new_events_delivers_and_marks_rows_sent():
    route = respx.post(INGEST_URL).mock(return_value=httpx.Response(202))
    row_id = _log_row(customer_id="cust_send_ok")

    async with httpx.AsyncClient() as client:
        await _send_new_events(client, HOSTED_API_BASE, API_KEY)

    assert route.called
    request_body = json.loads(route.calls.last.request.content)
    assert len(request_body["events"]) == 1
    assert set(request_body["events"][0].keys()) == ALLOWED_TELEMETRY_FIELDS
    assert route.calls.last.request.headers["authorization"] == f"Bearer {API_KEY}"

    with SessionLocal() as session:
        row = session.get(ProxiedRequest, row_id)
        assert row.telemetry_sent_at is not None

    with SessionLocal() as session:
        assert session.query(TelemetryQueue).count() == 0


@pytest.mark.asyncio
@respx.mock
async def test_send_new_events_on_failure_enqueues_and_still_marks_sent():
    respx.post(INGEST_URL).mock(return_value=httpx.Response(500))
    row_id = _log_row(customer_id="cust_send_fail")

    async with httpx.AsyncClient() as client:
        await _send_new_events(client, HOSTED_API_BASE, API_KEY)

    with SessionLocal() as session:
        row = session.get(ProxiedRequest, row_id)
        assert row.telemetry_sent_at is not None  # handed off, not lost

    with SessionLocal() as session:
        queued = session.query(TelemetryQueue).all()
        assert len(queued) == 1
        assert queued[0].attempts == 1
        assert queued[0].payload["customer_id"] == "cust_send_fail"


@pytest.mark.asyncio
@respx.mock
async def test_send_new_events_ignores_already_sent_rows():
    route = respx.post(INGEST_URL).mock(return_value=httpx.Response(202))
    _log_row(customer_id="cust_already_sent", telemetry_sent_at=datetime.now(timezone.utc))

    async with httpx.AsyncClient() as client:
        await _send_new_events(client, HOSTED_API_BASE, API_KEY)

    assert not route.called


@pytest.mark.asyncio
@respx.mock
async def test_drain_retry_queue_delivers_due_rows_and_deletes_them():
    route = respx.post(INGEST_URL).mock(return_value=httpx.Response(202))
    long_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    queue_id = _queue_row(attempts=1, last_attempt_at=long_ago)

    async with httpx.AsyncClient() as client:
        await _drain_retry_queue(client, HOSTED_API_BASE, API_KEY)

    assert route.called
    with SessionLocal() as session:
        assert session.get(TelemetryQueue, queue_id) is None


@pytest.mark.asyncio
@respx.mock
async def test_drain_retry_queue_skips_rows_not_yet_due():
    route = respx.post(INGEST_URL).mock(return_value=httpx.Response(202))
    just_now = datetime.now(timezone.utc)
    queue_id = _queue_row(attempts=1, last_attempt_at=just_now)  # backoff(1) = 30s, not elapsed

    async with httpx.AsyncClient() as client:
        await _drain_retry_queue(client, HOSTED_API_BASE, API_KEY)

    assert not route.called
    with SessionLocal() as session:
        row = session.get(TelemetryQueue, queue_id)
        assert row is not None
        assert row.attempts == 1


@pytest.mark.asyncio
@respx.mock
async def test_drain_retry_queue_increments_attempts_on_repeated_failure():
    respx.post(INGEST_URL).mock(return_value=httpx.Response(500))
    long_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    queue_id = _queue_row(attempts=1, last_attempt_at=long_ago)

    async with httpx.AsyncClient() as client:
        await _drain_retry_queue(client, HOSTED_API_BASE, API_KEY)

    with SessionLocal() as session:
        row = session.get(TelemetryQueue, queue_id)
        assert row is not None
        assert row.attempts == 2


@pytest.mark.asyncio
@respx.mock
async def test_drain_retry_queue_never_deletes_rows_that_still_fail():
    respx.post(INGEST_URL).mock(return_value=httpx.Response(500))
    long_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    queue_id = _queue_row(
        attempts=5, last_attempt_at=long_ago, payload={"customer_id": "cust_never_dropped", "cost_usd": "0.01"}
    )

    async with httpx.AsyncClient() as client:
        await _drain_retry_queue(client, HOSTED_API_BASE, API_KEY)

    with SessionLocal() as session:
        assert session.get(TelemetryQueue, queue_id) is not None  # nothing silently dropped


def test_backoff_grows_exponentially_and_caps():
    assert _backoff_seconds(1) == 30
    assert _backoff_seconds(2) == 60
    assert _backoff_seconds(3) == 120
    assert _backoff_seconds(4) == 240
    assert _backoff_seconds(20) == 3600  # capped at 1 hour


@pytest.mark.asyncio
async def test_run_telemetry_cycle_never_raises_even_on_unexpected_errors(monkeypatch):
    def _boom():
        raise RuntimeError("simulated DB outage")

    monkeypatch.setattr("marginguard.telemetry.sender.SessionLocal", _boom)

    async with httpx.AsyncClient() as client:
        await run_telemetry_cycle(client, HOSTED_API_BASE, API_KEY)  # must not raise
