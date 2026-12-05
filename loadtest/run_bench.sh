#!/usr/bin/env bash
# Start the API with a given MAX_CONCURRENCY, run one k6 scenario, stop the API,
# and check that no sandbox containers were left behind.
#   loadtest/run_bench.sh <scenario> <max_concurrency>
set -euo pipefail
scenario=$1; conc=$2; port=8090
cd "$(dirname "$0")/.."
MAX_CONCURRENCY=$conc LOG_LEVEL=WARNING .venv/bin/uvicorn --factory sandbox_runner.api:app_from_env \
  --port $port --no-access-log >"loadtest/results/server-$scenario-c$conc.log" 2>&1 &
server=$!
trap 'kill -INT $server 2>/dev/null; wait $server 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do curl -sf "localhost:$port/readyz" >/dev/null && break; sleep 0.2; done
k6 run -q -e SCENARIO="$scenario" -e LABEL="c$conc" -e BASE_URL="http://127.0.0.1:$port" loadtest/k6_execute.js || true
kill -INT $server; wait $server 2>/dev/null || true; trap - EXIT
echo "  leftover containers: $(docker ps -aq --filter label=app=sandbox-runner | wc -l | tr -d ' ')"
