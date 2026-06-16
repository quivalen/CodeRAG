// Progressive enhancement only — every page works with this file absent.
// 1) Stream the LLM answer inline instead of navigating to the plain-text endpoint.
// 2) Press "/" to focus the search box.

(function () {
  "use strict";

  document.addEventListener("click", async function (event) {
    const trigger = event.target.closest("[data-stream]");
    if (!trigger) return;
    event.preventDefault();

    const out = document.getElementById("answer");
    if (!out) return;
    out.hidden = false;
    out.textContent = "";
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
