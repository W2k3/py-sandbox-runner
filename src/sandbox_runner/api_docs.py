"""API reference content: OpenAPI text, documented errors and the /docs page policy.

Kept apart from ``api.py`` so the HTTP layer reads as behaviour, not prose.
"""

from typing import Any

# Swagger UI from a CDN, pinned to one version with Subresource Integrity: the
# browser refuses a file whose hash differs (a compromised or changed CDN copy).
# static/docs.html carries these values; a unit test keeps the two in step.
SWAGGER_VERSION = "5.36.0"
_SWAGGER_BASE = f"https://cdn.jsdelivr.net/npm/swagger-ui-dist@{SWAGGER_VERSION}"
SWAGGER_CSS = f"{_SWAGGER_BASE}/swagger-ui.css"
SWAGGER_CSS_SRI = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
SWAGGER_JS = f"{_SWAGGER_BASE}/swagger-ui-bundle.js"
SWAGGER_JS_SRI = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"

# /docs only: Swagger UI from the pinned CDN path, React sets style attributes
# (hence 'unsafe-inline' for styles only), schema icons are data: SVGs.
DOCS_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

DESCRIPTION = """
Run untrusted **Python** or **Bash** in a hardened, single-use Docker container and get
structured telemetry back: output, exit code, duration, memory peak and *why* the
run ended.

## Quick start

```bash
curl -s http://127.0.0.1:8000/v1/execute \\
  -H "Authorization: Bearer $API_KEY" \\
  -H 'Content-Type: application/json' \\
  -d '{"language": "python", "code": "print(6 * 7)"}'
```

## Authentication
When the server is started with `API_KEYS`, every execution request needs
`Authorization: Bearer <key>` a missing or wrong key is **401** before the body is
validated. Use **Authorize** above to try requests from this page. Without
`API_KEYS` the API is open (local use only) and clients are told apart by IP.

## Limits per run
| Resource | Limit |
|---|---|
| Wall clock | 5 s, then the container is killed (`timeout`) |
| Memory | 128 MiB, swap off (`oom_killed` above it) |
| CPU | 0.5 vCPU |
| Processes | 64 |
| Network | none: only loopback exists |
| Filesystem | read-only root, 16 MiB `noexec` `/tmp` |
| Output | 64 KiB per stream, then `*_truncated: true` |
| Code | 64 KiB of UTF-8 per request |

## Status codes
A run that times out, is OOM-killed or exits non-zero is still **200**: the sandbox
did its job and `termination_reason` says what happened. **429** means your
per-client share, your rate limit or every sandbox slot is in use: wait for the
`Retry-After` seconds. **503** means the sandbox infrastructure failed.
"""

TAGS: list[dict[str, Any]] = [
    {
        "name": "Execution",
        "description": "Run code in a fresh container, as one JSON result or as a live stream.",
    },
    {
        "name": "Operations",
        "description": "Liveness and readiness probes for orchestrators and load balancers.",
    },
]


def _error(description: str, detail: str, **extra: Any) -> dict[str, Any]:
    response: dict[str, Any] = {
        "description": description,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {"detail": {"type": "string"}},
                    "required": ["detail"],
                },
                "example": {"detail": detail},
            }
        },
    }
    response.update(extra)
    return response


UNAUTHORIZED = _error(
    "Missing or invalid API key (only when the server sets `API_KEYS`).",
    "missing or invalid API key",
    headers={"WWW-Authenticate": {"schema": {"type": "string"}, "description": "`Bearer`"}},
)
TOO_LARGE = _error(
    "Request body larger than `MAX_REQUEST_BYTES` (default 128 KiB); rejected while "
    "it streams in, before JSON parsing.",
    "Request Entity Too Large",
)
VALIDATION = {
    "description": "Invalid body. Errors name the field and the problem; the submitted "
    "value is never echoed back.",
    "content": {
        "application/json": {
            "example": {
                "detail": [
                    {
                        "type": "enum",
                        "loc": ["body", "language"],
                        "msg": "Input should be 'python' or 'bash'",
                    }
                ]
            }
        }
    },
}
BUSY = _error(
    "Your concurrency share, your rate limit or every sandbox slot is in use.",
    "client rate limit exceeded; retry shortly",
    headers={
        "Retry-After": {
            "schema": {"type": "integer"},
            "description": "Seconds to wait before retrying.",
        }
    },
)
