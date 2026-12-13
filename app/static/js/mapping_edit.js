// Mapping page in edit mode (US-30): cells, added and deleted rows go into the team's draft at once.
(function () {
  "use strict";
  const G = window.ReconGrid;
  const host = document.getElementById("edit-grid");
  if (!host) return;
  const csrf = document.querySelector("meta[name=csrf-token]").content;
  const errorBox = document.getElementById("edit-error");
  const sheet = host.dataset.sheet;
  const editable = host.dataset.editable === "true";
  let api;

  function post(url, body) {
    errorBox.textContent = "";
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    })
      .then((r) => r.json().then((data) => ({ ok: r.ok, data })))
      .then(({ ok, data }) => {
        if (!ok) throw new Error(data.error || "Not saved.");
        return data;
      });
  }

  function columns(data) {
    return data.columns.map((name, i) => ({
      headerName: name || " ",
      colId: `c${i}`,
      editable: (p) => editable && Boolean(name) && p.data.state !== "delete",
      valueGetter: (p) => p.data.values[i],
      valueSetter: (p) => {
        p.data.values[i] = p.newValue === "" ? null : p.newValue;
        return true;
      },
      pinned: i === 0 ? "left" : undefined,
    }));
  }

  G.fetchJson(host.dataset.url)
    .then((data) => {
      api = agGrid.createGrid(
        host,
        G.defaultOptions({
          columnDefs: columns(data),
          rowData: data.rows,
          getRowId: (p) => p.data.key,
          rowSelection: { mode: "singleRow", checkboxes: false, enableClickSelection: true },
          rowClassRules: {
            "row-added": (p) => p.data.state === "add",
            "row-edited": (p) => p.data.state === "edit",
            "row-deleted": (p) => p.data.state === "delete",
          },
          stopEditingWhenCellsLoseFocus: true,
          onCellValueChanged: (event) => {
            const i = Number(event.colDef.colId.slice(1));
            post(host.dataset.cellUrl, {
              sheet,
              row: event.data.key,
              column: data.columns[i],
              value: event.newValue === "" ? null : event.newValue,
            })
              .then(() => {
                if (event.data.state !== "add") event.data.state = "edit";
                api.redrawRows({ rowNodes: [event.node] });
              })
              .catch((e) => {
                event.data.values[i] = event.oldValue;
                api.refreshCells({ rowNodes: [event.node], force: true });
                errorBox.textContent = e.message;
              });
          },
        })
      );
      G.bindQuickFilter(api);
    })
    .catch((error) => host.replaceChildren(G.el("p", { class: "text-danger p-3", text: error.message })));

  const addButton = document.getElementById("add-row");
  if (addButton) {
    addButton.addEventListener("click", () => {
      post(host.dataset.rowsUrl, { sheet })
        .then((data) => {
          const width = api.getColumnDefs().length;
          const result = api.applyTransaction({
            add: [{ key: data.result, values: new Array(width).fill(null), state: "add" }],
          });
          const node = result.add[0];
          api.ensureNodeVisible(node, "bottom");
          api.startEditingCell({ rowIndex: node.rowIndex, colKey: "c0" });
        })
        .catch((e) => (errorBox.textContent = e.message));
    });
  }

  const deleteButton = document.getElementById("delete-row");
  if (deleteButton) {
    deleteButton.addEventListener("click", () => {
      const node = api.getSelectedNodes()[0];
      if (!node) {
        errorBox.textContent = "Select a row first.";
        return;
      }
      post(host.dataset.deleteUrl, { sheet, row: node.data.key })
        .then(() => {
          if (node.data.state === "add") {
            api.applyTransaction({ remove: [node.data] });
          } else {
            node.data.state = "delete";
            api.redrawRows({ rowNodes: [node] });
          }
        })
        .catch((e) => (errorBox.textContent = e.message));
    });
  }
})();
