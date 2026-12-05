import dataclasses
from pathlib import Path
from typing import Any

import pytest

from sandbox_runner.config import DEFAULT_LIMITS, SandboxLimits, Settings


def test_default_limits_match_threat_model() -> None:
    assert DEFAULT_LIMITS.cpu_nano == 500_000_000
    assert DEFAULT_LIMITS.memory == "128m"
    assert DEFAULT_LIMITS.pids == 64
    assert DEFAULT_LIMITS.timeout_s == 5.0
    assert DEFAULT_LIMITS.tmpfs_size == "16m"
    assert DEFAULT_LIMITS.max_code_bytes == 64 * 1024
    assert DEFAULT_LIMITS.max_output_bytes == 64 * 1024


def test_limits_are_immutable_after_creation() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        DEFAULT_LIMITS.pids = 10_000  # type: ignore[misc]


@pytest.mark.parametrize("field", ["cpu_nano", "pids", "max_code_bytes", "max_output_bytes"])
def test_non_positive_limit_is_rejected(field: str) -> None:
    kwargs: dict[str, Any] = {field: 0}
    with pytest.raises(ValueError, match=field):
        SandboxLimits(**kwargs)


def test_zero_timeout_is_rejected() -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        SandboxLimits(timeout_s=0)


def test_code_limit_above_kernel_arg_limit_is_rejected() -> None:
    with pytest.raises(ValueError, match="MAX_ARG_STRLEN"):
        SandboxLimits(max_code_bytes=200 * 1024)


def test_settings_from_empty_env_uses_defaults() -> None:
    assert Settings.from_env({}) == Settings()


def test_settings_read_from_environment_variables() -> None:
    settings = Settings.from_env(
        {
            "SANDBOX_IMAGE": "custom:1",
            "SECCOMP_PROFILE": "/etc/sb/seccomp.json",
            "MAX_CONCURRENCY": "8",
            "QUEUE_TIMEOUT_S": "1.5",
            "MAX_REQUEST_BYTES": "4096",
            "LOG_LEVEL": "debug",
            "LOG_RAW_CODE": "true",
        }
    )
    assert settings.sandbox_image == "custom:1"
    assert settings.seccomp_profile == Path("/etc/sb/seccomp.json")
    assert settings.max_concurrency == 8
    assert settings.queue_timeout_s == 1.5
    assert settings.max_request_bytes == 4096
    assert settings.log_level == "DEBUG"
    assert settings.log_raw_code is True


def test_malformed_env_value_fails_fast_with_clear_message() -> None:
    with pytest.raises(ValueError, match="invalid environment configuration"):
        Settings.from_env({"MAX_CONCURRENCY": "lots"})


def test_zero_concurrency_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_concurrency"):
        Settings.from_env({"MAX_CONCURRENCY": "0"})


def test_default_seccomp_profile_ships_inside_the_package() -> None:
    import sandbox_runner

    package_dir = Path(sandbox_runner.__file__).parent
    assert Settings().seccomp_profile == package_dir / "seccomp.json"
    assert Settings().seccomp_profile.is_file()


def test_v2_access_settings_from_env() -> None:
    settings = Settings.from_env(
        {
            "API_KEYS": "alice:" + "k" * 32,
            "PER_CLIENT_CONCURRENCY": "1",
            "RATE_LIMIT_PER_MINUTE": "30",
            "RATE_LIMIT_BURST": "5",
        }
    )
    assert settings.api_keys.client_for("k" * 32) == "alice"
    assert (settings.per_client_concurrency, settings.rate_limit_per_minute) == (1, 30)
    assert settings.rate_limit_burst == 5


def test_defaults_leave_auth_off_with_fair_share_on() -> None:
    settings = Settings()
    assert settings.api_keys.enabled is False
    assert settings.per_client_concurrency == 2


def test_bad_api_key_spec_fails_fast() -> None:
    with pytest.raises(ValueError, match="invalid environment configuration"):
        Settings.from_env({"API_KEYS": "alice:short"})


def test_settings_repr_never_contains_keys() -> None:
    key = "s" * 32
    assert key not in repr(Settings.from_env({"API_KEYS": f"alice:{key}"}))


def test_sandbox_runtime_from_env() -> None:
    assert Settings().sandbox_runtime is None
    assert Settings.from_env({"SANDBOX_RUNTIME": "runsc"}).sandbox_runtime == "runsc"
    assert Settings.from_env({"SANDBOX_RUNTIME": ""}).sandbox_runtime is None


def test_pool_size_from_env() -> None:
    assert Settings.from_env({}).pool_size == 0  # off by default (ADR 0015)
    assert Settings.from_env({"POOL_SIZE": "3"}).pool_size == 3


@pytest.mark.parametrize("size", [-1, 17])
def test_pool_size_out_of_range_rejected(size: int) -> None:
    with pytest.raises(ValueError, match="pool_size"):
        Settings(pool_size=size)
