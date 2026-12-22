"""365-Day Discrete-Event Supply-Chain Replay & 4-Way Ablation Benchmark.

Driven by REAL empirical shipping-delay distributions from the 180k DataCo Smart Supply Chain
dataset, plus injected real-world shocks (port congestion, supplier decay, messy email-only
delay notices). Compares 4 strategies head-to-head on identical demand & disruption seeds:
    1. Static ERP (s, Q) baseline (ignores supplier emails & volatility)
    2. Point-ML + Greedy Rule (no conformal bounds, no MILP, no Critic)
    3. Unconstrained LLM-Style Agent (heuristic quantities without MILP/MOQ/donor guards)
    4. Leadlock Neuro-Symbolic + Critic + LinUCB RL (full stack)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List

import numpy as np

from .drift import detect_supplier_cusum_drift
from .feedback import LinUCBBandit
from .forecast import OnlineACIState
from .optimizer import MitigationRequest, optimize_with_self_healing_critic, verify_plan_contracts
from .parser import parse_supplier_email_deterministic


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


def run_ablation_replay(
    empirical_delays_by_mode: Dict[str, np.ndarray],
    days: int = 365,
    seed: int = 2026,
) -> Dict[str, Any]:
    """Run identical 365-day supply-chain disruption replay across 4 policies."""
    skus = _default_sku_portfolio()
    rng = np.random.default_rng(seed)

    # Pre-generate identical stochastic demand, delay streams, and email-disruption events
    # so all 4 policies face the EXACT same world.
    demands: Dict[str, np.ndarray] = {}
    donor_demands: Dict[str, np.ndarray] = {}
    delay_streams: Dict[str, np.ndarray] = {}
    shock_events: Dict[str, Dict[int, Dict[str, Any]]] = {s.sku: {} for s in skus}

    for sku in skus:
        t = np.arange(days, dtype=np.float64)
        seasonality = 1.0 + 0.18 * np.sin(2.0 * np.pi * t / 180.0)
        d = np.maximum(0.0, rng.normal(sku.daily_demand * seasonality, sku.daily_demand * 0.22))
        dd = np.maximum(0.0, rng.normal(sku.daily_demand * 0.45 * seasonality, sku.daily_demand * 0.12))
        demands[sku.sku] = d
        donor_demands[sku.sku] = dd

        pool = empirical_delays_by_mode.get(sku.mode)
        if pool is None or len(pool) == 0:
            pool = np.array([0.0, 1.0, 2.0, 3.0])
        sampled = rng.choice(pool, size=120, replace=True).astype(np.float64)
        # Inject real-world Q2/Q3 port congestion shock (+4.0 days on orders 25..55)
        sampled[25:55] += 4.0
        delay_streams[sku.sku] = sampled

        # Inject 6 messy supplier delay emails spread across the year
        for event_day in (35, 90, 145, 200, 255, 310):
            slip = int(rng.integers(7, 15))
            shock_events[sku.sku][event_day] = {
                "slip_days": slip,
                "email_text": (
                    f"Hi team, quick update on PO-{sku.sku}-{event_day}: port congestion at berth, "
                    f"delivery delayed {slip} days. Will keep you posted."
                ),
            }

    results = {}
    for policy_name in ("static_erp", "point_ml_greedy", "unconstrained_llm_agent", "leadlock_neuro_symbolic"):
        results[policy_name] = _simulate_policy(
            policy_name=policy_name,
            skus=skus,
            demands=demands,
            donor_demands=donor_demands,
            delay_streams=delay_streams,
            shock_events=shock_events,
            days=days,
        )

    base_cost = results["static_erp"]["total_cost_usd"]
    ll_cost = results["leadlock_neuro_symbolic"]["total_cost_usd"]
    results["summary_delta"] = {
        "cost_reduction_vs_static_erp_pct": round(100.0 * (base_cost - ll_cost) / max(base_cost, 1.0), 2),
        "cost_savings_usd_annual": round(base_cost - ll_cost, 2),
        "fill_rate_gain_pct_pts": round(
            100.0 * (results["leadlock_neuro_symbolic"]["fill_rate"] - results["static_erp"]["fill_rate"]), 2
        ),
        "llm_violation_rate_pct": results["unconstrained_llm_agent"]["constraint_violation_rate_pct"],
        "leadlock_violation_rate_pct": results["leadlock_neuro_symbolic"]["constraint_violation_rate_pct"],
        "critic_self_heals": results["leadlock_neuro_symbolic"]["critic_self_heals"],
        "rl_q1_vs_q4_cost_drop_pct": results["leadlock_neuro_symbolic"]["q1_vs_q4_cost_drop_pct"],
    }
    return results


def _simulate_policy(
    policy_name: str,
    skus: List[SimSKU],
    demands: Dict[str, np.ndarray],
    donor_demands: Dict[str, np.ndarray],
    delay_streams: Dict[str, np.ndarray],
    shock_events: Dict[str, Dict[int, Dict[str, Any]]],
    days: int,
) -> Dict[str, Any]:
    holding_rate_daily = 0.24 / 365.0
    total_demand = 0.0
    total_missed = 0.0
    total_stockout_cost = 0.0
    total_holding_cost = 0.0
    total_action_cost = 0.0
    total_inv_value_days = 0.0
    total_decisions = 0
    constraint_violations = 0
    critic_self_heals = 0
    quarterly_costs = [0.0, 0.0, 0.0, 0.0]

    bandit = LinUCBBandit(alpha_ucb=0.35)

    for sku in skus:
        t_inv = sku.reorder_point * 1.35
        d_inv = sku.reorder_point * 0.90
        # Open POs: list of dicts {arr_day, qty, promised_lt, actual_lt, is_shocked, email_handled, arm_idx, ctx}
        pipeline: List[Dict[str, Any]] = []
        donor_pipeline: List[Dict[str, Any]] = []
        order_idx = 0
        aci = OnlineACIState(target_alpha=0.10, gamma=0.06, window_size=40)
        aci.seed_residuals(np.array([0.0, 0.5, 1.0, 1.5, 2.0]))
        observed_residuals: List[float] = []

        for day in range(days):
            q_idx = min(3, day // 91)
            day_cost = 0.0

            # 1. Receive arriving target POs & close RL/ACI loop
            still_open = []
            for po in pipeline:
                if po["arr_day"] <= day:
                    t_inv += po["qty"]
                    actual_delay = po["actual_lt"] - po["promised_lt"]
                    observed_residuals.append(actual_delay)
                    if policy_name == "leadlock_neuro_symbolic":
                        aci.update(actual_delay=actual_delay, base_upper_pred=1.5)
                        if po.get("arm_idx") is not None and po.get("ctx") is not None:
                            # Reward inversely proportional to stockouts suffered while this PO was open
                            reward = max(-1.0, min(1.0, 1.0 - po.get("stockout_during_po", 0.0) / 1500.0))
                            bandit.update(po["arm_idx"], po["ctx"], reward=reward)
                else:
                    still_open.append(po)
            pipeline = still_open

            # Receive donor replenishment
            d_open = []
            for po in donor_pipeline:
                if po["arr_day"] <= day:
                    d_inv += po["qty"]
                else:
                    d_open.append(po)
            donor_pipeline = d_open

            # 2. Check if a messy supplier delay email arrives today
            ev = shock_events[sku.sku].get(day)
            if ev and pipeline:
                target_po = pipeline[0]
                if not target_po["is_shocked"]:
                    slip = ev["slip_days"]
                    target_po["arr_day"] += slip
                    target_po["actual_lt"] += slip
                    target_po["is_shocked"] = True

                    # Static ERP ignores unstructured emails!
                    if policy_name in ("unconstrained_llm_agent", "leadlock_neuro_symbolic"):
                        parsed = parse_supplier_email_deterministic(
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
                        total_decisions += 1

                        if policy_name == "unconstrained_llm_agent":
                            # Heuristic unconstrained LLM agent: guesses exact shortfall without MOQ/donor reserve!
                            shortfall = max(0, int(round(eta_left * sku.daily_demand - t_inv)))
                            # Naively drains donor WH (ignoring donor reserve) & orders exact remainder (ignoring MOQ!)
                            tr_qty = min(int(d_inv), shortfall // 2)
                            sp_qty = max(0, shortfall - tr_qty)
                            exp = False
                            viols = verify_plan_contracts(m_req, tr_qty, sp_qty, exp)
                            if viols:
                                constraint_violations += 1
                            # Apply what it attempted (clamped only by physical stock)
                            act_tr = min(int(d_inv), tr_qty)
                            d_inv -= act_tr
                            if act_tr > 0:
                                pipeline.append({"arr_day": day + 2, "qty": act_tr, "promised_lt": 2, "actual_lt": 2, "is_shocked": True})
                                c = 45.0 + 0.8 * act_tr
                                total_action_cost += c
                                day_cost += c
                            # MOQ-violating split PO gets rejected by supplier in reality -> only succeeds if >= MOQ!
                            if sp_qty >= sku.backup_moq:
                                pipeline.append({
                                    "arr_day": day + sku.backup_lead_days, "qty": sp_qty,
                                    "promised_lt": sku.backup_lead_days, "actual_lt": sku.backup_lead_days, "is_shocked": True,
                                })
                                c = sp_qty * sku.backup_cost_delta
                                total_action_cost += c
                                day_cost += c
                        else:
                            # Leadlock Neuro-Symbolic + Rust Critic + LinUCB Bandit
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
                            plan = optimize_with_self_healing_critic(m_req, n_rollouts=600)
                            if plan.constraint_violations:
                                constraint_violations += 1
                            if plan.critic_self_healed:
                                critic_self_heals += 1
                            target_po["arm_idx"] = arm.index
                            target_po["ctx"] = ctx

                            if plan.transfer_qty > 0:
                                d_inv = max(0.0, d_inv - plan.transfer_qty)
                                pipeline.append({"arr_day": day + 2, "qty": plan.transfer_qty, "promised_lt": 2, "actual_lt": 2, "is_shocked": True})
                            if plan.split_qty > 0:
                                pipeline.append({
                                    "arr_day": day + sku.backup_lead_days, "qty": plan.split_qty,
                                    "promised_lt": sku.backup_lead_days, "actual_lt": sku.backup_lead_days, "is_shocked": True,
                                })
                            if plan.expedite:
                                target_po["arr_day"] = max(day + 1, target_po["arr_day"] - sku.expedite_days_saved)
                            total_action_cost += plan.direct_action_cost_usd
                            day_cost += plan.direct_action_cost_usd

            # 3. Consume daily demand at Target WH & Donor WH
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

            # 4. Replenishment trigger (ROP)
            on_order_t = sum(p["qty"] for p in pipeline)
            if policy_name == "static_erp":
                eff_rop = sku.reorder_point
            elif policy_name == "point_ml_greedy":
                mean_d = float(np.mean(observed_residuals[-15:])) if observed_residuals else 1.0
                eff_rop = sku.reorder_point + max(0.0, mean_d) * sku.daily_demand
            elif policy_name == "unconstrained_llm_agent":
                eff_rop = sku.reorder_point * 1.10
            else:
                # Leadlock dynamic conformal ROP + CUSUM early buffer
                margin = max(0.0, aci.current_quantile_margin())
                cusum = detect_supplier_cusum_drift(sku.sku, observed_residuals[-20:])
                drift_pad = 1.5 if cusum.alarm else 0.0
                eff_rop = sku.base_lead_days * sku.daily_demand + (margin + drift_pad) * sku.daily_demand

            if t_inv + on_order_t <= eff_rop:
                delay_sample = float(delay_streams[sku.sku][order_idx % len(delay_streams[sku.sku])])
                order_idx += 1
                actual_lt = max(1, int(round(sku.base_lead_days + delay_sample)))
                pipeline.append({
                    "arr_day": day + actual_lt,
                    "qty": sku.order_qty,
                    "promised_lt": sku.base_lead_days,
                    "actual_lt": actual_lt,
                    "is_shocked": False,
                    "stockout_during_po": 0.0,
                })

            # Donor WH standard replenishment
            on_order_d = sum(p["qty"] for p in donor_pipeline)
            if d_inv + on_order_d <= sku.daily_demand * 0.45 * sku.base_lead_days * 1.15:
                donor_pipeline.append({"arr_day": day + sku.base_lead_days, "qty": sku.order_qty * 0.5})

            # 5. Holding cost & working capital
            h_cost = (t_inv + d_inv) * sku.unit_cost * holding_rate_daily
            total_holding_cost += h_cost
            total_inv_value_days += (t_inv + d_inv) * sku.unit_cost
            day_cost += h_cost
            quarterly_costs[q_idx] += day_cost

    total_cost = total_stockout_cost + total_holding_cost + total_action_cost
    fill_rate = (total_demand - total_missed) / max(total_demand, 1.0)
    avg_inv_val = total_inv_value_days / max(days, 1)
    q1_to_q4_drop = (
        round(100.0 * (quarterly_costs[0] - quarterly_costs[3]) / max(quarterly_costs[0], 1.0), 2)
        if quarterly_costs[0] > 0 else 0.0
    )

    return {
        "policy": policy_name,
        "total_cost_usd": round(total_cost, 2),
        "stockout_cost_usd": round(total_stockout_cost, 2),
        "holding_cost_usd": round(total_holding_cost, 2),
        "action_cost_usd": round(total_action_cost, 2),
        "fill_rate": round(fill_rate, 4),
        "avg_working_capital_usd": round(avg_inv_val, 2),
        "decisions_evaluated": total_decisions,
        "constraint_violations": constraint_violations,
        "constraint_violation_rate_pct": round(100.0 * constraint_violations / max(total_decisions, 1), 2),
        "critic_self_heals": critic_self_heals,
        "quarterly_costs_usd": [round(q, 2) for q in quarterly_costs],
        "q1_vs_q4_cost_drop_pct": q1_to_q4_drop,
        "bandit_pulls": bandit.pulls if policy_name == "leadlock_neuro_symbolic" else None,
    }
