// Progressive enhancement only — every page works with this file absent.
// 1) Light/dark theme toggle (persisted; the initial theme is set in base.html).
// 2) Stream the LLM answer inline instead of navigating to the plain-text endpoint.
// 3) Press "/" to focus the search box.

(function () {
  "use strict";

  var root = document.documentElement;

  function setTheme(theme) {
    root.dataset.theme = theme;
    try {
      localStorage.setItem("coderag-theme", theme);
    } catch (e) {}
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "dark" ? "#0b1322" : "#ffffff");
  }

  document.addEventListener("click", function (event) {
    if (!event.target.closest("[data-theme-toggle]")) return;
    setTheme(root.dataset.theme === "dark" ? "light" : "dark");
  });

  document.addEventListener("click", async function (event) {
    const trigger = event.target.closest("[data-stream]");
    if (!trigger) return;
    event.preventDefault();

    const out = document.getElementById("answer");
    if (!out) return;
    out.hidden = false;
    out.textContent = "";
    out.classList.add("loading");
    trigger.classList.add("loading");

    try {
      const resp = await fetch(trigger.dataset.stream, {
        headers: { Accept: "text/plain" },
      });
      if (!resp.ok || !resp.body) {
        out.textContent = "Answer request failed (" + resp.status + ").";
        return;
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        out.textContent += decoder.decode(value, { stream: true });
      }
    } catch (err) {
      out.textContent += "\n[stream error: " + err + "]";
    } finally {
      out.classList.remove("loading");
      trigger.classList.remove("loading");
    }
  });

  document.addEventListener("keydown", function (event) {
    if (event.key !== "/" || event.metaKey || event.ctrlKey) return;
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
    const box = document.querySelector('input[name="q"]');
    if (box) {
      event.preventDefault();
      box.focus();
    }
  });
})();
