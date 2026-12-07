"""Telemetry helpers: memory-peak probe, output capping, decoding, timing.

Pure functions with no Docker knowledge, so they are trivial to unit test.

Memory peak (ADR 0005): Docker's stats API has no peak on cgroup v2 and returns
nothing once the container exits, so the user's command is wrapped in a tiny shell
script that, after the code finishes, reads the cgroup's ``memory.peak`` and prints
it as the final stderr line. The executor strips that line before returning stderr.
"""

import codecs
import re
import time
from collections.abc import Iterable

PEAK_MARKER = "__SANDBOX_MEMORY_PEAK__="
# Room for the marker line when reading stderr, so it does not eat into the user's cap.
MARKER_RESERVE = 64

# Only shell builtins run after the user's code ("$@"): after a fork bomb the pids
# limit is exhausted, and `cat` or `$(...)` would need a new process.
# Also reports the kernel's own oom_kill counter: Docker's OOMKilled flag comes from
# an event that can arrive after the exit is processed (seen as a CI flake).
_PROBE_SCRIPT = (
    '"$@"; rc=$?; peak=; oom=; '
    "read -r peak 2>/dev/null </sys/fs/cgroup/memory.peak; "
    "while read -r key value; do "
    '[ "$key" = oom_kill ] && oom=$value; '
    "done 2>/dev/null </sys/fs/cgroup/memory.events; "
    f"printf '\\n%s%s:%s\\n' '{PEAK_MARKER}' \"$peak\" \"$oom\" >&2; "
    'exit "$rc"'
)
# "<peak>:<oom_kills>"; v0.1.0 printed "<peak>" only, still accepted.
_MARKER_AT_END = re.compile(rf"\n{re.escape(PEAK_MARKER)}(\d*)(?::(\d*))?\n\Z")


def with_memory_probe(command: list[str]) -> list[str]:
    """Wrap ``command`` so the container reports its cgroup memory peak on exit.

    The user's argv is passed as positional parameters (``"$@"``), never spliced
    into the script text, so the code cannot break out of the wrapper.
    """
    return ["sh", "-c", _PROBE_SCRIPT, "sandbox", *command]


def split_peak_marker(stderr: str) -> tuple[str, int | None, int | None]:
    """Remove the trailing marker line; return (stderr, peak bytes, kernel OOM kills).

    Only a marker at the very end counts. A missing marker (killed at the deadline)
    or an unreadable cgroup file gives ``None`` for that value.
    """
    match = _MARKER_AT_END.search(stderr)
    if match is None:
        return stderr, None, None
    peak, oom_kills = (int(g) if g else None for g in match.group(1, 2))
    return stderr[: match.start()], peak, oom_kills


class MarkerFilter:
    """Strip the memory-peak marker from stderr while it is being streamed.

    The marker is the last line, so while streaming we cannot know a line is the
    marker until the stream ends. ``feed`` returns everything that cannot be the
    start of a marker and holds back only a suffix that still could be; ``finish``
    returns the rest with the marker removed, plus the peak.
    """

    def __init__(self) -> None:
        """Start with nothing held back."""
        self._pending = ""

    def feed(self, chunk: str) -> str:
        """Add stderr text; return what is safe to show now."""
        buffer = self._pending + chunk
        hold_from = len(buffer)
        # The marker line holds two newlines, so only the last two can start it.
        for start in _last_newlines(buffer, count=2):
            if _could_be_marker(buffer[start:]):
                hold_from = start  # earliest valid start wins
        self._pending = buffer[hold_from:]
        return buffer[:hold_from]

    def finish(self) -> tuple[str, int | None, int | None]:
        """Return the held-back text without the marker, the peak and OOM kills."""
        result = split_peak_marker(self._pending)
        self._pending = ""
        return result


def _last_newlines(text: str, count: int) -> list[int]:
    positions: list[int] = []
    index = len(text)
    while len(positions) < count:
        index = text.rfind("\n", 0, index)
        if index < 0:
            break
        positions.append(index)
    return positions


def _could_be_marker(suffix: str) -> bool:
    """Whether ``suffix`` (starting with a newline) may still become the marker line."""
    rest = suffix[1:]
    if len(rest) <= len(PEAK_MARKER):
        return PEAK_MARKER.startswith(rest)
    return (
        rest.startswith(PEAK_MARKER)
        and re.fullmatch(r"\d*(:\d*)?\n?", rest[len(PEAK_MARKER) :]) is not None
    )


def read_capped(chunks: Iterable[bytes], limit: int) -> tuple[bytes, bool]:
    """Read at most ``limit`` bytes from a stream; return (data, truncated).

    Stops consuming as soon as the limit is passed, so a flood of output never
    has to fit in our memory.
    """
    buffer = bytearray()
    try:
        for chunk in chunks:
            buffer += chunk
            if len(buffer) > limit:
                return bytes(buffer[:limit]), True
    finally:
        close = getattr(chunks, "close", None)
        if close is not None:
            close()
    return bytes(buffer), False


def cap_text(text: str, limit: int) -> tuple[str, bool]:
    """Truncate ``text`` to at most ``limit`` UTF-8 bytes (head kept)."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    return decode_output(data[:limit], truncated=True), True


def decode_output(data: bytes, *, truncated: bool) -> str:
    """Decode sandbox output as UTF-8.

    Invalid bytes become U+FFFD. If the data was cut at the cap, a multi-byte
    character split by the cut is dropped instead of showing up as garbage.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    return decoder.decode(data, final=not truncated)


def elapsed_ms(start: float) -> int:
    """Milliseconds since ``start`` (a ``time.perf_counter()`` value)."""
    return round((time.perf_counter() - start) * 1000)
