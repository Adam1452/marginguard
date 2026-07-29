import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import yaml
from sqlalchemy import func

from marginguard.storage.db import SessionLocal
from marginguard.storage.models import (
    Budget,
    BudgetPeriod,
    BudgetPolicy70,
    BudgetPolicy90,
    BudgetPolicy100,
    BudgetScope,
    ProxiedRequest,
    RequestStatus,
)

logger = logging.getLogger(__name__)

# Requests that never actually reached the provider never incurred spend, so
# they're excluded from period-spend totals.
_NON_SPENDING_STATUSES = (RequestStatus.BLOCKED_BUDGET, RequestStatus.BLOCKED_LOOP)

# Cap applied by the REDUCE_OUTPUT policy at the 90% threshold.
REDUCED_MAX_TOKENS = 256


@dataclass(frozen=True)
class BudgetRule:
    scope: BudgetScope
    scope_id: str | None
    period: BudgetPeriod
    max_cost_usd: Decimal
    policy_70: BudgetPolicy70
    policy_90: BudgetPolicy90
    policy_100: BudgetPolicy100


@dataclass(frozen=True)
class BudgetDecision:
    # "ALLOW" | "REDUCE_OUTPUT" | "BLOCK" — the only thing a caller needs to act on.
    action: str
    alert: bool
    threshold: int | None  # 70, 90, 100, or None if no threshold was crossed
    rule: BudgetRule | None
    current_spend: Decimal = Decimal("0")

    @property
    def allowed(self) -> bool:
        return self.action != "BLOCK"


_ALLOW = BudgetDecision(action="ALLOW", alert=False, threshold=None, rule=None)


class BudgetEnforcer:
    """Loads budgets.yaml and decides whether a request should proceed.

    The file is the founder's source of truth: it's re-read whenever its
    mtime changes, so edits take effect without a restart. Each successful
    load is also mirrored into the `budgets` table so the configured
    budgets are queryable like any other local data.
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._rules: list[BudgetRule] = []
        self._load_if_changed(force=True)

    def _load_if_changed(self, force: bool = False) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except OSError:
            if force:
                logger.info("Budgets file %s not found; no budgets configured.", self._path)
                self._rules = []
                self._mtime = None
            return

        if not force and mtime == self._mtime:
            return

        with self._lock:
            try:
                raw = self._path.read_text()
                data = yaml.safe_load(raw) or {}
                rules = [self._parse_rule(entry) for entry in data.get("budgets", [])]
            except Exception:
                logger.exception(
                    "Failed to load budgets file %s; keeping previously loaded rules.", self._path
                )
                return
            self._rules = rules
            self._mtime = mtime
            self._sync_to_db(rules)

    @staticmethod
    def _parse_rule(entry: dict) -> BudgetRule:
        return BudgetRule(
            scope=BudgetScope(str(entry["scope"]).upper()),
            scope_id=entry.get("scope_id"),
            period=BudgetPeriod(str(entry["period"]).upper()),
            max_cost_usd=Decimal(str(entry["max_cost_usd"])),
            policy_70=BudgetPolicy70(str(entry.get("policy_70", "NONE")).upper()),
            policy_90=BudgetPolicy90(str(entry.get("policy_90", "NONE")).upper()),
            policy_100=BudgetPolicy100(str(entry.get("policy_100", "ALLOW_WITH_ALERT")).upper()),
        )

    def _sync_to_db(self, rules: list[BudgetRule]) -> None:
        # Best-effort mirror only — the in-memory `rules` list is what enforcement
        # actually reads, so a failure here never affects request handling.
        try:
            now = datetime.now(timezone.utc)
            with SessionLocal() as session:
                session.query(Budget).delete()
                for rule in rules:
                    session.add(
                        Budget(
                            scope=rule.scope,
                            scope_id=rule.scope_id,
                            period=rule.period,
                            max_cost_usd=rule.max_cost_usd,
                            policy_70=rule.policy_70,
                            policy_90=rule.policy_90,
                            policy_100=rule.policy_100,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                session.commit()
        except Exception:
            logger.exception("Failed to mirror budgets into local storage")

    def _find_rule(self, scope: BudgetScope, scope_id: str | None) -> BudgetRule | None:
        for rule in self._rules:
            if rule.scope == scope and rule.scope_id == scope_id:
                return rule
        return None

    @staticmethod
    def _period_start(period: BudgetPeriod, now: datetime) -> datetime:
        if period == BudgetPeriod.DAILY:
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def _period_spend(self, rule: BudgetRule, *, customer_id: str | None, feature: str) -> Decimal:
        now = datetime.now(timezone.utc)
        period_start = self._period_start(rule.period, now)

        with SessionLocal() as session:
            query = session.query(func.sum(ProxiedRequest.cost_usd)).filter(
                ProxiedRequest.occurred_at >= period_start,
                ProxiedRequest.status.notin_(_NON_SPENDING_STATUSES),
            )
            if rule.scope == BudgetScope.CUSTOMER:
                query = query.filter(ProxiedRequest.customer_id == customer_id)
            elif rule.scope == BudgetScope.FEATURE:
                query = query.filter(ProxiedRequest.feature == feature)
            total = query.scalar()
        return total if total is not None else Decimal("0")

    def check(self, *, customer_id: str | None, feature: str) -> BudgetDecision:
        """Decide what to do with an incoming request, before it's forwarded.

        Only the accumulated spend so far this period is considered — the
        cost of *this* request isn't known until the provider responds with
        real token usage, so a budget only ever blocks the request that
        arrives once you're already over, never the one that would tip you
        over. The most specific matching rule wins: CUSTOMER, then FEATURE,
        then GLOBAL.
        """
        self._load_if_changed()

        for scope, scope_id in (
            (BudgetScope.CUSTOMER, customer_id),
            (BudgetScope.FEATURE, feature),
            (BudgetScope.GLOBAL, None),
        ):
            if scope != BudgetScope.GLOBAL and not scope_id:
                continue
            rule = self._find_rule(scope, scope_id)
            if rule is None:
                continue
            spend = self._period_spend(rule, customer_id=customer_id, feature=feature)
            return self._apply_policy(rule, spend)

        return _ALLOW

    @staticmethod
    def _apply_policy(rule: BudgetRule, spend: Decimal) -> BudgetDecision:
        if rule.max_cost_usd <= 0:
            pct = Decimal("100")
        else:
            pct = (spend / rule.max_cost_usd) * 100

        if pct >= 100:
            if rule.policy_100 == BudgetPolicy100.BLOCK:
                return BudgetDecision(action="BLOCK", alert=True, threshold=100, rule=rule, current_spend=spend)
            return BudgetDecision(action="ALLOW", alert=True, threshold=100, rule=rule, current_spend=spend)

        if pct >= 90:
            if rule.policy_90 == BudgetPolicy90.REDUCE_OUTPUT:
                return BudgetDecision(
                    action="REDUCE_OUTPUT", alert=True, threshold=90, rule=rule, current_spend=spend
                )
            alert = rule.policy_90 == BudgetPolicy90.ALERT_ONLY
            return BudgetDecision(action="ALLOW", alert=alert, threshold=90, rule=rule, current_spend=spend)

        if pct >= 70:
            if rule.policy_70 == BudgetPolicy70.CHEAPER_MODEL:
                # v2 feature — needs model routing, which doesn't exist yet.
                # Fail open per §4.2: degrade to an alert rather than doing nothing silently.
                logger.warning(
                    "Budget policy_70=CHEAPER_MODEL is not implemented yet (needs model routing); "
                    "treating as ALERT_ONLY for scope=%s scope_id=%s.",
                    rule.scope,
                    rule.scope_id,
                )
                return BudgetDecision(action="ALLOW", alert=True, threshold=70, rule=rule, current_spend=spend)
            alert = rule.policy_70 == BudgetPolicy70.ALERT_ONLY
            return BudgetDecision(action="ALLOW", alert=alert, threshold=70, rule=rule, current_spend=spend)

        return BudgetDecision(action="ALLOW", alert=False, threshold=None, rule=rule, current_spend=spend)


def budget_exceeded_error_body(decision: BudgetDecision) -> dict:
    """OpenAI-compatible error shape, so client SDKs get something catchable."""
    rule = decision.rule
    scope_desc = rule.scope.value.lower() if rule else "unknown"
    return {
        "error": {
            "message": (
                f"MarginGuard: budget exceeded for {scope_desc} scope "
                f"(spent ${decision.current_spend} of ${rule.max_cost_usd if rule else '?'} "
                f"{rule.period.value.lower() if rule else ''} budget)."
            ),
            "type": "budget_exceeded",
            "param": None,
            "code": "marginguard_budget_exceeded",
        }
    }
