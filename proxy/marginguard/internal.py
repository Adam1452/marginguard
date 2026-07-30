import html
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func

from marginguard import __version__
from marginguard.storage.db import SessionLocal
from marginguard.storage.models import LoopDetection, ProxiedRequest, TelemetryQueue

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal")


def _parse_period(period: str) -> timedelta:
    """Accepts e.g. "30d", "7d", "24h". Falls back to 30 days on anything unparseable."""
    normalized = (period or "30d").strip().lower()
    try:
        if normalized.endswith("h"):
            return timedelta(hours=int(normalized[:-1]))
        if normalized.endswith("d"):
            return timedelta(days=int(normalized[:-1]))
    except ValueError:
        pass
    return timedelta(days=30)


def _margins_data(request: Request, period: str) -> dict:
    window = _parse_period(period)
    since = datetime.now(timezone.utc) - window
    period_days = Decimal(window.total_seconds()) / Decimal(86400)
    revenue_config = request.app.state.revenue_config

    with SessionLocal() as session:
        rows = (
            session.query(
                ProxiedRequest.customer_id,
                func.sum(ProxiedRequest.cost_usd).label("total_cost"),
                func.count(ProxiedRequest.id).label("request_count"),
            )
            .filter(ProxiedRequest.occurred_at >= since)
            .group_by(ProxiedRequest.customer_id)
            .order_by(func.sum(ProxiedRequest.cost_usd).desc())
            .all()
        )

    customers = []
    for customer_id, total_cost, request_count in rows:
        total_cost = total_cost or Decimal("0")
        revenue_for_period = None
        margin_pct = None

        monthly_revenue = revenue_config.monthly_revenue_for(customer_id) if customer_id else None
        if monthly_revenue is not None:
            # customers.yaml only states a monthly figure; prorate linearly to
            # whatever window was actually requested.
            revenue_for_period = (monthly_revenue * period_days / Decimal(30)).quantize(Decimal("0.01"))
            if revenue_for_period > 0:
                margin_pct = float(
                    ((revenue_for_period - total_cost) / revenue_for_period * 100).quantize(Decimal("0.01"))
                )

        customers.append(
            {
                "customer_id": customer_id,
                "request_count": request_count,
                "total_cost_usd": str(total_cost),
                "revenue_usd": str(revenue_for_period) if revenue_for_period is not None else None,
                "margin_pct": margin_pct,
            }
        )

    return {"period": period, "since": since.isoformat(), "customers": customers}


@router.get("/margins")
def get_margins(request: Request, period: str = Query("30d")):
    return _margins_data(request, period)


@router.get("/loops")
def get_loops(period: str = Query("7d"), limit: int = Query(100, le=1000)):
    since = datetime.now(timezone.utc) - _parse_period(period)
    with SessionLocal() as session:
        rows = (
            session.query(LoopDetection)
            .filter(LoopDetection.occurred_at >= since)
            .order_by(LoopDetection.occurred_at.desc())
            .limit(limit)
            .all()
        )

    return {
        "period": period,
        "loop_detections": [
            {
                "customer_id": row.customer_id,
                "feature": row.feature,
                "tool_name": row.tool_name,
                "repeat_count": row.repeat_count,
                "window_seconds": row.window_seconds,
                "cost_before_stop_usd": str(row.cost_before_stop),
                "occurred_at": row.occurred_at.isoformat(),
                "action_taken": row.action_taken.value,
            }
            for row in rows
        ],
    }


@router.get("/health")
def get_health():
    db_connected = True
    queued_telemetry_count = None
    try:
        with SessionLocal() as session:
            queued_telemetry_count = session.query(func.count(TelemetryQueue.id)).scalar() or 0
    except Exception:
        logger.exception("Health check: DB connectivity check failed")
        db_connected = False

    return {
        "status": "ok" if db_connected else "degraded",
        "version": __version__,
        "db_connected": db_connected,
        "queued_telemetry_count": queued_telemetry_count,
    }


def _dashboard_row(c: dict) -> str:
    customer_id = html.escape(c["customer_id"] or "(unlabeled)")
    cost = html.escape(c["total_cost_usd"])
    revenue = "$" + html.escape(c["revenue_usd"]) if c["revenue_usd"] is not None else "—"
    margin = f"{c['margin_pct']}%" if c["margin_pct"] is not None else "—"
    return (
        f"<tr><td>{customer_id}</td><td>{c['request_count']}</td>"
        f"<td>${cost}</td><td>{revenue}</td><td>{margin}</td></tr>"
    )


def _render_dashboard_html(data: dict) -> str:
    rows_html = "".join(_dashboard_row(c) for c in data["customers"])
    if not rows_html:
        rows_html = '<tr><td colspan="5" class="empty">No requests in this period.</td></tr>'

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>MarginGuard — Margins</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 2rem; color: #1a1a1a; }}
  h1 {{ font-size: 1.25rem; margin-bottom: 0.25rem; }}
  p.meta {{ color: #666; margin-top: 0; font-size: 0.9rem; }}
  table {{ border-collapse: collapse; width: 100%; max-width: 800px; }}
  th, td {{ text-align: left; padding: 0.5rem 0.75rem; border-bottom: 1px solid #ddd; }}
  th {{ background: #f5f5f5; }}
  td.empty {{ text-align: center; color: #888; }}
</style>
</head>
<body>
<h1>MarginGuard — Margins by customer</h1>
<p class="meta">Period: {html.escape(data['period'])} (since {html.escape(data['since'])})</p>
<table>
<thead><tr><th>Customer</th><th>Requests</th><th>Cost</th><th>Revenue</th><th>Margin</th></tr></thead>
<tbody>{rows_html}</tbody>
</table>
</body>
</html>"""


@router.get("/dashboard", response_class=HTMLResponse)
def get_dashboard(request: Request, period: str = Query("30d")):
    data = _margins_data(request, period)
    return HTMLResponse(_render_dashboard_html(data))
