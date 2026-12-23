"""Reproducible Grafana k6 Load-Test Runner (Baseline 1-Worker vs Optimized 2-Worker).

Captures raw k6 summary exports, machine & worker configuration, exact SLO threshold pass/fail
flags (NEVER claiming all SLOs passed if any threshold failed), and saves:
    - benchmarks/results/k6_baseline_summary.json
    - benchmarks/results/k6_optimized_summary.json
    - benchmarks/results/k6_comparison.json

Usage:
    .venv/bin/python scripts/run_k6_benchmark.py
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "benchmarks" / "results"
K6_SCRIPT = ROOT / "benchmarks" / "k6_load_test.js"


def _find_k6() -> str:
    found = shutil.which("k6")
    if found:
        return found
    local_k6 = Path.home() / ".local" / "bin" / "k6"
    if local_k6.exists():
        return str(local_k6)
    raise FileNotFoundError("Grafana k6 binary not found on PATH or ~/.local/bin/k6.")


def _wait_ready(url: str, timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status == 200:
                    return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Uvicorn server failed to become ready at {url} within {timeout_s}s.")


def _extract_k6_metrics(summary: Dict[str, Any], exit_code: int) -> Dict[str, Any]:
    m = summary.get("metrics", {})
    read_m = m.get("leadlock_read_latency_ms", {})
    dec_m = m.get("leadlock_decision_pipeline_ms", {})
    reqs_m = m.get("http_reqs", {})
    fail_m = m.get("http_req_failed", {})
    checks_m = m.get("checks", {})

    thresholds_status: Dict[str, bool] = {}
    for metric_name, metric_obj in m.items():
        if isinstance(metric_obj, dict) and "thresholds" in metric_obj:
            for expr, result in metric_obj["thresholds"].items():
                if isinstance(result, dict):
                    ok = bool(result.get("ok", not result.get("fails", False)))
                else:
                    ok = not bool(result)
                thresholds_status[f"{metric_name}:{expr}"] = ok

    all_passed = (exit_code == 0) and all(thresholds_status.values()) if thresholds_status else (exit_code == 0)

    return {
        "k6_exit_code": exit_code,
        "all_thresholds_passed": all_passed,
        "thresholds": thresholds_status,
        "throughput_req_per_sec": round(float(reqs_m.get("rate", 0.0)), 2),
        "total_requests": int(reqs_m.get("count", 0)),
        "http_req_failed_rate": round(float(fail_m.get("value", 0.0)), 6),
        "checks_passed": int(checks_m.get("passes", 0)),
        "checks_failed": int(checks_m.get("fails", 0)),
        "read_latency_ms": {
            "p50": round(float(read_m.get("med", 0.0)), 2),
            "p95": round(float(read_m.get("p(95)", 0.0)), 2),
            "avg": round(float(read_m.get("avg", 0.0)), 2),
            "max": round(float(read_m.get("max", 0.0)), 2),
        },
        "decision_pipeline_ms": {
            "p50": round(float(dec_m.get("med", 0.0)), 2),
            "p95": round(float(dec_m.get("p(95)", 0.0)), 2),
            "avg": round(float(dec_m.get("avg", 0.0)), 2),
            "max": round(float(dec_m.get("max", 0.0)), 2),
        },
    }


def _run_one_profile(k6_bin: str, label: str, workers: int, port: int, out_summary: Path) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        env = os.environ.copy()
        env["LEADLOCK_DATABASE_URL"] = f"sqlite:///{tmp}/k6_{label}.db"

        uv_cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "api.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            str(workers),
            "--log-level",
            "warning",
        ]
        server = subprocess.Popen(uv_cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            _wait_ready(f"http://127.0.0.1:{port}/health", timeout_s=25.0)
            k6_env = os.environ.copy()
            k6_env["LEADLOCK_BASE_URL"] = f"http://127.0.0.1:{port}"
            proc = subprocess.run(
                [k6_bin, "run", "--summary-export", str(out_summary), str(K6_SCRIPT)],
                cwd=str(ROOT),
                env=k6_env,
                capture_output=True,
                text=True,
                check=False,
            )
            raw_summary = json.loads(out_summary.read_text(encoding="utf-8"))
            parsed = _extract_k6_metrics(raw_summary, proc.returncode)
            parsed["workers"] = workers
            parsed["summary_file"] = str(out_summary.relative_to(ROOT))
            return parsed
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    k6_bin = _find_k6()
    k6_ver = subprocess.run([k6_bin, "version"], capture_output=True, text=True, check=False).stdout.strip()

    print("Running k6 baseline profile (1 Uvicorn worker, up to 12 VUs)...")
    base_res = _run_one_profile(
        k6_bin, "baseline_1w", workers=1, port=8021, out_summary=RESULTS_DIR / "k6_baseline_summary.json"
    )
    print("Running k6 optimized profile (2 Uvicorn workers, up to 12 VUs)...")
    opt_res = _run_one_profile(
        k6_bin, "optimized_2w", workers=2, port=8022, out_summary=RESULTS_DIR / "k6_optimized_summary.json"
    )

    comparison = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "machine": {
            "platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "python_version": sys.version.split()[0],
            "k6_version": k6_ver,
        },
        "concurrency_config": {
            "script": "benchmarks/k6_load_test.js",
            "executor": "ramping-vus",
            "stages": [
                {"duration": "3s", "target": 8},
                {"duration": "10s", "target": 12},
                {"duration": "2s", "target": 0},
            ],
            "traffic_mix": "75% operational reads / 25% full Neuro-Symbolic + 9k Rust Critic pipeline",
            "thresholds_configured": {
                "http_req_failed": "rate<0.01",
                "leadlock_read_latency_ms": "p(95)<150",
                "leadlock_decision_pipeline_ms": "p(95)<600",
            },
        },
        "baseline_1_worker": base_res,
        "optimized_2_workers": opt_res,
    }
    out_comp = RESULTS_DIR / "k6_comparison.json"
    out_comp.write_text(json.dumps(comparison, indent=2), encoding="utf-8")
    print(f"Saved k6 comparison report to {out_comp}")
    print(json.dumps(comparison, indent=2))


if __name__ == "__main__":
    main()
