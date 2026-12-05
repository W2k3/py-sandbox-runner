#!/usr/bin/env bash
# Start the API with a given MAX_CONCURRENCY, run one k6 scenario, stop the API,
# and check that no sandbox containers were left behind.
#   loadtest/run_bench.sh <scenario> <max_concurrency> [label]
# Extra server settings come from the environment (e.g. PER_CLIENT_CONCURRENCY).
set -euo pipefail
scenario=$1; conc=$2; label=${3:-c$conc}; port=8090
if [ "$scenario" = fair ]; then  # the benchmark-only keys from k6_execute.js
  export API_KEYS="attacker:bench-attacker-key-0000000000"
  for i in 1 2 3 4 5; do API_KEYS="$API_KEYS,honest$i:bench-honest-key-$i-000000000"; done
fi
cd "$(dirname "$0")/.."
MAX_CONCURRENCY=$conc LOG_LEVEL=WARNING .venv/bin/uvicorn --factory sandbox_runner.api:app_from_env \
  --port $port --no-access-log >"loadtest/results/server-$scenario-$label.log" 2>&1 &
server=$!
trap 'kill -INT $server 2>/dev/null; wait $server 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do curl -sf "localhost:$port/readyz" >/dev/null && break; sleep 0.2; done
k6 run -q -e SCENARIO="$scenario" -e LABEL="$label" -e BASE_URL="http://127.0.0.1:$port" loadtest/k6_execute.js || true
kill -INT $server; wait $server 2>/dev/null || true; trap - EXIT
echo "  leftover containers: $(docker ps -aq --filter label=app=sandbox-runner | wc -l | tr -d ' ')"
