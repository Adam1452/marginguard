import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, Enum, Integer, Numeric, String, Text, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Provider(str, enum.Enum):
    OPENAI = "OPENAI"
    ANTHROPIC = "ANTHROPIC"


class RequestStatus(str, enum.Enum):
    OK = "OK"
    BLOCKED_BUDGET = "BLOCKED_BUDGET"
    BLOCKED_LOOP = "BLOCKED_LOOP"
    ERROR = "ERROR"


class BudgetScope(str, enum.Enum):
    CUSTOMER = "CUSTOMER"
    FEATURE = "FEATURE"
    GLOBAL = "GLOBAL"


class BudgetPeriod(str, enum.Enum):
    DAILY = "DAILY"
    MONTHLY = "MONTHLY"


class BudgetPolicy70(str, enum.Enum):
    NONE = "NONE"
    CHEAPER_MODEL = "CHEAPER_MODEL"
    ALERT_ONLY = "ALERT_ONLY"


class BudgetPolicy90(str, enum.Enum):
    NONE = "NONE"
    ALERT_ONLY = "ALERT_ONLY"
    REDUCE_OUTPUT = "REDUCE_OUTPUT"


class BudgetPolicy100(str, enum.Enum):
    BLOCK = "BLOCK"
    ALLOW_WITH_ALERT = "ALLOW_WITH_ALERT"


class LoopActionTaken(str, enum.Enum):
    STOPPED = "STOPPED"
    ALERTED_ONLY = "ALERTED_ONLY"


class ProxiedRequest(Base):
    """One row per proxied API call. Matches §3.1 of marginguard-plan.md."""

    __tablename__ = "requests"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    feature: Mapped[str] = mapped_column(String, default="unlabeled")
    plan: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[Provider] = mapped_column(Enum(Provider))
    model: Mapped[str] = mapped_column(String)
    # Set only when core/model_router.py swapped the model before forwarding
    # — the model the caller actually asked for. Null means no routing rule
    # applied, i.e. `model` above already reflects what the caller requested.
    requested_model: Mapped[str | None] = mapped_column(String, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    latency_ms: Mapped[int] = mapped_column(Integer)
    # True when core/output_limiter.py capped max_tokens on the forwarded request.
    output_limit_applied: Mapped[bool] = mapped_column(Boolean, default=False)
    tool_calls: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[RequestStatus] = mapped_column(Enum(RequestStatus))
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Local bookkeeping only, not part of §3.1 — set once this row's event has
    # been handed off to the telemetry sender (sent or queued for retry), so
    # the sender knows what's new. Never itself sent anywhere.
    telemetry_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Budget(Base):
    """Founder-configured spend limit, mirrored from budgets.yaml. Matches §3.1."""

    __tablename__ = "budgets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    scope: Mapped[BudgetScope] = mapped_column(Enum(BudgetScope))
    scope_id: Mapped[str | None] = mapped_column(String, nullable=True)
    period: Mapped[BudgetPeriod] = mapped_column(Enum(BudgetPeriod))
    max_cost_usd: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    policy_70: Mapped[BudgetPolicy70] = mapped_column(Enum(BudgetPolicy70), default=BudgetPolicy70.NONE)
    policy_90: Mapped[BudgetPolicy90] = mapped_column(Enum(BudgetPolicy90), default=BudgetPolicy90.NONE)
    policy_100: Mapped[BudgetPolicy100] = mapped_column(
        Enum(BudgetPolicy100), default=BudgetPolicy100.ALLOW_WITH_ALERT
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LoopDetection(Base):
    """One row per detected agent loop. Matches §3.1."""

    __tablename__ = "loop_detections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    feature: Mapped[str] = mapped_column(String)
    tool_name: Mapped[str] = mapped_column(String)
    repeat_count: Mapped[int] = mapped_column(Integer)
    window_seconds: Mapped[int] = mapped_column(Integer)
    cost_before_stop: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    action_taken: Mapped[LoopActionTaken] = mapped_column(Enum(LoopActionTaken))


class TelemetryQueue(Base):
    """Local buffer for failed uploads to the hosted dashboard. Matches §3.1.

    Nothing writes to this table yet — the telemetry sender lands in Phase 5 —
    but /internal/health reports its count now so the endpoint's contract is
    already correct once that sender exists.
    """

    __tablename__ = "telemetry_queue"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    payload: Mapped[dict] = mapped_column(JSON)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
