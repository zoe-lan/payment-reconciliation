// Final Outstanding Report edited in the browser (US-33): the rows stay in the page until Save final.
(function () {
  "use strict";
  const G = window.ReconGrid;
  const host = document.getElementById("oe-editor");
  if (!host) return;
  const csrf = document.querySelector("meta[name=csrf-token]").content;
  const errorBox = document.getElementById("oe-error");
  const saveButton = document.getElementById("oe-save");
  const yellowBox = document.getElementById("oe-yellow");
  const SECTIONS = [["cnr", "Credits not received"], ["dnr", "Debits not realized"]];
  const DATES = new Set(["Post Date", "TD", "SD"]);
  const grids = {}; // currency -> {cnr: api, dnr: api}
  const totals = {}; // currency -> {total, closing, diff, badge}
  const hidden = {}; // "currency:section" -> spacer rows with their place
  let data;
  let dirty = false;
  let nextId = 1;

  // Amount cells may hold simple formulas such as =2900-700; read them without eval
  function evaluate(text) {
    const src = text.replace(/\s+/g, "");
    if (!/^[0-9.+\-*/()]+$/.test(src)) return NaN;
    let i = 0;
    function number() {
      const m = /^\d*\.?\d+/.exec(src.slice(i));
      if (!m) throw new Error();
      i += m[0].length;
      return parseFloat(m[0]);
    }
    function factor() {
      if (src[i] === "-") { i += 1; return -factor(); }
      if (src[i] === "+") { i += 1; return factor(); }
      if (src[i] === "(") {
        i += 1;
        const v = expr();
        if (src[i] !== ")") throw new Error();
        i += 1;
        return v;
      }
      return number();
    }
    function term() {
      let v = factor();
      while (src[i] === "*" || src[i] === "/") {
        const op = src[i];
        i += 1;
        v = op === "*" ? v * factor() : v / factor();
      }
      return v;
    }
    function expr() {
      let v = term();
      while (src[i] === "+" || src[i] === "-") {
        const op = src[i];
        i += 1;
        v = op === "+" ? v + term() : v - term();
      }
      return v;
    }
    try {
      const v = expr();
      return i === src.length ? v : NaN;
    } catch (e) {
      return NaN;
    }
  }

  function amountOf(value) {
    if (typeof value === "number") return value;
    if (value == null || value === "") return 0;
    const text = String(value).trim();
    if (text.startsWith("=")) return evaluate(text.slice(1));
    const n = Number(text.replace(/,/g, ""));
    return Number.isFinite(n) ? n : NaN;
  }

  function empty(v) {
    return v == null || (typeof v === "string" && v.trim() === "");
  }

  function markDirty() {
    if (!dirty) {
      dirty = true;
      window.addEventListener("beforeunload", warn);
    }
  }

  function warn(event) {
    event.preventDefault();
    event.returnValue = "";
  }

  function columns(fields) {
    return fields.map((name, i) => {
      const col = {
        headerName: name,
        field: name,
        editable: true,
        valueGetter: (p) => p.data.values[name],
        valueSetter: (p) => {
          p.data.values[name] = p.newValue === "" ? null : p.newValue;
          return true;
        },
        cellClassRules: {
          "cell-yellow": (p) => p.data.yellow.includes(name) && empty(p.data.values[name]),
          "cell-changed": (p) => p.data.src !== null && p.data.original[name] !== p.data.values[name],
        },
        tooltipValueGetter: (p) => {
          const v = p.data.values[name];
          return typeof v === "string" && v.length > 40 ? v : null;
        },
      };
      if (i === 0) col.rowDrag = true;
      if (name === "Amount") {
        col.type = "rightAligned";
        col.valueFormatter = (p) => {
          const n = amountOf(p.value);
          return Number.isNaN(n) ? String(p.value) : (empty(p.value) ? "" : G.formatMoney(n));
        };
      } else if (DATES.has(name)) {
        col.valueFormatter = (p) => G.formatDate(p.value);
      }
      if (name === "Description" || name === "Comments") col.maxWidth = 420;
      return col;
    });
  }

  function refreshTotals() {
    let yellow = 0;
    Object.entries(grids).forEach(([currency, apis]) => {
      let sum = 0;
      let bad = false;
      Object.values(apis).forEach((api) => {
        api.forEachNode((node) => {
          const n = amountOf(node.data.values.Amount);
          if (Number.isNaN(n)) bad = true;
          else sum += n;
          node.data.yellow.forEach((name) => { if (empty(node.data.values[name])) yellow += 1; });
        });
      });
      const t = totals[currency];
      t.total.textContent = bad ? "—" : G.formatMoney(sum);
      if (t.closingValue === null || bad) {
        t.diff.textContent = "—";
        t.badge.replaceChildren();
        return;
      }
      const diff = Math.round((sum - t.closingValue) * 100) / 100;
      t.diff.textContent = G.formatMoney(diff === 0 ? 0 : diff);
      const ok = diff === 0;
      t.badge.replaceChildren(G.el("span", {
        class: `badge border ${ok ? "bg-success-subtle text-success-emphasis border-success-subtle"
          : "bg-danger-subtle text-danger-emphasis border-danger-subtle"}`,
        text: ok ? "Balanced" : "Not balanced",
      }));
    });
    yellowBox.replaceChildren(yellow
      ? G.el("span", { class: "text-danger", text: `${yellow} yellow cell${yellow === 1 ? "" : "s"} to fill` })
      : G.el("span", { class: "text-success", text: "No yellow cells to fill" }));
  }

  function rowsOf(list) {
    return list.map((row) => ({
      id: `r${nextId++}`,
      src: row.src,
      values: Object.assign({}, row.values),
      original: Object.assign({}, row.values),
      yellow: row.yellow || [],
    }));
  }

  // Spacer rows of the report (no text, no amount) are kept where they are but not shown
  function isBlank(row) {
    return Object.values(row.values).every((v) => empty(v) || v === 0);
  }

  function sectionBlock(currency, key, title, rows) {
    const blanks = [];
    const shown = [];
    rows.forEach((row, index) => (isBlank(row) ? blanks.push({ index, row }) : shown.push(row)));
    hidden[`${currency}:${key}`] = blanks;
    const gridHost = G.el("div", { class: "ag-theme-quartz oe-grid", id: `grid-${currency}-${key}` });
    const add = G.el("button", { type: "button", class: "btn btn-sm btn-outline-secondary", text: "Add row" });
    const del = G.el("button", { type: "button", class: "btn btn-sm btn-outline-danger", text: "Delete selected", disabled: true });
    const block = G.el("section", { class: "mb-3" }, [
      G.el("div", { class: "d-flex align-items-center gap-2 mb-1" }, [
        G.el("h3", { class: "h6 m-0 small fw-semibold", text: title }),
        G.el("div", { class: "ms-auto d-flex gap-2" }, [add, del]),
      ]),
      gridHost,
    ]);
    const api = agGrid.createGrid(gridHost, G.defaultOptions({
      columnDefs: columns(data.fields),
      defaultColDef: { sortable: false, filter: false, resizable: true, minWidth: 90 },
      rowData: rowsOf(shown),
      getRowId: (p) => p.data.id,
      domLayout: "autoHeight",
      rowDragManaged: true,
      rowSelection: { mode: "multiRow", checkboxes: true, headerCheckbox: true, enableClickSelection: false },
      rowClassRules: { "row-added": (p) => p.data.src === null },
      stopEditingWhenCellsLoseFocus: true,
      enableCellTextSelection: false,
      onCellValueChanged: (event) => {
        markDirty();
        event.api.refreshCells({ rowNodes: [event.node], force: true });
        refreshTotals();
      },
      onRowDragEnd: () => markDirty(),
      onSelectionChanged: (event) => { del.disabled = event.api.getSelectedRows().length === 0; },
    }));
    add.addEventListener("click", () => {
      const row = { id: `r${nextId++}`, src: null, values: {}, original: {}, yellow: [] };
      const result = api.applyTransaction({ add: [row] });
      markDirty();
      const node = result.add[0];
      api.ensureNodeVisible(node);
      api.startEditingCell({ rowIndex: node.rowIndex, colKey: data.fields[0] });
    });
    del.addEventListener("click", () => {
      const selected = api.getSelectedRows();
      if (!selected.length) return;
      api.applyTransaction({ remove: selected });
      markDirty();
      refreshTotals();
    });
    return { block, api };
  }

  function currencyBlock(currency, info) {
    const total = G.el("td", { class: "text-end" });
    const diff = G.el("td", { class: "text-end" });
    const badge = G.el("td");
    const closingValue = info.closing === null ? null : Number(info.closing);
    totals[currency] = { total, diff, badge, closingValue };
    const table = G.el("table", { class: "table table-sm align-middle small balance-table mb-2" }, [
      G.el("thead", { class: "table-light" }, [G.el("tr", {}, [
        G.el("th", { text: "Report total", class: "text-end" }),
        G.el("th", { text: "Bank Statement closing", class: "text-end" }),
        G.el("th", { text: "Difference", class: "text-end" }),
        G.el("th"),
      ])]),
      G.el("tbody", {}, [G.el("tr", {}, [
        total,
        G.el("td", { class: "text-end", text: closingValue === null ? "—" : G.formatMoney(closingValue) }),
        diff,
        badge,
      ])]),
    ]);
    const card = G.el("div", { class: "card mb-3" }, [
      G.el("div", { class: "card-header py-2 fw-semibold", text: `(${currency})` }),
    ]);
    const body = G.el("div", { class: "card-body py-2" }, [G.el("div", { class: "col-lg-6" }, [table])]);
    card.appendChild(body);
    host.appendChild(card);
    grids[currency] = {};
    SECTIONS.forEach(([key, title]) => {
      const { block, api } = sectionBlock(currency, key, title, info.sections[key] || []);
      body.appendChild(block);
      grids[currency][key] = api;
    });
  }

  function payload() {
    const currencies = {};
    Object.entries(grids).forEach(([currency, apis]) => {
      currencies[currency] = {};
      Object.entries(apis).forEach(([key, api]) => {
        api.stopEditing();
        const rows = [];
        api.forEachNodeAfterFilterAndSort((node) => rows.push({ src: node.data.src, values: node.data.values }));
        (hidden[`${currency}:${key}`] || []).forEach(({ index, row }) => {
          rows.splice(Math.min(index, rows.length), 0, { src: row.src, values: row.values });
        });
        currencies[currency][key] = rows;
      });
    });
    return { base_version_id: data.base_version_id, currencies };
  }

  saveButton.addEventListener("click", () => {
    errorBox.textContent = "";
    saveButton.disabled = true;
    fetch(host.dataset.saveUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(payload()),
    })
      .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
      .then(({ ok, body }) => {
        if (!ok) throw new Error(body.error || "Not saved.");
        window.removeEventListener("beforeunload", warn);
        window.location.assign(body.redirect);
      })
      .catch((e) => {
        errorBox.textContent = e.message;
        saveButton.disabled = false;
      });
  });

  G.fetchJson(host.dataset.url)
    .then((loaded) => {
      if (loaded.error) throw new Error(loaded.error);
      data = loaded;
      document.getElementById("oe-base").textContent = data.base;
      Object.entries(data.currencies).forEach(([currency, info]) => currencyBlock(currency, info));
      refreshTotals();
      saveButton.disabled = false;
    })
    .catch((error) => host.replaceChildren(G.el("p", { class: "text-danger", text: error.message })));
})();
