/**
 * Leadlock Grafana k6 Load Test
 *
 * Tests the live FastAPI + Rust PyO3 + SQLite/Postgres control plane under concurrent virtual users:
 *   - Setup: signs up an isolated tenant workspace, seeds multi-warehouse data, and mints a scoped API key
 *   - Mixed traffic:
 *       75% fast operational reads (/v1/dashboard/summary, /v1/proposals, /v1/audit/master-data, /v1/graph/blast-radius)
 *       25% heavy Neuro-Symbolic write path (POST /v1/signals/email -> Parse -> Conformal ML -> MILP -> 9k Rust Critic -> Policy Gate)
 *   - Enforces strict SLO thresholds: < 1% HTTP error rate, p(95) reads < 150ms, p(95) decision pipeline < 600ms
 */
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Trend } from 'k6/metrics';

const BASE_URL = __ENV.LEADLOCK_BASE_URL || 'http://127.0.0.1:8011';

const readLatency = new Trend('leadlock_read_latency_ms', true);
const decisionLatency = new Trend('leadlock_decision_pipeline_ms', true);

export const options = {
  scenarios: {
    mixed_ops_load: {
      executor: 'ramping-vus',
      startVUs: 2,
      stages: [
        { duration: '3s', target: 8 },
        { duration: '10s', target: 12 },
        { duration: '2s', target: 0 },
      ],
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
    leadlock_read_latency_ms: ['p(95)<150'],
    leadlock_decision_pipeline_ms: ['p(95)<600'],
  },
};

export function setup() {
  const email = `k6-${Date.now()}@leadlock.io`;
  const su = http.post(
    `${BASE_URL}/v1/auth/signup`,
    JSON.stringify({
      email,
      password: 'k6password123',
      full_name: 'k6 Load Tester',
      workspace_name: 'k6 Load Workspace',
    }),
    { headers: { 'Content-Type': 'application/json' } }
  );
  check(su, { 'signup 201': (r) => r.status === 201 });
  const token = su.json('access_token');
  const authHeaders = {
    Authorization: `Bearer ${token}`,
    'Content-Type': 'application/json',
  };

  const seed = http.post(`${BASE_URL}/v1/demo/seed`, null, { headers: authHeaders });
  check(seed, { 'seed 200': (r) => r.status === 200 });

  const keyRes = http.post(
    `${BASE_URL}/v1/auth/api-keys`,
    JSON.stringify({ name: 'k6-runner', role: 'buyer' }),
    { headers: authHeaders }
  );
  check(keyRes, { 'api-key 201': (r) => r.status === 201 });
  return { apiKey: keyRes.json('api_key') };
}

export default function (data) {
  const headers = {
    'X-API-Key': data.apiKey,
    'Content-Type': 'application/json',
  };

  const roll = Math.random();
  if (roll < 0.75) {
    const routes = [
      '/v1/dashboard/summary',
      '/v1/proposals',
      '/v1/audit/master-data',
      '/v1/graph/blast-radius?country=China',
    ];
    const path = routes[Math.floor(Math.random() * routes.length)];
    const res = http.get(`${BASE_URL}${path}`, { headers });
    readLatency.add(res.timings.duration);
    check(res, { 'read 200': (r) => r.status === 200 });
  } else {
    const slip = 7 + (__ITER % 8);
    const res = http.post(
      `${BASE_URL}/v1/signals/email`,
      JSON.stringify({
        raw_text: `PO-2026-0891 delayed ${slip} days at port; shipping 40 pcs Friday, remaining 60 delayed ${slip} days.`,
        idempotency_key: `k6-${__VU}-${__ITER}-${Date.now()}`,
        prefer_llm: false,
      }),
      { headers }
    );
    decisionLatency.add(res.timings.duration);
    check(res, {
      'decision 200': (r) => r.status === 200,
      'zero contract violations': (r) =>
        r.status === 200 && r.json('mitigation_plan.constraint_violations').length === 0,
    });
  }
  sleep(0.05);
}
