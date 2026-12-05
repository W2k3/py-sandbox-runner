# 7. Web playground

Status: accepted (2026-12-05)

## Decisions
- **Plain HTML/CSS/JS** in `src/sandbox_runner/static/`, served by FastAPI
  (`/` and `/static/*`). No framework, no build step, no CDN.
- **Layout**: editor + presets left, result right, session enforcement log below.
  Badge colours: completed = green, timeout = amber, oom_killed = red, error = grey.
- **Results on completion**, not streamed (WebSocket/SSE is v2).
- **Presets** (each says what the attack is and which control blocks it):
  Hello world, Fork bomb (`pids_limit`), Infinite loop (CPU quota + deadline),
  Memory hog (128 MiB, swap off), Network probe (`network_mode=none`), Disk write
  (read-only root + noexec 16 MiB tmpfs), Privilege check (UID 65534, no caps,
  no-new-privileges, seccomp), Output flood (64 KiB cap + deadline).

## XSS: sandbox output is untrusted
1. Output is inserted only with `textContent`; a unit test fails if `app.js` ever
   contains `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write` or `eval(`.
2. Strict CSP on the playground (`default-src 'self'`, no inline script, no framing),
   plus `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.
Verified in headless Chrome: a run printing `<img src=x onerror=alert(1)>` renders as text.

## Lesson recorded
The fork-bomb preset and test originally ended in ~15 ms because the parent shell
exited at once and the container stopped before the bomb grew. Both now keep the
parent alive and the test asserts "Resource temporarily unavailable" (limit hit).
