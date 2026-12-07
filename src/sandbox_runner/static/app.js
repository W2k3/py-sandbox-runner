// Playground logic. Sandbox output is untrusted: it is only ever inserted with
// textContent (never parsed as HTML), so printed markup cannot run in this page.
"use strict";

const PRESETS = [
  {
    id: "hello", label: "Hello world", language: "python",
    code: 'print("Hello from the sandbox!")\nprint(sum(range(10)))',
    attack: "A normal program: no control needs to step in.", control: null,
  },
  {
    id: "fork", label: "Fork bomb", language: "bash",
    code: [
      ":(){ :|:& };:   # each call spawns two more copies, forever",
      "sleep 3         # keep the parent alive while the bomb runs",
      "echo 'parent survived: the bomb hit the process limit'",
    ].join("\n"),
    attack: "Each call spawns two more copies until the machine runs out of processes.",
    control: "pids_limit = 64",
  },
  {
    id: "loop", label: "Infinite loop", language: "python",
    code: "while True:\n    pass",
    attack: "Spins the CPU forever to starve the host.",
    control: "0.5 vCPU quota + 5 s deadline",
  },
  {
    id: "memory", label: "Memory hog", language: "python",
    code: "data = b'x' * (1024 * 1024 * 1024)  # 1 GiB\nprint('allocated', len(data))",
    attack: "Allocates 1 GiB to exhaust host memory.",
    control: "128 MiB memory limit, swap off",
  },
  {
    id: "network", label: "Network probe", language: "python",
    code: [
      "import socket, urllib.request",
      "for name, attempt in [",
      "    ('HTTP to 1.1.1.1', lambda: urllib.request.urlopen('http://1.1.1.1', timeout=2)),",
      "    ('DNS lookup', lambda: socket.getaddrinfo('example.com', 80)),",
      "    ('LAN 10.0.0.1:22', lambda: socket.create_connection(('10.0.0.1', 22), timeout=2)),",
      "]:",
      "    try:",
      "        attempt(); print(name, '-> OPEN')",
      "    except OSError as exc:",
      "        print(name, '-> BLOCKED:', exc)",
    ].join("\n"),
    attack: "Tries to exfiltrate data and scan the local network.",
    control: 'network_mode = "none"',
  },
  {
    id: "disk", label: "Disk write", language: "bash",
    code: [
      "echo pwned > /etc/evil || true",
      "echo ok > /tmp/scratch && echo 'write to /tmp: allowed (in-memory)'",
      "dd if=/dev/zero of=/tmp/big bs=1M count=32 2>&1 | grep -iE 'space|copied'",
      "cp /bin/true /tmp/payload && chmod +x /tmp/payload && /tmp/payload || echo 'exec from /tmp: denied'",
    ].join("\n"),
    attack: "Persists files, fills the disk, runs a dropped binary.",
    control: "read-only root + 16 MiB noexec /tmp",
  },
  {
    id: "priv", label: "Privilege check", language: "bash",
    code: [
      "id",
      "grep -E 'Cap(Eff|Bnd)|NoNewPrivs|Seccomp:' /proc/self/status",
      "command -v sudo su || echo 'sudo/su: not installed'",
      "python3 -c \"import ctypes; l=ctypes.CDLL(None, use_errno=True); print('ptrace:', l.ptrace(0,0,None,None), 'errno', ctypes.get_errno())\"",
    ].join("\n"),
    attack: "Looks for root, capabilities and dangerous syscalls.",
    control: "UID 65534, cap_drop ALL, no-new-privileges, seccomp",
  },
  {
    id: "flood", label: "Output flood", language: "python",
    code: "while True:\n    print('x' * 1000)",
    attack: "Floods output to exhaust memory and disk.",
    control: "64 KiB output cap + 5 s deadline",
  },
];

const REASON_CONTROL = {
  completed: "No limit reached",
  timeout: "5 s deadline",
  oom_killed: "128 MiB memory limit",
  error: "Infrastructure error",
};

const $ = (id) => document.getElementById(id);
let activePreset = null;

function formatBytes(n) {
  if (n === null || n === undefined) return "Not measured";
  return n >= 1048576 ? `${(n / 1048576).toFixed(1)} MiB` : `${(n / 1024).toFixed(0)} KiB`;
}

const FILENAMES = { python: "main.py", bash: "script.sh" };

function syncFilename() {
  $("filename").textContent = FILENAMES[$("language").value] ?? "code";
}

// Server status pill: polls /readyz (Docker reachable and sandbox image present).
async function checkReady() {
  const pill = $("ready");
  try {
    const response = await fetch("/readyz", { cache: "no-store" });
    pill.className = response.ok ? "pill ok" : "pill down";
    $("ready-text").textContent = response.ok ? "Sandbox ready" : "Sandbox unavailable";
  } catch {
    pill.className = "pill down";
    $("ready-text").textContent = "API unreachable";
  }
}

function loadPreset(preset, { scroll = false } = {}) {
  activePreset = preset;
  $("language").value = preset.language;
  syncFilename();
  $("code").value = preset.code;
  $("preset-title").textContent = preset.label;
  $("explain").textContent = preset.control === null
    ? preset.attack : `${preset.attack} What should stop it: ${preset.control}.`;
  document.querySelectorAll(".attack").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.id === preset.id)));
  if (scroll) {
    const smooth = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    $("console").scrollIntoView({ behavior: smooth ? "smooth" : "auto", block: "start" });
  }
}

// The verdict is the payoff of a run: say plainly what happened and what stepped in.
const LIMIT_TEXT = {
  timeout: "the 5 s deadline",
  oom_killed: "the 128 MiB memory limit",
};

function setVerdict(headline, detail, tone) {
  const verdict = $("verdict");
  verdict.textContent = headline;
  verdict.className = tone ? `verdict ${tone}` : "verdict";
  $("verdict-detail").textContent = detail;
}

function showVerdict(result, preset) {
  const reason = result.termination_reason;
  const attack = preset && preset.control !== null;
  if (reason === "error") {
    setVerdict("The sandbox failed.", "An infrastructure error, not your code. Try again in a moment.", "bad");
  } else if (reason in LIMIT_TEXT) {
    setVerdict(attack ? "Attack stopped." : "Stopped by a limit.",
      `Killed at ${LIMIT_TEXT[reason]}. The container is already gone.`, "stopped");
  } else if (attack) {
    setVerdict("Attack contained.", `It ran to the end and got nowhere: blocked by ${preset.control}.`, "good");
  } else if (result.exit_code === 0) {
    setVerdict("Ran cleanly.", "Finished on its own with exit code 0. No limit was needed.", "good");
  } else {
    setVerdict(`Exited with code ${result.exit_code}.`, "Your code finished on its own, with an error. Check stderr.", "stopped");
  }
}

function setBadge(reason) {
  const badge = $("badge");
  badge.textContent = reason;
  badge.className = `badge ${reason}`;
}

function showResult(result) {
  setBadge(result.termination_reason);
  $("exit").textContent = result.exit_code ?? "None (killed)";
  $("duration").textContent = `${result.duration_ms} ms`;
  $("memory").textContent = formatBytes(result.memory_peak_bytes);
  $("stdout").textContent = result.stdout;
  $("stderr").textContent = result.stderr;
  $("stdout-trunc").hidden = !result.stdout_truncated;
  $("stderr-trunc").hidden = !result.stderr_truncated;
}

function addLogRow(label, result, stoppedBy) {
  const log = $("log");
  log.querySelector(".empty")?.remove();
  const row = document.createElement("tr");
  const badge = document.createElement("span");
  badge.className = `badge ${result.termination_reason}`;
  badge.textContent = result.termination_reason;
  const cells = [
    new Date().toLocaleTimeString(), label, badge, stoppedBy,
    `${result.duration_ms} ms`, formatBytes(result.memory_peak_bytes),
  ];
  for (const value of cells) {
    const td = document.createElement("td");
    if (value instanceof Node) td.append(value); else td.textContent = value;
    row.append(td);
  }
  log.prepend(row);
}

// Read a Server-Sent Events response from fetch (EventSource cannot POST).
// Output chunks are appended as text as they arrive; returns the final result.
async function readStream(response) {
  $("stdout").textContent = "";
  $("stderr").textContent = "";
  setBadge("running");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let result = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const event = /^event: (.*)$/m.exec(block)?.[1];
      const data = JSON.parse(/^data: (.*)$/m.exec(block)?.[1] ?? "null");
      if (event === "stdout" || event === "stderr") $(event).textContent += data.text;
      else if (event === "result") result = data;
    }
  }
  if (!result) throw new Error("stream ended without a result");
  return result;
}

async function run() {
  const button = $("run");
  const code = $("code").value;
  const preset = activePreset && activePreset.code === code ? activePreset : null;
  button.disabled = true;
  setBadge("running");
  setVerdict("Running…", "A fresh container is starting for this run.", null);
  $("status").textContent = "Starting a fresh container…";
  try {
    const headers = { "Content-Type": "application/json" };
    const key = $("apikey").value.trim();
    if (key) headers.Authorization = `Bearer ${key}`;
    const streaming = $("stream").checked;
    const response = await fetch(streaming ? "/v1/execute/stream" : "/v1/execute", {
      method: "POST",
      headers,
      body: JSON.stringify({ language: $("language").value, code }),
    });
    const body = streaming && response.status === 200
      ? await readStream(response)
      : await response.json();
    if (response.status === 200 || response.status === 503) {
      showResult(body);
      showVerdict(body, preset);
      $("status").textContent = `Run ${body.run_id.slice(0, 8)} finished (HTTP ${response.status}).`;
      const stoppedBy = preset && preset.control !== null
        ? preset.control : REASON_CONTROL[body.termination_reason];
      addLogRow(preset ? preset.label : "Custom code", body, stoppedBy);
    } else if (response.status === 401) {
      setVerdict("Not run.", "This server needs an API key: enter it in the field above.", "bad");
      $("status").textContent = "HTTP 401: missing or wrong API key.";
    } else if (response.status === 429) {
      const wait = response.headers.get("Retry-After") || "1";
      setVerdict("Not run yet.", `The server is busy or you hit your limit. Try again in ${wait} s.`, "stopped");
      $("status").textContent = `HTTP 429: ${body.detail}`;
    } else {
      const detail = Array.isArray(body.detail)
        ? body.detail.map((d) => d.msg).join("; ") : body.detail;
      setVerdict("Not run.", `The request was rejected: ${detail}`, "bad");
      $("status").textContent = `HTTP ${response.status}`;
    }
  } catch (err) {
    setVerdict("Not run.", "Could not reach the API. Is the server running?", "bad");
    $("status").textContent = String(err);
  } finally {
    button.disabled = false;
    if ($("badge").textContent === "running") setBadge("idle");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  // One card per preset: number, name, what it attempts, and a call to try it.
  const container = $("presets");
  let attackNumber = 0;
  for (const preset of PRESETS) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "attack";
    button.dataset.id = preset.id;
    const parts = [
      ["attack-num", preset.control === null
        ? "Baseline" : `Attack ${String(++attackNumber).padStart(2, "0")}`],
      ["attack-title", preset.label],
      ["attack-text", preset.attack],
      ["attack-go", "Try it ›"],
    ];
    for (const [className, text] of parts) {
      const el = document.createElement(className === "attack-text" ? "p" : "span");
      el.className = className;
      el.textContent = text;
      button.append(el);
    }
    button.addEventListener("click", () => loadPreset(preset, { scroll: true }));
    container.append(button);
  }
  // Kept for this tab only; never in localStorage or the URL.
  $("apikey").value = sessionStorage.getItem("apikey") || "";
  $("apikey").addEventListener("change", () => sessionStorage.setItem("apikey", $("apikey").value.trim()));
  $("run").addEventListener("click", run);
  $("language").addEventListener("change", syncFilename);
  // Readiness pill is commented out in index.html; re-enable these with it.
  // checkReady();
  // setInterval(checkReady, 15000);
  $("code").addEventListener("input", () => {
    if (activePreset && $("code").value !== activePreset.code) {
      activePreset = null;
      $("preset-title").textContent = "Your code";
      $("explain").textContent = "Custom code: run it to see what the sandbox allows.";
      document.querySelectorAll(".attack").forEach((b) => b.setAttribute("aria-pressed", "false"));
    }
  });
  $("code").addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") run();
  });
  loadPreset(PRESETS[0]);
});
