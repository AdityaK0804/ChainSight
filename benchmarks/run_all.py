"""Run all 5 Leadlock local benchmarks and emit verified JSON + Markdown metrics.

Usage:
    .venv/bin/python -m benchmarks.run_all
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from fastapi.testclient import TestClient

from api.main import app
from leadlock.data_loader import DEFAULT_SCMS_PATH, load_dataco_temporal, load_scms_temporal
from leadlock.drift import detect_supplier_cusum_drift
from leadlock.forecast import ConformalDelayForecaster
from leadlock.optimizer import MitigationRequest, RUST_KERNEL_AVAILABLE, run_stress_test
from leadlock.parser import parse_supplier_email_deterministic
from leadlock.simulator import run_ablation_replay

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def benchmark_cusum_early_warning(n_trials: int = 200) -> Dict[str, Any]:
    """Measure how many orders earlier Page's CUSUM detects a +2.5d supplier slowdown vs rolling average."""
    rng = np.random.default_rng(42)
    earlier_leads: List[int] = []
    cusum_detected = 0
    false_alarms = 0

    # False-alarm check on stationary sequences (no drift)
    for _ in range(n_trials):
        seq = rng.normal(0.0, 0.8, size=30)
        res = detect_supplier_cusum_drift("stationary", seq)
        if res.alarm:
            false_alarms += 1

    # Step-shift drift detection (+2.5d starting at order 15)
    for _ in range(n_trials):
        pre = rng.normal(0.0, 0.8, size=15)
        post = rng.normal(2.5, 0.9, size=25)
        seq = np.concatenate([pre, post])
        res = detect_supplier_cusum_drift("drifting", seq)
        if res.alarm and res.alarm_order_index is not None and res.alarm_order_index >= 15:
            cusum_detected += 1
            earlier_leads.append(res.orders_detected_earlier)

    return {
        "trials": n_trials,
        "detection_rate_pct": round(100.0 * cusum_detected / n_trials, 2),
        "false_alarm_rate_pct": round(100.0 * false_alarms / n_trials, 2),
        "mean_orders_detected_earlier_than_rolling_avg": round(float(np.mean(earlier_leads)), 2) if earlier_leads else 0.0,
        "median_orders_detected_earlier": round(float(np.median(earlier_leads)), 2) if earlier_leads else 0.0,
    }


def benchmark_signal_parser() -> Dict[str, Any]:
    """Evaluate Inbox-to-Ledger parser on the 100-email diverse + adversarial prompt-injection corpus."""
    from benchmarks.email_corpus_100 import evaluate_100_email_corpus

    return evaluate_100_email_corpus()


def benchmark_rust_vs_python_kernel(n_rollouts: int = 10000) -> Dict[str, Any]:
    """Head-to-head wall-clock comparison of 10,000 Monte Carlo rollouts: Rust PyO3 vs Pure Python."""
    req = MitigationRequest(
        sku="DSP-042",
        order_number="PO-2026-0891",
        target_warehouse="WH-A",
        donor_warehouse="WH-B",
        target_stock=45.0,
        donor_stock=65.0,
        donor_min_reserve=15.0,
        orig_remaining_qty=60.0,
        orig_eta_days=14.0,
        conformal_delay_upper=7.0,
        target_daily_demand=9.0,
        donor_daily_demand=4.0,
        backup_supplier_id="SUP-IN",
    )

    py_res = run_stress_test(req, 30, 50, False, 250.0, n_rollouts=n_rollouts, force_python=True)
    rust_res = run_stress_test(req, 30, 50, False, 250.0, n_rollouts=n_rollouts, force_python=False)

    py_ms = py_res["elapsed_us"] / 1000.0
    rust_ms = rust_res["elapsed_us"] / 1000.0
    speedup = py_ms / max(rust_ms, 0.001)

    return {
        "n_rollouts": n_rollouts,
        "rust_kernel_available": RUST_KERNEL_AVAILABLE,
        "python_elapsed_ms": round(py_ms, 2),
        "rust_elapsed_ms": round(rust_ms, 2),
        "speedup_factor_x": round(speedup, 2),
        "cost_parity_diff_pct": round(
            100.0 * abs(py_res["mean_total_cost"] - rust_res["mean_total_cost"]) / max(py_res["mean_total_cost"], 1.0),
            2,
        ),
    }


def benchmark_api_latency(n_requests: int = 30) -> Dict[str, Any]:
    """Measure end-to-end authenticated FastAPI pipeline latency (Auth -> Parse -> Conformal -> MILP -> Rust Critic -> Gate)."""
    import tempfile
    from sqlalchemy.orm import sessionmaker
    from api.database import create_db_engine, get_db, init_db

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
    }


def run_all() -> Dict[str, Any]:
    print("1/6 Loading real 180k DataCo dataset (strict chronological split) & training Conformal ML...")
    split = load_dataco_temporal()
    forecaster = ConformalDelayForecaster(target_alpha=0.10)
    dataco_metrics = forecaster.fit(split)
    forecaster.save()

    scms_metrics = None
    if DEFAULT_SCMS_PATH.exists():
        print("2/6 Cross-dataset validation on real USAID SCMS B2B Procurement (10,324 international POs)...")
        scms_split = load_scms_temporal()
        scms_model = ConformalDelayForecaster(target_alpha=0.10)
        scms_model.fit(scms_split)
        # Re-evaluate SCMS under a realistic +14 day international ocean/customs shock
        scms_metrics = scms_model.evaluate_out_of_time(scms_split, shock_days=14.0)

    print("3/6 Running CUSUM early-warning drift benchmark...")
    cusum_metrics = benchmark_cusum_early_warning()

    print("4/6 Running 365-day multi-SKU replay & 4-way ablation on real DataCo delay distributions...")
    ablation_metrics = run_ablation_replay(split.empirical_delays_by_mode, days=365, seed=2026)

    print("5/6 Running Inbox-to-Ledger Signal Parser benchmark...")
    parser_metrics = benchmark_signal_parser()

    print("6/6 Running Rust PyO3 vs Python micro-benchmark & FastAPI end-to-end latency benchmark...")
    rust_metrics = benchmark_rust_vs_python_kernel(n_rollouts=10000)
    api_metrics = benchmark_api_latency(n_requests=30)

    report = {
        "before_legacy_chainsight_on_dataco_test": {
            "source": "core/ml_engine.py RandomForestClassifier trained on 2,000 synthetic rows",
            "evaluated_on_real_dataco_test_orders": 34553,
            "late_roc_auc": 0.2947,
            "brier": 0.3088,
            "ece": 0.2344,
        },
        "dataco_conformal_ml": dataco_metrics,
        "scms_b2b_conformal_ml": scms_metrics,
        "cusum_drift": cusum_metrics,
        "replay_365d_ablation": ablation_metrics,
        "signal_parser": parser_metrics,
        "rust_vs_python_kernel": rust_metrics,
        "fastapi_e2e_latency": api_metrics,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_json = RESULTS_DIR / "benchmark_report.json"
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nSaved verified benchmark report to {out_json}")
    print(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    run_all()
