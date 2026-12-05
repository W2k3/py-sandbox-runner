"""Identify callers and keep each within its share (ADR 0011).

Pure logic, no FastAPI or Docker: the API layer calls these.

- ``ApiKeys``: maps a presented API key to a client id. Only SHA-256 digests of the
  keys are kept, and every comparison uses ``hmac.compare_digest`` against every
  stored key, so response time does not reveal how much of a key was right.
- ``ClientLimiter``: per-client concurrency share plus a token-bucket rate limit,
  so one client cannot occupy every sandbox slot (the v0.1.0 hostile-mix finding).
"""

import hashlib
import hmac
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field

MIN_KEY_LENGTH = 24
_PRUNE_INTERVAL_S = 60.0


def _digest(key: str) -> bytes:
    return hashlib.sha256(key.encode("utf-8")).digest()


@dataclass(frozen=True)
class ApiKeys:
    """API keys, stored as SHA-256 digests. No keys means authentication is off."""

    _entries: tuple[tuple[bytes, str], ...] = ()

    @classmethod
    def parse(cls, spec: str) -> "ApiKeys":
        """Parse ``"client_id:key,client_id:key"``; raise ``ValueError`` if malformed."""
        entries: list[tuple[bytes, str]] = []
        clients: set[str] = set()
        for item in (part.strip() for part in spec.split(",")):
            if not item:
                continue
            client, sep, key = item.partition(":")
            client = client.strip()
            if not sep:
                raise ValueError("API_KEYS entries must look like client_id:key")
            if not client:
                raise ValueError("API_KEYS entry has an empty client_id")
            if len(key) < MIN_KEY_LENGTH:
                raise ValueError(
                    f"API key for {client!r} must be at least {MIN_KEY_LENGTH} characters"
                )
            digest = _digest(key)
            if client in clients:
                raise ValueError(f"API_KEYS has a duplicate client {client!r}")
            if any(hmac.compare_digest(digest, d) for d, _ in entries):
                raise ValueError(f"API_KEYS has a duplicate key (client {client!r})")
            clients.add(client)
            entries.append((digest, client))
        return cls(tuple(entries))

    @property
    def enabled(self) -> bool:
        """Whether any key is configured (if not, the API is open)."""
        return bool(self._entries)

    def client_for(self, presented: str) -> str | None:
        """Return the client id owning ``presented``, or ``None``."""
        digest = _digest(presented)
        found: str | None = None
        for stored, client in self._entries:  # no early exit: same time for any key
            if hmac.compare_digest(digest, stored):
                found = client
        return found

    def __repr__(self) -> str:
        """Show client ids only, never digests."""
        return f"ApiKeys(clients={[c for _, c in self._entries]})"


@dataclass(frozen=True)
class Rejection:
    """Why a client was refused, and when it may retry."""

    reason: str
    retry_after_s: int


@dataclass
class _ClientState:
    tokens: float
    updated: float
    in_flight: int = 0


@dataclass
class ClientLimiter:
    """Per-client concurrency share and token-bucket rate limit.

    Not thread-safe by design: the API calls it only from the event loop thread,
    with no ``await`` between check and update.
    """

    concurrency: int
    per_minute: int
    burst: int
    clock: Callable[[], float] = time.monotonic
    _clients: dict[str, _ClientState] = field(default_factory=dict)
    _last_prune: float | None = None

    def __post_init__(self) -> None:
        """Reject limits that would refuse every request."""
        if min(self.concurrency, self.per_minute, self.burst) < 1:
            raise ValueError("per-client limits must be >= 1")

    @property
    def _rate_per_s(self) -> float:
        return self.per_minute / 60.0

    def try_acquire(self, client: str) -> Rejection | None:
        """Admit one run for ``client`` (return ``None``) or say why not."""
        now = self.clock()
        self._maybe_prune(now)
        state = self._clients.get(client)
        if state is None:
            state = self._clients[client] = _ClientState(tokens=self.burst, updated=now)
        self._refill(state, now)

        if state.in_flight >= self.concurrency:
            return Rejection("client concurrency limit reached", retry_after_s=1)
        if state.tokens < 1:
            wait = (1 - state.tokens) / self._rate_per_s
            return Rejection("client rate limit exceeded", retry_after_s=math.ceil(wait - 1e-9))
        state.tokens -= 1
        state.in_flight += 1
        return None

    def release(self, client: str) -> None:
        """Mark one of ``client``'s runs as finished."""
        state = self._clients.get(client)
        if state is None or state.in_flight == 0:
            raise RuntimeError(f"release without acquire for {client!r}")
        state.in_flight -= 1

    def tracked_clients(self) -> int:
        """How many clients currently have state (for tests and metrics)."""
        return len(self._clients)

    def _refill(self, state: _ClientState, now: float) -> None:
        elapsed = max(0.0, now - state.updated)
        state.tokens = min(float(self.burst), state.tokens + elapsed * self._rate_per_s)
        state.updated = now

    def _maybe_prune(self, now: float) -> None:
        """Forget idle clients whose bucket is full again, so memory stays bounded."""
        if self._last_prune is None:
            self._last_prune = now
            return
        if now - self._last_prune < _PRUNE_INTERVAL_S:
            return
        self._last_prune = now
        for client, state in list(self._clients.items()):
            self._refill(state, now)
            if state.in_flight == 0 and state.tokens >= self.burst:
                del self._clients[client]
