# 11. Authentication and per-client fair share (v2)

Status: accepted (2026-12-05)

## Problem
v0.1.0's hostile benchmark (ADR 0009): hostile code holds a slot for the full 5 s
deadline, so one client could fill every slot and lock others out. Isolation held;
availability did not. Fair limits need to know *who* is calling.

## Authentication
- `API_KEYS="client_id:key,client_id:key"`; keys >= 24 characters; malformed or
  duplicate entries fail at start-up.
- Sent as `Authorization: Bearer <key>`. Missing or wrong → **401** with
  `WWW-Authenticate: Bearer`. Auth runs before body validation, so unauthenticated
  callers get no validation feedback.
- Only SHA-256 digests are kept in memory; lookup compares the digest with **every**
  stored digest using `hmac.compare_digest` (no early exit), so timing reveals nothing
  about which key or how much of it matched.
- Applies to `/v1/execute`. Health checks, docs and the playground page stay open
  (the playground has a key field, kept in `sessionStorage` only).
- **No keys configured = auth off** (local development), a WARNING at start-up, and
  clients identified as `ip:<address>`.

## Per-client limits (`access.ClientLimiter`)
1. **Concurrency share** `PER_CLIENT_CONCURRENCY` (default 2 of 4 slots): a client's
   extra requests get 429 at once, without waiting for or holding a global slot.
2. **Token bucket** `RATE_LIMIT_PER_MINUTE` (60) / `RATE_LIMIT_BURST` (10); 429 with a
   `Retry-After` computed from the refill time. A concurrency rejection spends no token.
Order: auth (401) → validation (422) → client limits (429) → global slot (429).
Idle clients whose bucket is full are forgotten, so memory stays bounded.
Audit records and rejection logs now carry `client_id`.

## Evidence (k6 `fair` scenario, 1 min, same laptop as ADR 0009)
One attacker key with 15 VUs sending only infinite loops / fork bombs as fast as
possible; five honest keys, 1 VU each, normal code with 1 s think time.

| Server config | Honest requests refused | Honest p95 |
|---|---|---|
| v0.1.0 behaviour (no share, no rate limit) | 66.3% | 667 ms |
| share only (2 per client) | 0.0% | 242 ms |
| v2 defaults (share 2 + 60/min, burst 10) | 0.0% | 323 ms |

0 containers left after each run. A first run wrongly showed 37% refusals under the
defaults: the benchmark gave two VUs the same key (k6's `__VU` is global across
scenarios), and the rate limiter correctly throttled that client. Each honest client
is now its own scenario.

## Limits of this design
- Many attacker *keys* (or IPs when auth is off) still add up; the global cap holds,
  but issuing keys is the real control. Keys are static config, no rotation API yet.
- Limits are per process (one instance per daemon, ADR 0006).
- Rejected requests still cost a little CPU; at ~3,000 req/s of spam the server kept
  serving honest clients, but a reverse proxy should rate-limit by IP in production.
