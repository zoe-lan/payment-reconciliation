// A read-only grid for one sheet (Sources page, Mapping page): same rows and colours as the Excel file.
(function () {
  "use strict";
  const G = window.ReconGrid;
  const host = document.getElementById("sheet-grid");
  if (!host) return;

  G.fetchJson(host.dataset.url)
    .then((sheet) => {
      const api = agGrid.createGrid(
        host,
        G.defaultOptions({
          columnDefs: G.sheetColumns(sheet),
          rowData: sheet.rows,
          getRowStyle: G.sheetRowStyle,
        })
      );
      G.bindQuickFilter(api);
    })
    .catch((error) => {
      host.replaceChildren(G.el("p", { class: "text-danger p-3", text: error.message }));
    });
})();
