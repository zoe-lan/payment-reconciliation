// Close page: start the close and follow its progress; the page reloads when it is done.
(function () {
  "use strict";

  const panel = document.getElementById("close-panel");
  if (!panel) { return; }
  const csrf = document.querySelector("meta[name=csrf-token]").content;
  let polling = null;

  function show(status) {
    const box = document.getElementById("run-progress");
    box.classList.remove("d-none");
    document.getElementById("run-message").textContent = status.message || "";
    document.getElementById("run-percent").textContent = (status.progress || 0) + "%";
    document.getElementById("run-bar").style.width = (status.progress || 0) + "%";
  }

  function follow(afterId) {
    if (polling) { window.clearInterval(polling); }
    polling = window.setInterval(async function () {
      const response = await fetch(panel.dataset.statusUrl, { headers: { "Accept": "application/json" } });
      if (!response.ok) { return; }
      const status = await response.json();
      if (!status.id || status.id <= afterId) { return; }
      show(status);
      if (status.finished) {
        window.clearInterval(polling);
        window.location.reload();
      }
    }, 1500);
  }

  async function start(button) {
    const box = document.getElementById("run-progress");
    const afterId = Number(box.dataset.latestId) || 0;
    button.disabled = true;
    const summary = panel.querySelector(".run-summary");
    const line = document.createElement("div");
    line.textContent = "Running";
    summary.replaceChildren(line);
    show({ progress: 0, message: "Starting" });
    follow(afterId);
    const response = await fetch(panel.dataset.startUrl, {
      method: "POST", headers: { "X-CSRFToken": csrf, "Accept": "application/json" },
    });
    if (!response.ok) {
      let message = "The close could not start.";
      try { message = (await response.json()).error || message; } catch (e) { /* keep default */ }
      window.clearInterval(polling);
      box.classList.add("d-none");
      const error = document.createElement("div");
      error.className = "text-danger";
      error.textContent = message;
      summary.replaceChildren(error);
      button.disabled = false;
    }
  }

  const button = document.getElementById("run-close");
  if (button) {
    button.addEventListener("click", function () { if (!button.disabled) { start(button); } });
  }
  if (document.querySelector("#run-progress[data-active]")) { follow(0); }
})();
