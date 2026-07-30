"""Sends locally-logged request events to the hosted MarginGuard dashboard.

Off by default (MARGINGUARD_TELEMETRY_ENABLED=false). Every event this
module sends is built exclusively through
marginguard.telemetry.schema.build_telemetry_payload — this file has no say
over what's inside a payload, only over batching it, POSTing it, and
retrying on failure. See schema.py for the actual trust contract.

Per §4.2 (fail open, never fail closed): a telemetry failure must never
affect the proxied request it describes. By the time this code runs, that
request has already completed — nothing here can block or fail it. Every
public entry point below catches its own exceptions rather than propagating
them.
"""

import asyncio
import logging
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from marginguard.storage.db import SessionLocal
from marginguard.storage.models import ProxiedRequest, TelemetryQueue
from marginguard.telemetry.schema import build_telemetry_payload

logger = logging.getLogger(__name__)

BATCH_SIZE = 500
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 3600


def _ingest_url(hosted_api_base: str) -> str:
    return f"{hosted_api_base.rstrip('/')}/api/ingest/events/"


def _backoff_seconds(attempts: int) -> int:
    """Exponential backoff: 30s, 60s, 120s, ... capped at 1 hour."""
    return min(RETRY_BASE_SECONDS * (2 ** max(attempts - 1, 0)), RETRY_MAX_SECONDS)


def _as_utc(value: datetime) -> datetime:
    # SQLite drops tzinfo on round-trip even for a TIMESTAMP column written
    # with an aware datetime; everything this module writes is UTC, so a
    # naive value read back is always UTC too.
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


async def _post_events(
    http_client: httpx.AsyncClient, hosted_api_base: str, api_key: str, events: list[dict]
) -> bool:
    if not events:
        return True
    try:
        response = await http_client.post(
            _ingest_url(hosted_api_base),
            json={"events": events},
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10.0,
        )
    except httpx.HTTPError:
        logger.warning("Telemetry upload failed to reach the hosted API", exc_info=True)
        return False

    if response.status_code == 202:
        return True

    logger.warning(
        "Telemetry upload rejected: status=%s body=%s", response.status_code, response.text[:500]
    )
    return False


def _enqueue_for_retry(session: Session, events: list[dict], now: datetime) -> None:
    for event in events:
        session.add(TelemetryQueue(payload=event, attempts=1, last_attempt_at=now, created_at=now))


async def _send_new_events(http_client: httpx.AsyncClient, hosted_api_base: str, api_key: str) -> None:
    """Send anything logged locally that hasn't been handed to telemetry yet."""
    with SessionLocal() as session:
        pending_rows = (
            session.query(ProxiedRequest)
            .filter(ProxiedRequest.telemetry_sent_at.is_(None))
            .order_by(ProxiedRequest.occurred_at.asc())
            .limit(BATCH_SIZE)
            .all()
        )
        if not pending_rows:
            return

        events = [build_telemetry_payload(row) for row in pending_rows]
        delivered = await _post_events(http_client, hosted_api_base, api_key, events)

        now = datetime.now(timezone.utc)
        if not delivered:
            # Hand off to the retry queue with the already-built (allow-listed)
            # payloads — retries never go back to `requests` for raw data.
            _enqueue_for_retry(session, events, now)

        # Either way, this row's job is done: it was sent, or its redacted
        # payload is now safely queued for retry. Marking it here prevents
        # the next cycle from picking it up and double-sending it.
        for row in pending_rows:
            row.telemetry_sent_at = now
        session.commit()

    logger.info(
        "Telemetry: %s new event(s) %s", len(pending_rows), "delivered" if delivered else "queued for retry"
    )


async def _drain_retry_queue(http_client: httpx.AsyncClient, hosted_api_base: str, api_key: str) -> None:
    """Retry previously-failed uploads whose backoff window has elapsed."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        # Backoff depends on each row's own `attempts`, so "is it due" can't
        # be pushed into the WHERE clause — filter in Python instead. Fetch
        # unbounded (not capped at BATCH_SIZE) so a queue backlog can't let
        # older, still-backing-off rows crowd out newer rows that are
        # actually due; only the outgoing POST batch is capped.
        candidates = session.query(TelemetryQueue).order_by(TelemetryQueue.created_at.asc()).all()
        due = [
            row
            for row in candidates
            if row.last_attempt_at is None
            or (now - _as_utc(row.last_attempt_at)).total_seconds() >= _backoff_seconds(row.attempts)
        ][:BATCH_SIZE]
        if not due:
            return

        events = [row.payload for row in due]
        delivered = await _post_events(http_client, hosted_api_base, api_key, events)

        if delivered:
            for row in due:
                session.delete(row)
        else:
            for row in due:
                row.attempts += 1
                row.last_attempt_at = now
        session.commit()

    logger.info("Telemetry retry queue: %s event(s) %s", len(due), "delivered" if delivered else "still failing")


async def run_telemetry_cycle(http_client: httpx.AsyncClient, hosted_api_base: str, api_key: str) -> None:
    """One pass: drain due retries, then send anything new.

    Never raises — see the module docstring on fail-open. Whatever goes
    wrong here, the next cycle picks up where this one left off; nothing is
    lost, since rows are only ever marked as sent after a successful POST or
    a successful (committed) hand-off to telemetry_queue.
    """
    try:
        await _drain_retry_queue(http_client, hosted_api_base, api_key)
        await _send_new_events(http_client, hosted_api_base, api_key)
    except Exception:
        logger.exception("Telemetry cycle failed; will retry on the next tick")


async def telemetry_loop(
    http_client: httpx.AsyncClient, hosted_api_base: str, api_key: str, interval_seconds: int
) -> None:
    """Runs run_telemetry_cycle on a fixed interval until cancelled."""
    while True:
        await asyncio.sleep(interval_seconds)
        await run_telemetry_cycle(http_client, hosted_api_base, api_key)
