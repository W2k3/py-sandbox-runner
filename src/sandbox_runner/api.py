"""HTTP API: a thin FastAPI layer over ``Executor``.

Run with:  uvicorn --factory sandbox_runner.api:app_from_env

The app is built by a factory (no module-level app or globals), so importing this
module does not touch Docker and tests can inject a mock executor. This module
never imports the Docker SDK: Docker knowledge stays in the executor.
"""

import asyncio
import functools
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, NoReturn

import anyio.to_thread
from fastapi import Depends, FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from starlette.requests import Request
from starlette.responses import Response

from sandbox_runner import __version__, api_docs
from sandbox_runner.access import ClientLimiter
from sandbox_runner.config import Settings
from sandbox_runner.executor import Executor, OutputCallback, SandboxUnavailableError
from sandbox_runner.logging_config import configure_logging
from sandbox_runner.metrics import CONTENT_TYPE, Metrics
from sandbox_runner.models import ExecuteRequest, ExecuteResult, TerminationReason

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("sandbox_runner.audit")  # one record per run

_RETRY_AFTER_S = 1
_STATIC_DIR = Path(__file__).parent / "static"

# Playground pages: scripts/styles only from this origin, no inline script, no
# framing. Defence in depth on top of rendering sandbox output as text only.
_PAGE_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def create_app(settings: Settings, executor: Executor) -> FastAPI:
    """Build the FastAPI app around an injected executor."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            await anyio.to_thread.run_sync(executor.check_ready)
        except SandboxUnavailableError as exc:
            logger.critical("start-up check failed, refusing to start: %s", exc)
            raise
        await anyio.to_thread.run_sync(executor.remove_leftovers)  # crash recovery
        executor.start_pool()  # no-op unless POOL_SIZE > 0; fills in the background
        if not settings.api_keys.enabled:
            logger.warning(
                "API_KEYS is not set: authentication is OFF. Fine for local use on "
                "127.0.0.1; never expose this service without keys."
            )
        logger.info(
            "sandbox-runner %s ready (image=%s, max_concurrency=%d, per_client=%d, "
            "pool=%d, auth=%s)",
            __version__,
            settings.sandbox_image,
            settings.max_concurrency,
            settings.per_client_concurrency,
            settings.pool_size,
            "on" if settings.api_keys.enabled else "off",
        )
        yield
        await anyio.to_thread.run_sync(executor.close_pool)
        await anyio.to_thread.run_sync(executor.remove_leftovers)

    app = FastAPI(
        title="py-sandbox-runner",
        version=__version__,
        summary="Run untrusted Python/Bash code in hardened, single-use containers.",
        description=api_docs.DESCRIPTION,
        openapi_tags=api_docs.TAGS,
        docs_url=None,  # replaced by the themed page below
        redoc_url=None,
        lifespan=lifespan,
        # Rejects larger bodies with 413 while they stream in, before JSON parsing,
        # whether or not the client sent a Content-Length.
        max_body_size=settings.max_request_bytes,
    )
    app.add_exception_handler(RequestValidationError, _validation_error_without_input)
    slots = asyncio.Semaphore(settings.max_concurrency)
    metrics = Metrics(settings.max_concurrency)
    limiter = ClientLimiter(
        concurrency=settings.per_client_concurrency,
        per_minute=settings.rate_limit_per_minute,
        burst=settings.rate_limit_burst,
    )

    # HTTPBearer documents the scheme in OpenAPI (Swagger's Authorize button);
    # auto_error=False so a missing key is our own 401, and only when keys are set.
    bearer = HTTPBearer(
        auto_error=False,
        scheme_name="bearer",
        description="API key from `API_KEYS`, sent as `Authorization: Bearer <key>`.",
    )

    def authenticate(
        http_request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> str:
        """Return the caller's client id; 401 if keys are configured and none match."""
        if not settings.api_keys.enabled:
            return f"ip:{_client_ip(http_request)}"
        client = (
            settings.api_keys.client_for(credentials.credentials.strip())
            if credentials is not None
            else None
        )
        if client is None:
            metrics.auth_failures.inc()
            raise HTTPException(
                status_code=401,
                detail="missing or invalid API key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return client

    async def admit(client_id: str, http_request: Request) -> None:
        """Take the client's share and a global slot, or raise 429. Pair with ``run``."""
        rejection = limiter.try_acquire(client_id)
        if rejection is not None:
            metrics.rejections.labels(rejection.reason).inc()
            _reject(client_id, http_request, rejection.reason, rejection.retry_after_s)
        try:
            await asyncio.wait_for(slots.acquire(), timeout=settings.queue_timeout_s)
        except TimeoutError:
            limiter.release(client_id)
            metrics.rejections.labels("sandbox capacity exhausted").inc()
            _reject(client_id, http_request, "sandbox capacity exhausted", _RETRY_AFTER_S)
        metrics.slots_in_use.inc()

    async def run(
        request: ExecuteRequest,
        client_id: str,
        http_request: Request,
        on_output: OutputCallback | None = None,
    ) -> ExecuteResult:
        """Execute an admitted request; always gives the slot and share back."""
        call = (
            functools.partial(executor.execute, request, on_output=on_output)
            if on_output
            else functools.partial(executor.execute, request)
        )
        try:
            # The Docker SDK blocks: run it in a worker thread, not the event loop.
            result = await anyio.to_thread.run_sync(call)
        finally:
            slots.release()
            metrics.slots_in_use.dec()
            limiter.release(client_id)
        metrics.observe_run(request.language, result)
        _audit(request, result, client_id, _client_ip(http_request), settings.log_raw_code)
        return result

    background: set[asyncio.Task[ExecuteResult]] = set()  # strong refs to running streams

    @app.post(
        "/v1/execute",
        response_model=ExecuteResult,
        tags=["Execution"],
        summary="Run code and wait for the result",
        responses={
            200: {"description": "The run finished: completed, timed out or OOM-killed."},
            401: api_docs.UNAUTHORIZED,
            413: api_docs.TOO_LARGE,
            422: api_docs.VALIDATION,
            429: api_docs.BUSY,
            503: {
                "model": ExecuteResult,
                "description": "Sandbox infrastructure failure (`termination_reason: error`); "
                "your code may not have run.",
            },
        },
    )
    async def execute(
        request: ExecuteRequest,
        http_request: Request,
        client_id: str = Depends(authenticate),
    ) -> Any:
        """Run code in a fresh sandbox and return its telemetry.

        A run that times out or is OOM-killed is still a 200: the sandbox worked.
        """
        await admit(client_id, http_request)
        result = await run(request, client_id, http_request)
        if result.termination_reason is TerminationReason.ERROR:
            return JSONResponse(status_code=503, content=result.model_dump(mode="json"))
        return result

    @app.post(
        "/v1/execute/stream",
        tags=["Execution"],
        summary="Run code and stream its output live (SSE)",
        responses={
            200: {
                "content": {
                    "text/event-stream": {
                        "example": 'event: stdout\ndata: {"text": "step 0\\n"}\n\n'
                        'event: result\ndata: {"run_id": "…", "termination_reason": '
                        '"completed", "exit_code": 0, "...": "..."}\n\n'
                    }
                },
                "description": "Server-Sent Events: `stdout`/`stderr` events with "
                '`{"text": ...}` as output arrives, then one `result` event '
                "(an ExecuteResult; infrastructure errors appear as "
                '`termination_reason: "error"`).',
            },
            401: api_docs.UNAUTHORIZED,
            413: api_docs.TOO_LARGE,
            422: api_docs.VALIDATION,
            429: api_docs.BUSY,
        },
    )
    async def execute_stream(
        request: ExecuteRequest,
        http_request: Request,
        client_id: str = Depends(authenticate),
    ) -> StreamingResponse:
        """Run code and stream its output live (Server-Sent Events).

        Auth and limits are decided before streaming starts, so they keep their real
        status codes. The run belongs to a background task: if the client
        disconnects, the run still finishes, is audited and frees its slot.
        """
        await admit(client_id, http_request)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()

        def on_output(stream: str, text: str) -> None:  # called from reader threads
            loop.call_soon_threadsafe(queue.put_nowait, (stream, text))

        async def run_then_close() -> ExecuteResult:
            try:
                return await run(request, client_id, http_request, on_output)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(run_then_close())
        background.add(task)
        task.add_done_callback(background.discard)

        async def events() -> AsyncIterator[str]:
            while (item := await queue.get()) is not None:
                yield _sse(item[0], {"text": item[1]})
            result = await task
            yield _sse("result", result.model_dump(mode="json"))

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    @app.middleware("http")
    async def page_security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        path = request.url.path
        if path in ("/docs", "/static/docs.html"):
            response.headers.update(api_docs.DOCS_SECURITY_HEADERS)
        elif path == "/" or path.startswith("/static/"):
            response.headers.update(_PAGE_SECURITY_HEADERS)
        return response

    @app.get("/docs", include_in_schema=False)
    async def docs() -> FileResponse:
        """Step-by-step guide plus the themed Swagger UI reference."""
        return FileResponse(_STATIC_DIR / "docs.html")

    @app.get("/", include_in_schema=False)
    async def playground() -> FileResponse:
        """Serve the browser playground."""
        return FileResponse(_STATIC_DIR / "index.html")

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        """Prometheus scrape endpoint (no client identities, no secrets)."""
        return Response(content=metrics.render(), media_type=CONTENT_TYPE)

    @app.get("/healthz", tags=["Operations"], summary="Liveness probe")
    async def healthz() -> dict[str, str]:
        """Liveness: the process is up and serving."""
        return {"status": "ok"}

    @app.get(
        "/readyz",
        tags=["Operations"],
        summary="Readiness probe",
        responses={
            503: {
                "description": "Docker or the sandbox image is unavailable",
                "content": {
                    "application/json": {"example": {"detail": "Docker daemon not reachable: ..."}}
                },
            }
        },
    )
    async def readyz() -> dict[str, str]:
        """Readiness: Docker reachable and sandbox image present."""
        try:
            await anyio.to_thread.run_sync(executor.check_ready)
        except SandboxUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "ready"}

    return app


def app_from_env() -> FastAPI:
    """Build the app for uvicorn from environment variables and a real Docker client."""
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    return create_app(settings, Executor.from_env(settings))


async def _validation_error_without_input(request: Request, exc: Exception) -> JSONResponse:
    """422 response that never echoes the submitted input back.

    FastAPI's default includes each invalid value: that reflects untrusted code to
    the client and crashes on values JSON cannot encode (e.g. a lone surrogate).
    """
    if not isinstance(exc, RequestValidationError):  # registered only for this type
        raise exc
    errors = [{k: v for k, v in e.items() if k not in {"input", "ctx"}} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _reject(client_id: str, http_request: Request, reason: str, retry_after_s: int) -> NoReturn:
    """Log a refused request and raise 429 with ``Retry-After``."""
    logger.warning(
        "rejected: %s",
        reason,
        extra={
            "fields": {
                "event": "rejected",
                "reason": reason,
                "client_id": client_id,
                "client_ip": _client_ip(http_request),
            }
        },
    )
    raise HTTPException(
        status_code=429,
        detail=f"{reason}; retry shortly",
        headers={"Retry-After": str(retry_after_s)},
    )


def _audit(
    request: ExecuteRequest, result: ExecuteResult, client_id: str, client_ip: str, raw: bool
) -> None:
    """Write the audit record: who ran what, and what happened (Ch 4 "Logging")."""
    code_bytes = request.code.encode("utf-8")
    fields: dict[str, Any] = {
        "event": "run",
        "run_id": result.run_id,
        "language": request.language.value,
        "code_sha256": hashlib.sha256(code_bytes).hexdigest(),
        "code_bytes": len(code_bytes),
        "termination_reason": result.termination_reason.value,
        "exit_code": result.exit_code,
        "duration_ms": result.duration_ms,
        "memory_peak_bytes": result.memory_peak_bytes,
        "client_id": client_id,
        "client_ip": client_ip,
    }
    if raw:  # debug only (LOG_RAW_CODE): code may contain secrets
        fields["code"] = request.code
    audit_logger.info("run %s", result.termination_reason.value, extra={"fields": fields})


def _sse(event: str, data: dict[str, Any]) -> str:
    """One Server-Sent Event; JSON escapes newlines, so data is a single line."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
