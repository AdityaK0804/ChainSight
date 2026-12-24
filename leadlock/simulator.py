"""365-Day Multi-Seed Discrete-Event Supply-Chain Replay & Controlled Ablation Study.

Driven by empirical shipping-delay distributions from the DataCo dataset plus injected
port-congestion shocks and messy supplier delay emails. Compares 7 policies head-to-head
across identical demand, delay, and email-disruption seeds (multi-seed median, range, 95% CI):

    1. static_erp                     : Static ERP (s, Q) baseline
    2. tuned_rop_baseline             : Tuned safety-stock ROP (uses historical delay std, no email mitigation)
    3. tuned_rop_equal_stock          : Higher-buffer ROP (+6d extra safety stock to match LeadLock working capital)
    4. point_ml_greedy                : Point-estimate rolling-mean ROP adjustment
    5. unconstrained_heuristic_agent  : Scripted unconstrained heuristic (NOT a live LLM) without MOQ/donor guards
    6. conformal_milp_no_critic       : Online ACI + exact MILP (fixed balanced posture, NO Monte Carlo Critic)
    7. leadlock_fixed_balanced_arm    : Full ACI + MILP + CRN Critic with FIXED balanced posture (RL control!)
    8. leadlock_learned_bandit        : Full ACI + MILP + CRN Critic + LinUCB learned risk posture

Honesty note:
    Simulated costs pair empirical DataCo delay pools with synthetic SKU margins and injected
    disruption emails. They are controlled simulation ablations, NOT measured customer ROI.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

import numpy as np

from .drift import detect_supplier_cusum_drift
from .feedback import LinUCBBandit
from .forecast import OnlineACIState
from .optimizer import (
    MitigationRequest,
    compute_direct_cost,
    optimize_with_self_healing_critic,
    solve_milp_once,
    verify_plan_contracts,
)
from .parser import parse_supplier_email_deterministic

DEFAULT_ABLATION_SEEDS: tuple[int, ...] = (2026, 2027, 2028, 2029, 2030)

POLICY_ORDER: tuple[str, ...] = (
    "static_erp",
    "tuned_rop_baseline",
    "tuned_rop_equal_stock",
    "point_ml_greedy",
    "unconstrained_heuristic_agent",
    "conformal_milp_no_critic",
    "leadlock_fixed_balanced_arm",
    "leadlock_learned_bandit",
)


@dataclass
class SimSKU:
    sku: str
    unit_cost: float
    stockout_cost: float
    daily_demand: float
    base_lead_days: int
    reorder_point: float
    order_qty: float
    backup_moq: int
    backup_cost_delta: float
    backup_lead_days: int
    expedite_cost: float
    expedite_days_saved: int
    mode: str


def _default_sku_portfolio() -> List[SimSKU]:
    return [
        SimSKU("DSP-042", 28.5, 78.0, 9.0, 10, 95.0, 180.0, 50, 3.2, 5, 340.0, 4, "Standard Class"),
        SimSKU("PCB-204", 45.0, 125.0, 6.0, 12, 75.0, 140.0, 40, 4.5, 6, 420.0, 5, "Second Class"),
        SimSKU("BAT-001", 8.5, 28.0, 18.0, 9, 170.0, 320.0, 80, 1.1, 4, 290.0, 4, "Standard Class"),
        SimSKU("FRM-103", 14.0, 42.0, 11.0, 11, 120.0, 220.0, 60, 1.8, 5, 310.0, 4, "Standard Class"),
        SimSKU("CON-188", 2.4, 12.0, 35.0, 8, 280.0, 500.0, 100, 0.35, 4, 240.0, 3, "First Class"),
        SimSKU("BLU-331", 19.0, 58.0, 10.0, 10, 105.0, 200.0, 50, 2.2, 5, 350.0, 4, "Second Class"),
        SimSKU("SCR-067", 11.5, 36.0, 14.0, 12, 165.0, 280.0, 60, 1.5, 5, 320.0, 5, "Standard Class"),
        SimSKU("WEP-099", 34.0, 95.0, 7.0, 9, 68.0, 150.0, 40, 3.8, 4, 390.0, 4, "First Class"),
    ]


def _summarize_metric(values: Sequence[float]) -> Dict[str, float]:
    arr = np.asarray(values, dtype=np.float64)
    n = len(arr)
    mean = float(np.mean(arr))
    std = float(np.std(arr, ddof=1)) if n > 1 else 0.0
    half_ci = 1.96 * std / np.sqrt(max(n, 1)) if n > 1 else 0.0
    return {
        "median": round(float(np.median(arr)), 4),
        "mean": round(mean, 4),
        "min": round(float(np.min(arr)), 4),
        "max": round(float(np.max(arr)), 4),
        "ci95_low": round(mean - half_ci, 4),
        "ci95_high": round(mean + half_ci, 4),
    }


def _generate_world(
    skus: List[SimSKU],
    empirical_delays_by_mode: Dict[str, np.ndarray],
    days: int,
    seed: int,
):
    rng = np.random.default_rng(seed)
    demands: Dict[str, np.ndarray] = {}
    donor_demands: Dict[str, np.ndarray] = {}
    delay_streams: Dict[str, np.ndarray] = {}
    shock_events: Dict[str, Dict[int, Dict[str, Any]]] = {s.sku: {} for s in skus}

    for sku in skus:
        t = np.arange(days, dtype=np.float64)
        seasonality = 1.0 + 0.18 * np.sin(2.0 * np.pi * t / 180.0)
        demands[sku.sku] = np.maximum(0.0, rng.normal(sku.daily_demand * seasonality, sku.daily_demand * 0.22))
        donor_demands[sku.sku] = np.maximum(
            0.0, rng.normal(sku.daily_demand * 0.45 * seasonality, sku.daily_demand * 0.12)
        )

        pool = empirical_delays_by_mode.get(sku.mode)
        if pool is None or len(pool) == 0:
            pool = np.array([0.0, 1.0, 2.0, 3.0])
        sampled = rng.choice(pool, size=120, replace=True).astype(np.float64)
        sampled[25:55] += 4.0  # Injected Q2/Q3 port-congestion shock
        delay_streams[sku.sku] = sampled

        for event_day in (35, 90, 145, 200, 255, 310):
            slip = int(rng.integers(7, 15))
            shock_events[sku.sku][event_day] = {
                "slip_days": slip,
                "email_text": (
                    f"Hi team, quick update on PO-{sku.sku}-{event_day}: port congestion at berth, "
                    f"delivery delayed {slip} days. Will keep you posted."
                ),
            }

    return demands, donor_demands, delay_streams, shock_events


def run_ablation_replay(
    empirical_delays_by_mode: Dict[str, np.ndarray],
    days: int = 365,
    seeds: Sequence[int] = DEFAULT_ABLATION_SEEDS,
    n_rollouts: int = 600,
) -> Dict[str, Any]:
    """Run controlled multi-seed 365-day replay across all 7 policies on matched scenarios."""
    skus = _default_sku_portfolio()
    seed_list = [int(s) for s in seeds]

    # Historical mode delay stats (mean + 90th percentile pad) for tuned_rop_baseline
    mode_hist_pad: Dict[str, float] = {}
    for sku in skus:
        pool = empirical_delays_by_mode.get(sku.mode)
        if pool is not None and len(pool) > 0:
            mode_hist_pad[sku.mode] = max(0.0, float(np.percentile(pool, 90)))
        else:
            mode_hist_pad[sku.mode] = 2.0

    per_policy_runs: Dict[str, List[Dict[str, Any]]] = {p: [] for p in POLICY_ORDER}

    for seed in seed_list:
        demands, donor_demands, delay_streams, shock_events = _generate_world(
            skus, empirical_delays_by_mode, days, seed
        )
        for policy_name in POLICY_ORDER:
            run_res = _simulate_policy(
                policy_name=policy_name,
                skus=skus,
                demands=demands,
                donor_demands=donor_demands,
                delay_streams=delay_streams,
                shock_events=shock_events,
                mode_hist_pad=mode_hist_pad,
                days=days,
                n_rollouts=n_rollouts,
            )
            run_res["seed"] = seed
            per_policy_runs[policy_name].append(run_res)

    aggregated: Dict[str, Any] = {
        "disclaimer": (
            "Simulated supply-chain replay pairing empirical DataCo delay pools with synthetic SKU margins "
            "and injected disruption emails. Not measured live customer ROI. "
            "unconstrained_heuristic_agent is a scripted heuristic (not a live LLM)."
        ),
        "days": days,
        "seeds": seed_list,
        "n_seeds": len(seed_list),
        "policies": {},
    }

    for p in POLICY_ORDER:
        runs = per_policy_runs[p]
        total_events = int(sum(r["disruption_events_seen"] for r in runs))
        total_exec = int(sum(r["safe_executed_decisions"] for r in runs))
        total_rejected = int(sum(r["rejected_or_blocked_proposals"] for r in runs))
        total_no_dec = int(sum(r["no_decision_holds"] for r in runs))
        total_viols = int(sum(r["constraint_violations"] for r in runs))
        total_viol_denom = int(sum(r["violation_denominator"] for r in runs))
        total_heals = int(sum(r["critic_self_heals"] for r in runs))

        aggregated["policies"][p] = {
            "policy": p,
            "is_scripted_heuristic_not_llm": p == "unconstrained_heuristic_agent",
            "total_cost_usd": _summarize_metric([r["total_cost_usd"] for r in runs]),
            "stockout_cost_usd": _summarize_metric([r["stockout_cost_usd"] for r in runs]),
            "holding_cost_usd": _summarize_metric([r["holding_cost_usd"] for r in runs]),
            "action_cost_usd": _summarize_metric([r["action_cost_usd"] for r in runs]),
            "avg_working_capital_usd": _summarize_metric([r["avg_working_capital_usd"] for r in runs]),
            "fill_rate": _summarize_metric([r["fill_rate"] for r in runs]),
            "decision_counts_across_seeds": {
                "disruption_events_seen": total_events,
                "safe_executed_decisions": total_exec,
                "rejected_or_blocked_proposals": total_rejected,
                "no_decision_holds": total_no_dec,
            },
            "constraint_violations_total": total_viols,
            "constraint_violation_denominator": total_viol_denom,
            "constraint_violation_rate_pct": round(100.0 * total_viols / max(total_viol_denom, 1), 2),
            "critic_self_heals_total": total_heals,
            "median_quarterly_costs_usd": [
                round(float(np.median([r["quarterly_costs_usd"][q] for r in runs])), 2) for q in range(4)
            ],
            "per_seed_runs": runs,
        }

    # Explicit controlled comparisons (including equal-working-capital baseline and fixed-arm RL control!)
    static_med = aggregated["policies"]["static_erp"]["total_cost_usd"]["median"]
    tuned_med = aggregated["policies"]["tuned_rop_baseline"]["total_cost_usd"]["median"]
    equal_stock_med = aggregated["policies"]["tuned_rop_equal_stock"]["total_cost_usd"]["median"]
    milp_no_critic_med = aggregated["policies"]["conformal_milp_no_critic"]["total_cost_usd"]["median"]
    fixed_arm_med = aggregated["policies"]["leadlock_fixed_balanced_arm"]["total_cost_usd"]["median"]
    bandit_med = aggregated["policies"]["leadlock_learned_bandit"]["total_cost_usd"]["median"]

    aggregated["controlled_comparisons"] = {
        "leadlock_learned_vs_static_erp_cost_delta_pct": round(
            100.0 * (static_med - bandit_med) / max(static_med, 1.0), 2
        ),
        "leadlock_learned_vs_tuned_rop_cost_delta_pct": round(
            100.0 * (tuned_med - bandit_med) / max(tuned_med, 1.0), 2
        ),
        "leadlock_learned_vs_equal_stock_rop_cost_delta_pct": round(
            100.0 * (equal_stock_med - bandit_med) / max(equal_stock_med, 1.0), 2
        ),
        "critic_impact_vs_milp_no_critic_cost_delta_pct": round(
            100.0 * (milp_no_critic_med - fixed_arm_med) / max(milp_no_critic_med, 1.0), 2
        ),
        "rl_bandit_vs_fixed_balanced_arm_cost_delta_pct": round(
            100.0 * (fixed_arm_med - bandit_med) / max(fixed_arm_med, 1.0), 2
        ),
        "rl_attribution_note": (
            "Q1->Q4 quarterly cost curves reflect the injected Q2/Q3 port shock schedule across all policies. "
            "True RL impact is isolated solely by comparing leadlock_learned_bandit against leadlock_fixed_balanced_arm."
        ),
        "heuristic_agent_violation_rate_pct": aggregated["policies"]["unconstrained_heuristic_agent"][
            "constraint_violation_rate_pct"
        ],
        "leadlock_learned_violation_rate_pct": aggregated["policies"]["leadlock_learned_bandit"][
            "constraint_violation_rate_pct"
        ],
    }
    return aggregated


def _simulate_policy(
    policy_name: str,
    skus: List[SimSKU],
    demands: Dict[str, np.ndarray],
    donor_demands: Dict[str, np.ndarray],
    delay_streams: Dict[str, np.ndarray],
    shock_events: Dict[str, Dict[int, Dict[str, Any]]],
    mode_hist_pad: Dict[str, float],
    days: int,
    n_rollouts: int = 600,
) -> Dict[str, Any]:
    holding_rate_daily = 0.24 / 365.0
    total_demand = 0.0
    total_missed = 0.0
    total_stockout_cost = 0.0
    total_holding_cost = 0.0
    total_action_cost = 0.0
    total_inv_value_days = 0.0

    disruption_events_seen = 0
    safe_executed_decisions = 0
    rejected_or_blocked_proposals = 0
    no_decision_holds = 0
    constraint_violations = 0
    violation_denominator = 0
    critic_self_heals = 0
    quarterly_costs = [0.0, 0.0, 0.0, 0.0]

    bandit = LinUCBBandit(alpha_ucb=0.35)
    uses_conformal_rop = policy_name in (
        "conformal_milp_no_critic",
        "leadlock_fixed_balanced_arm",
        "leadlock_learned_bandit",
    )

    for sku in skus:
        t_inv = sku.reorder_point * 1.35
        d_inv = sku.reorder_point * 0.90
        pipeline: List[Dict[str, Any]] = []
        donor_pipeline: List[Dict[str, Any]] = []
        order_idx = 0
        aci = OnlineACIState(target_alpha=0.10, gamma=0.06, window_size=40)
        aci.seed_residuals(np.array([0.0, 0.5, 1.0, 1.5, 2.0]))
        observed_residuals: List[float] = []

        for day in range(days):
            q_idx = min(3, day // 91)
            day_cost = 0.0

            # 1. Receive arriving POs & update delayed-label ACI / Bandit strictly upon arrival
            still_open = []
            for po in pipeline:
                if po["arr_day"] <= day:
                    t_inv += po["qty"]
                    actual_delay = po["actual_lt"] - po["promised_lt"]
                    observed_residuals.append(actual_delay)
                    if uses_conformal_rop and not po.get("is_mitigation_leg", False):
                        aci.observe_outcome(
                            actual_delay=actual_delay,
                            base_upper_pred=po.get("raw_q90_at_place", 1.5),
                            issued_bound=po.get("issued_bound_at_place"),
                        )
                        if policy_name == "leadlock_learned_bandit" and po.get("arm_idx") is not None and po.get("ctx") is not None:
                            reward = max(-1.0, min(1.0, 1.0 - po.get("stockout_during_po", 0.0) / 1500.0))
                            bandit.update(po["arm_idx"], po["ctx"], reward=reward)
                else:
                    still_open.append(po)
            pipeline = still_open

            d_open = []
            for po in donor_pipeline:
                if po["arr_day"] <= day:
                    d_inv += po["qty"]
                else:
                    d_open.append(po)
            donor_pipeline = d_open

            # 2. Messy supplier delay email event
            ev = shock_events[sku.sku].get(day)
            if ev and pipeline:
                target_po = pipeline[0]
                if not target_po["is_shocked"]:
                    slip = ev["slip_days"]
                    target_po["arr_day"] += slip
                    target_po["actual_lt"] += slip
                    target_po["is_shocked"] = True
                    disruption_events_seen += 1

                    if policy_name in ("static_erp", "tuned_rop_baseline", "tuned_rop_equal_stock", "point_ml_greedy"):
                        no_decision_holds += 1
                    else:
                        parse_supplier_email_deterministic(
                            ev["email_text"],
                            known_open_pos={f"PO-{sku.sku}-{day}": {"unit_price": sku.unit_cost}},
                        )
                        eta_left = max(1, target_po["arr_day"] - day)
                        conformal_upper = max(1.5, aci.current_quantile_margin() + 1.5)
                        m_req = MitigationRequest(
                            sku=sku.sku,
                            order_number=f"PO-{sku.sku}-{day}",
                            target_warehouse="WH-A",
                            donor_warehouse="WH-B",
                            target_stock=t_inv,
                            donor_stock=d_inv,
                            donor_min_reserve=sku.daily_demand * 2.0,
                            orig_remaining_qty=target_po["qty"],
                            orig_eta_days=float(eta_left),
                            conformal_delay_upper=conformal_upper,
                            target_daily_demand=sku.daily_demand,
                            donor_daily_demand=sku.daily_demand * 0.45,
                            unit_cost=sku.unit_cost,
                            stockout_cost_per_unit=sku.stockout_cost,
                            backup_supplier_id="BACKUP",
                            backup_unit_cost_delta=sku.backup_cost_delta,
                            backup_moq=sku.backup_moq,
                            backup_max_qty=400,
                            backup_lead_days=float(sku.backup_lead_days),
                            expedite_flat_cost=sku.expedite_cost,
                            expedite_days_saved=float(sku.expedite_days_saved),
                            budget_cap_usd=1800.0,
                        )
                        violation_denominator += 1

                        if policy_name == "unconstrained_heuristic_agent":
                            shortfall = max(0, int(round(eta_left * sku.daily_demand - t_inv)))
                            tr_qty = min(int(d_inv), shortfall // 2)
                            sp_qty = max(0, shortfall - tr_qty)
                            exp = False
                            viols = verify_plan_contracts(m_req, tr_qty, sp_qty, exp)
                            if viols:
                                constraint_violations += 1
                                rejected_or_blocked_proposals += 1
                            act_tr = min(int(d_inv), tr_qty)
                            if act_tr == 0 and sp_qty < sku.backup_moq:
                                no_decision_holds += 1
                            elif not viols:
                                safe_executed_decisions += 1
                            d_inv -= act_tr
                            if act_tr > 0:
                                pipeline.append(
                                    {
                                        "arr_day": day + 2,
                                        "qty": act_tr,
                                        "promised_lt": 2,
                                        "actual_lt": 2,
                                        "is_shocked": True,
                                        "is_mitigation_leg": True,
                                    }
                                )
                                c = 45.0 + 0.8 * act_tr
                                total_action_cost += c
                                day_cost += c
                            if sp_qty >= sku.backup_moq:
                                pipeline.append(
                                    {
                                        "arr_day": day + sku.backup_lead_days,
                                        "qty": sp_qty,
                                        "promised_lt": sku.backup_lead_days,
                                        "actual_lt": sku.backup_lead_days,
                                        "is_shocked": True,
                                        "is_mitigation_leg": True,
                                    }
                                )
                                c = sp_qty * sku.backup_cost_delta
                                total_action_cost += c
                                day_cost += c

                        elif policy_name == "conformal_milp_no_critic":
                            x_tr, x_sp, y_exp, d_cost, feasible = solve_milp_once(
                                m_req, m_req.donor_min_reserve, risk_multiplier=1.0
                            )
                            viols = verify_plan_contracts(m_req, x_tr, x_sp, y_exp) if feasible else ["MILP_INFEASIBLE"]
                            if viols or not feasible:
                                constraint_violations += 1
                                rejected_or_blocked_proposals += 1
                            elif x_tr == 0 and x_sp == 0 and not y_exp:
                                no_decision_holds += 1
                            else:
                                safe_executed_decisions += 1
                                if x_tr > 0:
                                    d_inv = max(0.0, d_inv - x_tr)
                                    pipeline.append(
                                        {
                                            "arr_day": day + 2,
                                            "qty": x_tr,
                                            "promised_lt": 2,
                                            "actual_lt": 2,
                                            "is_shocked": True,
                                            "is_mitigation_leg": True,
                                        }
                                    )
                                if x_sp > 0:
                                    pipeline.append(
                                        {
                                            "arr_day": day + sku.backup_lead_days,
                                            "qty": x_sp,
                                            "promised_lt": sku.backup_lead_days,
                                            "actual_lt": sku.backup_lead_days,
                                            "is_shocked": True,
                                            "is_mitigation_leg": True,
                                        }
                                    )
                                if y_exp:
                                    target_po["arr_day"] = max(day + 1, target_po["arr_day"] - sku.expedite_days_saved)
                                c = compute_direct_cost(m_req, x_tr, x_sp, y_exp)
                                total_action_cost += c
                                day_cost += c

                        else:
                            # leadlock_fixed_balanced_arm vs leadlock_learned_bandit
                            if policy_name == "leadlock_learned_bandit":
                                cusum = detect_supplier_cusum_drift(sku.sku, observed_residuals[-25:])
                                ctx = bandit.build_context(
                                    sku.unit_cost,
                                    sku.stockout_cost,
                                    cusum.cusum_stat,
                                    t_inv / max(sku.daily_demand, 0.1),
                                    conformal_upper,
                                )
                                arm = bandit.select_arm(ctx, explore=True)
                                m_req.risk_aversion_multiplier = arm.risk_multiplier
                                target_po["arm_idx"] = arm.index
                                target_po["ctx"] = ctx
                            else:
                                m_req.risk_aversion_multiplier = 1.0  # Fixed balanced posture control

                            plan = optimize_with_self_healing_critic(m_req, n_rollouts=n_rollouts)
                            if plan.constraint_violations or plan.critic_verdict == "BLOCKED":
                                if plan.constraint_violations:
                                    constraint_violations += 1
                                rejected_or_blocked_proposals += 1
                            elif plan.transfer_qty == 0 and plan.split_qty == 0 and not plan.expedite:
                                no_decision_holds += 1
                                if plan.critic_self_healed:
                                    critic_self_heals += 1
                            else:
                                safe_executed_decisions += 1
                                if plan.critic_self_healed:
                                    critic_self_heals += 1
                                if plan.transfer_qty > 0:
                                    d_inv = max(0.0, d_inv - plan.transfer_qty)
                                    pipeline.append(
                                        {
                                            "arr_day": day + 2,
                                            "qty": plan.transfer_qty,
                                            "promised_lt": 2,
                                            "actual_lt": 2,
                                            "is_shocked": True,
                                            "is_mitigation_leg": True,
                                        }
                                    )
                                if plan.split_qty > 0:
                                    pipeline.append(
                                        {
                                            "arr_day": day + sku.backup_lead_days,
                                            "qty": plan.split_qty,
                                            "promised_lt": sku.backup_lead_days,
                                            "actual_lt": sku.backup_lead_days,
                                            "is_shocked": True,
                                            "is_mitigation_leg": True,
                                        }
                                    )
                                if plan.expedite:
                                    target_po["arr_day"] = max(day + 1, target_po["arr_day"] - sku.expedite_days_saved)
                                total_action_cost += plan.direct_action_cost_usd
                                day_cost += plan.direct_action_cost_usd

            # 3. Consume daily demand
            dem_t = float(demands[sku.sku][day])
            dem_d = float(donor_demands[sku.sku][day])
            total_demand += dem_t + dem_d

            missed_t = max(0.0, dem_t - t_inv)
            t_inv = max(0.0, t_inv - dem_t)
            missed_d = max(0.0, dem_d - d_inv)
            d_inv = max(0.0, d_inv - dem_d)

            missed_today = missed_t + missed_d
            total_missed += missed_today
            so_cost = missed_today * sku.stockout_cost
            total_stockout_cost += so_cost
            day_cost += so_cost

            for po in pipeline:
                po["stockout_during_po"] = po.get("stockout_during_po", 0.0) + missed_t * sku.stockout_cost

            # 4. Replenishment ROP policy
            on_order_t = sum(p["qty"] for p in pipeline)
            if policy_name == "static_erp":
                eff_rop = sku.reorder_point
            elif policy_name == "tuned_rop_baseline":
                # Tuned static safety stock using 90th-percentile historical mode delay
                eff_rop = sku.base_lead_days * sku.daily_demand + mode_hist_pad.get(sku.mode, 2.0) * sku.daily_demand
            elif policy_name == "tuned_rop_equal_stock":
                # Matched working-capital ROP baseline (+6 extra days of safety stock to equalize average inventory value)
                eff_rop = sku.base_lead_days * sku.daily_demand + (mode_hist_pad.get(sku.mode, 2.0) + 6.0) * sku.daily_demand
            elif policy_name == "point_ml_greedy":
                mean_d = float(np.mean(observed_residuals[-15:])) if observed_residuals else 1.0
                eff_rop = sku.reorder_point + max(0.0, mean_d) * sku.daily_demand
            elif policy_name == "unconstrained_heuristic_agent":
                eff_rop = sku.reorder_point * 1.10
            else:
                margin = max(0.0, aci.current_quantile_margin())
                cusum = detect_supplier_cusum_drift(sku.sku, observed_residuals[-20:])
                drift_pad = 1.5 if cusum.alarm else 0.0
                eff_rop = sku.base_lead_days * sku.daily_demand + (margin + drift_pad) * sku.daily_demand

            if t_inv + on_order_t <= eff_rop:
                delay_sample = float(delay_streams[sku.sku][order_idx % len(delay_streams[sku.sku])])
                order_idx += 1
                actual_lt = max(1, int(round(sku.base_lead_days + delay_sample)))
                raw_q90_place = 1.5
                _, bound_place = aci.predict_bound(raw_q90_place)
                pipeline.append(
                    {
                        "arr_day": day + actual_lt,
                        "qty": sku.order_qty,
                        "promised_lt": sku.base_lead_days,
                        "actual_lt": actual_lt,
                        "is_shocked": False,
                        "is_mitigation_leg": False,
                        "raw_q90_at_place": raw_q90_place,
                        "issued_bound_at_place": bound_place,
                        "stockout_during_po": 0.0,
                    }
                )

            on_order_d = sum(p["qty"] for p in donor_pipeline)
            if d_inv + on_order_d <= sku.daily_demand * 0.45 * sku.base_lead_days * 1.15:
                donor_pipeline.append({"arr_day": day + sku.base_lead_days, "qty": sku.order_qty * 0.5})

            h_cost = (t_inv + d_inv) * sku.unit_cost * holding_rate_daily
            total_holding_cost += h_cost
            total_inv_value_days += (t_inv + d_inv) * sku.unit_cost
            day_cost += h_cost
            quarterly_costs[q_idx] += day_cost

    total_cost = total_stockout_cost + total_holding_cost + total_action_cost
    fill_rate = (total_demand - total_missed) / max(total_demand, 1.0)
    avg_inv_val = total_inv_value_days / max(days, 1)

    return {
        "policy": policy_name,
        "total_cost_usd": round(total_cost, 2),
        "stockout_cost_usd": round(total_stockout_cost, 2),
        "holding_cost_usd": round(total_holding_cost, 2),
        "action_cost_usd": round(total_action_cost, 2),
        "fill_rate": round(fill_rate, 4),
        "avg_working_capital_usd": round(avg_inv_val, 2),
        "disruption_events_seen": disruption_events_seen,
        "safe_executed_decisions": safe_executed_decisions,
        "rejected_or_blocked_proposals": rejected_or_blocked_proposals,
        "no_decision_holds": no_decision_holds,
        "constraint_violations": constraint_violations,
        "violation_denominator": violation_denominator,
        "constraint_violation_rate_pct": round(100.0 * constraint_violations / max(violation_denominator, 1), 2),
        "critic_self_heals": critic_self_heals,
        "quarterly_costs_usd": [round(q, 2) for q in quarterly_costs],
        "bandit_pulls": bandit.pulls if policy_name == "leadlock_learned_bandit" else None,
    }
