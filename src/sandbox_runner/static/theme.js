// Light / dark mode. Loaded in <head> without defer so the theme is set before the
// first paint (no flash). A saved choice wins; otherwise the system setting is
// followed, live. External file, so the strict CSP (no inline script) still holds.
"use strict";

(() => {
  const KEY = "theme";
  const root = document.documentElement;
  const system = window.matchMedia("(prefers-color-scheme: light)");

  const saved = () => {
    try {
      const value = localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch {
      return null; // storage blocked: follow the system
    }
  };
  const apply = (theme) => {
    root.dataset.theme = theme;
    const button = document.getElementById("theme-toggle");
    if (button) {
      const next = theme === "light" ? "dark" : "light";
      button.setAttribute("aria-label", `Switch to ${next} mode`);
      button.title = `Switch to ${next} mode`;
    }
  };

  apply(saved() ?? (system.matches ? "light" : "dark"));
  system.addEventListener("change", (e) => {
    if (!saved()) apply(e.matches ? "light" : "dark");
  });

  document.addEventListener("DOMContentLoaded", () => {
    apply(root.dataset.theme);
    document.getElementById("theme-toggle")?.addEventListener("click", () => {
      const next = root.dataset.theme === "light" ? "dark" : "light";
      try { localStorage.setItem(KEY, next); } catch { /* not saved, still applied */ }
      apply(next);
    });
  });
})();
