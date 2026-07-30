from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from marginguard.main import app
from marginguard.storage.db import SessionLocal, init_db
from marginguard.storage.models import LoopActionTaken, LoopDetection

init_db()


def _log_detection(*, customer_id, tool_name="search_web", occurred_at=None):
    with SessionLocal() as session:
        session.add(
            LoopDetection(
                customer_id=customer_id,
                feature="research_agent",
                tool_name=tool_name,
                repeat_count=4,
                window_seconds=300,
                cost_before_stop=Decimal("0.01"),
                occurred_at=occurred_at or datetime.now(timezone.utc),
                action_taken=LoopActionTaken.STOPPED,
            )
        )
        session.commit()


def test_loops_endpoint_lists_recent_detections():
    _log_detection(customer_id="cust_loops_a", tool_name="search_web")

    with TestClient(app) as client:
        response = client.get("/internal/loops?period=7d")

    assert response.status_code == 200
    body = response.json()
    entry = next(d for d in body["loop_detections"] if d["customer_id"] == "cust_loops_a")
    assert entry["tool_name"] == "search_web"
    assert entry["repeat_count"] == 4
    assert entry["action_taken"] == "STOPPED"


def test_loops_endpoint_excludes_detections_outside_the_period():
    old = datetime.now(timezone.utc) - timedelta(days=30)
    _log_detection(customer_id="cust_loops_old", occurred_at=old)

    with TestClient(app) as client:
        response = client.get("/internal/loops?period=7d")

    body = response.json()
    assert not any(d["customer_id"] == "cust_loops_old" for d in body["loop_detections"])


def test_loops_endpoint_orders_most_recent_first():
    older = datetime.now(timezone.utc) - timedelta(minutes=10)
    newer = datetime.now(timezone.utc) - timedelta(minutes=1)
    _log_detection(customer_id="cust_loops_order_1", occurred_at=older)
    _log_detection(customer_id="cust_loops_order_2", occurred_at=newer)

    with TestClient(app) as client:
        response = client.get("/internal/loops?period=1d")

    body = response.json()
    ids = [d["customer_id"] for d in body["loop_detections"]]
    assert ids.index("cust_loops_order_2") < ids.index("cust_loops_order_1")
