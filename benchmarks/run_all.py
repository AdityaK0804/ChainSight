"""Reproducible, Leakage-Controlled Benchmark Suite for Leadlock (ZERO hardcoded metrics).

Usage:
    .venv/bin/python -m benchmarks.run_all

Produces:
    benchmarks/results/benchmark_report.json
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from fastapi.testclient import TestClient
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.metrics import average_precision_score, brier_score_loss, mean_absolute_error, roc_auc_score
from sqlalchemy.orm import sessionmaker

from api.database import create_db_engine, get_db, init_db
from api.main import app
from benchmarks.email_corpus_100 import evaluate_100_email_corpus, evaluate_unseen_40_email_holdout
from leadlock.data_loader import DEFAULT_DATACO_PATH, DEFAULT_SCMS_PATH, TemporalDatasetSplit, load_dataco_temporal, load_scms_temporal
from leadlock.drift import detect_supplier_cusum_drift
from leadlock.forecast import ARTIFACT_PATH, ConformalDelayForecaster, expected_calibration_error
from leadlock.optimizer import MitigationRequest, RUST_KERNEL_AVAILABLE, run_stress_test
from leadlock.simulator import DEFAULT_ABLATION_SEEDS, run_ablation_replay

RESULTS_DIR = Path(__file__).resolve().parent / "results"
GLOBAL_SEED = 42


def _pinned_versions() -> Dict[str, str]:
    pkgs = ("fastapi", "pydantic", "sqlalchemy", "lightgbm", "scikit-learn", "scipy", "numpy", "pypdf")
    out: Dict[str, str] = {}
    for p in pkgs:
        try:
            out[p] = importlib.metadata.version(p)
        except importlib.metadata.PackageNotFoundError:
            out[p] = "not_installed"
    return out


def evaluate_baselines_on_same_split(split: TemporalDatasetSplit, seed: int = GLOBAL_SEED) -> Dict[str, Any]:
    """Evaluate simple PIT historical-rate/MA and RandomForest baselines on the EXACT same held-out test records."""
    # 1. Point-in-time historical corridor/mode late-rate & mean-delay baseline (columns 9 and 10 of OrderFeatureInput)
    pit_late_prob = np.clip(split.X_test[:, 9].astype(np.float64), 0.001, 0.999)
    pit_mean_delay = split.X_test[:, 10].astype(np.float64)
    # Historical empirical 90th-percentile residual margin computed strictly on calibration split
    cal_pit_resid = split.y_delay_cal - split.X_cal[:, 10].astype(np.float64)
    pit_q90_margin = float(np.quantile(cal_pit_resid, 0.90))
    pit_cov = float(np.mean(split.y_delay_test <= (pit_mean_delay + pit_q90_margin)))

    hist_metrics = {
        "model": "pit_historical_corridor_mode_rate_and_ma",
        "line_items_test": len(split.y_late_test),
        "distinct_orders_test": split.metadata["distinct_orders_test"],
        "p50_mae_days": round(float(mean_absolute_error(split.y_delay_test, pit_mean_delay)), 4),
        "late_roc_auc": round(float(roc_auc_score(split.y_late_test, pit_late_prob)), 4),
        "late_pr_auc": round(float(average_precision_score(split.y_late_test, pit_late_prob)), 4),
        "brier": round(float(brier_score_loss(split.y_late_test, pit_late_prob)), 4),
        "ece": round(float(expected_calibration_error(split.y_late_test, pit_late_prob)), 4),
        "nominal_coverage": round(pit_cov, 4),
    }

    # 2. Legacy-architecture RandomForest baseline trained live on the SAME point-in-time X_train (zero hardcoded metrics!)
    rf_clf = RandomForestClassifier(
        n_estimators=120,
        max_depth=12,
        min_samples_leaf=20,
        random_state=seed,
        n_jobs=-1,
    )
    rf_reg = RandomForestRegressor(
        n_estimators=120,
        max_depth=12,
        min_samples_leaf=20,
        random_state=seed,
        n_jobs=-1,
    )
    rf_clf.fit(split.X_train, split.y_late_train)
    rf_reg.fit(split.X_train, split.y_delay_train)

    rf_prob = np.clip(rf_clf.predict_proba(split.X_test)[:, 1], 0.001, 0.999)
    rf_pred_delay = rf_reg.predict(split.X_test)
    rf_cal_resid = split.y_delay_cal - rf_reg.predict(split.X_cal)
    rf_q90_margin = float(np.quantile(rf_cal_resid, 0.90))
    rf_cov = float(np.mean(split.y_delay_test <= (rf_pred_delay + rf_q90_margin)))

    rf_metrics = {
        "model": "random_forest_same_pit_features",
        "random_seed": seed,
        "line_items_test": len(split.y_late_test),
        "distinct_orders_test": split.metadata["distinct_orders_test"],
        "p50_mae_days": round(float(mean_absolute_error(split.y_delay_test, rf_pred_delay)), 4),
        "late_roc_auc": round(float(roc_auc_score(split.y_late_test, rf_prob)), 4),
        "late_pr_auc": round(float(average_precision_score(split.y_late_test, rf_prob)), 4),
        "brier": round(float(brier_score_loss(split.y_late_test, rf_prob)), 4),
        "ece": round(float(expected_calibration_error(split.y_late_test, rf_prob)), 4),
        "nominal_coverage": round(rf_cov, 4),
    }

    return {
        "pit_historical_rate_baseline": hist_metrics,
        "random_forest_baseline": rf_metrics,
    }


def benchmark_cusum_early_warning(n_trials: int = 200, seed: int = GLOBAL_SEED) -> Dict[str, Any]:
    """Measure how many orders earlier Page's CUSUM detects a +2.5d supplier slowdown vs rolling average."""
    rng = np.random.default_rng(seed)
    earlier_leads: List[int] = []
    cusum_detected = 0
    false_alarms = 0

    for _ in range(n_trials):
        seq = rng.normal(0.0, 0.8, size=30)
        res = detect_supplier_cusum_drift("stationary", seq)
        if res.alarm:
            false_alarms += 1

    for _ in range(n_trials):
        pre = rng.normal(0.0, 0.8, size=15)
        post = rng.normal(2.5, 0.9, size=25)
        seq = np.concatenate([pre, post])
        res = detect_supplier_cusum_drift("drifting", seq)
        if res.alarm and res.alarm_order_index is not None and res.alarm_order_index >= 15:
            cusum_detected += 1
            earlier_leads.append(res.orders_detected_earlier)

    return {
        "seed": seed,
        "trials": n_trials,
        "detection_rate_pct": round(100.0 * cusum_detected / n_trials, 2),
        "false_alarm_rate_pct": round(100.0 * false_alarms / n_trials, 2),
        "mean_orders_detected_earlier_than_rolling_avg": round(float(np.mean(earlier_leads)), 2) if earlier_leads else 0.0,
        "median_orders_detected_earlier": round(float(np.median(earlier_leads)), 2) if earlier_leads else 0.0,
    }


def benchmark_rust_vs_python_kernel(
    n_rollouts: int = 10000,
    repeats: int = 5,
) -> Dict[str, Any]:
    """Repeated multi-scenario parity & wall-clock comparison: Compiled Rust PyO3 vs Pure Python."""
    scenarios = [
        (
            "balanced_transfer_and_split",
            MitigationRequest(
                sku="DSP-042", order_number="PO-1", target_warehouse="WH-A", donor_warehouse="WH-B",
                target_stock=45.0, donor_stock=65.0, donor_min_reserve=15.0, orig_remaining_qty=60.0,
                orig_eta_days=14.0, conformal_delay_upper=7.0, target_daily_demand=9.0, donor_daily_demand=4.0,
                backup_supplier_id="SUP-IN",
            ),
            (30, 50, False, 250.0, 1.0),
        ),
        (
            "demand_surge_donor_stress",
            MitigationRequest(
                sku="PCB-204", order_number="PO-2", target_warehouse="WH-A", donor_warehouse="WH-B",
                target_stock=20.0, donor_stock=55.0, donor_min_reserve=10.0, orig_remaining_qty=100.0,
                orig_eta_days=16.0, conformal_delay_upper=8.0, target_daily_demand=8.0, donor_daily_demand=4.5,
                backup_supplier_id="SUP-IN",
            ),
            (25, 60, False, 290.0, 1.30),
        ),
        (
            "expedite_only_high_demand",
            MitigationRequest(
                sku="BAT-001", order_number="PO-3", target_warehouse="WH-A", donor_warehouse="WH-B",
                target_stock=60.0, donor_stock=120.0, donor_min_reserve=30.0, orig_remaining_qty=200.0,
                orig_eta_days=12.0, conformal_delay_upper=5.0, target_daily_demand=18.0, donor_daily_demand=6.0,
                backup_supplier_id="SUP-IN",
            ),
            (0, 0, True, 380.0, 1.0),
        ),
    ]

    all_py_ms: List[float] = []
    all_rust_ms: List[float] = []
    all_speedups: List[float] = []
    all_cost_diffs: List[float] = []
    all_prob_diffs: List[float] = []
    scenario_summaries: List[Dict[str, Any]] = []

    for sc_idx, (sc_name, req, (tr, sp, exp, dcost, shock_mult)) in enumerate(scenarios):
        sc_py: List[float] = []
        sc_rs: List[float] = []
        sc_cdiff: List[float] = []
        sc_pdiff: List[float] = []

        for rep in range(repeats):
            seed = 1000 + sc_idx * 100 + rep
            py_res = run_stress_test(
                req, tr, sp, exp, dcost,
                demand_shock_multiplier=shock_mult, n_rollouts=n_rollouts, seed=seed, force_python=True,
            )
            rs_res = run_stress_test(
                req, tr, sp, exp, dcost,
                demand_shock_multiplier=shock_mult, n_rollouts=n_rollouts, seed=seed, force_python=False,
            )
            py_ms = py_res["elapsed_us"] / 1000.0
            rs_ms = rs_res["elapsed_us"] / 1000.0
            cdiff = 100.0 * abs(py_res["mean_total_cost"] - rs_res["mean_total_cost"]) / max(py_res["mean_total_cost"], 1.0)
            pdiff = abs(py_res["target_stockout_prob"] - rs_res["target_stockout_prob"])

            sc_py.append(py_ms)
            sc_rs.append(rs_ms)
            sc_cdiff.append(cdiff)
            sc_pdiff.append(pdiff)
            all_py_ms.append(py_ms)
            all_rust_ms.append(rs_ms)
            all_speedups.append(py_ms / max(rs_ms, 0.001))
            all_cost_diffs.append(cdiff)
            all_prob_diffs.append(pdiff)

        scenario_summaries.append({
            "scenario": sc_name,
            "repeats": repeats,
            "python_median_ms": round(float(np.median(sc_py)), 2),
            "rust_median_ms": round(float(np.median(sc_rs)), 2),
            "speedup_median_x": round(float(np.median(sc_py)) / max(float(np.median(sc_rs)), 0.001), 2),
            "mean_cost_parity_diff_pct": round(float(np.mean(sc_cdiff)), 3),
            "max_target_prob_parity_diff": round(float(np.max(sc_pdiff)), 4),
        })

    return {
        "n_rollouts_per_run": n_rollouts,
        "scenarios_tested": len(scenarios),
        "repeats_per_scenario": repeats,
        "total_paired_runs": len(all_py_ms),
        "rust_kernel_available": RUST_KERNEL_AVAILABLE,
        "python_median_ms": round(float(np.median(all_py_ms)), 2),
        "python_mean_ms": round(float(np.mean(all_py_ms)), 2),
        "python_std_ms": round(float(np.std(all_py_ms, ddof=1)), 2),
        "rust_median_ms": round(float(np.median(all_rust_ms)), 2),
        "rust_mean_ms": round(float(np.mean(all_rust_ms)), 2),
        "rust_std_ms": round(float(np.std(all_rust_ms, ddof=1)), 2),
        "speedup_median_x": round(float(np.median(all_speedups)), 2),
        "speedup_min_x": round(float(np.min(all_speedups)), 2),
        "speedup_max_x": round(float(np.max(all_speedups)), 2),
        "mean_cost_parity_diff_pct": round(float(np.mean(all_cost_diffs)), 3),
        "max_cost_parity_diff_pct": round(float(np.max(all_cost_diffs)), 3),
        "max_target_stockout_prob_diff": round(float(np.max(all_prob_diffs)), 4),
        "per_scenario": scenario_summaries,
    }


def benchmark_api_latency(n_requests: int = 30) -> Dict[str, Any]:
    """Measure end-to-end authenticated FastAPI pipeline latency in an isolated temporary DB."""
    latencies_ms: List[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        eng = create_db_engine(f"sqlite:///{tmp}/bench_api.db")
        init_db(eng)
        BenchSession = sessionmaker(autocommit=False, autoflush=False, bind=eng, future=True)

        def _override():
            db = BenchSession()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override
        try:
            with TestClient(app) as client:
                su = client.post(
                    "/v1/auth/signup",
                    json={
                        "email": "bench@leadlock.dev",
                        "password": "benchpassword123",
                        "full_name": "Bench Runner",
                        "workspace_name": "Bench Co",
                    },
                )
                assert su.status_code == 201, su.text
                headers = {"Authorization": f"Bearer {su.json()['access_token']}"}
                assert client.post("/v1/demo/seed", headers=headers).status_code == 200

                for i in range(n_requests):
                    t0 = time.perf_counter()
                    r = client.post(
                        "/v1/signals/email",
                        headers=headers,
                        json={
                            "raw_text": f"PO-2026-0891 delayed {8 + (i % 6)} days due to port congestion; shipping 40 pcs Friday, remaining 60 later.",
                            "idempotency_key": f"bench-{i}-{time.time_ns()}",
                            "prefer_llm": False,
                        },
                    )
                    assert r.status_code == 200, r.text
                    latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        finally:
            app.dependency_overrides.clear()

    arr = np.array(latencies_ms)
    return {
        "requests": n_requests,
        "p50_ms": round(float(np.percentile(arr, 50)), 2),
        "p95_ms": round(float(np.percentile(arr, 95)), 2),
        "p99_ms": round(float(np.percentile(arr, 99)), 2),
        "mean_ms": round(float(np.mean(arr)), 2),
        "std_ms": round(float(np.std(arr, ddof=1)), 2),
    }


def run_all() -> Dict[str, Any]:
    print("1/6 Loading point-in-time embargoed DataCo split, evaluating baselines & Conformal LightGBM...")
    dataco_split = load_dataco_temporal(DEFAULT_DATACO_PATH)
    dataco_baselines = evaluate_baselines_on_same_split(dataco_split, seed=GLOBAL_SEED)
    forecaster = ConformalDelayForecaster(target_alpha=0.10, random_seed=GLOBAL_SEED, model_tag="dataco")
    dataco_metrics = forecaster.fit(dataco_split, shock_days=3.5)
    forecaster.save(ARTIFACT_PATH)

    scms_section = None
    if DEFAULT_SCMS_PATH.exists():
        print("2/6 Loading point-in-time embargoed USAID SCMS vendor-PO split & evaluating baselines + Conformal LightGBM...")
        scms_split = load_scms_temporal(DEFAULT_SCMS_PATH)
        scms_baselines = evaluate_baselines_on_same_split(scms_split, seed=GLOBAL_SEED)
        scms_model = ConformalDelayForecaster(target_alpha=0.10, random_seed=GLOBAL_SEED, model_tag="scms")
        scms_metrics = scms_model.fit(scms_split, shock_days=14.0)
        scms_section = {
            "leadlock_conformal_lgbm": scms_metrics,
            "same_split_baselines": scms_baselines,
        }

    print("3/6 Running Page's CUSUM early-warning drift benchmark...")
    cusum_metrics = benchmark_cusum_early_warning(n_trials=200, seed=GLOBAL_SEED)

    print("4/6 Running controlled 8-policy multi-seed 365-day replay ablation (5 seeds, incl. equal-stock ROP)...")
    ablation_metrics = run_ablation_replay(
        dataco_split.empirical_delays_by_mode,
        days=365,
        seeds=DEFAULT_ABLATION_SEEDS,
        n_rollouts=600,
    )

    print("5/6 Running deterministic NLP parser evaluation (curated 100 + 40-email regression corpus after tuning)...")
    parser_curated = evaluate_100_email_corpus()
    parser_unseen = evaluate_unseen_40_email_holdout()

    print("6/6 Running repeated multi-scenario Rust PyO3 vs Python parity/timing & FastAPI latency benchmarks...")
    rust_metrics = benchmark_rust_vs_python_kernel(n_rollouts=10000, repeats=5)
    api_metrics = benchmark_api_latency(n_requests=30)

    report = {
        "reproducibility": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "global_seed": GLOBAL_SEED,
            "ablation_seeds": list(DEFAULT_ABLATION_SEEDS),
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "pinned_packages": _pinned_versions(),
            "commands": {
                "train_artifact": ".venv/bin/python scripts/train_forecaster.py",
                "run_benchmarks": ".venv/bin/python -m benchmarks.run_all",
                "run_tests": ".venv/bin/pytest -v tests/",
                "run_k6": ".venv/bin/python scripts/run_k6_benchmark.py",
            },
        },
        "dataco_prospective_evaluation": {
            "leadlock_conformal_lgbm": dataco_metrics,
            "same_split_baselines": dataco_baselines,
        },
        "scms_b2b_prospective_evaluation": scms_section,
        "cusum_drift": cusum_metrics,
        "replay_365d_multi_seed_ablation": ablation_metrics,
        "signal_parser_deterministic_nlp": {
            "curated_100": parser_curated,
            "independent_unseen_40": parser_unseen,
        },
        "rust_vs_python_kernel": rust_metrics,
        "fastapi_inprocess_e2e_latency": api_metrics,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_json = RESULTS_DIR / "benchmark_report.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSaved verified benchmark report to {out_json}")
    return report


if __name__ == "__main__":
    run_all()
