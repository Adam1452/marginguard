from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient

from marginguard.config import settings
from marginguard.main import app
from marginguard.storage.db import SessionLocal, init_db
from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus

init_db()


def _log(*, customer_id, cost_usd, occurred_at=None, status=RequestStatus.OK):
    with SessionLocal() as session:
        session.add(
            ProxiedRequest(
                customer_id=customer_id,
                feature="chat_reply",
                provider=Provider.OPENAI,
                model="gpt-4o-mini",
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(cost_usd),
                latency_ms=0,
                status=status,
                occurred_at=occurred_at or datetime.now(timezone.utc),
            )
        )
        session.commit()


def _by_customer(customers: list[dict], customer_id: str | None) -> dict:
    return next(c for c in customers if c["customer_id"] == customer_id)


def test_margins_aggregates_cost_and_request_count_per_customer():
    _log(customer_id="cust_margins_a", cost_usd="1.00")
    _log(customer_id="cust_margins_a", cost_usd="2.50")
    _log(customer_id="cust_margins_b", cost_usd="0.10")

    with TestClient(app) as client:
        response = client.get("/internal/margins?period=30d")

    assert response.status_code == 200
    body = response.json()
    a = _by_customer(body["customers"], "cust_margins_a")
    b = _by_customer(body["customers"], "cust_margins_b")

    assert a["request_count"] == 2
    assert Decimal(a["total_cost_usd"]) == Decimal("3.50")
    assert b["request_count"] == 1
    assert Decimal(b["total_cost_usd"]) == Decimal("0.10")


def test_margins_excludes_requests_outside_the_period():
    old = datetime.now(timezone.utc) - timedelta(days=100)
    _log(customer_id="cust_margins_old", cost_usd="5.00", occurred_at=old)

    with TestClient(app) as client:
        response = client.get("/internal/margins?period=30d")

    body = response.json()
    assert not any(c["customer_id"] == "cust_margins_old" for c in body["customers"])


def test_margins_with_no_revenue_configured_has_null_margin():
    _log(customer_id="cust_no_revenue", cost_usd="1.00")

    with TestClient(app) as client:
        response = client.get("/internal/margins?period=30d")

    body = response.json()
    row = _by_customer(body["customers"], "cust_no_revenue")
    assert row["revenue_usd"] is None
    assert row["margin_pct"] is None


def test_margins_with_revenue_configured_computes_margin_pct(tmp_path, monkeypatch):
    customers_path = tmp_path / "customers.yaml"
    customers_path.write_text(
        """
        customers:
          - customer_id: cust_with_revenue
            monthly_revenue_usd: 100.00
        """
    )
    monkeypatch.setattr(settings, "marginguard_customers_file", str(customers_path))

    _log(customer_id="cust_with_revenue", cost_usd="30.00")

    with TestClient(app) as client:
        # 30-day period matches the monthly revenue figure directly (no proration needed).
        response = client.get("/internal/margins?period=30d")

    body = response.json()
    row = _by_customer(body["customers"], "cust_with_revenue")
    assert row["revenue_usd"] == "100.00"
    assert row["margin_pct"] == 70.0


def test_margins_prorates_revenue_for_non_monthly_periods(tmp_path, monkeypatch):
    customers_path = tmp_path / "customers.yaml"
    customers_path.write_text(
        """
        customers:
          - customer_id: cust_prorated
            monthly_revenue_usd: 300.00
        """
    )
    monkeypatch.setattr(settings, "marginguard_customers_file", str(customers_path))

    _log(customer_id="cust_prorated", cost_usd="1.00")

    with TestClient(app) as client:
        # 15 days -> half the monthly revenue: 300 * 15/30 = 150.00
        response = client.get("/internal/margins?period=15d")

    body = response.json()
    row = _by_customer(body["customers"], "cust_prorated")
    assert row["revenue_usd"] == "150.00"


def test_margins_unlabeled_requests_are_grouped_under_null_customer():
    _log(customer_id=None, cost_usd="0.05")

    with TestClient(app) as client:
        response = client.get("/internal/margins?period=30d")

    body = response.json()
    assert any(c["customer_id"] is None for c in body["customers"])


def test_dashboard_html_renders_margins_table():
    _log(customer_id="cust_dashboard", cost_usd="4.20")

    with TestClient(app) as client:
        response = client.get("/internal/dashboard")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "cust_dashboard" in response.text
    assert "4.20" in response.text


def test_dashboard_html_escapes_customer_id_to_prevent_xss():
    _log(customer_id="<script>alert(1)</script>", cost_usd="1.00")

    with TestClient(app) as client:
        response = client.get("/internal/dashboard")

    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;" in response.text
