// Inputs page (US-08–US-10): upload files, remove them, run matching and follow its progress.
// The server recognises each file and decides what is allowed; this script only sends and shows.
(function () {
  "use strict";

  const host = document.getElementById("inputs");
  if (!host) { return; }
  const messages = document.getElementById("upload-messages");
  const csrf = document.querySelector("meta[name=csrf-token]").content;
  const POLL_MS = 1500;
  let polling = null;

  function headers() {
    return { "X-CSRFToken": csrf, "Accept": "application/json" };
  }

  function say(text, kind) {
    const line = document.createElement("div");
    line.className = "upload-message upload-" + (kind || "info");
    line.textContent = text;
    messages.prepend(line);
    while (messages.children.length > 12) { messages.lastElementChild.remove(); }
    return line;
  }

  function swap(html) {
    if (typeof html === "string") { host.innerHTML = html; }
  }

  async function readJson(response) {
    try { return await response.json(); } catch (e) { return {}; }
  }

  async function uploadOne(file, slot) {
    const body = new FormData();
    body.append("file", file);
    if (slot) { body.append("slot", slot); }
    try {
      const response = await fetch(host.dataset.uploadUrl, { method: "POST", headers: headers(), body: body });
      const data = await readJson(response);
      if (!response.ok) {
        return { outcome: "rejected", text: file.name + ": " + (data.error || "upload failed (" + response.status + ")") };
      }
      swap(data.panel);
      return { outcome: data.result.outcome, text: data.result.name + ": " + data.result.message };
    } catch (e) {
      return { outcome: "rejected", text: file.name + ": the upload did not reach the server." };
    }
  }

  async function uploadFiles(files, slot) {
    messages.replaceChildren();
    const pending = say("", "info");
    const added = [];
    for (let i = 0; i < files.length; i += 1) {
      pending.textContent = "Uploading " + (i + 1) + " of " + files.length + ": " + files[i].name;
      const result = await uploadOne(files[i], slot);
      if (result.outcome === "added" || result.outcome === "replaced") {
        added.push(result.text);
      } else {
        say(result.text, result.outcome);
      }
    }
    pending.remove();
    if (added.length === 1) {
      say(added[0], "added");
    } else if (added.length > 1) {
      say(added.length + " files added.", "added");
    }
  }

  async function removeFile(url) {
    const response = await fetch(url, { method: "POST", headers: headers() });
    const data = await readJson(response);
    say(data.message || "Not removed.", response.ok ? "added" : "rejected");
    swap(data.panel);
  }

  function showProgress(status) {
    const box = document.getElementById("run-progress");
    if (!box) { return; }
    box.classList.remove("d-none");
    document.getElementById("run-message").textContent = status.message || "";
    document.getElementById("run-percent").textContent = (status.progress || 0) + "%";
    document.getElementById("run-bar").style.width = (status.progress || 0) + "%";
  }

  function stopPolling() {
    if (polling) { window.clearInterval(polling); polling = null; }
  }

  function follow(afterId) {
    stopPolling();
    polling = window.setInterval(async function () {
      const response = await fetch(host.dataset.statusUrl, { headers: { "Accept": "application/json" } });
      if (!response.ok) { return; }
      const status = await response.json();
      if (!status.id || status.id <= afterId) { return; }
      showProgress(status);
      if (!status.finished) { return; }
      stopPolling();
      if (status.status === "succeeded") {
        window.location.assign(status.next_url || host.dataset.resultsUrl);
      } else {
        window.location.reload();
      }
    }, POLL_MS);
  }

  async function runMatching(button) {
    const box = document.getElementById("run-progress");
    const afterId = Number(box ? box.dataset.latestId : 0) || 0;
    button.disabled = true;
    const summary = host.querySelector(".run-summary");
    if (summary) {
      const line = document.createElement("div");
      line.textContent = "Running";
      summary.replaceChildren(line);
    }
    showProgress({ progress: 0, message: "Starting" });
    follow(afterId);
    const response = await fetch(host.dataset.matchUrl, { method: "POST", headers: headers() });
    if (!response.ok) {
      const data = await readJson(response);
      stopPolling();
      if (box) { box.classList.add("d-none"); }
      say(data.error || "Matching could not start.", "rejected");
      button.disabled = false;
    }
  }

  host.addEventListener("change", function (event) {
    const input = event.target.closest("input[data-upload]");
    if (input && input.files.length) {
      uploadFiles(Array.from(input.files), input.dataset.slot || "");
      input.value = "";
    }
  });

  host.addEventListener("click", function (event) {
    const remove = event.target.closest("[data-remove]");
    if (remove) {
      remove.disabled = true;
      removeFile(remove.dataset.remove);
      return;
    }
    const run = event.target.closest("#run-matching");
    if (run && !run.disabled) { runMatching(run); }
  });

  ["dragenter", "dragover"].forEach(function (name) {
    host.addEventListener(name, function (event) {
      const card = event.target.closest(".inputs-card.drop-enabled");
      if (!card) { return; }
      event.preventDefault();
      card.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    host.addEventListener(name, function (event) {
      const card = event.target.closest(".inputs-card.drop-enabled");
      if (!card) { return; }
      event.preventDefault();
      if (name === "dragleave" && card.contains(event.relatedTarget)) { return; }
      card.classList.remove("drag-over");
      if (name === "drop" && event.dataTransfer && event.dataTransfer.files.length) {
        uploadFiles(Array.from(event.dataTransfer.files), "");
      }
    });
  });

  const active = document.querySelector("#run-progress[data-active]");
  if (active) { follow(0); }
})();
