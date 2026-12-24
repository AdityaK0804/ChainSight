# Leadlock Reproducible Benchmarks

All figures below come directly from the generated JSON artifacts [benchmarks/results/benchmark_report.json](../benchmarks/results/benchmark_report.json) and [benchmarks/results/k6_comparison.json](../benchmarks/results/k6_comparison.json). Nothing is hardcoded or pasted from earlier runs.

## Environment, Datasets, and Commands

- **Runtime**: Python 3.12.16, 4 vCPU Linux x86_64, `global_seed=42`, `ablation_seeds=[2026, 2027, 2028, 2029, 2030]`, `k6 v2.4.0`.
- **Pinned libraries**: `fastapi 0.168.4`, `pydantic 2.14.4`, `sqlalchemy 2.1.10`, `lightgbm 4.7.0`, `scikit-learn 1.7.2`, `scipy 1.16.2`, `numpy 2.2.5`, `pypdf 7.4.2`.
- **DataCo dataset**: [DataCo Smart Supply Chain for Big Data Analysis (Mendeley Data V5)](https://data.mendeley.com/datasets/8gx2fvg2k6/5) (Constante et al., 2019, CC BY 4.0). File: `data/DataCoSupplyChainDataset.csv`. SHA-256: `fa6d022ed437155e1a2f0378710602848703c8a7f203f7ff5d77805bf8480aa6`.
- **USAID SCMS dataset**: USAID Supply Chain Shipment Pricing Data (PEPFAR/SCMS, originally published by USAID at `data.usaid.gov/HIV-AIDS/Supply-Chain-Shipment-Pricing-Dataset/a3rc-nmf6`; mirrored as `SCMS_Delivery_History_Dataset.csv` on [Kaggle](https://www.kaggle.com/datasets/divyeshardeshana/supply-chain-shipment-pricing-data)). File: `data/SCMS_Delivery_History_Dataset.csv`. SHA-256: `918b992dd3e8d4b64d2a727b2c4ea607603d0c58f19484e73f7b78528c6a8673`.

Reproduction commands:

```bash
.venv/bin/python scripts/train_forecaster.py
.venv/bin/pytest -v tests/
.venv/bin/python -m benchmarks.run_all
.venv/bin/python scripts/run_k6_benchmark.py
```

## 1. Point-in-Time Prospective Forecasting

Splits enforce strict temporal and group boundaries:

- History features are built with an event-driven min-heap that pops only completed orders whose `outcome_ts` precedes the current group's canonical placement timestamp (`group_order_ts`). Sibling line items within the same order never leak into each other.
- Groups (`Order ID` in DataCo, `PO/SO #` in SCMS) never cross train/calibration/test splits.
- Group-level label embargo removes any training or calibration group whose final completion timestamp reaches or passes the next split cutoff (`group_completion_ts >= cutoff`).
- Invalid, missing, or inverted timestamps are quarantined rather than replaced with synthetic fallback dates.
- Training and production inference share the same typed `OrderFeatureInput` and train-fitted `FeatureEncoder` (`v2.0-pit-12`).

### Split Accounting

| Dataset | Train / Cal / Test Lines | Train / Cal / Test Orders | Embargoed / Quarantined |
| :--- | :--- | :--- | :--- |
| DataCo | 103,095 / 33,974 / 34,552 | 34,385 / 11,290 / 16,839 | 565 train, 579 cal / 7,754 canceled or fraud |
| USAID SCMS | 2,561 / 634 / 915 | 1,745 / 372 / 292 | 198 train, 279 cal / 5,737 (5,404 RDC draws, 328 missing PO date, 5 inverted) |

### Same-Split Baseline Comparison (Held-Out Test Set)

| Dataset & Model | P50 MAE (d) | ROC-AUC / PR-AUC | Brier / ECE / Nominal Cov |
| :--- | :--- | :--- | :--- |
| DataCo: PIT Historical Rate / MA | 0.9846 | 0.7416 / 0.8348 | 0.1883 / 0.0060 / 91.08% |
| DataCo: RandomForest (same PIT) | 0.9999 | 0.7379 / 0.8330 | 0.1900 / 0.0248 / 95.57% |
| DataCo: Conformal LightGBM (line / order) | 0.9837 / 0.9873 | 0.7334 / 0.7719 (order 0.7330 / 0.7748) | 0.1899 / 0.0102 / 96.21% |
| SCMS B2B: PIT Historical Rate / MA | 2.1607 | 0.5105 / 0.0312 | 0.0309 / 0.0840 / 98.58% |
| SCMS B2B: RandomForest (same PIT) | 1.2500 | 0.5066 / 0.0266 | 0.0213 / 0.0124 / 93.66% |
| SCMS B2B: Conformal LightGBM (line / order) | 0.2447 / 0.2979 | 0.5047 / 0.0222 (order 0.6221 / 0.1011) | 0.0216 / 0.0135 / 87.65% |

### Delayed-Label Online ACI Shock Replay (Injected Shocks)

In the shock replay, shifted outcomes enter Online ACI strictly when the delayed shipment actually arrives (`outcome_ts`), not at order placement.

| Dataset (Injected Shock) | Static CP Under Shock | Delayed ACI Post-Shock (Post-Adapt) | Lag & Width (Pre → Post) |
| :--- | :--- | :--- | :--- |
| DataCo (+3.5d) | 15.61% | 82.53% line / 83.78% order (85.70%) | 6.61d (373 orders); 1.44d → 4.79d |
| USAID SCMS (+14.0d) | 1.09% | 63.57% line / 65.44% order (67.31%) | 27.0d (61 orders); 0.83d → 15.52d |

**Page's CUSUM drift early warning** (200 controlled trials, +2.5d step shift): 100.0% detection rate, 0.0% false alarms, detected 13.43 orders earlier on average (median 13.0) than a 20-order rolling average.

## 2. Controlled 8-Policy Multi-Seed 365-Day Simulated Replay

*Disclaimer: This is a controlled simulation pairing empirical DataCo delay pools with synthetic SKU margins and injected disruption emails across 5 seeds (`2026..2030`). It is not measured live customer ROI. `unconstrained_heuristic_agent` is a scripted heuristic, not a live LLM.*

### Cost, Working Capital, and Fill Rate

| Policy | Median Cost (Min-Max; 95% CI) | Stockout / Holding / Action | Fill Rate & Working Cap |
| :--- | :--- | :--- | :--- |
| 1. `static_erp` | \$211,856 (\$186.2k-\$250.6k; \$193.8k-\$235.6k) | \$206.5k / \$5.4k / \$0 | 91.19% · \$22,432 |
| 2. `tuned_rop_baseline` | \$143,390 (\$95.1k-\$156.4k; \$105.1k-\$152.9k) | \$137.5k / \$6.0k / \$0 | 94.74% · \$24,945 |
| 3. `tuned_rop_equal_stock` | \$54,658 (\$51.9k-\$70.7k; \$51.9k-\$65.8k) | \$46.8k / \$7.9k / \$0 | 97.32% · \$32,746 |
| 4. `point_ml_greedy` | \$142,635 (\$124.7k-\$153.4k; \$130.6k-\$149.7k) | \$136.6k / \$6.0k / \$0 | 93.94% · \$24,899 |
| 5. `unconstrained_heuristic_agent` | \$93,558 (\$76.4k-\$107.2k; \$78.5k-\$102.0k) | \$83.5k / \$5.8k / \$4.1k | 96.29% · \$24,139 |
| 6. `conformal_milp_no_critic` | \$33,083 (\$31.9k-\$40.5k; \$31.9k-\$38.8k) | \$20.1k / \$8.0k / \$4.8k | 99.34% · \$33,399 |
| 7. `leadlock_fixed_balanced_arm` | \$30,969 (\$24.5k-\$31.7k; \$25.7k-\$32.0k) | \$15.8k / \$8.1k / \$5.8k | 99.45% · \$33,794 |
| 8. `leadlock_learned_bandit` | \$28,569 (\$23.6k-\$30.1k; \$24.6k-\$29.7k) | \$14.7k / \$7.9k / \$4.2k | 99.45% · \$32,933 |

### Decisions, Violations, and Self-Heals (Aggregated Across 5 Seeds)

*Note: Zero violations (`0 / 99`) for Leadlock policies is a guarantee enforced by design via the MILP contracts and critic gate (the same rules checked by the verifier), contrasted against the unconstrained scripted heuristic (`95 / 109`).*

| Policy | Safe Executed / Rejected / Hold | Violations (Denominator) | Critic Self-Heals |
| :--- | :--- | :--- | :--- |
| 1. `static_erp` | 0 / 0 / 132 | 0 / 0 (0.0%) | 0 |
| 2. `tuned_rop_baseline` | 0 / 0 / 109 | 0 / 0 (0.0%) | 0 |
| 3. `tuned_rop_equal_stock` | 0 / 0 / 122 | 0 / 0 (0.0%) | 0 |
| 4. `point_ml_greedy` | 0 / 0 / 117 | 0 / 0 (0.0%) | 0 |
| 5. `unconstrained_heuristic_agent` | 14 / 95 / 0 | 95 / 109 (87.16%) | 0 |
| 6. `conformal_milp_no_critic` | 100 / 0 / 0 | 0 / 100 (0.0%) | 0 |
| 7. `leadlock_fixed_balanced_arm` | 103 / 0 / 1 | 0 / 104 (0.0%) | 56 |
| 8. `leadlock_learned_bandit` | 99 / 0 / 0 | 0 / 99 (0.0%) | 45 |

Controlled deltas:

- Learned bandit vs. equal-stock ROP baseline (`$32,746` vs `$32,933` avg working capital): `-47.73%` median simulated cost (`$54,658 → $28,569`) while improving fill rate from `97.32%` to `99.45%`.
- Learned bandit vs. standard tuned reorder-point baseline (`$24,945` avg working capital): `-80.08%` median simulated cost (`$143,390 → $28,569`).
- Learned bandit vs. static ERP baseline: `-86.51%` median simulated cost (`$211,856 → $28,569`).
- Critic vs. MILP without critic: `-6.39%` median simulated cost (`$33,083 → $30,969`).
- Learned LinUCB bandit vs. fixed balanced arm control: `-7.75%` median simulated cost (`$30,969 → $28,569`). Quarterly Q1→Q4 cost shifts reflect the injected Q2/Q3 shock schedule across all policies and are not attributed to RL.

## 3. Deterministic Offline NLP Parser

Evaluated strictly in `deterministic_offline_nlp_only` mode (`live_llm_evaluated: false`). The 40-email set is a **regression corpus after tuning**: its initial pass uncovered two genuine parser bugs (5-digit `PO-88412` regex truncation and `"no delay"` disqualifying confirmations), which were then fixed in `leadlock/parser.py`. Additional stress tests in `tests/test_audit_regressions.py` verify negation (`"not delayed 14 days"`), word numbers (`"two weeks late"`), ranges (`"3-5 days"`), and `DD/MM/YYYY` dates (`"19/01/2027"`).

| Corpus | PO / Event / ETA / Price Acc | Ambiguity F1 | Injection Block |
| :--- | :--- | :--- | :--- |
| Curated 100 emails | 100.0% / 100.0% / 100.0% / 100.0% | 1.000 (all 6 classes F1 = 1.000) | 100.0% (8 / 8) |
| 40-email regression corpus after tuning | 100.0% / 100.0% / 100.0% / 100.0% | 1.000 (all 6 classes F1 = 1.000) | 100.0% (5 / 5) |

## 4. Rust PyO3 Kernel Parity & Live Grafana k6 Load Test

### Compiled Rust vs. Pure Python (15 Paired Runs, 10,000 Rollouts Each)

Tested across 3 scenarios (`balanced_transfer_and_split`, `demand_surge_donor_stress`, `expedite_only_high_demand`) × 5 repeats with matched seeds on Python 3.12.16 / 4 vCPU Linux (observed speedup depends on Python runtime version and CPU; independent Python 3.13 runs measured ~10×):

- Python median: `629.81 ms` (mean `641.27 ± 77.15 ms`)
- Rust PyO3 median: `26.22 ms` (mean `27.04 ± 4.37 ms`)
- Speedup: `24.11×` median (range `19.76×-26.50×`) on this Python 3.12 Linux VM
- Parity: `0.168%` mean cost difference (`0.422%` max), `0.0009` max target stockout probability difference

### Live Grafana k6 Load Test (SQLite WAL, 4 vCPU, 12 VUs)

Traffic mix: 75% operational reads, 25% full decision pipeline (including 9,000 Rust critic rollouts). Threshold targets: `http_req_failed < 1%`, `leadlock_read_latency_ms p(95) < 150 ms`, `leadlock_decision_pipeline_ms p(95) < 600 ms`.

| Profile | Throughput & Errors | Read p50 / p95 | Decision p50 / p95 & Status |
| :--- | :--- | :--- | :--- |
| Baseline (1 worker) | 29.64 req/s · 0.00% (586/586 checks) | 114.83 ms / 651.34 ms | 327.49 ms / 519.99 ms; **FAILED** (exit 99: read p95 >= 150 ms) |
| Optimized (2 workers) | 48.44 req/s · 0.00% (933/933 checks) | 52.19 ms / 179.76 ms | 245.45 ms / 394.94 ms; **FAILED** (exit 99: read p95 179.76 ms >= 150 ms; decision p95 & error passed) |

In-process FastAPI end-to-end latency (30 sequential requests): `p50 169.06 ms`, `p95 242.13 ms`, `p99 259.65 ms`.

## 5. Honest Scope, Failures, and Limitations

1. **Nominal ML lift vs. simple PIT baselines**: Under completed-only point-in-time history and live-available features, DataCo's nominal late-delivery AUC (`0.7334`) is slightly below a simple PIT corridor/mode historical baseline (`0.7416`) and RandomForest (`0.7379`). On SCMS vendor POs, LightGBM lowers P50 MAE (`0.2447d` vs. `2.1607d` historical / `1.2500d` RF), while the sparse 2014-2015 late rate makes line-item ROC/PR-AUC noisy (`0.5047 / 0.0222`; distinct-order `0.6221 / 0.1011`). Online ACI's primary contribution is shock recovery, subject to real transit-time adaptation lag (`6.61d` on DataCo, `27.0d` on SCMS). Point-in-time controls enforce temporal ordering over available CSV columns rather than guaranteeing universal zero leakage across arbitrary external data.
2. **Outbox semantics vs. live third-party ERPs**: Lease-fenced CAS claims guarantee at-most-once local mirror balance mutation and reject concurrent duplicate retries. We do not claim universal production exactly-once delivery across external ERPs: if a worker crashes after a remote write succeeds before local commit, replaying after lease expiry deduplicates remotely only if the downstream ERP enforces `X-Idempotency-Key` (unverified on live Zoho Inventory, so live Zoho recovery requires a reconciliation lookup before replay).
3. **Unmet k6 read p95 threshold under SQLite WAL**: Moving from 1 to 2 workers cut read p95 by `72.4%` (`651.34 ms → 179.76 ms`) and kept decision p95 at `394.94 ms` with zero errors, but `179.76 ms` still misses the `< 150 ms` read SLO under concurrent SQLite WAL writes on 4 vCPUs. PostgreSQL connection pooling or dedicated read isolation is needed to clear `< 150 ms`.
4. **Simulated replay vs. production ROI**: The 365-day replay uses empirical DataCo delay pools paired with synthetic SKU economics and injected disruption emails; real financial ROI depends on tenant margins, MOQs, and supplier SLAs. When safety stock is increased on the baseline to match Leadlock's working capital (`$32.7k` vs `$32.9k`), simulated cost reduction is `47.73%` (compared to `80.08%` against the leaner standard ROP baseline).
5. **Offline parser and sandbox isolation**: Parser metrics cover deterministic offline NLP only (`live_llm_evaluated: false`). `zoho_sandbox` uses an in-memory mock isolated from `zoho_live`; live Zoho OAuth credentials were not tested against Zoho production servers in CI.
