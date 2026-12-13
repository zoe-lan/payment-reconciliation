// Reports charts (US-35, US-36). Data comes from the page (data attribute), no inline script (CSP).
// Categorical slots 1–3 of the validated palette; every chart has a table with the same figures.
(function () {
  "use strict";
  if (!window.Chart) return;
  const source = document.getElementById("report-data");
  if (!source) return;
  const data = JSON.parse(source.dataset.charts || "{}");
  const SERIES = ["#257de0", "#f47230", "#00b894"];
  const INK = "#191919";
  const INK_2 = "#666666";
  const GRID = "#e7e7e7";
  const AXIS = "#c2c2c2";
  const SURFACE = "#ffffff";
  const number = new Intl.NumberFormat("en-US");

  Chart.defaults.font.family = 'system-ui, -apple-system, "Segoe UI", sans-serif';
  Chart.defaults.font.size = 12;
  Chart.defaults.color = INK_2;
  Chart.defaults.borderColor = GRID;
  Chart.defaults.animation = false;
  Chart.defaults.maintainAspectRatio = false;

  const tooltip = {
    backgroundColor: SURFACE,
    titleColor: INK_2,
    bodyColor: INK,
    borderColor: "rgba(11, 11, 11, 0.10)",
    borderWidth: 1,
    padding: 8,
    boxWidth: 10,
    boxHeight: 2,
    usePointStyle: false,
    bodyFont: { weight: "600" },
  };

  // The total at the tip of each horizontal stacked bar (one number)
  const tipTotal = {
    id: "tipTotal",
    afterDatasetsDraw(chart) {
      const ctx = chart.ctx;
      const last = chart.data.datasets.length - 1;
      ctx.save();
      ctx.fillStyle = INK;
      ctx.font = `12px ${Chart.defaults.font.family}`;
      ctx.textBaseline = "middle";
      chart.data.labels.forEach((_, index) => {
        const total = chart.data.datasets.reduce((sum, d) => sum + (d.data[index] || 0), 0);
        if (!total) return;
        let x = chart.chartArea.left;
        let y = 0;
        for (let d = last; d >= 0; d -= 1) {
          const bar = chart.getDatasetMeta(d).data[index];
          if (bar && chart.data.datasets[d].data[index]) {
            x = Math.max(x, bar.x);
            y = bar.y;
          }
        }
        ctx.fillText(number.format(total), x + 6, y);
      });
      ctx.restore();
    },
  };

  // Round only the data end of the outermost non-empty segment of a stack
  function outerRadius(context) {
    const index = context.dataIndex;
    const datasets = context.chart.data.datasets;
    for (let d = datasets.length - 1; d >= 0; d -= 1) {
      if (datasets[d].data[index]) return d === context.datasetIndex ? 4 : 0;
    }
    return 0;
  }

  function stackedBars(canvas, labels, series, horizontal, titles) {
    return new Chart(canvas, {
      type: "bar",
      plugins: horizontal ? [tipTotal] : [],
      data: {
        labels,
        datasets: series.map((s, i) => ({
          label: s.name,
          data: s.values,
          backgroundColor: SERIES[i],
          hoverBackgroundColor: SERIES[i] + "CC",
          borderColor: SURFACE,
          borderWidth: horizontal ? { right: 2 } : { top: 2 },
          borderSkipped: "start",
          borderRadius: outerRadius,
          maxBarThickness: 24,
        })),
      },
      options: {
        indexAxis: horizontal ? "y" : "x",
        layout: { padding: { right: horizontal ? 36 : 0 } },
        interaction: { mode: "nearest", axis: horizontal ? "y" : "x", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: Object.assign({}, tooltip, {
            filter: (item) => item.raw > 0,
            callbacks: {
              title: (items) => (titles && items.length ? titles[items[0].dataIndex] : items.length ? items[0].label : ""),
              label: (item) => `${number.format(item.raw)}  ${item.dataset.label}`,
            },
          }),
        },
        scales: {
          x: {
            stacked: true,
            grid: { display: horizontal, color: GRID },
            border: { color: AXIS },
            ticks: horizontal ? { precision: 0 } : {},
            beginAtZero: true,
          },
          y: {
            stacked: true,
            grid: { display: !horizontal, color: GRID },
            border: { color: AXIS, display: horizontal },
            ticks: horizontal ? { autoSkip: false } : { precision: 0 },
            beginAtZero: true,
          },
        },
      },
    });
  }

  // ------------------------------------------------------------ US-35 exceptions per SD
  const exceptionsCanvas = document.getElementById("exceptions-chart");
  if (exceptionsCanvas && data.trend) {
    const chart = stackedBars(exceptionsCanvas, data.trend.labels, [{ name: "exceptions", values: data.trend.exceptions }], false);
    chart.options.plugins.tooltip.callbacks.afterBody = (items) => {
      const found = data.trend.by_result[items[0].dataIndex] || {};
      return Object.entries(found).map(([name, n]) => `${name}: ${number.format(n)}`);
    };
    chart.update();
  }

  // ------------------------------------------------------------ US-36 dealers
  const dealersCanvas = document.getElementById("dealers-chart");
  if (dealersCanvas && data.dealers && data.dealers.labels.length) {
    document.getElementById("dealers-box").style.height = `${data.dealers.labels.length * 34 + 40}px`;
    stackedBars(dealersCanvas, data.dealers.labels, data.dealers.series, true, data.dealers.titles);
  }
})();
