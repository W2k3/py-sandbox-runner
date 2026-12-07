// Starts Swagger UI on /docs. Kept out of the HTML so the page needs no inline script.
"use strict";

document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("base-url").textContent = window.location.origin;
  if (typeof window.SwaggerUIBundle !== "function") {
    // CDN blocked or the integrity check failed: say so instead of a blank page.
    const box = document.getElementById("swagger-ui");
    box.textContent = "The interactive reference could not load. The raw schema is at /openapi.json.";
    box.classList.add("swagger-failed");
    return;
  }
  window.SwaggerUIBundle({
    url: "/openapi.json",
    dom_id: "#swagger-ui",
    deepLinking: true,
    docExpansion: "list",
    defaultModelsExpandDepth: 1,
    defaultModelExpandDepth: 2,
    displayRequestDuration: true,
    tryItOutEnabled: true,
    persistAuthorization: false, // the key stays in memory, never in localStorage
    filter: false,
    syntaxHighlight: { activated: true, theme: "monokai" },
  });
});
