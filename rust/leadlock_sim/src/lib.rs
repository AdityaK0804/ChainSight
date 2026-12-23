use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::time::Instant;

/// Fast, deterministic SplitMix64 PRNG so every benchmark run is 100% reproducible.
#[derive(Clone)]
struct Rng {
    state: u64,
}

impl Rng {
    #[inline]
    fn new(seed: u64) -> Self {
        Self {
            state: seed.wrapping_add(0x9E37_79B9_7F4A_7C15),
        }
    }

    #[inline]
    fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    #[inline]
    fn next_f64(&mut self) -> f64 {
        // Uniform in (0, 1)
        let u = (self.next_u64() >> 11) as f64 * (1.0 / ((1u64 << 53) as f64));
        if u <= 1e-12 {
            1e-12
        } else if u >= 1.0 - 1e-12 {
            1.0 - 1e-12
        } else {
            u
        }
    }

    #[inline]
    fn normal(&mut self) -> f64 {
        let u1 = self.next_f64();
        let u2 = self.next_f64();
        (-2.0 * u1.ln()).sqrt() * (2.0 * std::f64::consts::PI * u2).cos()
    }
}

/// Run N stochastic day-by-day Monte Carlo rollouts to stress-test a candidate
/// recovery plan across both the Target Warehouse and Donor Warehouse.
///
/// Catches secondary failures (e.g., draining a donor warehouse into a stockout)
/// in < 5ms for 10,000 rollouts so the Self-Healing Critic can tighten constraints
/// and re-solve before a human ever sees the proposal.
#[pyfunction]
#[pyo3(signature = (
    target_stock,
    donor_stock,
    transfer_qty,
    transfer_lead_days,
    orig_remaining_qty,
    orig_eta_days,
    expedite_days_saved,
    conformal_delay_upper,
    split_qty,
    backup_lead_days,
    target_daily_demand,
    donor_daily_demand,
    demand_cv,
    stockout_cost_per_unit,
    holding_cost_per_unit_day,
    action_direct_cost,
    horizon_days = 30,
    n_rollouts = 10000,
    demand_shock_multiplier = 1.0,
    seed = 42
))]
#[allow(clippy::too_many_arguments)]
fn monte_carlo_stress_test<'py>(
    py: Python<'py>,
    target_stock: f64,
    donor_stock: f64,
    transfer_qty: f64,
    transfer_lead_days: usize,
    orig_remaining_qty: f64,
    orig_eta_days: f64,
    expedite_days_saved: f64,
    conformal_delay_upper: f64,
    split_qty: f64,
    backup_lead_days: f64,
    target_daily_demand: f64,
    donor_daily_demand: f64,
    demand_cv: f64,
    stockout_cost_per_unit: f64,
    holding_cost_per_unit_day: f64,
    action_direct_cost: f64,
    horizon_days: usize,
    n_rollouts: usize,
    demand_shock_multiplier: f64,
    seed: u64,
) -> PyResult<Bound<'py, PyDict>> {
    let (
        target_stockout_runs,
        donor_stockout_runs,
        sum_target_missed,
        sum_donor_missed,
        sum_cost,
        p50_cost,
        p95_cost,
        elapsed_us,
    ) = py.allow_threads(|| {
        let t0 = Instant::now();
        let mut rng = Rng::new(seed);
        let mut costs: Vec<f64> = Vec::with_capacity(n_rollouts);

        let mut target_stockout_runs: usize = 0;
        let mut donor_stockout_runs: usize = 0;
        let mut sum_target_missed: f64 = 0.0;
        let mut sum_donor_missed: f64 = 0.0;
        let mut sum_cost: f64 = 0.0;

        let extra_delay_scale = conformal_delay_upper.max(0.5);
        let eff_target_demand = (target_daily_demand * demand_shock_multiplier).max(0.0);
        let eff_donor_demand = (donor_daily_demand * demand_shock_multiplier).max(0.0);

        for _ in 0..n_rollouts {
            let shock_u = rng.next_f64();
            let extra_delay = -extra_delay_scale * 0.45 * (1.0 - shock_u).ln();
            let clipped_delay = extra_delay.min(extra_delay_scale * 1.6);

            let orig_arrival = ((orig_eta_days - expedite_days_saved + clipped_delay).max(1.0)).round() as usize;
            let backup_jitter = (rng.normal() * (backup_lead_days * 0.15).max(0.5)).max(-1.0);
            let backup_arrival = ((backup_lead_days + backup_jitter).max(1.0)).round() as usize;

            let mut t_inv = target_stock;
            let mut d_inv = (donor_stock - transfer_qty).max(0.0);

            let mut t_missed = 0.0;
            let mut d_missed = 0.0;
            let mut hold_cost = 0.0;

            for day in 1..=horizon_days {
                if transfer_qty > 0.0 && day == transfer_lead_days.max(1) {
                    t_inv += transfer_qty;
                }
                if orig_remaining_qty > 0.0 && day == orig_arrival {
                    t_inv += orig_remaining_qty;
                }
                if split_qty > 0.0 && day == backup_arrival {
                    t_inv += split_qty;
                }

                let d_t = (eff_target_demand * (1.0 + demand_cv * rng.normal())).max(0.0);
                if d_t > t_inv {
                    t_missed += d_t - t_inv;
                    t_inv = 0.0;
                } else {
                    t_inv -= d_t;
                }

                if eff_donor_demand > 0.0 {
                    let d_d = (eff_donor_demand * (1.0 + demand_cv * rng.normal())).max(0.0);
                    if d_d > d_inv {
                        d_missed += d_d - d_inv;
                        d_inv = 0.0;
                    } else {
                        d_inv -= d_d;
                    }
                }

                hold_cost += (t_inv + d_inv) * holding_cost_per_unit_day;
            }

            if t_missed > 1e-6 {
                target_stockout_runs += 1;
            }
            if d_missed > 1e-6 {
                donor_stockout_runs += 1;
            }
            sum_target_missed += t_missed;
            sum_donor_missed += d_missed;

            let total_cost = action_direct_cost + hold_cost + (t_missed + d_missed) * stockout_cost_per_unit;
            sum_cost += total_cost;
            costs.push(total_cost);
        }

        costs.sort_by(|a, b| a.total_cmp(b));
        let p95_idx = (((n_rollouts as f64) * 0.95) as usize).min(costs.len().saturating_sub(1));
        let p50_idx = costs.len() / 2;
        let elapsed_us = t0.elapsed().as_micros() as u64;
        (
            target_stockout_runs,
            donor_stockout_runs,
            sum_target_missed,
            sum_donor_missed,
            sum_cost,
            costs.get(p50_idx).copied().unwrap_or(0.0),
            costs.get(p95_idx).copied().unwrap_or(0.0),
            elapsed_us,
        )
    });

    let n_f = n_rollouts.max(1) as f64;
    let out = PyDict::new(py);
    out.set_item("engine", "rust_pyo3")?;
    out.set_item("n_rollouts", n_rollouts)?;
    out.set_item("target_stockout_prob", target_stockout_runs as f64 / n_f)?;
    out.set_item("donor_stockout_prob", donor_stockout_runs as f64 / n_f)?;
    out.set_item("mean_target_missed_units", sum_target_missed / n_f)?;
    out.set_item("mean_donor_missed_units", sum_donor_missed / n_f)?;
    out.set_item("mean_total_cost", sum_cost / n_f)?;
    out.set_item("p50_total_cost", p50_cost)?;
    out.set_item("p95_total_cost", p95_cost)?;
    out.set_item("elapsed_us", elapsed_us)?;
    Ok(out)
}

/// Fast 365-day discrete-event replay kernel for a single SKU across empirical
/// DataCo delay samples and daily demand realizations.
#[pyfunction]
#[pyo3(signature = (
    daily_demands,
    empirical_delays,
    initial_stock,
    donor_initial_stock,
    base_lead_days,
    reorder_point,
    order_qty,
    unit_cost,
    stockout_penalty_per_unit,
    holding_cost_rate_daily,
    expedite_cost_flat,
    expedite_days_saved,
    use_conformal_buffer,
    conformal_extra_days,
    allow_transfer
))]
#[allow(clippy::too_many_arguments)]
fn replay_sku_year<'py>(
    py: Python<'py>,
    daily_demands: Vec<f64>,
    empirical_delays: Vec<f64>,
    initial_stock: f64,
    donor_initial_stock: f64,
    base_lead_days: usize,
    reorder_point: f64,
    order_qty: f64,
    unit_cost: f64,
    stockout_penalty_per_unit: f64,
    holding_cost_rate_daily: f64,
    expedite_cost_flat: f64,
    expedite_days_saved: usize,
    use_conformal_buffer: bool,
    conformal_extra_days: f64,
    allow_transfer: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let t0 = Instant::now();
    let n_days = daily_demands.len();
    let mut inv = initial_stock;
    let mut donor_inv = donor_initial_stock;
    // Open POs: (arrival_day, qty)
    let mut pipeline: Vec<(usize, f64)> = Vec::new();
    let mut delay_idx: usize = 0;

    let mut total_demand = 0.0;
    let mut total_missed = 0.0;
    let mut stockout_days: usize = 0;
    let mut holding_cost = 0.0;
    let mut expedite_cost = 0.0;
    let mut transfer_cost = 0.0;
    let mut inv_sum = 0.0;
    let mut orders_placed: usize = 0;

    let mean_demand = if n_days > 0 {
        daily_demands.iter().sum::<f64>() / (n_days as f64)
    } else {
        1.0
    };
    let effective_rop = if use_conformal_buffer {
        reorder_point + mean_demand * conformal_extra_days.max(0.0)
    } else {
        reorder_point
    };

    for (day, &dem) in daily_demands.iter().enumerate() {
        // Receive arriving POs
        let mut arrived = 0.0;
        pipeline.retain(|&(arr_day, qty)| {
            if arr_day <= day {
                arrived += qty;
                false
            } else {
                true
            }
        });
        inv += arrived;

        // Emergency inter-warehouse rebalance when stock is about to breach
        if allow_transfer && inv < dem * 2.0 && donor_inv > dem * 5.0 {
            let need = (dem * 4.0 - inv).max(0.0).min(donor_inv - dem * 3.0);
            if need > 1.0 {
                donor_inv -= need;
                inv += need;
                transfer_cost += 45.0 + need * 0.5;
            }
        }

        // Consume demand
        total_demand += dem;
        if dem > inv {
            total_missed += dem - inv;
            inv = 0.0;
            stockout_days += 1;
        } else {
            inv -= dem;
        }

        // Check inventory position & place PO if needed
        let on_order: f64 = pipeline.iter().map(|&(_, q)| q).sum();
        if inv + on_order <= effective_rop {
            let sample_delay = if !empirical_delays.is_empty() {
                let d = empirical_delays[delay_idx % empirical_delays.len()];
                delay_idx += 1;
                d
            } else {
                0.0
            };

            let mut actual_lt = ((base_lead_days as f64) + sample_delay).max(1.0).round() as usize;
            if use_conformal_buffer && inv < mean_demand * (base_lead_days as f64 * 0.6) && sample_delay > 1.5 {
                actual_lt = actual_lt.saturating_sub(expedite_days_saved).max(1);
                expedite_cost += expedite_cost_flat;
            }
            pipeline.push((day + actual_lt, order_qty));
            orders_placed += 1;
        }

        holding_cost += inv * unit_cost * holding_cost_rate_daily;
        inv_sum += inv;
    }

    let stockout_cost = total_missed * stockout_penalty_per_unit;
    let total_cost = stockout_cost + holding_cost + expedite_cost + transfer_cost;
    let fill_rate = if total_demand > 0.0 {
        (total_demand - total_missed) / total_demand
    } else {
        1.0
    };
    let avg_inv_value = if n_days > 0 {
        (inv_sum / (n_days as f64)) * unit_cost
    } else {
        0.0
    };

    let out = PyDict::new(py);
    out.set_item("engine", "rust_pyo3")?;
    out.set_item("total_cost", total_cost)?;
    out.set_item("stockout_cost", stockout_cost)?;
    out.set_item("holding_cost", holding_cost)?;
    out.set_item("expedite_cost", expedite_cost)?;
    out.set_item("transfer_cost", transfer_cost)?;
    out.set_item("fill_rate", fill_rate)?;
    out.set_item("stockout_days", stockout_days)?;
    out.set_item("avg_inventory_value", avg_inv_value)?;
    out.set_item("orders_placed", orders_placed)?;
    out.set_item("elapsed_us", t0.elapsed().as_micros() as u64)?;
    Ok(out)
}

#[pymodule]
fn leadlock_sim(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(monte_carlo_stress_test, m)?)?;
    m.add_function(wrap_pyfunction!(replay_sku_year, m)?)?;
    Ok(())
}
