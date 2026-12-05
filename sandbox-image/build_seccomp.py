"""Generate src/sandbox_runner/seccomp.json from Docker's default profile plus extra denials.

Usage:  python sandbox-image/build_seccomp.py

Docker's default profile is an allowlist (defaultAction = ERRNO). We remove the
syscalls below from every allow rule, so they fall through to the default
EPERM, and add one explicit deny rule that documents them. Upstream is pinned by
commit so the output is reproducible; bump UPSTREAM_COMMIT to pick up changes.
"""

import json
import urllib.request
from pathlib import Path

UPSTREAM_COMMIT = "a0fa70805f742f7da15b367770d802ea2a86c68b"  # moby/profiles
UPSTREAM_URL = (
    f"https://raw.githubusercontent.com/moby/profiles/{UPSTREAM_COMMIT}/seccomp/default.json"
)
OUTPUT = Path(__file__).resolve().parents[1] / "src" / "sandbox_runner" / "seccomp.json"

DENIED = sorted(
    {
        "ptrace",  # inspect/modify other processes
        "mount",  # filesystem manipulation
        "umount2",
        "unshare",  # new namespaces: a classic container-escape step
        "setns",
        "keyctl",  # kernel keyring: history of kernel bugs
        "add_key",
        "request_key",
        "bpf",  # load programs into the kernel
        "perf_event_open",  # side channels and kernel bugs
        "userfaultfd",  # used to win kernel race conditions in exploits
        "personality",  # can disable ASLR
        "kexec_load",  # load a new kernel
        "reboot",
    }
)
EPERM = 1


def build(profile: dict) -> dict:  # type: ignore[type-arg]
    kept = []
    for rule in profile["syscalls"]:
        names = [n for n in rule["names"] if n not in DENIED]
        if names:
            kept.append({**rule, "names": names})
    kept.append(
        {
            "names": DENIED,
            "action": "SCMP_ACT_ERRNO",
            "errnoRet": EPERM,
            "comment": "py-sandbox-runner: denied in addition to Docker's default profile",
        }
    )
    return {**profile, "syscalls": kept}


def main() -> None:
    with urllib.request.urlopen(UPSTREAM_URL, timeout=30) as resp:
        upstream = json.load(resp)
    OUTPUT.write_text(json.dumps(build(upstream), indent=2) + "\n")
    print(f"wrote {OUTPUT} ({len(DENIED)} extra denials)")


if __name__ == "__main__":
    main()
