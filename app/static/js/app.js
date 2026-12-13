// Shared front-end helpers. Business rules stay on the server.
(function () {
  "use strict";

  // Disable submit buttons after the first click to avoid double submissions
  document.addEventListener("submit", function (event) {
    const form = event.target;
    form.querySelectorAll("button[type=submit], input[type=submit]").forEach(function (button) {
      window.setTimeout(function () { button.disabled = true; }, 0);
    });
  });
})();
