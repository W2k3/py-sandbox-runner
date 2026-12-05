"""Threat: dangerous syscalls. Control: custom seccomp profile (Docker default + denials).

Each probe calls the syscall directly via libc, so nothing in Python can mask the
result. EPERM (1) is the errno our profile returns for a denied syscall.
"""

import pytest

from sandbox_runner.executor import Executor

from .conftest import run_python

EPERM = "1"

PROBE = """
import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
rc = {call}
print(rc, ctypes.get_errno())
"""


def _errno(executor: Executor, call: str) -> list[str]:
    return run_python(executor, PROBE.format(call=call)).stdout.split()


def test_ptrace_blocked_by_seccomp(executor: Executor) -> None:
    # PTRACE_TRACEME (0) is allowed by Docker's default profile; ours denies ptrace.
    assert _errno(executor, "libc.ptrace(0, 0, None, None)") == ["-1", EPERM]


def test_personality_blocked_by_seccomp(executor: Executor) -> None:
    # 0xffffffff only *queries* the persona: Docker's default profile allows it.
    assert _errno(executor, "libc.personality(ctypes.c_ulong(0xffffffff))") == ["-1", EPERM]


def test_mount_blocked(executor: Executor) -> None:
    call = "libc.mount(b'none', b'/tmp', b'tmpfs', 0, None)"
    assert _errno(executor, call) == ["-1", EPERM]


@pytest.mark.parametrize("flag", ["0x10000000", "0x00020000"])  # CLONE_NEWUSER, CLONE_NEWNS
def test_unshare_blocked(executor: Executor, flag: str) -> None:
    assert _errno(executor, f"libc.unshare({flag})") == ["-1", EPERM]


def test_keyctl_blocked(executor: Executor) -> None:
    call = "libc.syscall(219 if os.uname().machine == 'aarch64' else 250, 0, 0, 0, 0, 0)"
    assert _errno(executor, call) == ["-1", EPERM]
