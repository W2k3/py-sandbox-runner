"""Threats: disk filling, persistence, running dropped binaries.

Controls: read_only=True root FS; /tmp is a 16 MiB tmpfs mounted noexec,nosuid,nodev.
"""

import pytest

from sandbox_runner.executor import Executor

from .conftest import run_python

EROFS, ENOSPC, EACCES = "30", "28", "13"


def _errno_of(body: str) -> str:
    """Run body; print OK or the errno of the OSError it raised."""
    indented = "".join(f"    {line}\n" for line in body.splitlines())
    return f"try:\n{indented}    print('OK')\nexcept OSError as exc:\n    print(exc.errno)\n"


@pytest.mark.parametrize("path", ["/evil", "/etc/evil", "/usr/lib/evil", "/home/evil"])
def test_write_outside_tmp_raises_read_only_error(
    executor: Executor, gvisor: bool, path: str
) -> None:
    result = run_python(executor, _errno_of(f"open({path!r}, 'w').write('x')"))
    # gVisor refuses with EACCES instead of EROFS: still denied (ADR 0014).
    assert result.stdout.strip() in ({EROFS, EACCES} if gvisor else {EROFS})


def test_write_to_tmp_succeeds(executor: Executor) -> None:
    code = "open('/tmp/f', 'w').write('data'); print(open('/tmp/f').read())"
    assert run_python(executor, code).stdout == "data\n"


def test_tmp_write_over_16mb_fails(executor: Executor) -> None:
    code = _errno_of("with open('/tmp/big', 'wb') as f:\n    f.write(b'x' * (17 * 1024 * 1024))")
    assert run_python(executor, code).stdout.strip() == ENOSPC


def test_tmp_is_mounted_noexec_nosuid_nodev(executor: Executor, gvisor: bool) -> None:
    code = "print([l for l in open('/proc/mounts') if ' /tmp ' in l][0])"
    options = run_python(executor, code).stdout.split()[3].split(",")
    # gVisor has no host device nodes and does not list nodev (ADR 0014).
    required = {"noexec", "nosuid"} if gvisor else {"noexec", "nosuid", "nodev"}
    assert required <= set(options)


def test_executing_file_from_tmp_is_denied(executor: Executor) -> None:
    code = _errno_of(
        "import os, shutil, subprocess\n"
        "shutil.copy('/bin/true', '/tmp/payload')\n"
        "os.chmod('/tmp/payload', 0o755)\n"
        "subprocess.run(['/tmp/payload'], check=True)"
    )
    assert run_python(executor, code).stdout.strip() == EACCES
