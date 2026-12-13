// Shared helpers for the data grids (AG Grid Community). Display only: values come from the server.
(function (global) {
  "use strict";

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})(T.*)?$/;
  const HEX = /^[0-9A-Fa-f]{6}$/;
  const moneyFormat = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  function formatDate(value) {
    const m = ISO_DATE.exec(value || "");
    return m ? `${m[3]} ${MONTHS[Number(m[2]) - 1]} ${m[1]}` : (value == null ? "" : String(value));
  }

  function formatMoney(value) {
    return typeof value === "number" ? moneyFormat.format(value) : (value == null ? "" : String(value));
  }

  function colour(hex) {
    return hex && HEX.test(hex) ? `#${hex}` : null;
  }

  // Build DOM nodes without innerHTML, so text from files is never treated as markup
  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([key, value]) => {
      if (value == null || value === false) return;
      if (key === "text") node.textContent = value;
      else if (key === "style") Object.assign(node.style, value);
      else node.setAttribute(key, value === true ? "" : value);
    });
    (children || []).forEach((child) => {
      if (child == null) return;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    });
    return node;
  }

  async function fetchJson(url) {
    const response = await fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
    if (response.status === 401) {
      window.location.reload();
      throw new Error("Signed out");
    }
    if (!response.ok) throw new Error(`Request failed (${response.status})`);
    return response.json();
  }

  // Columns for a sheet stored as positional rows ({values: [...], colour, fill_row})
  function sheetColumns(sheet) {
    const money = new Set(sheet.money_columns || []);
    const dates = new Set(sheet.date_columns || []);
    return (sheet.columns || []).map((name, i) => {
      const col = {
        headerName: name || " ",
        colId: `c${i}`,
        valueGetter: (p) => (p.data.values || [])[i],
        tooltipValueGetter: (p) => {
          const v = (p.data.values || [])[i];
          return typeof v === "string" && v.length > 40 ? v : null;
        },
      };
      if (money.has(name)) {
        col.valueFormatter = (p) => formatMoney(p.value);
        col.type = "rightAligned";
        col.filter = "agNumberColumnFilter";
      } else if (dates.has(name)) {
        col.valueFormatter = (p) => formatDate(p.value);
      }
      if (i === 0) {
        col.pinned = "left";
        col.cellStyle = (p) => (colour(p.data.colour) ? { backgroundColor: colour(p.data.colour) } : null);
      }
      return col;
    });
  }

  function sheetRowStyle(params) {
    const c = params.data && params.data.fill_row ? colour(params.data.colour) : null;
    return c ? { backgroundColor: c } : null;
  }

  function defaultOptions(extra) {
    return Object.assign(
      {
        defaultColDef: { sortable: true, filter: true, resizable: true, minWidth: 90 },
        autoSizeStrategy: { type: "fitCellContents" },
        tooltipShowDelay: 300,
        enableCellTextSelection: true,
        ensureDomOrder: true,
        overlayNoRowsTemplate: "<span class=\"text-muted\">No rows</span>",
      },
      extra || {}
    );
  }

  function bindQuickFilter(api) {
    const box = document.getElementById("quick-filter");
    if (box) box.addEventListener("input", () => api.setGridOption("quickFilterText", box.value));
  }

  global.ReconGrid = {
    formatDate,
    formatMoney,
    colour,
    el,
    fetchJson,
    sheetColumns,
    sheetRowStyle,
    defaultOptions,
    bindQuickFilter,
  };
})(window);
