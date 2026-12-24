import React from 'react'
import { useScene } from './Motion'
import { Performance } from './Comparison'
const replay = [
  ['static_erp', 211856, '91.19% fill · $22.4k stock'],
  ['tuned_rop_baseline', 143390, '94.74% fill · $24.9k stock'],
  ['unconstrained_heuristic_agent', 93558, '95/109 violations (87.16%) · scripted heuristic'],
  ['tuned_rop_equal_stock', 54658, '97.32% fill · $32.7k stock · equal-stock control'],
  ['conformal_milp_no_critic', 33083, '0/100 violations (by design) · $33.4k stock'],
  ['leadlock_fixed_balanced_arm', 30969, '0/104 violations (by design) · −6.39% · RL control'],
  ['leadlock_learned_bandit', 28569, '99.45% fill · $32.9k stock · −47.7% vs equal-stock ROP'],
]
export default function Benchmarks() {
  const [ref, progress] = useScene()
  return (
    <section className="chapter" id="benchmarks">
      <small>Benchmarks</small>
      <h2>Performance in controlled tests.</h2>
      <Performance />
      <h3>Throughput and latency</h3>
      <div className="compare" ref={ref} data-visible={progress > 0}>
        {[
          ['48.44 req/s', 'Throughput · 12 virtual users · 0.00% errors'],
          ['394.94ms', 'Decision pipeline p95 · below 600ms target', 394.94 / 600],
          ['179.76ms', 'SQLite WAL read p95 · above 150ms target', 179.76 / 150],
        ].map(([value, text, ratio]) => (
          <div key={value}>
            <strong>{value}</strong>
            <p>{text}</p>
            {ratio ? (
              <div className="latency-track" aria-hidden="true">
                <i style={{ width: ratio * 80 + '%' }} />
              </div>
            ) : (
              <div className="load-lanes" aria-hidden="true">
                {Array.from({ length: 12 }, (_, i) => (
                  <i key={i} style={{ animationDelay: i * 45 + 'ms' }} />
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
      <h3>Test methods and results</h3>
      <details>
        <summary>Controlled 5-Seed 365-Day Simulated Ablation</summary>
        <p>
          Median simulated cost and service outcomes across 8 policies, including an equal-stock ROP control
          ($32.7k vs $32.9k average stock). These results do not measure live customer ROI.
        </p>
        {replay.map(([name, value, outcome]) => (
          <div className="replay" key={name}>
            <code>{name}</code>
            <div>
              <div style={{ width: (value / 211856) * 100 + '%' }} />
            </div>
            <code>${value.toLocaleString('en-US')}</code>
            <span>{outcome}</span>
          </div>
        ))}
      </details>
      <details>
        <summary>Forecast coverage after supply shocks</summary>
        <p>
          DataCo · +3.5d shock · 34,552 test line items / 16,839 distinct orders. Static CP coverage fell to
          15.61%. Delayed online ACI recovered to 82.53% overall and 85.70% after adaptation. Lag was 6.61d /
          373 orders.
        </p>
        <p>
          USAID SCMS B2B · +14.0d shock · 915 line items / 292 distinct vendor POs. Static CP fell to 1.09%.
          Online ACI reached 63.57% overall and 67.31% after adaptation. Lag was 27.0d / 61 orders. LightGBM
          P50 MAE was 0.2447d versus 2.1607d historical and 1.2500d random forest.
        </p>
        <p>
          Page’s CUSUM detected drift in 100.0% of 200 controlled trials with 0.0% false alarms, 13.43 orders
          earlier than a 20-order rolling average.
        </p>
      </details>
      <details>
        <summary>Kernel parity, offline parsing and load tests</summary>
        <p>
          Rust PyO3 · 15 paired runs of 10,000 rollouts (Python 3.12, 4 vCPU Linux). Median 26.22ms versus
          Python 629.81ms (24.11× median speedup; speedup varies by Python version and CPU). Mean cost parity
          0.168%.
        </p>
        <p>
          Deterministic Offline NLP Parser (curated 100 + 40-email regression corpus after tuning) · 100%
          match for PO, event, ETA and price. Injection block rate 100% (8/8 and 5/5).{' '}
          <code>live_llm_evaluated: false</code>
        </p>
        <p>
          Live Grafana k6 · 12 virtual users, SQLite WAL, 2 workers. 48.44 req/s, 0.00% errors. Decision p95
          passed at 394.94ms. Reads missed the 150ms target at 179.76ms. Test PostgreSQL under your own
          workload before scaling.
        </p>
      </details>
      <p className="scope">
        The lease-fenced outbox limits local mirror updates to at most once. Verify remote idempotency before
        retrying live Zoho writes. Reconcile uncertain writes with the ERP first.
      </p>
    </section>
  )
}
