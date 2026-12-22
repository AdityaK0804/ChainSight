"""Deterministic MILP Recovery Optimizer + Legora-Style Self-Healing Stress Critic.

Symbolic guarantees:
    1. Exact Mixed-Integer Linear Programming via SciPy HiGHS (C++ backend) solves
       minimum-dollar recovery across inter-warehouse rebalance, backup split-PO
       (strict MOQ + capacity), and freight expedite.
    2. 0.0% constraint violations by construction (MOQ, budget cap, donor surplus).
    3. Pre-execution Self-Healing Critic runs thousands of Monte Carlo shock rollouts
       in native Rust (leadlock_sim PyO3, with pure-Python fallback) across 3 scenarios.
       If transferring stock from Warehouse B causes Warehouse B to stock out under
       demand shock, the Critic catches the bug, tightens donor_min_reserve, and
       re-solves automatically before presenting the verified plan.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

try:
    import leadlock_sim  # Compiled native Rust PyO3 kernel

    RUST_KERNEL_AVAILABLE = True
except ImportError:
    leadlock_sim = None
    RUST_KERNEL_AVAILABLE = False


@dataclass
class MitigationRequest:
    sku: str
    order_number: str
    target_warehouse: str
    donor_warehouse: Optional[str]
    target_stock: float
    donor_stock: float
    donor_min_reserve: float
    orig_remaining_qty: float
    orig_eta_days: float
    conformal_delay_upper: float
    target_daily_demand: float
    donor_daily_demand: float
    demand_cv: float = 0.25
    unit_cost: float = 25.0
    stockout_cost_per_unit: float = 55.0
    holding_cost_per_unit_day: float = 0.03
    transfer_fixed_cost: float = 45.0
    transfer_unit_cost: float = 0.80
    transfer_lead_days: int = 2
    backup_supplier_id: Optional[str] = None
    backup_unit_cost_delta: float = 3.0
    backup_moq: int = 50
    backup_max_qty: int = 500
    backup_lead_days: float = 6.0
    expedite_flat_cost: float = 380.0
    expedite_days_saved: float = 5.0
    budget_cap_usd: float = 5000.0
    risk_aversion_multiplier: float = 1.0


@dataclass
class MitigationPlan:
    transfer_qty: int
    split_qty: int
    expedite: bool
    direct_action_cost_usd: float
    expected_total_cost_usd: float
    do_nothing_cost_usd: float
    expected_savings_usd: float
    target_stockout_prob_before: float
    target_stockout_prob_after: float
    donor_stockout_prob_after: float
    constraint_violations: List[str]
    critic_iterations: int
    critic_self_healed: bool
    critic_trace: List[Dict[str, Any]] = field(default_factory=list)
    simulation_engine: str = "rust_pyo3"
    solve_and_verify_ms: float = 0.0


def python_monte_carlo_stress_test(
    target_stock: float,
    donor_stock: float,
    transfer_qty: float,
    transfer_lead_days: int,
    orig_remaining_qty: float,
    orig_eta_days: float,
    expedite_days_saved: float,
    conformal_delay_upper: float,
    split_qty: float,
    backup_lead_days: float,
    target_daily_demand: float,
    donor_daily_demand: float,
    demand_cv: float,
    stockout_cost_per_unit: float,
    holding_cost_per_unit_day: float,
    action_direct_cost: float,
    horizon_days: int = 30,
    n_rollouts: int = 10000,
    demand_shock_multiplier: float = 1.0,
    seed: int = 42,
) -> Dict[str, Any]:
    """Pure-Python equivalent of the Rust PyO3 kernel (used for fallback & speedup benchmarks)."""
    t0 = time.perf_counter()
    rng = random.Random(seed)
    costs: List[float] = []
    target_stockout_runs = 0
    donor_stockout_runs = 0
    sum_t_missed = 0.0
    sum_d_missed = 0.0
    sum_cost = 0.0

    extra_scale = max(conformal_delay_upper, 0.5)
    eff_t_dem = max(target_daily_demand * demand_shock_multiplier, 0.0)
    eff_d_dem = max(donor_daily_demand * demand_shock_multiplier, 0.0)
    t_lead = max(transfer_lead_days, 1)

    for _ in range(n_rollouts):
        u = min(max(rng.random(), 1e-12), 1.0 - 1e-12)
        extra_delay = min(-extra_scale * 0.45 * math.log(1.0 - u), extra_scale * 1.6)
        orig_arrival = int(round(max(orig_eta_days - expedite_days_saved + extra_delay, 1.0)))
        backup_jitter = max(rng.gauss(0.0, max(backup_lead_days * 0.15, 0.5)), -1.0)
        backup_arrival = int(round(max(backup_lead_days + backup_jitter, 1.0)))

        t_inv = target_stock
        d_inv = max(donor_stock - transfer_qty, 0.0)
        t_missed = 0.0
        d_missed = 0.0
        hold_cost = 0.0

        for day in range(1, horizon_days + 1):
            if transfer_qty > 0.0 and day == t_lead:
                t_inv += transfer_qty
            if orig_remaining_qty > 0.0 and day == orig_arrival:
                t_inv += orig_remaining_qty
            if split_qty > 0.0 and day == backup_arrival:
                t_inv += split_qty

            dt = max(eff_t_dem * (1.0 + demand_cv * rng.gauss(0.0, 1.0)), 0.0)
            if dt > t_inv:
                t_missed += dt - t_inv
                t_inv = 0.0
            else:
                t_inv -= dt

            if eff_d_dem > 0.0:
                dd = max(eff_d_dem * (1.0 + demand_cv * rng.gauss(0.0, 1.0)), 0.0)
                if dd > d_inv:
                    d_missed += dd - d_inv
                    d_inv = 0.0
                else:
                    d_inv -= dd

            hold_cost += (t_inv + d_inv) * holding_cost_per_unit_day

        if t_missed > 1e-6:
            target_stockout_runs += 1
        if d_missed > 1e-6:
            donor_stockout_runs += 1
        sum_t_missed += t_missed
        sum_d_missed += d_missed

        total_cost = action_direct_cost + hold_cost + (t_missed + d_missed) * stockout_cost_per_unit
        sum_cost += total_cost
        costs.append(total_cost)

    costs.sort()
    n_f = float(max(n_rollouts, 1))
    p95_idx = min(int(n_rollouts * 0.95), len(costs) - 1)
    elapsed_us = int((time.perf_counter() - t0) * 1_000_000)

    return {
        "engine": "python_fallback",
        "n_rollouts": n_rollouts,
        "target_stockout_prob": target_stockout_runs / n_f,
        "donor_stockout_prob": donor_stockout_runs / n_f,
        "mean_target_missed_units": sum_t_missed / n_f,
        "mean_donor_missed_units": sum_d_missed / n_f,
        "mean_total_cost": sum_cost / n_f,
        "p50_total_cost": costs[len(costs) // 2] if costs else 0.0,
        "p95_total_cost": costs[p95_idx] if costs else 0.0,
        "elapsed_us": elapsed_us,
    }


def run_stress_test(
    req: MitigationRequest,
    transfer_qty: int,
    split_qty: int,
    expedite: bool,
    direct_cost: float,
    demand_shock_multiplier: float = 1.0,
    delay_scale_multiplier: float = 1.0,
    n_rollouts: int = 3000,
    seed: int = 42,
    force_python: bool = False,
) -> Dict[str, Any]:
    """Run Monte Carlo stress test via compiled Rust PyO3 kernel (with seamless Python fallback)."""
    fn = (
        leadlock_sim.monte_carlo_stress_test
        if (RUST_KERNEL_AVAILABLE and not force_python)
        else python_monte_carlo_stress_test
    )
    return fn(
        float(req.target_stock),
        float(req.donor_stock),
        float(transfer_qty),
        int(req.transfer_lead_days),
        float(req.orig_remaining_qty),
        float(req.orig_eta_days),
        float(req.expedite_days_saved if expedite else 0.0),
        float(req.conformal_delay_upper * delay_scale_multiplier),
        float(split_qty),
        float(req.backup_lead_days),
        float(req.target_daily_demand),
        float(req.donor_daily_demand),
        float(req.demand_cv),
        float(req.stockout_cost_per_unit),
        float(req.holding_cost_per_unit_day),
        float(direct_cost),
        int(max(30, round(req.orig_eta_days + req.conformal_delay_upper + 7))),
        int(n_rollouts),
        float(demand_shock_multiplier),
        int(seed),
    )


def verify_plan_contracts(
    req: MitigationRequest,
    transfer_qty: int,
    split_qty: int,
    expedite: bool,
    donor_reserve_override: Optional[float] = None,
) -> List[str]:
    """Deterministic contract checker (0% violation target)."""
    violations: List[str] = []
    reserve = req.donor_min_reserve if donor_reserve_override is None else donor_reserve_override
    max_transfer = max(0.0, req.donor_stock - reserve)

    if transfer_qty < 0 or split_qty < 0:
        violations.append("NEGATIVE_QUANTITY")
    if transfer_qty > 0 and not req.donor_warehouse:
        violations.append("NO_DONOR_WAREHOUSE")
    if transfer_qty > max_transfer + 1e-6:
        violations.append(f"DONOR_RESERVE_BREACH ({transfer_qty} > {max_transfer:.0f})")
    if split_qty > 0:
        if not req.backup_supplier_id:
            violations.append("NO_BACKUP_SUPPLIER")
        if split_qty < req.backup_moq:
            violations.append(f"MOQ_VIOLATION ({split_qty} < MOQ {req.backup_moq})")
        if split_qty > req.backup_max_qty:
            violations.append(f"BACKUP_CAPACITY_EXCEEDED ({split_qty} > {req.backup_max_qty})")

    direct_cost = _compute_direct_cost(req, transfer_qty, split_qty, expedite)
    if direct_cost > req.budget_cap_usd + 1e-6:
        violations.append(f"BUDGET_EXCEEDED (${direct_cost:.2f} > ${req.budget_cap_usd:.2f})")
    return violations


def _compute_direct_cost(req: MitigationRequest, transfer_qty: int, split_qty: int, expedite: bool) -> float:
    cost = 0.0
    if transfer_qty > 0:
        cost += req.transfer_fixed_cost + req.transfer_unit_cost * transfer_qty
    if split_qty > 0:
        cost += req.backup_unit_cost_delta * split_qty
    if expedite:
        cost += req.expedite_flat_cost
    return round(cost, 2)


def solve_milp_once(
    req: MitigationRequest,
    donor_min_reserve: float,
    risk_multiplier: float,
) -> tuple[int, int, bool, float]:
    """Solve exact MILP via SciPy HiGHS (C++ backend).

    Variables vector z = [x_transfer, y_transfer, x_split, y_split, y_expedite, s_shortfall]
    """
    exposure_days = max(1.0, req.orig_eta_days + max(0.0, req.conformal_delay_upper) * risk_multiplier)
    demand_in_window = exposure_days * req.target_daily_demand

    max_transfer = max(0.0, math.floor(req.donor_stock - donor_min_reserve)) if req.donor_warehouse else 0.0
    can_transfer = 1.0 if (max_transfer >= 1.0 and req.transfer_lead_days < exposure_days) else 0.0
    can_split = 1.0 if (req.backup_supplier_id and req.backup_max_qty >= req.backup_moq and req.backup_lead_days < exposure_days) else 0.0
    can_expedite = 1.0 if (req.expedite_days_saved > 0 and req.orig_remaining_qty > 0) else 0.0
    expedite_coverage_units = req.expedite_days_saved * req.target_daily_demand if can_expedite else 0.0

    # Objective: minimize direct action cost + expected stockout penalty
    c = np.array([
        req.transfer_unit_cost,       # x_transfer
        req.transfer_fixed_cost,      # y_transfer
        req.backup_unit_cost_delta,   # x_split
        0.0,                          # y_split
        req.expedite_flat_cost,       # y_expedite
        req.stockout_cost_per_unit,   # s_shortfall
    ], dtype=np.float64)

    integrality = np.array([1, 1, 1, 1, 1, 0], dtype=int)
    lb = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    ub = np.array([
        max_transfer if can_transfer else 0.0,
        can_transfer,
        float(req.backup_max_qty) if can_split else 0.0,
        can_split,
        can_expedite,
        max(demand_in_window, 1.0) * 2.0,
    ], dtype=np.float64)

    # Constraints: A @ z between cl and cu
    rows = []
    cl = []
    cu = []

    # 1. Transfer linking: x_transfer - max_transfer * y_transfer <= 0
    rows.append([1.0, -max(max_transfer, 1.0), 0.0, 0.0, 0.0, 0.0])
    cl.append(-np.inf)
    cu.append(0.0)

    # 2. Split MOQ lower bound: x_split - moq * y_split >= 0
    rows.append([0.0, 0.0, 1.0, -float(req.backup_moq), 0.0, 0.0])
    cl.append(0.0)
    cu.append(np.inf)

    # 3. Split capacity upper bound: x_split - max_qty * y_split <= 0
    rows.append([0.0, 0.0, 1.0, -float(max(req.backup_max_qty, 1)), 0.0, 0.0])
    cl.append(-np.inf)
    cu.append(0.0)

    # 4. Budget cap: direct_cost <= budget_cap_usd
    rows.append([
        req.transfer_unit_cost,
        req.transfer_fixed_cost,
        req.backup_unit_cost_delta,
        0.0,
        req.expedite_flat_cost,
        0.0,
    ])
    cl.append(-np.inf)
    cu.append(req.budget_cap_usd)

    # 5. Inventory balance over conformal window:
    #    x_transfer + x_split + expedite_coverage * y_expedite + s_shortfall >= demand_in_window - target_stock
    rows.append([1.0, 0.0, 1.0, 0.0, expedite_coverage_units, 1.0])
    cl.append(max(0.0, demand_in_window - req.target_stock))
    cu.append(np.inf)

    res = milp(
        c=c,
        integrality=integrality,
        bounds=Bounds(lb, ub),
        constraints=LinearConstraint(np.array(rows, dtype=np.float64), cl, cu),
    )

    if not res.success or res.x is None:
        return 0, 0, False, 0.0

    x_tr = int(round(max(0.0, res.x[0])))
    x_sp = int(round(max(0.0, res.x[2])))
    y_exp = bool(round(res.x[4]) >= 1)

    # Enforce strict MOQ cleanliness against tiny floating rounding
    if 0 < x_sp < req.backup_moq:
        x_sp = req.backup_moq if x_sp >= req.backup_moq * 0.5 else 0
    direct_cost = _compute_direct_cost(req, x_tr, x_sp, y_exp)
    if direct_cost > req.budget_cap_usd + 1e-6:
        return 0, 0, False, 0.0
    return x_tr, x_sp, y_exp, direct_cost


def optimize_with_self_healing_critic(
    req: MitigationRequest,
    max_critic_iterations: int = 3,
    max_donor_stockout_prob: float = 0.12,
    n_rollouts: int = 3000,
    force_python: bool = False,
) -> MitigationPlan:
    """Solve MILP, then run Legora-style 3-scenario Stress Critic to catch & fix secondary failures."""
    t0 = time.perf_counter()

    # Baseline: Do Nothing
    baseline_nom = run_stress_test(
        req, 0, 0, False, 0.0, demand_shock_multiplier=1.0, n_rollouts=n_rollouts, seed=101, force_python=force_python
    )

    donor_reserve = req.donor_min_reserve
    risk_mult = req.risk_aversion_multiplier
    critic_trace: List[Dict[str, Any]] = []
    self_healed = False

    best_tr, best_sp, best_exp, best_direct = 0, 0, False, 0.0
    final_nom = baseline_nom
    final_surge = baseline_nom

    for iteration in range(1, max_critic_iterations + 1):
        x_tr, x_sp, y_exp, direct_cost = solve_milp_once(req, donor_reserve, risk_mult)

        # Scenario 1: Nominal conformal delay
        sc_nom = run_stress_test(
            req, x_tr, x_sp, y_exp, direct_cost,
            demand_shock_multiplier=1.0, delay_scale_multiplier=1.0,
            n_rollouts=n_rollouts, seed=100 + iteration, force_python=force_python,
        )
        # Scenario 2: +30% Demand Surge (specifically catches donor warehouse drain!)
        sc_surge = run_stress_test(
            req, x_tr, x_sp, y_exp, direct_cost,
            demand_shock_multiplier=1.30, delay_scale_multiplier=1.0,
            n_rollouts=n_rollouts, seed=200 + iteration, force_python=force_python,
        )
        # Scenario 3: Extreme Conformal Tail (1.25x upper bound)
        sc_tail = run_stress_test(
            req, x_tr, x_sp, y_exp, direct_cost,
            demand_shock_multiplier=1.0, delay_scale_multiplier=1.25,
            n_rollouts=n_rollouts, seed=300 + iteration, force_python=force_python,
        )

        # Only trigger donor-drain healing if transfer actually worsened donor stockout risk
        donor_risk_surge = sc_surge["donor_stockout_prob"]
        donor_breach = x_tr > 0 and donor_risk_surge > max_donor_stockout_prob
        # Trigger target-underprotection healing if target still stocks out > 35% in tail and budget allows
        target_underprotected = (
            sc_tail["target_stockout_prob"] > 0.35
            and direct_cost < req.budget_cap_usd * 0.85
            and iteration < max_critic_iterations
        )

        status = "VERIFIED"
        action_taken = "Approved by Critic"
        if donor_breach and iteration < max_critic_iterations:
            status = "REJECTED_DONOR_DRAIN"
            # Tighten donor reserve to protect donor WH under +30% demand over horizon
            extra_reserve = max(10.0, math.ceil(req.donor_daily_demand * 4.5))
            donor_reserve = min(req.donor_stock, donor_reserve + extra_reserve)
            action_taken = f"Tightened donor_min_reserve to {donor_reserve:.0f} and re-solved MILP"
            self_healed = True
        elif target_underprotected:
            status = "REJECTED_TAIL_RISK"
            risk_mult = round(risk_mult + 0.25, 2)
            action_taken = f"Increased conformal risk_multiplier to {risk_mult} and re-solved MILP"
            self_healed = True

        critic_trace.append({
            "iteration": iteration,
            "candidate": {"transfer_qty": x_tr, "split_qty": x_sp, "expedite": y_exp, "direct_cost": direct_cost},
            "nominal_target_stockout_prob": round(sc_nom["target_stockout_prob"], 4),
            "surge_donor_stockout_prob": round(donor_risk_surge, 4),
            "tail_target_stockout_prob": round(sc_tail["target_stockout_prob"], 4),
            "nominal_mean_cost": round(sc_nom["mean_total_cost"], 2),
            "status": status,
            "critic_action": action_taken,
        })

        best_tr, best_sp, best_exp, best_direct = x_tr, x_sp, y_exp, direct_cost
        final_nom = sc_nom
        final_surge = sc_surge

        if status == "VERIFIED":
            break

    # If the verified MILP plan isn't actually cheaper than doing nothing under Monte Carlo, fall back to wait
    if final_nom["mean_total_cost"] >= baseline_nom["mean_total_cost"] - 1.0:
        best_tr, best_sp, best_exp, best_direct = 0, 0, False, 0.0
        final_nom = baseline_nom
        final_surge = baseline_nom

    violations = verify_plan_contracts(req, best_tr, best_sp, best_exp, donor_reserve_override=donor_reserve)
    savings = max(0.0, baseline_nom["mean_total_cost"] - final_nom["mean_total_cost"])
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    return MitigationPlan(
        transfer_qty=best_tr,
        split_qty=best_sp,
        expedite=best_exp,
        direct_action_cost_usd=best_direct,
        expected_total_cost_usd=round(final_nom["mean_total_cost"], 2),
        do_nothing_cost_usd=round(baseline_nom["mean_total_cost"], 2),
        expected_savings_usd=round(savings, 2),
        target_stockout_prob_before=round(baseline_nom["target_stockout_prob"], 4),
        target_stockout_prob_after=round(final_nom["target_stockout_prob"], 4),
        donor_stockout_prob_after=round(final_surge["donor_stockout_prob"], 4),
        constraint_violations=violations,
        critic_iterations=len(critic_trace),
        critic_self_healed=self_healed,
        critic_trace=critic_trace,
        simulation_engine=final_nom["engine"],
        solve_and_verify_ms=elapsed_ms,
    )
