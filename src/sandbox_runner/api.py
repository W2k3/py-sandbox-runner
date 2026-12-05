"""HTTP API: a thin FastAPI layer over ``Executor``.

Run with:  uvicorn --factory sandbox_runner.api:app_from_env

The app is built by a factory (no module-level app or globals), so importing this
module does not touch Docker and tests can inject a mock executor. This module
never imports the Docker SDK: Docker knowledge stays in the executor.
"""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio.to_thread
from fastapi import FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import Request
from starlette.responses import Response

from sandbox_runner import __version__
from sandbox_runner.config import Settings
from sandbox_runner.executor import Executor, SandboxUnavailableError
from sandbox_runner.logging_config import configure_logging
from sandbox_runner.models import ExecuteRequest, ExecuteResult, TerminationReason

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger("sandbox_runner.audit")  # one record per run

_RETRY_AFTER_S = "1"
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
        logger.info(
            "sandbox-runner %s ready (image=%s, max_concurrency=%d)",
            __version__,
            settings.sandbox_image,
            settings.max_concurrency,
        )
        yield
        await anyio.to_thread.run_sync(executor.remove_leftovers)

    app = FastAPI(
        title="py-sandbox-runner",
        version=__version__,
        summary="Run untrusted Python/Bash code in hardened, single-use containers.",
        lifespan=lifespan,
        # Rejects larger bodies with 413 while they stream in, before JSON parsing,
        # whether or not the client sent a Content-Length.
        max_body_size=settings.max_request_bytes,
    )
    app.add_exception_handler(RequestValidationError, _validation_error_without_input)
    slots = asyncio.Semaphore(settings.max_concurrency)

    @app.post(
        "/v1/execute",
        response_model=ExecuteResult,
        responses={
            413: {"description": "Request body too large"},
            429: {"description": "All sandbox slots busy; retry after the Retry-After delay"},
            503: {"model": ExecuteResult, "description": "Sandbox infrastructure failure"},
        },
    )
    async def execute(request: ExecuteRequest, http_request: Request) -> Any:
        """Run code in a fresh sandbox and return its telemetry.

        A run that times out or is OOM-killed is still a 200: the sandbox worked.
        """
        try:
            await asyncio.wait_for(slots.acquire(), timeout=settings.queue_timeout_s)
        except TimeoutError:
            logger.warning(
                "rejected: sandbox capacity exhausted",
                extra={"fields": {"event": "rejected", "client_ip": _client_ip(http_request)}},
            )
            raise HTTPException(
                status_code=429,
                detail="sandbox capacity exhausted; retry shortly",
                headers={"Retry-After": _RETRY_AFTER_S},
            ) from None
        try:
            # The Docker SDK blocks: run it in a worker thread, not the event loop.
            result = await anyio.to_thread.run_sync(executor.execute, request)
        finally:
            slots.release()
        _audit(request, result, _client_ip(http_request), settings.log_raw_code)
        if result.termination_reason is TerminationReason.ERROR:
            return JSONResponse(status_code=503, content=result.model_dump(mode="json"))
        return result

    app.mount("/static", StaticFiles(directory=_STATIC_DIR), name="static")

    @app.middleware("http")
    async def page_security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers.update(_PAGE_SECURITY_HEADERS)
        return response

    @app.get("/", include_in_schema=False)
    async def playground() -> FileResponse:
        """Serve the browser playground."""
        return FileResponse(_STATIC_DIR / "index.html")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Liveness: the process is up and serving."""
        return {"status": "ok"}

    @app.get("/readyz", responses={503: {"description": "Docker or the image is unavailable"}})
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


def _audit(request: ExecuteRequest, result: ExecuteResult, client_ip: str, raw: bool) -> None:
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
        "client_ip": client_ip,
    }
    if raw:  # debug only (LOG_RAW_CODE): code may contain secrets
        fields["code"] = request.code
    audit_logger.info("run %s", result.termination_reason.value, extra={"fields": fields})
