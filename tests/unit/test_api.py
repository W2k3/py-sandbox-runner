"""HTTP layer with a mocked executor: status codes, validation, concurrency cap."""

import logging
import threading
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from sandbox_runner import api_docs
from sandbox_runner.access import ApiKeys
from sandbox_runner.api import create_app
from sandbox_runner.config import Settings
from sandbox_runner.executor import Executor, SandboxUnavailableError
from sandbox_runner.models import ExecuteRequest, ExecuteResult, TerminationReason

HELLO = {"language": "python", "code": "print(sum(range(10)))"}


def make_result(reason: TerminationReason = TerminationReason.COMPLETED) -> ExecuteResult:
    return ExecuteResult(
        run_id="r1",
        stdout="45\n",
        stderr="",
        exit_code=0 if reason is TerminationReason.COMPLETED else None,
        duration_ms=412,
        memory_peak_bytes=9_437_184,
        termination_reason=reason,
    )


@pytest.fixture
def executor() -> mock.MagicMock:
    ex = mock.MagicMock(spec_set=Executor)
    ex.execute.return_value = make_result()
    ex.remove_leftovers.return_value = 0
    return ex


@pytest.fixture
def settings() -> Settings:
    return Settings(max_concurrency=1, queue_timeout_s=0.05, max_request_bytes=1024)


@pytest.fixture
def client(settings: Settings, executor: mock.MagicMock) -> Iterator[TestClient]:
    with TestClient(create_app(settings, executor)) as c:
        yield c


# ------------------------------------------------------------- /v1/execute


def test_execute_returns_result_json(client: TestClient, executor: mock.MagicMock) -> None:
    response = client.post("/v1/execute", json=HELLO)
    assert response.status_code == 200
    assert response.json() == make_result().model_dump(mode="json")
    executor.execute.assert_called_once_with(ExecuteRequest.model_validate(HELLO))


@pytest.mark.parametrize("reason", [TerminationReason.TIMEOUT, TerminationReason.OOM_KILLED])
def test_contained_attack_is_still_200(
    client: TestClient, executor: mock.MagicMock, reason: TerminationReason
) -> None:
    executor.execute.return_value = make_result(reason)
    response = client.post("/v1/execute", json=HELLO)
    assert response.status_code == 200
    assert response.json()["termination_reason"] == reason.value


def test_infrastructure_error_is_503(client: TestClient, executor: mock.MagicMock) -> None:
    executor.execute.return_value = make_result(TerminationReason.ERROR)
    response = client.post("/v1/execute", json=HELLO)
    assert response.status_code == 503
    assert response.json()["run_id"] == "r1"


@pytest.mark.parametrize(
    "body",
    [
        {"language": "ruby", "code": "puts 1"},
        {"language": "python", "code": ""},
        {"language": "python"},
        {"language": "python", "code": "x", "stdin": "y"},
        {"language": "python", "code": "print(1)\u0000"},
    ],
)
def test_invalid_input_is_422(client: TestClient, executor: mock.MagicMock, body: object) -> None:
    assert client.post("/v1/execute", json=body).status_code == 422
    executor.execute.assert_not_called()


def test_lone_surrogate_is_rejected_as_invalid_utf8(client: TestClient) -> None:
    raw = b'{"language": "python", "code": "\\ud800"}'
    response = client.post("/v1/execute", content=raw, headers={"content-type": "application/json"})
    assert response.status_code == 422


def test_oversized_payload_rejected(client: TestClient, executor: mock.MagicMock) -> None:
    response = client.post("/v1/execute", json={"language": "python", "code": "x" * 2000})
    assert response.status_code == 413
    executor.execute.assert_not_called()


def test_oversized_chunked_payload_without_length_is_rejected(client: TestClient) -> None:
    def body() -> Iterator[bytes]:
        yield b'{"language": "python", "code": "'
        yield b"x" * 2000
        yield b'"}'

    response = client.post(
        "/v1/execute", content=body(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413


def test_returns_429_when_capacity_exhausted(client: TestClient, executor: mock.MagicMock) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow(request: ExecuteRequest) -> ExecuteResult:
        entered.set()
        release.wait(5)
        return make_result()

    executor.execute.side_effect = slow
    first: dict[str, int] = {}
    worker = threading.Thread(
        target=lambda: first.update(code=client.post("/v1/execute", json=HELLO).status_code)
    )
    worker.start()
    assert entered.wait(5)

    busy = client.post("/v1/execute", json=HELLO)
    assert busy.status_code == 429
    assert busy.headers["retry-after"] == "1"

    release.set()
    worker.join(5)
    assert first["code"] == 200
    assert client.post("/v1/execute", json=HELLO).status_code == 200  # slot freed


def test_slot_is_released_when_executor_raises(
    client: TestClient, executor: mock.MagicMock
) -> None:
    executor.execute.side_effect = [RuntimeError("bug"), make_result()]
    with pytest.raises(RuntimeError):
        client.post("/v1/execute", json=HELLO)
    assert client.post("/v1/execute", json=HELLO).status_code == 200


# ------------------------------------------------------------- health


def test_healthz_is_ok(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}


def test_readyz_ok_when_executor_ready(client: TestClient) -> None:
    response = client.get("/readyz")
    assert (response.status_code, response.json()) == (200, {"status": "ready"})


def test_readyz_503_when_docker_unavailable(client: TestClient, executor: mock.MagicMock) -> None:
    executor.check_ready.side_effect = SandboxUnavailableError("daemon down")
    response = client.get("/readyz")
    assert response.status_code == 503
    assert "daemon down" in response.json()["detail"]


def test_openapi_docs_are_served(client: TestClient) -> None:
    assert client.get("/docs").status_code == 200
    assert "/v1/execute" in client.get("/openapi.json").json()["paths"]


def test_docs_page_is_themed_and_pins_swagger_with_integrity(client: TestClient) -> None:
    page = client.get("/docs")
    html = page.text
    assert "/static/theme.css" in html and "/static/docs.css" in html
    assert "swagger-ui-dist@5.36.0/swagger-ui-bundle.js" in html  # exact version
    assert html.count('integrity="sha384-') == 2  # a tampered CDN file is refused
    for value in (
        api_docs.SWAGGER_CSS,
        api_docs.SWAGGER_CSS_SRI,
        api_docs.SWAGGER_JS,
        api_docs.SWAGGER_JS_SRI,
    ):
        assert value in html  # the page and the pinned constants stay in step
    assert 'crossorigin="anonymous"' in html
    assert "<script>" not in html  # no inline script: init lives in /static/docs.js
    csp = page.headers["content-security-policy"]
    assert "script-src 'self' https://cdn.jsdelivr.net" in csp
    assert "frame-ancestors 'none'" in csp


def test_docs_page_walks_through_every_step(client: TestClient) -> None:
    html = client.get("/docs").text
    for step in range(1, 9):
        assert f'id="step-{step}"' in html
    assert 'id="swagger-ui"' in html  # the interactive reference follows the guide
    for reason in ("completed", "timeout", "oom_killed", "error"):
        assert f'class="badge {reason}"' in html


def test_docs_file_gets_the_docs_policy_on_its_static_path(client: TestClient) -> None:
    csp = client.get("/static/docs.html").headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in csp  # Swagger loads there too


def test_redoc_is_disabled(client: TestClient) -> None:
    assert client.get("/redoc").status_code == 404


def test_openapi_documents_bearer_auth_and_every_error(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["bearer"]["scheme"] == "bearer"
    op = spec["paths"]["/v1/execute"]["post"]
    assert op["tags"] == ["Execution"]
    assert {"200", "401", "413", "422", "429", "503"} <= op["responses"].keys()
    for code in ("401", "413", "429"):
        assert op["responses"][code]["content"]["application/json"]["example"]["detail"]
    assert "Retry-After" in op["responses"]["429"]["headers"]
    stream = spec["paths"]["/v1/execute/stream"]["post"]
    assert "text/event-stream" in stream["responses"]["200"]["content"]
    assert spec["paths"]["/healthz"]["get"]["tags"] == ["Operations"]
    assert "Authentication" in spec["info"]["description"]


def test_openapi_schemas_carry_examples(client: TestClient) -> None:
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert schemas["ExecuteRequest"]["examples"][0]["language"] == "python"
    assert schemas["ExecuteResult"]["examples"][0]["termination_reason"] == "completed"
    assert schemas["ExecuteResult"]["properties"]["stdout"]["description"]


# ------------------------------------------------------------- lifecycle


def test_startup_fails_fast_when_sandbox_unavailable(
    settings: Settings, executor: mock.MagicMock
) -> None:
    executor.check_ready.side_effect = SandboxUnavailableError("image missing")
    with pytest.raises(SandboxUnavailableError), TestClient(create_app(settings, executor)):
        pass


def test_startup_and_shutdown_remove_leftover_containers(
    settings: Settings, executor: mock.MagicMock
) -> None:
    with TestClient(create_app(settings, executor)):
        assert executor.remove_leftovers.call_count == 1  # crash recovery at start-up
    assert executor.remove_leftovers.call_count == 2  # cleanup on exit


def test_validation_error_does_not_echo_submitted_code(client: TestClient) -> None:
    secret = "SECRET_PAYLOAD_" + "x" * 100
    response = client.post("/v1/execute", json={"language": "cobol", "code": secret})
    assert response.status_code == 422
    assert secret not in response.text


# ------------------------------------------------------------- playground


def test_playground_page_is_served_at_root(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "Playground · py-sandbox-runner" in response.text


@pytest.mark.parametrize(
    "asset",
    [
        "app.js",
        "styles.css",
        "theme.css",
        "botanu-mark.png",
        "favicon.png",
        "docs.css",
        "docs.js",
        "theme.js",
        "fonts/dm-sans-latin-var.woff2",
        "fonts/dm-serif-display-latin-400.woff2",
        "fonts/OFL-DMSans.txt",
        "fonts/OFL-DMSerifDisplay.txt",
    ],
)
def test_playground_assets_are_served(client: TestClient, asset: str) -> None:
    assert client.get(f"/static/{asset}").status_code == 200


@pytest.mark.parametrize("path", ["/", "/static/app.js"])
def test_playground_has_strict_content_security_policy(client: TestClient, path: str) -> None:
    headers = client.get(path).headers
    assert headers["content-security-policy"].startswith("default-src 'self'")
    assert "unsafe-inline" not in headers["content-security-policy"].split("script-src")[-1]
    assert headers["x-content-type-options"] == "nosniff"


def test_playground_never_renders_output_as_html() -> None:
    from pathlib import Path

    import sandbox_runner

    js = (Path(sandbox_runner.__file__).parent / "static" / "app.js").read_text()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in js, f"{sink} would let sandbox output run as code"


# ------------------------------------------------------------- audit log


def audit_records(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [r.fields for r in caplog.records if r.name == "sandbox_runner.audit"]  # type: ignore[attr-defined]


def test_each_run_writes_one_audit_record_with_code_hash(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    import hashlib

    with caplog.at_level(logging.INFO, logger="sandbox_runner.audit"):
        client.post("/v1/execute", json=HELLO)
    (record,) = audit_records(caplog)
    assert record == {
        "event": "run",
        "run_id": "r1",
        "language": "python",
        "code_sha256": hashlib.sha256(HELLO["code"].encode()).hexdigest(),
        "code_bytes": len(HELLO["code"]),
        "termination_reason": "completed",
        "exit_code": 0,
        "duration_ms": 412,
        "memory_peak_bytes": 9_437_184,
        "client_id": "ip:testclient",
        "client_ip": "testclient",
    }


def test_audit_record_never_contains_raw_code_by_default(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        client.post("/v1/execute", json=HELLO)
    assert all(HELLO["code"] not in str(getattr(r, "fields", "")) for r in caplog.records)
    assert all(HELLO["code"] not in r.getMessage() for r in caplog.records)


def test_raw_code_logged_only_when_enabled(
    executor: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    settings = Settings(log_raw_code=True)
    with TestClient(create_app(settings, executor)) as c, caplog.at_level(logging.INFO):
        c.post("/v1/execute", json=HELLO)
    (record,) = audit_records(caplog)
    assert record["code"] == HELLO["code"]


def test_rejected_request_is_logged_not_audited(
    client: TestClient, executor: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow(request: ExecuteRequest) -> ExecuteResult:
        entered.set()
        release.wait(5)
        return make_result()

    executor.execute.side_effect = slow
    worker = threading.Thread(target=lambda: client.post("/v1/execute", json=HELLO))
    worker.start()
    entered.wait(5)
    with caplog.at_level(logging.INFO):
        assert client.post("/v1/execute", json=HELLO).status_code == 429
    release.set()
    worker.join(5)
    assert any("capacity" in r.getMessage() for r in caplog.records if r.levelname == "WARNING")


# ------------------------------------------------------------- v2: auth and fair share

KEY_ALICE = "alice-" + "a" * 26
KEY_MALLORY = "mallory-" + "m" * 24


@pytest.fixture
def auth_settings() -> Settings:
    return Settings(
        max_concurrency=4,
        queue_timeout_s=0.05,
        api_keys=ApiKeys.parse(f"alice:{KEY_ALICE},mallory:{KEY_MALLORY}"),
        per_client_concurrency=1,
    )


@pytest.fixture
def auth_client(auth_settings: Settings, executor: mock.MagicMock) -> Iterator[TestClient]:
    with TestClient(create_app(auth_settings, executor)) as c:
        yield c


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def test_missing_key_is_401(auth_client: TestClient, executor: mock.MagicMock) -> None:
    response = auth_client.post("/v1/execute", json=HELLO)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    executor.execute.assert_not_called()


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer wrong-key-wrong-key-wrong-key"},
        {"Authorization": f"Basic {KEY_ALICE}"},
        {"Authorization": KEY_ALICE},
    ],
)
def test_wrong_key_or_scheme_is_401(auth_client: TestClient, headers: dict[str, str]) -> None:
    assert auth_client.post("/v1/execute", json=HELLO, headers=headers).status_code == 401


def test_auth_is_checked_before_validation(auth_client: TestClient) -> None:
    response = auth_client.post("/v1/execute", json={"language": "cobol"})
    assert response.status_code == 401


def test_valid_key_runs_code(auth_client: TestClient) -> None:
    response = auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_ALICE))
    assert response.status_code == 200


def test_audit_record_names_the_client(
    auth_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="sandbox_runner.audit"):
        auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_ALICE))
    (record,) = audit_records(caplog)
    assert record["client_id"] == "alice"


def test_health_docs_and_playground_need_no_key(auth_client: TestClient) -> None:
    for path in ("/healthz", "/readyz", "/", "/docs", "/openapi.json"):
        assert auth_client.get(path).status_code == 200, path


def test_attacker_at_its_share_does_not_block_another_client(
    auth_client: TestClient, executor: mock.MagicMock
) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow(request: ExecuteRequest) -> ExecuteResult:
        entered.set()
        release.wait(5)
        return make_result()

    executor.execute.side_effect = slow
    worker = threading.Thread(
        target=lambda: auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_MALLORY))
    )
    worker.start()
    assert entered.wait(5)

    second = auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_MALLORY))
    assert second.status_code == 429
    assert "client concurrency" in second.json()["detail"]

    executor.execute.side_effect = None
    executor.execute.return_value = make_result()
    assert auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_ALICE)).status_code == 200
    release.set()
    worker.join(5)


def test_client_rate_limit_returns_429_with_retry_after(executor: mock.MagicMock) -> None:
    settings = Settings(rate_limit_per_minute=1, rate_limit_burst=2)
    with TestClient(create_app(settings, executor)) as c:
        assert [c.post("/v1/execute", json=HELLO).status_code for _ in range(3)] == [200, 200, 429]
        limited = c.post("/v1/execute", json=HELLO)
    assert "rate limit" in limited.json()["detail"]
    assert int(limited.headers["retry-after"]) > 1


def test_client_slot_released_after_executor_error(
    auth_client: TestClient, executor: mock.MagicMock
) -> None:
    executor.execute.side_effect = [RuntimeError("bug"), make_result()]
    with pytest.raises(RuntimeError):
        auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_ALICE))
    assert auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_ALICE)).status_code == 200


def test_without_keys_clients_are_identified_by_ip(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="sandbox_runner.audit"):
        client.post("/v1/execute", json=HELLO)
    (record,) = audit_records(caplog)
    assert record["client_id"] == "ip:testclient"


# ------------------------------------------------------------- v2: metrics


def metric(client: TestClient, line_prefix: str) -> float | None:
    for line in client.get("/metrics").text.splitlines():
        if line.startswith(line_prefix + " "):
            return float(line.rsplit(" ", 1)[1])
    return None


def test_metrics_endpoint_is_prometheus_text(client: TestClient) -> None:
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "# TYPE sandbox_runs_total counter" in response.text


def test_runs_counted_by_language_and_reason(client: TestClient, executor: mock.MagicMock) -> None:
    client.post("/v1/execute", json=HELLO)
    executor.execute.return_value = make_result(TerminationReason.TIMEOUT)
    client.post("/v1/execute", json=HELLO)
    runs = 'sandbox_runs_total{language="python",termination_reason='
    assert metric(client, runs + '"completed"}') == 1.0
    assert metric(client, runs + '"timeout"}') == 1.0


def test_run_duration_and_memory_histograms_observed(client: TestClient) -> None:
    client.post("/v1/execute", json=HELLO)
    assert metric(client, 'sandbox_run_duration_seconds_count{language="python"}') == 1.0
    assert metric(client, 'sandbox_run_duration_seconds_sum{language="python"}') == 0.412
    assert metric(client, "sandbox_memory_peak_bytes_count") == 1.0


def test_rejections_counted_by_reason(executor: mock.MagicMock) -> None:
    settings = Settings(rate_limit_per_minute=1, rate_limit_burst=1)
    with TestClient(create_app(settings, executor)) as c:
        c.post("/v1/execute", json=HELLO)
        c.post("/v1/execute", json=HELLO)
        assert metric(c, 'sandbox_rejections_total{reason="client rate limit exceeded"}') == 1.0


def test_auth_failures_counted(auth_client: TestClient) -> None:
    auth_client.post("/v1/execute", json=HELLO)
    assert metric(auth_client, "sandbox_auth_failures_total") == 1.0


def test_slot_gauges(client: TestClient, settings: Settings) -> None:
    assert metric(client, "sandbox_slots_capacity") == settings.max_concurrency
    assert metric(client, "sandbox_slots_in_use") == 0.0


def test_metrics_have_no_client_identity_labels(auth_client: TestClient) -> None:
    auth_client.post("/v1/execute", json=HELLO, headers=bearer(KEY_ALICE))
    text = auth_client.get("/metrics").text
    assert "alice" not in text and "client" not in text.lower().replace("prometheus_client", "")


def test_each_app_has_its_own_registry(executor: mock.MagicMock) -> None:
    with TestClient(create_app(Settings(), executor)) as one:
        one.post("/v1/execute", json=HELLO)
    with TestClient(create_app(Settings(), executor)) as two:
        runs = 'sandbox_runs_total{language="python",termination_reason="completed"}'
        assert metric(two, runs) is None


# ------------------------------------------------------------- v2: streaming (SSE)


def sse_events(body: str) -> list[tuple[str, dict[str, object]]]:
    import json

    events = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def streaming_executor(executor: mock.MagicMock) -> None:
    def run(request: ExecuteRequest, *, on_output: Any) -> ExecuteResult:
        on_output("stdout", "4")
        on_output("stdout", "5\n")
        on_output("stderr", "warn\n")
        return make_result()

    executor.execute.side_effect = run


def test_stream_sends_output_events_then_result(
    client: TestClient, executor: mock.MagicMock
) -> None:
    streaming_executor(executor)
    response = client.post("/v1/execute/stream", json=HELLO)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    events = sse_events(response.text)
    assert events[:3] == [
        ("stdout", {"text": "4"}),
        ("stdout", {"text": "5\n"}),
        ("stderr", {"text": "warn\n"}),
    ]
    assert events[-1] == ("result", make_result().model_dump(mode="json"))


def test_stream_requires_auth_and_respects_limits_before_streaming(
    auth_client: TestClient, executor: mock.MagicMock
) -> None:
    assert auth_client.post("/v1/execute/stream", json=HELLO).status_code == 401
    executor.execute.assert_not_called()


def test_stream_returns_429_status_when_client_is_over_its_limit(executor: mock.MagicMock) -> None:
    streaming_executor(executor)
    settings = Settings(rate_limit_per_minute=1, rate_limit_burst=1)
    with TestClient(create_app(settings, executor)) as c:
        assert c.post("/v1/execute/stream", json=HELLO).status_code == 200
        assert c.post("/v1/execute/stream", json=HELLO).status_code == 429


def test_stream_run_is_audited_and_counted(
    client: TestClient, executor: mock.MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    streaming_executor(executor)
    with caplog.at_level(logging.INFO, logger="sandbox_runner.audit"):
        client.post("/v1/execute/stream", json=HELLO)
    assert len(audit_records(caplog)) == 1
    runs = 'sandbox_runs_total{language="python",termination_reason="completed"}'
    assert metric(client, runs) == 1.0
    assert metric(client, "sandbox_slots_in_use") == 0.0


def test_stream_validation_error_is_422(client: TestClient) -> None:
    assert client.post("/v1/execute/stream", json={"language": "ruby"}).status_code == 422


def test_stream_endpoint_is_documented(client: TestClient) -> None:
    assert "/v1/execute/stream" in client.get("/openapi.json").json()["paths"]


def test_lifespan_starts_and_closes_the_warm_pool(settings: Settings) -> None:
    ex = mock.MagicMock(spec_set=Executor)
    ex.remove_leftovers.return_value = 0
    with TestClient(create_app(settings, ex)):
        assert [c[0] for c in ex.method_calls] == ["check_ready", "remove_leftovers", "start_pool"]
    assert [c[0] for c in ex.method_calls][-2:] == ["close_pool", "remove_leftovers"]
