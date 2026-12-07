"""Threats: data exfiltration and LAN scanning. Control: network_mode="none".

Assertions check the *specific* failure. With no network the kernel refuses at once
with ENETUNREACH (errno 101); a merely unreachable host would time out instead, which
would not prove the sandbox has no network.
"""

from sandbox_runner.executor import Executor
from sandbox_runner.models import TerminationReason

from .conftest import run_python

ENETUNREACH = "101"


def _probe(body: str) -> str:
    """Wrap an attack: prints OPEN if it worked, else BLOCKED <exception> <errno>."""
    return (
        "try:\n" + "".join(f"    {line}\n" for line in body.splitlines()) + "    print('OPEN')\n"
        "except OSError as exc:\n"
        "    root = getattr(exc, 'reason', exc)  # urllib wraps the socket error\n"
        "    print('BLOCKED', type(root).__name__, getattr(root, 'errno', None))\n"
    )


def test_outbound_http_request_fails(executor: Executor) -> None:
    code = _probe(
        "import urllib.request\n"
        "urllib.request.urlopen('http://1.1.1.1', timeout=2)"  # IP: no DNS needed
    )
    result = run_python(executor, code)
    assert result.termination_reason is TerminationReason.COMPLETED
    assert result.stdout.split() == ["BLOCKED", "OSError", ENETUNREACH]


def test_outbound_dns_lookup_fails(executor: Executor) -> None:
    result = run_python(executor, _probe("import socket\nsocket.getaddrinfo('example.com', 80)"))
    assert result.stdout.split()[:2] == ["BLOCKED", "gaierror"], result.stdout


def test_connect_to_private_ip_fails(executor: Executor) -> None:
    code = _probe("import socket\nsocket.create_connection(('10.0.0.1', 22), timeout=2)")
    result = run_python(executor, code)
    assert result.stdout.split() == ["BLOCKED", "OSError", ENETUNREACH]


def test_only_loopback_interface_exists(executor: Executor) -> None:
    # Ask the network stack, not sysfs: gVisor does not populate /sys/class/net.
    code = "import socket; print(sorted(name for _, name in socket.if_nameindex()))"
    assert run_python(executor, code).stdout.strip() == "['lo']"
