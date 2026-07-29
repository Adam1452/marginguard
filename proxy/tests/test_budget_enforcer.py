from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from marginguard.core.budget_enforcer import REDUCED_MAX_TOKENS, BudgetEnforcer
from marginguard.storage.db import SessionLocal, init_db
from marginguard.storage.models import ProxiedRequest, Provider, RequestStatus

init_db()


def _log(*, customer_id=None, feature="unlabeled", cost_usd="0", status=RequestStatus.OK):
    with SessionLocal() as session:
        session.add(
            ProxiedRequest(
                customer_id=customer_id,
                feature=feature,
                provider=Provider.OPENAI,
                model="gpt-4o-mini",
                input_tokens=0,
                output_tokens=0,
                cost_usd=Decimal(cost_usd),
                latency_ms=0,
                status=status,
                occurred_at=datetime.now(timezone.utc),
            )
        )
        session.commit()


def _write_budgets(tmp_path: Path, yaml_text: str) -> Path:
    path = tmp_path / "budgets.yaml"
    path.write_text(yaml_text)
    return path


def test_no_budgets_file_allows_everything(tmp_path):
    enforcer = BudgetEnforcer(tmp_path / "does_not_exist.yaml")
    decision = enforcer.check(customer_id="cust_x", feature="chat_reply")
    assert decision.action == "ALLOW"
    assert decision.allowed


def test_under_threshold_allows_with_no_alert(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_under
            period: monthly
            max_cost_usd: 10.00
            policy_70: ALERT_ONLY
            policy_90: ALERT_ONLY
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_under", cost_usd="5.00")  # 50%

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_under", feature="chat_reply")

    assert decision.action == "ALLOW"
    assert decision.alert is False
    assert decision.threshold is None


def test_at_70_percent_triggers_alert_only(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_70
            period: monthly
            max_cost_usd: 10.00
            policy_70: ALERT_ONLY
            policy_90: ALERT_ONLY
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_70", cost_usd="7.00")  # exactly 70%

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_70", feature="chat_reply")

    assert decision.action == "ALLOW"
    assert decision.alert is True
    assert decision.threshold == 70


def test_at_90_percent_reduce_output_caps_max_tokens(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_90
            period: monthly
            max_cost_usd: 10.00
            policy_70: ALERT_ONLY
            policy_90: REDUCE_OUTPUT
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_90", cost_usd="9.00")  # exactly 90%

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_90", feature="chat_reply")

    assert decision.action == "REDUCE_OUTPUT"
    assert decision.alert is True
    assert decision.threshold == 90
    assert REDUCED_MAX_TOKENS > 0


def test_over_100_percent_with_block_policy_blocks(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_over
            period: monthly
            max_cost_usd: 10.00
            policy_70: ALERT_ONLY
            policy_90: ALERT_ONLY
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_over", cost_usd="12.00")  # 120%

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_over", feature="chat_reply")

    assert decision.action == "BLOCK"
    assert not decision.allowed
    assert decision.threshold == 100


def test_at_100_percent_with_allow_with_alert_policy_still_forwards(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_soft
            period: monthly
            max_cost_usd: 10.00
            policy_100: ALLOW_WITH_ALERT
        """,
    )
    _log(customer_id="cust_soft", cost_usd="10.00")  # exactly 100%

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_soft", feature="chat_reply")

    assert decision.action == "ALLOW"
    assert decision.allowed
    assert decision.alert is True
    assert decision.threshold == 100


def test_customer_scope_takes_priority_over_feature_and_global(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_priority
            period: monthly
            max_cost_usd: 100.00
            policy_100: ALLOW_WITH_ALERT
          - scope: feature
            scope_id: chat_reply
            period: monthly
            max_cost_usd: 1.00
            policy_100: BLOCK
          - scope: global
            period: monthly
            max_cost_usd: 1.00
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_priority", feature="chat_reply", cost_usd="5.00")

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_priority", feature="chat_reply")

    # Only the customer-scoped rule (max $100) applies; feature/global rules
    # (max $1, already blown) must be ignored once a more specific rule matches.
    assert decision.action == "ALLOW"
    assert decision.rule.scope.value == "CUSTOMER"


def test_feature_scope_applies_when_no_customer_rule_matches(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: feature
            scope_id: document_summary
            period: daily
            max_cost_usd: 1.00
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_z", feature="document_summary", cost_usd="2.00")

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_z", feature="document_summary")

    assert decision.action == "BLOCK"
    assert decision.rule.scope.value == "FEATURE"


def test_global_scope_applies_when_no_other_rule_matches(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: global
            period: monthly
            max_cost_usd: 1.00
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_unrelated", feature="unrelated_feature", cost_usd="2.00")

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_unrelated", feature="unrelated_feature")

    assert decision.action == "BLOCK"
    assert decision.rule.scope.value == "GLOBAL"


def test_blocked_and_prior_blocked_requests_do_not_count_as_spend(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_noblock_spend
            period: monthly
            max_cost_usd: 10.00
            policy_100: BLOCK
        """,
    )
    _log(customer_id="cust_noblock_spend", cost_usd="20.00", status=RequestStatus.BLOCKED_BUDGET)
    _log(customer_id="cust_noblock_spend", cost_usd="20.00", status=RequestStatus.BLOCKED_LOOP)
    _log(customer_id="cust_noblock_spend", cost_usd="1.00", status=RequestStatus.OK)

    enforcer = BudgetEnforcer(path)
    decision = enforcer.check(customer_id="cust_noblock_spend", feature="chat_reply")

    assert decision.action == "ALLOW"
    assert decision.current_spend == Decimal("1.00")


def test_hot_reload_picks_up_file_changes(tmp_path):
    path = _write_budgets(
        tmp_path,
        """
        budgets:
          - scope: customer
            scope_id: cust_reload
            period: monthly
            max_cost_usd: 1.00
            policy_100: ALLOW_WITH_ALERT
        """,
    )
    _log(customer_id="cust_reload", cost_usd="2.00")

    enforcer = BudgetEnforcer(path)
    first = enforcer.check(customer_id="cust_reload", feature="chat_reply")
    assert first.action == "ALLOW"
    assert first.alert is True

    # Bump the mtime forward so the change is reliably detected even on
    # filesystems with coarse mtime resolution.
    import os
    import time

    time.sleep(0.01)
    path.write_text(
        """
        budgets:
          - scope: customer
            scope_id: cust_reload
            period: monthly
            max_cost_usd: 1.00
            policy_100: BLOCK
        """
    )
    new_mtime = path.stat().st_mtime + 1
    os.utime(path, (new_mtime, new_mtime))

    second = enforcer.check(customer_id="cust_reload", feature="chat_reply")
    assert second.action == "BLOCK"
