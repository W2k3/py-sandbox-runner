// API reference page: tabs, copy buttons, live base URL, table of contents, Swagger UI.
// Kept out of the HTML so the page needs no inline script (strict CSP).
"use strict";

const EXAMPLE_ORIGIN = "http://127.0.0.1:8000";

// Examples are written for the default address; show the address this page is served from.
function useThisOrigin() {
  const origin = window.location.origin;
  if (origin === EXAMPLE_ORIGIN || !origin.startsWith("http")) return;
  document.querySelectorAll("pre code, code.origin").forEach((el) => {
    if (el.textContent.includes(EXAMPLE_ORIGIN)) {
      el.textContent = el.textContent.split(EXAMPLE_ORIGIN).join(origin);
    }
  });
}

function setUpTabs() {
  document.querySelectorAll("[data-tabs]").forEach((tabs) => {
    const buttons = [...tabs.querySelectorAll('[role="tab"]')];
    const panels = [...tabs.querySelectorAll('[role="tabpanel"]')];
    const select = (index) => {
      buttons.forEach((b, i) => b.setAttribute("aria-selected", String(i === index)));
      panels.forEach((p, i) => { p.hidden = i !== index; });
    };
    buttons.forEach((button, index) => {
      button.addEventListener("click", () => select(index));
      button.addEventListener("keydown", (e) => {
        if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
        const next = (index + (e.key === "ArrowRight" ? 1 : buttons.length - 1)) % buttons.length;
        select(next);
        buttons[next].focus();
      });
    });
  });
}

function addCopyButtons() {
  document.querySelectorAll(".guide pre").forEach((pre) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "copy";
    button.textContent = "Copy";
    button.setAttribute("aria-label", "Copy code to clipboard");
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(pre.querySelector("code").textContent);
        button.textContent = "Copied";
      } catch {
        button.textContent = "Press Ctrl+C";
      }
      setTimeout(() => { button.textContent = "Copy"; }, 1600);
    });
    pre.append(button);
  });
}

// Highlight the table-of-contents entry for the section being read.
function trackSections() {
  const links = new Map(
    [...document.querySelectorAll(".toc a")].map((a) => [a.getAttribute("href").slice(1), a]),
  );
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      links.forEach((a) => a.classList.remove("active"));
      links.get(entry.target.id)?.classList.add("active");
    }
  }, { rootMargin: "-20% 0px -70% 0px" });
  document.querySelectorAll(".step-section[id]").forEach((s) => observer.observe(s));
}

async function showVersion() {
  try {
    const spec = await (await fetch("/openapi.json")).json();
    document.getElementById("version").textContent = `v${spec.info.version}`;
  } catch {
    /* the pill keeps its "API" label */
  }
}

function startSwagger() {
  const box = document.getElementById("swagger-ui");
  if (typeof window.SwaggerUIBundle !== "function") {
    // CDN blocked or the integrity check failed: say so instead of a blank area.
    box.textContent = "The interactive reference could not load. The raw schema is at /openapi.json.";
    box.classList.add("swagger-failed");
    return;
  }
  window.SwaggerUIBundle({
    url: "/openapi.json",
    dom_id: "#swagger-ui",
    deepLinking: false, // the guide uses #step-N anchors
    docExpansion: "list",
    defaultModelsExpandDepth: 0,
    defaultModelExpandDepth: 2,
    displayRequestDuration: true,
    tryItOutEnabled: true,
    persistAuthorization: false, // the key stays in memory, never in localStorage
    syntaxHighlight: { activated: true, theme: "monokai" },
  });
}

document.addEventListener("DOMContentLoaded", () => {
  useThisOrigin();
  setUpTabs();
  addCopyButtons();
  trackSections();
  showVersion();
  startSwagger();
});
