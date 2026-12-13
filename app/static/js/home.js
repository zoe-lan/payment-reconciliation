// Home charts (US-05, change #5). Data comes from the page (data attributes), no inline script (CSP).
(function () {
  "use strict";
  if (!window.Chart) return;
  const HEX = /^[0-9A-Fa-f]{6}$/;
  const colour = (hex) => (HEX.test(hex || "") ? `#${hex}` : "#C5CAD1");

  // ------------------------------------------------------------ latest SD by stage (donut)
  const box = document.getElementById("stage-chart");
  if (box) {
    const stages = JSON.parse(box.dataset.stages || "{}");
    const buttons = document.querySelectorAll("#stage-buttons [data-stage]");
    const legend = document.getElementById("stage-legend");
    const centreValue = document.getElementById("stage-centre-value");
    const centreLabel = document.getElementById("stage-centre-label");
    let rows = [];

    const donut = new Chart(document.getElementById("stage-donut"), {
      type: "doughnut",
      data: { labels: [], datasets: [{ data: [], backgroundColor: [], borderColor: "#ffffff", borderWidth: 2 }] },
      options: {
        maintainAspectRatio: false,
        animation: false,
        cutout: "68%",
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (ctx) => `${ctx.label}: ${ctx.parsed}` } },
        },
        onHover: (event, elements) => {
          event.native.target.style.cursor = elements.length ? "pointer" : "default";
        },
        onClick: (event, elements) => {
          if (elements.length && rows[elements[0].index]) window.location.href = rows[elements[0].index].url;
        },
      },
    });

    function legendRow(row, total) {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = row.url;
      link.className = "stage-legend-row";
      const swatch = document.createElement("span");
      swatch.className = "stage-swatch";
      swatch.style.backgroundColor = colour(row.colour);
      const name = document.createElement("span");
      name.className = "stage-name";
      name.textContent = row.label;
      const count = document.createElement("span");
      count.className = "stage-count";
      count.textContent = row.count;
      const share = document.createElement("span");
      share.className = "stage-share";
      share.textContent = total ? `${((100 * row.count) / total).toFixed(1)}%` : "";
      link.append(swatch, name, count, share);
      item.appendChild(link);
      return item;
    }

    function show(key) {
      const stage = stages[key];
      if (!stage) return;
      rows = stage.rows || [];
      const total = rows.reduce((sum, r) => sum + r.count, 0);
      donut.data.labels = rows.map((r) => r.label);
      donut.data.datasets[0].data = rows.map((r) => r.count);
      donut.data.datasets[0].backgroundColor = rows.map((r) => colour(r.colour));
      donut.update();
      centreValue.textContent = stage.centre;
      centreLabel.textContent = stage.centre_label;
      legend.replaceChildren(...rows.map((r) => legendRow(r, total)));
      buttons.forEach((b) => {
        const on = b.dataset.stage === key;
        b.classList.toggle("active", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }

    buttons.forEach((b) => b.addEventListener("click", () => show(b.dataset.stage)));
    show(box.dataset.default);
  }

  // ------------------------------------------------------------ auto-match rate trend (line)
  const canvas = document.getElementById("auto-match-chart");
  if (canvas) {
    const series = JSON.parse(canvas.dataset.series || "[]");
    new Chart(canvas, {
      type: "line",
      data: {
        labels: series.map((p) => p.label),
        datasets: [
          {
            label: "Reconciled automatically (%)",
            data: series.map((p) => p.rate),
            borderColor: "#3b6a96",
            backgroundColor: "rgba(59, 106, 150, 0.10)",
            fill: true,
            tension: 0.25,
            pointRadius: 3,
            borderWidth: 2,
          },
        ],
      },
      options: {
        maintainAspectRatio: false,
        animation: false,
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (ctx) => `${ctx.parsed.y}% reconciled automatically` } },
        },
        scales: {
          x: { grid: { display: false } },
          y: { min: 0, max: 100, ticks: { stepSize: 25, callback: (v) => `${v}%` } },
        },
      },
    });
  }
})();
