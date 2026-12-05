// k6 load tests for py-sandbox-runner.
//
//   k6 run -e SCENARIO=cold    loadtest/k6_execute.js   # container start latency
//   k6 run -e SCENARIO=ramp    loadtest/k6_execute.js   # throughput under load
//   k6 run -e SCENARIO=hostile loadtest/k6_execute.js   # attacks + normal traffic
//   k6 run -e SCENARIO=fair    loadtest/k6_execute.js   # 1 attacker vs 5 honest clients
//     (fair needs the server started with BENCH_API_KEYS below as API_KEYS)
//
// Optional: -e BASE_URL=http://127.0.0.1:8000 (default). Start the API first and
// check afterwards that no containers are left:
//   docker ps -aq --filter label=app=sandbox-runner
import http from "k6/http";
import { check, sleep } from "k6";
import { Rate, Trend } from "k6/metrics";

const BASE_URL = __ENV.BASE_URL || "http://127.0.0.1:8000";
const SCENARIO = __ENV.SCENARIO || "cold";

// 429 is designed back-pressure, not a failure: it is counted separately.
http.setResponseCallback(http.expectedStatuses(200, 429));
const rejected = new Rate("rejected_429");
const sandboxMs = new Trend("sandbox_duration_ms", true); // server-reported run time

const PAYLOADS = {
  normal: { language: "python", code: 'print("hi")', expect: "completed" },
  loop: { language: "python", code: "while True: pass", expect: "timeout" },
  forkbomb: { language: "bash", code: ":(){ :|:& };:\nsleep 2", expect: "completed|timeout" },
};

// Benchmark-only keys (never use these anywhere real). run_bench.sh sets API_KEYS.
export const BENCH_KEYS = {
  attacker: "bench-attacker-key-0000000000",
  ...Object.fromEntries([1, 2, 3, 4, 5].map((i) => [`honest${i}`, `bench-honest-key-${i}-000000000`])),
};

const SCENARIOS = {
  cold: {
    executor: "per-vu-iterations", vus: 1, iterations: 60, maxDuration: "5m",
  },
  ramp: {
    executor: "ramping-vus", startVUs: 1, gracefulRampDown: "10s",
    stages: [{ duration: "2m", target: 50 }, { duration: "15s", target: 50 }],
  },
  hostile: {
    executor: "constant-vus", vus: 20, duration: "1m",
  },
};

// One scenario per honest client: k6's __VU numbers VUs across *all* scenarios,
// so mapping VU -> key would make two VUs share a key (an earlier bug here).
const FAIR = {
  attacker: { executor: "constant-vus", vus: 15, duration: "1m", exec: "attacker" },
  ...Object.fromEntries([1, 2, 3, 4, 5].map((i) => [`honest${i}`, {
    executor: "constant-vus", vus: 1, duration: "1m", exec: "honest",
    env: { CLIENT_KEY: BENCH_KEYS[`honest${i}`] },
  }])),
};

export const options = {
  scenarios: SCENARIO === "fair" ? FAIR : { [SCENARIO]: SCENARIOS[SCENARIO] },
  thresholds: {
    http_req_failed: ["rate<0.01"], // excludes intended 429s
    checks: ["rate>0.99"],
    // Sub-metrics per kind, so the summary can report honest vs attacker 429 rates.
    "rejected_429{kind:normal}": ["rate>=0"],
    "rejected_429{kind:loop}": ["rate>=0"],
    // Latency SLOs set from the first measurements on an M2 laptop (ADR 0009):
    // cold p95 was 118 ms -> target 300 ms; under load p95 was 600-700 ms at c4
    // (most of it the up-to-0.5 s wait for a slot) -> target 1000 ms.
    "http_req_duration{kind:normal,status:200}": [SCENARIO === "cold" ? "p(95)<300" : "p(95)<1000"],
  },
  summaryTrendStats: ["min", "med", "avg", "p(90)", "p(95)", "p(99)", "max"],
};

function pickKind() {
  if (SCENARIO !== "hostile") return "normal";
  const r = Math.random();
  return r < 0.2 ? "loop" : r < 0.3 ? "forkbomb" : "normal";
}

export default function () {
  send(pickKind(), null);
}

export function attacker() {
  send(Math.random() < 0.67 ? "loop" : "forkbomb", BENCH_KEYS.attacker);
}

export function honest() {
  send("normal", __ENV.CLIENT_KEY);
  sleep(1); // think time: an honest client stays under the rate limit
}

function send(kind, key) {
  const { expect, ...body } = PAYLOADS[kind];
  const headers = { "Content-Type": "application/json" };
  if (key) headers.Authorization = `Bearer ${key}`;
  const res = http.post(`${BASE_URL}/v1/execute`, JSON.stringify(body), {
    headers,
    tags: { kind },
    timeout: "30s",
  });
  rejected.add(res.status === 429, { kind });
  if (res.status !== 200) return;
  const result = res.json();
  sandboxMs.add(result.duration_ms, { kind });
  check(result, {
    [`${kind}: expected termination`]: (r) => new RegExp(`^(${expect})$`).test(r.termination_reason),
    ...(kind === "normal" ? { "normal: correct output": (r) => r.stdout === "hi\n" } : {}),
  });
}

export function handleSummary(data) {
  const name = `loadtest/results/${SCENARIO}-${__ENV.LABEL || "run"}.json`;
  return { [name]: JSON.stringify(data, null, 2), stdout: textSummary(data) };
}

function textSummary(data) {
  const m = data.metrics;
  const fmt = (metric, stat) => (metric && metric.values[stat] !== undefined ? metric.values[stat].toFixed(0) : "-");
  const dur = m["http_req_duration{kind:normal,status:200}"] || m.http_req_duration;
  const lines = [
    `scenario=${SCENARIO} label=${__ENV.LABEL || "run"}`,
    `  requests: ${m.http_reqs.values.count}  (${m.http_reqs.values.rate.toFixed(2)} req/s)`,
    `  429 rate: ${(m.rejected_429.values.rate * 100).toFixed(1)}%   failed: ${(m.http_req_failed.values.rate * 100).toFixed(2)}%   checks: ${(m.checks ? m.checks.values.rate * 100 : 0).toFixed(2)}%`,
    ...(m["rejected_429{kind:normal}"] ? [`  honest (normal) 429 rate: ${(m["rejected_429{kind:normal}"].values.rate * 100).toFixed(1)}%   attacker 429 rate: ${(((m["rejected_429{kind:loop}"]?.values.rate ?? 0) * 100)).toFixed(1)}%`] : []),
    `  normal 200 latency ms: p50=${fmt(dur, "med")} p95=${fmt(dur, "p(95)")} p99=${fmt(dur, "p(99)")} max=${fmt(dur, "max")}`,
    `  sandbox run ms (server): p50=${fmt(m.sandbox_duration_ms, "med")} p95=${fmt(m.sandbox_duration_ms, "p(95)")}`,
    `  thresholds: ${Object.entries(data.metrics).flatMap(([k, v]) => Object.entries(v.thresholds || {}).map(([t, r]) => `${k} ${t} ${r.ok ? "OK" : "FAIL"}`)).join("; ")}`,
  ];
  return lines.join("\n") + "\n";
}
