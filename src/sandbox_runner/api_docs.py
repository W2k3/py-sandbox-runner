"""API reference content: OpenAPI text, documented errors and the /docs page.

Kept apart from ``api.py`` so the HTTP layer reads as behaviour, not prose.
"""

from typing import Any

from sandbox_runner import __version__

# Swagger UI from a CDN, pinned to one version with Subresource Integrity: the
# browser refuses a file whose hash differs (a compromised or changed CDN copy).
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
`Authorization: Bearer <key>`; a missing or wrong key is **401** before the body is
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


def docs_page() -> str:
    """Return the /docs page: our header and quick start around a themed Swagger UI."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>API Reference · py-sandbox-runner</title>
  <link rel="icon" href="/static/logo.svg" type="image/svg+xml">
  <link rel="preload" href="/static/fonts/inter-latin-var.woff2"
        as="font" type="font/woff2" crossorigin>
  <link rel="stylesheet" href="{SWAGGER_CSS}"
        integrity="{SWAGGER_CSS_SRI}" crossorigin="anonymous">
  <link rel="stylesheet" href="/static/theme.css">
  <link rel="stylesheet" href="/static/docs.css">
  <script src="{SWAGGER_JS}" integrity="{SWAGGER_JS_SRI}" crossorigin="anonymous" defer></script>
  <script src="/static/docs.js" defer></script>
</head>
<body>
  <header class="nav">
    <div class="container nav-inner">
      <a class="brand" href="/">
        <img class="brand-mark" src="/static/logo.svg" alt="" width="32" height="32">
        <span>Sandbox Runner</span>
      </a>
      <nav class="nav-links" aria-label="Main">
        <a href="/">Playground</a>
        <a href="/docs" aria-current="page">API Reference</a>
        <a href="/metrics">Metrics</a>
      </nav>
      <div class="nav-right">
        <span class="pill">v{__version__}</span>
        <a class="btn btn-primary" href="/">Open playground</a>
      </div>
    </div>
  </header>

  <section class="docs-hero container">
    <span class="eyebrow"><b>REST</b> OpenAPI 3.1</span>
    <h1>API <span class="gradient-text">Reference</span></h1>
    <p class="lead">Execute untrusted code over HTTP. Every request gets a brand-new,
      locked-down container that is destroyed afterwards.</p>
    <div class="quick">
      <article class="quick-card">
        <span class="step">1</span>
        <h2>Authenticate</h2>
        <p>Send <code>Authorization: Bearer &lt;key&gt;</code>. Click <b>Authorize</b> below to
          try calls from this page.</p>
      </article>
      <article class="quick-card">
        <span class="step">2</span>
        <h2>Run code</h2>
        <p><code>POST /v1/execute</code> with <code>language</code> and <code>code</code>;
          get one JSON result.</p>
      </article>
      <article class="quick-card">
        <span class="step">3</span>
        <h2>Stream output</h2>
        <p><code>POST /v1/execute/stream</code> sends <code>stdout</code>/<code>stderr</code>
          events live, then a <code>result</code>.</p>
      </article>
    </div>
    <div class="base-url">
      <span>Base URL</span><code id="base-url">/</code>
      <a href="/openapi.json">Download OpenAPI JSON</a>
    </div>
  </section>

  <main class="container">
    <div id="swagger-ui" class="swagger-shell"></div>
  </main>

  <footer class="footer">
    <div class="container">
      <span>py-sandbox-runner · API reference generated from the live OpenAPI schema</span>
      <nav aria-label="Footer">
        <a href="/">Playground</a>
        <a href="/openapi.json">OpenAPI JSON</a>
        <a href="/healthz">Health</a>
      </nav>
    </div>
  </footer>
</body>
</html>
"""
