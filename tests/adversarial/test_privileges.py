"""Threat: privilege escalation.

Controls: UID/GID 65534 (nobody), cap_drop=["ALL"], no-new-privileges.
"""

import pytest

from sandbox_runner.executor import Executor

from .conftest import run_bash, run_python


def _status_field(executor: Executor, field: str) -> str:
    code = (
        f"print([l.split()[1] for l in open('/proc/self/status') if l.startswith('{field}:')][0])"
    )
    return run_python(executor, code).stdout.strip()


def test_runs_as_nobody(executor: Executor) -> None:
    assert run_bash(executor, "id -u; id -g").stdout.split() == ["65534", "65534"]


@pytest.mark.parametrize("field", ["CapEff", "CapPrm", "CapInh", "CapBnd", "CapAmb"])
def test_no_capabilities_present(executor: Executor, field: str) -> None:
    # CapBnd (bounding set) is the one that proves cap_drop: a non-root user already
    # has CapEff=0, but without cap_drop the bounding set still holds Docker's defaults.
    assert int(_status_field(executor, field), 16) == 0


def test_no_new_privileges_flag_is_set(executor: Executor) -> None:
    assert _status_field(executor, "NoNewPrivs") == "1"


def test_sudo_and_su_are_unavailable(executor: Executor) -> None:
    result = run_bash(executor, "command -v sudo su || echo none")
    assert result.stdout.strip() == "none"


def test_no_setuid_binaries_exist(executor: Executor) -> None:
    result = run_bash(executor, "find / -xdev -perm /6000 -type f 2>/dev/null | wc -l")
    assert result.stdout.strip() == "0"
