"""Deterministic Symbolic Policy Guardrail Gate.

Separates safe, reversible Tier-0 actions (auto-executed atomically with idempotency keys)
from financial or uncertain Tier-1 actions (staged for 1-click Approve / Edit / Reject).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .optimizer import MitigationPlan


@dataclass
class AutonomyPolicyConfig:
    auto_execute_enabled: bool = True
    max_auto_transfer_cost_usd: float = 500.0
    max_auto_transfer_units: int = 100
    min_signal_confidence: float = 0.85
    min_data_health_score: float = 60.0
    require_approval_for_split_po: bool = True
    require_approval_for_expedite: bool = True
    require_approval_for_price_variance: bool = True


@dataclass
class PolicyVerdict:
    tier: str  # "TIER_0_AUTO" | "TIER_1_APPROVAL" | "BLOCKED"
    auto_execute_transfer: bool
    requires_human_approval: bool
    reasons: List[str] = field(default_factory=list)
    approval_signature: str = ""


def evaluate_policy_gate(
    plan: MitigationPlan,
    policy: AutonomyPolicyConfig,
    signal_confidence: float = 1.0,
    price_delta_usd: float = 0.0,
    data_health_score: float = 100.0,
    supplier_forced_review: bool = False,
    signing_secret: str = "leadlock-dev-signing-secret",
) -> PolicyVerdict:
    """Deterministically gate every MILP plan against hard workspace safety rules."""
    reasons: List[str] = []

    if plan.constraint_violations:
        return PolicyVerdict(
            tier="BLOCKED",
            auto_execute_transfer=False,
            requires_human_approval=True,
            reasons=[f"Hard contract violation: {', '.join(plan.constraint_violations)}"],
        )

    if data_health_score < policy.min_data_health_score:
        reasons.append(f"Master-data health ({data_health_score:.1f}) below floor ({policy.min_data_health_score:.1f}).")
    if signal_confidence < policy.min_signal_confidence:
        reasons.append(f"Signal extraction confidence ({signal_confidence:.2f}) below floor ({policy.min_signal_confidence:.2f}).")
    if supplier_forced_review:
        reasons.append("Supplier flagged for mandatory human review based on prior buyer rejections.")
    if abs(price_delta_usd) > 1e-6 and policy.require_approval_for_price_variance:
        reasons.append(f"Supplier unit price variance ({price_delta_usd:+.2f}/unit) requires human confirmation.")

    has_financial_commitment = False
    if plan.split_qty > 0 and policy.require_approval_for_split_po:
        has_financial_commitment = True
        reasons.append(f"Backup split PO ({plan.split_qty} units) requires buyer approval.")
    if plan.expedite and policy.require_approval_for_expedite:
        has_financial_commitment = True
        reasons.append("Paid freight expedite requires buyer approval.")

    # Can the reversible inter-warehouse transfer portion auto-execute safely?
    transfer_cost_est = plan.direct_action_cost_usd if (plan.split_qty == 0 and not plan.expedite) else min(
        plan.direct_action_cost_usd, policy.max_auto_transfer_cost_usd
    )
    transfer_safe = (
        policy.auto_execute_enabled
        and plan.transfer_qty > 0
        and plan.transfer_qty <= policy.max_auto_transfer_units
        and transfer_cost_est <= policy.max_auto_transfer_cost_usd
        and data_health_score >= policy.min_data_health_score
        and signal_confidence >= policy.min_signal_confidence
        and not supplier_forced_review
    )

    if not reasons and transfer_safe and not has_financial_commitment:
        tier = "TIER_0_AUTO"
        requires_approval = False
        reasons.append("Reversible transfer within workspace caps & confidence floor; auto-approved.")
    elif plan.transfer_qty == 0 and plan.split_qty == 0 and not plan.expedite:
        tier = "TIER_0_AUTO"
        requires_approval = False
        if not reasons:
            reasons.append("No mitigation needed; holding current schedule is optimal.")
    else:
        tier = "TIER_1_APPROVAL"
        requires_approval = True

    payload = json.dumps(
        {
            "transfer_qty": plan.transfer_qty,
            "split_qty": plan.split_qty,
            "expedite": plan.expedite,
            "direct_cost": plan.direct_action_cost_usd,
            "tier": tier,
        },
        sort_keys=True,
    ).encode("utf-8")
    sig = hmac.new(signing_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()[:24]

    return PolicyVerdict(
        tier=tier,
        auto_execute_transfer=transfer_safe,
        requires_human_approval=requires_approval,
        reasons=reasons,
        approval_signature=sig,
    )
