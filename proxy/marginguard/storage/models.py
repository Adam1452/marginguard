import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, DateTime, Enum, Integer, Numeric, String, Text, Uuid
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


class ProxiedRequest(Base):
    """One row per proxied API call. Matches §3.1 of marginguard-plan.md."""

    __tablename__ = "requests"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[str | None] = mapped_column(String, nullable=True)
    feature: Mapped[str] = mapped_column(String, default="unlabeled")
    plan: Mapped[str | None] = mapped_column(String, nullable=True)
    provider: Mapped[Provider] = mapped_column(Enum(Provider))
    model: Mapped[str] = mapped_column(String)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    latency_ms: Mapped[int] = mapped_column(Integer)
    tool_calls: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[RequestStatus] = mapped_column(Enum(RequestStatus))
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
