# 13. Streaming output with Server-Sent Events (v2)

Status: accepted (2026-12-05)

`POST /v1/execute/stream` takes the same body as `/v1/execute` and answers with
`text/event-stream`:

```
event: stdout
data: {"text": "step 0\n"}

event: stderr
data: {"text": "warning"}

event: result
data: {...ExecuteResult...}
```

## Decisions
- **SSE over WebSockets**: one-way server→client is all we need; plain HTTP, works
  through proxies (`X-Accel-Buffering: no`, `Cache-Control: no-cache`).
- **Status codes decided before streaming**: auth (401), validation (422) and limits
  (429) happen before the first byte. Once streaming starts the status is 200, so an
  infrastructure failure appears as `termination_reason: "error"` in `result`.
- **Follow logs, don't attach**: `container.logs(follow=True)` includes earlier
  output and works on already-exited containers; attaching fails for fast runs.
  One daemon reader thread per stream, joined (2 s max) when the container stops.
- **Marker filter**: the memory-peak line is the last stderr line, so
  `telemetry.MarkerFilter` holds back only text that could still become the marker
  (at most a newline plus a partial marker) and releases it once proven otherwise.
  Tested at every chunk boundary.
- **Same answer both ways**: streamed text equals `result.stdout` / `result.stderr`
  (same caps, same marker removal); the `result` event carries the full result, so
  clients may ignore the chunks.
- **Run owned by a background task**: if the client disconnects, the run finishes,
  is audited and counted, and frees its slot and client share. Reader-thread errors
  are logged and never break a run.
- The playground uses `fetch` + `ReadableStream` (EventSource cannot POST) and
  appends text with `textContent` only.
