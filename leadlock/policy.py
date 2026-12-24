"""Deterministic Symbolic Policy Guardrail Gate.

Separates:
  - BLOCKED: terminal non-approvable state for deterministic contract violations or blocked critic verdicts.
  - TIER_0_AUTO: reversible transfers within workspace caps & confidence/health floors (or no-op hold).
  - TIER_1_APPROVAL: financial commitments (split PO, expedite), price variance, low confidence/health,
    or NEEDS_REVIEW critic risk warnings.

Explicitly emits per-action permissions (`transfer`, `split_po`, `expedite`) for mixed plans so
execution layers never guess which sub-action is auto-executable vs requires approval vs is blocked.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from typing import Dict, List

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
    can_approve: bool = True
    action_permissions: Dict[str, str] = field(default_factory=dict)
    reasons: List[str] = field(default_factory=list)
    approval_signature: str = ""


def compute_plan_signature(
    transfer_qty: int,
    split_qty: int,
    expedite: bool,
    direct_cost: float,
    tier: str,
    plan_version: int = 1,
    signing_secret: str = "leadlock-dev-signing-secret",
) -> str:
    payload = json.dumps(
        {
            "transfer_qty": int(transfer_qty),
            "split_qty": int(split_qty),
            "expedite": bool(expedite),
            "direct_cost": round(float(direct_cost), 2),
            "tier": tier,
            "plan_version": int(plan_version),
        },
        sort_keys=True,
    ).encode("utf-8")
    return hmac.new(signing_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()[:24]


def evaluate_policy_gate(
    plan: MitigationPlan,
    policy: AutonomyPolicyConfig,
    signal_confidence: float = 1.0,
    price_delta_usd: float = 0.0,
    data_health_score: float = 100.0,
    supplier_forced_review: bool = False,
    signing_secret: str = "leadlock-dev-signing-secret",
    plan_version: int = 1,
    supplier_cancellation: bool = False,
) -> PolicyVerdict:
    """Deterministically gate every MILP plan against hard workspace safety rules."""
    reasons: List[str] = []

    # 1. Terminal BLOCKED state: hard deterministic contract violations OR blocked Critic verdict
    if plan.constraint_violations or plan.critic_verdict == "BLOCKED":
        if plan.constraint_violations:
            reasons.append(f"Hard contract violation: {', '.join(plan.constraint_violations)}")
        if plan.critic_verdict == "BLOCKED":
            breach_msg = ", ".join(plan.risk_threshold_breaches) if plan.risk_threshold_breaches else "unresolved critic block"
            reasons.append(f"Critic blocked execution: {breach_msg}")
        return PolicyVerdict(
            tier="BLOCKED",
            auto_execute_transfer=False,
            requires_human_approval=False,
            can_approve=False,
            action_permissions={
                "transfer": "blocked" if plan.transfer_qty > 0 else "none",
                "split_po": "blocked" if plan.split_qty > 0 else "none",
                "expedite": "blocked" if plan.expedite else "none",
            },
            reasons=reasons,
            approval_signature="",
        )

    # 2. Check global approval triggers
    health_ok = data_health_score >= policy.min_data_health_score
    conf_ok = signal_confidence >= policy.min_signal_confidence
    price_variance_flagged = abs(price_delta_usd) > 1e-6 and policy.require_approval_for_price_variance
    critic_needs_review = plan.critic_verdict == "NEEDS_REVIEW"

    if not health_ok:
        reasons.append(f"Master-data health ({data_health_score:.1f}) below floor ({policy.min_data_health_score:.1f}).")
    if not conf_ok:
        reasons.append(f"Signal extraction confidence ({signal_confidence:.2f}) below floor ({policy.min_signal_confidence:.2f}).")
    if supplier_forced_review:
        reasons.append("Supplier flagged for mandatory human review based on prior buyer rejections.")
    if supplier_cancellation:
        reasons.append("Supplier cancellation requires buyer approval; approving marks the purchase order cancelled.")
    if price_variance_flagged:
        reasons.append(f"Supplier unit price variance ({price_delta_usd:+.2f}/unit) requires human confirmation.")
    if critic_needs_review:
        reasons.append(f"Critic flagged residual risk for review: {', '.join(plan.risk_threshold_breaches)}.")

    # 3. Per-action permission matrix for mixed transfer / split_po / expedite plans
    # Estimate transfer-only cost safely
    transfer_cost_est = (
        plan.direct_action_cost_usd
        if (plan.split_qty == 0 and not plan.expedite)
        else (45.0 + 0.80 * plan.transfer_qty if plan.transfer_qty > 0 else 0.0)
    )
    global_auto_ok = (
        policy.auto_execute_enabled
        and health_ok
        and conf_ok
        and not supplier_forced_review
        and not supplier_cancellation
        and not price_variance_flagged
        and not critic_needs_review
    )

    transfer_safe = (
        global_auto_ok
        and plan.transfer_qty > 0
        and plan.transfer_qty <= policy.max_auto_transfer_units
        and transfer_cost_est <= policy.max_auto_transfer_cost_usd
    )

    if plan.transfer_qty <= 0:
        transfer_perm = "none"
    elif transfer_safe:
        transfer_perm = "auto_execute"
    else:
        transfer_perm = "requires_approval"
        if plan.transfer_qty > policy.max_auto_transfer_units:
            reasons.append(f"Transfer ({plan.transfer_qty} units) exceeds auto-exec cap ({policy.max_auto_transfer_units}).")
        elif transfer_cost_est > policy.max_auto_transfer_cost_usd:
            reasons.append(f"Transfer cost (${transfer_cost_est:.2f}) exceeds auto-exec cap (${policy.max_auto_transfer_cost_usd:.2f}).")
        elif not policy.auto_execute_enabled:
            reasons.append("Workspace auto-execute is disabled.")

    if plan.split_qty <= 0:
        split_perm = "none"
    elif policy.require_approval_for_split_po or not global_auto_ok:
        split_perm = "requires_approval"
        reasons.append(f"Backup split PO ({plan.split_qty} units) requires buyer approval.")
    else:
        split_perm = "auto_execute"

    if not plan.expedite:
        expedite_perm = "none"
    elif policy.require_approval_for_expedite or not global_auto_ok:
        expedite_perm = "requires_approval"
        reasons.append("Paid freight expedite requires buyer approval.")
    else:
        expedite_perm = "auto_execute"

    action_permissions = {
        "transfer": transfer_perm,
        "split_po": split_perm,
        "expedite": expedite_perm,
    }

    any_requires_approval = any(v == "requires_approval" for v in action_permissions.values())
    is_noop = plan.transfer_qty == 0 and plan.split_qty == 0 and not plan.expedite

    if is_noop and not (price_variance_flagged or not conf_ok or critic_needs_review or supplier_cancellation):
        tier = "TIER_0_AUTO"
        requires_approval = False
        if not reasons:
            reasons.append("No mitigation needed; holding current schedule is optimal.")
    elif not any_requires_approval and not reasons:
        tier = "TIER_0_AUTO"
        requires_approval = False
        reasons.append("Reversible transfer within workspace caps & confidence floor; auto-approved.")
    else:
        tier = "TIER_1_APPROVAL"
        requires_approval = True

    sig = compute_plan_signature(
        transfer_qty=plan.transfer_qty,
        split_qty=plan.split_qty,
        expedite=plan.expedite,
        direct_cost=plan.direct_action_cost_usd,
        tier=tier,
        plan_version=plan_version,
        signing_secret=signing_secret,
    )

    return PolicyVerdict(
        tier=tier,
        auto_execute_transfer=(transfer_perm == "auto_execute"),
        requires_human_approval=requires_approval,
        can_approve=True,
        action_permissions=action_permissions,
        reasons=reasons,
        approval_signature=sig,
    )
