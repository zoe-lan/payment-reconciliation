// Results grid (US-03), match detail panel (US-04) and the maker's final status (US-13, US-15).
(function () {
  "use strict";
  const G = window.ReconGrid;
  const el = G.el;
  const host = document.getElementById("results-grid");
  if (!host) return;

  const statusFilter = document.getElementById("status-filter");
  const openOnly = document.getElementById("open-only");
  const panelNode = document.getElementById("detail-panel");
  const panelBody = document.getElementById("detail-body");
  const panelTitle = document.getElementById("detail-title");
  const openBadge = document.getElementById("open-badge");
  const canDecide = host.dataset.canDecide === "true";
  const csrfMeta = document.querySelector("meta[name=csrf-token]");
  let colours = {};

  function statusBadge(status) {
    const c = colours[status] || {};
    return el("span", {
      class: "badge program-status",
      text: status || "",
      style: { backgroundColor: G.colour(c.fill) || "#fff", color: G.colour(c.font) || "#000" },
    });
  }

  function statusCell(params) {
    return params.value ? statusBadge(params.value) : "";
  }

  function finalCell(params) {
    const d = params.data || {};
    if (!d.final_status) return el("span", { class: "text-warning-emphasis", text: "Not set" });
    return el("span", { class: "d-inline-flex align-items-center gap-1" }, [
      el("span", { text: d.final_status }),
      el("span", { class: "badge text-bg-light border final-source", text: d.final_source }),
      d.override ? el("span", { class: "badge bg-danger-subtle text-danger-emphasis border border-danger-subtle", text: "Override" }) : null,
      d.program_changed ? el("span", { class: "badge bg-warning-subtle text-warning-emphasis border border-warning-subtle", text: "Changed" }) : null,
    ].filter(Boolean));
  }

  const columnDefs = [
    { headerName: "Program result", field: "program_status", cellRenderer: statusCell, pinned: "left", minWidth: 170 },
    { headerName: "Trans Number", field: "trans_number", pinned: "left" },
    { headerName: "Final status", field: "final_status", cellRenderer: finalCell, pinned: "left", minWidth: 220 },
    { headerName: "Dealer account", field: "dealer_account" },
    { headerName: "Dealer", field: "dealer_name", minWidth: 200 },
    { headerName: "Fund", field: "fund" },
    { headerName: "TD", field: "td", valueFormatter: (p) => G.formatDate(p.value) },
    { headerName: "Currency", field: "currency" },
    {
      headerName: "Net",
      field: "net",
      type: "rightAligned",
      filter: "agNumberColumnFilter",
      valueFormatter: (p) => G.formatMoney(p.value),
    },
    { headerName: "Remarks (bank ref)", field: "remarks" },
    { headerName: "Reason code", field: "reason_code", valueFormatter: (p) => p.value || "—" },
  ];

  const api = agGrid.createGrid(
    host,
    G.defaultOptions({
      columnDefs,
      rowData: [],
      getRowId: (p) => String(p.data.id),
      isExternalFilterPresent: () => Boolean(statusFilter.value) || openOnly.checked,
      doesExternalFilterPass: (node) =>
        (!statusFilter.value || node.data.program_status === statusFilter.value) &&
        (!openOnly.checked || !node.data.finalised),
      onRowClicked: (event) => openDetail(event.data.trans_number),
      rowClass: "clickable-row",
    })
  );
  G.bindQuickFilter(api);

  G.fetchJson(host.dataset.url)
    .then((data) => {
      colours = data.status_colours || {};
      const statuses = [...new Set(data.rows.map((r) => r.program_status))].sort();
      statuses.forEach((s) => statusFilter.appendChild(el("option", { value: s, text: s })));
      if (host.dataset.status && statuses.includes(host.dataset.status)) statusFilter.value = host.dataset.status;
      api.setGridOption("rowData", data.rows);
      api.onFilterChanged();
    })
    .catch((error) => host.before(el("p", { class: "text-danger", text: error.message })));

  statusFilter.addEventListener("change", () => api.onFilterChanged());
  openOnly.addEventListener("change", () => api.onFilterChanged());
  document.getElementById("export-csv").addEventListener("click", () =>
    api.exportDataAsCsv({ fileName: host.dataset.csvName })
  );

  // ------------------------------------------------------------ detail panel

  const SOURCE_COLUMNS = {
    bank_credits_sgd: ["Recon Status", "As of Date", "Amount", "Bank Reference", "Matched Trans Number(s)", "Text"],
    bank_credits_usd: ["Recon Status", "As of Date", "Amount", "Bank Reference", "Matched Trans Number(s)", "Text"],
    cpf_listing: ["Status", "Agent Code", "Listing File", "TD", "Fund", "Account #", "Gross", "Bank Ref"],
    platform_a_breakdown: ["Status", "Breakdown File", "Payment Date", "Fund", "TD", "Net", "Trans Number", "Bank Ref"],
    platform_b_breakdown: ["Status", "Breakdown File", "Payment Date", "Fund", "TD", "Net", "Trans Number", "Bank Ref"],
  };
  const RESULT_MARK = { pass: ["✓", "text-success", "Pass"], fail: ["✗", "text-danger", "Fail"], skip: ["—", "text-muted", "Not checked"] };

  function facts(pairs) {
    const dl = el("dl", { class: "row small mb-3 detail-facts" });
    pairs.forEach(([label, value]) => {
      if (value == null || value === "") return;
      dl.appendChild(el("dt", { class: "col-5 text-muted fw-normal", text: label }));
      dl.appendChild(el("dd", { class: "col-7 mb-1", text: String(value) }));
    });
    return dl;
  }

  function section(title, children) {
    return el("section", { class: "mb-3" }, [el("h3", { class: "h6 border-bottom pb-1", text: title }), ...children]);
  }

  function checksTable(checks) {
    const rows = checks.map((c) => {
      const [mark, cls, label] = RESULT_MARK[c.result] || RESULT_MARK.skip;
      return el("tr", {}, [
        el("td", { text: c.name }),
        el("td", { text: c.expected || "—" }),
        el("td", { text: c.actual || "—" }),
        el("td", { class: `text-center check-mark ${cls}`, title: label, "aria-label": label, text: mark }),
      ]);
    });
    return el("table", { class: "table table-sm small align-middle" }, [
      el("thead", {}, [el("tr", {}, ["Check", "Expected", "Actual", "Result"].map((h) => el("th", { text: h })))]),
      el("tbody", {}, rows),
    ]);
  }

  function sourceTable(src) {
    const wanted = (SOURCE_COLUMNS[src.key] || src.columns).filter((c) => src.columns.includes(c));
    const index = wanted.map((c) => src.columns.indexOf(c));
    const money = new Set(src.money_columns || []);
    const dates = new Set(src.date_columns || []);
    const body = src.rows.map((row) =>
      el(
        "tr",
        {},
        index.map((i, n) => {
          const name = wanted[n];
          let value = row.values[i];
          if (money.has(name)) value = G.formatMoney(value);
          else if (dates.has(name)) value = G.formatDate(value);
          const style = n === 0 && G.colour(row.colour) ? { backgroundColor: G.colour(row.colour) } : null;
          return el("td", { text: value == null ? "" : String(value), style, class: money.has(name) ? "text-end" : null });
        })
      )
    );
    return el("div", { class: "table-responsive mb-2" }, [
      el("div", { class: "small fw-semibold mb-1", text: src.title }),
      el("table", { class: "table table-sm table-bordered small source-rows" }, [
        el("thead", {}, [el("tr", {}, wanted.map((h) => el("th", { text: h })))]),
        el("tbody", {}, body),
      ]),
    ]);
  }

  // ------------------------------------------------------------ final status (US-13)

  function finalSummary(d) {
    const box = el("div", { class: "final-summary small mb-2" });
    if (!d.final_status) {
      box.appendChild(el("div", { class: "text-warning-emphasis fw-semibold", text: "Not final" }));
    } else {
      box.appendChild(
        el("div", { class: "d-flex flex-wrap align-items-center gap-1" }, [
          el("span", { class: "fw-semibold", text: d.final_status }),
          el("span", { class: "badge text-bg-light border", text: d.final_source }),
          d.override ? el("span", { class: "badge bg-danger-subtle text-danger-emphasis border border-danger-subtle", text: "Override" }) : null,
          d.final_remarks ? el("span", { class: "text-muted", text: `· ${d.final_remarks}` }) : null,
        ].filter(Boolean))
      );
    }
    const dec = d.decision;
    if (dec) {
      box.appendChild(el("div", { class: "text-muted", text: `${dec.by || ""} · ${(dec.at || "").replace("T", " ")}` }));
      box.appendChild(el("div", { text: dec.reason || "" }));
      if (d.override && d.base) {
        box.appendChild(el("div", { class: "text-muted", text: `Before: ${d.base.status}${d.base.remarks ? " · " + d.base.remarks : ""} (${d.base.source})` }));
      }
    }
    if (d.program_changed && dec) {
      box.appendChild(
        el("div", { class: "alert alert-warning py-1 px-2 mt-2 mb-0", text: `Program result changed since this decision (was ${dec.program_status || "—"}).` })
      );
    }
    return box;
  }

  function finalForm(d) {
    const form = el("form", { class: "final-form", novalidate: "novalidate" });
    const select = el("select", { class: "form-select form-select-sm", id: "final-status", required: "required" }, [
      el("option", { value: "", text: "Choose…" }),
      ...(d.allowed || []).map((s) => el("option", { value: s, text: s })),
    ]);
    select.value = d.final_status && (d.allowed || []).includes(d.final_status) ? d.final_status : "";
    const refs = [...new Set([d.final_remarks, d.remarks, d.group && d.group.bank_ref, ...(d.suggested_refs || [])].filter(Boolean))];
    const list = el("datalist", { id: "ref-options" }, refs.map((r) => el("option", { value: r })));
    const ref = el("input", { class: "form-control form-control-sm", id: "final-ref", list: "ref-options", maxlength: "64", autocomplete: "off" });
    ref.value = d.final_remarks || "";
    const reason = el("textarea", { class: "form-control form-control-sm", id: "final-reason", rows: "2", maxlength: "2000" });
    const error = el("div", { class: "text-danger small mt-1", role: "alert" });
    const save = el("button", { type: "submit", class: "btn btn-sm btn-primary", text: "Save final status" });
    const remove = d.decision ? el("button", { type: "button", class: "btn btn-sm btn-outline-secondary", text: "Remove decision" }) : null;
    form.append(
      el("div", { class: "row g-2" }, [
        el("div", { class: "col-6" }, [el("label", { class: "form-label small mb-0", for: "final-status", text: "Final status" }), select]),
        el("div", { class: "col-6" }, [el("label", { class: "form-label small mb-0", for: "final-ref", text: "Remarks (bank ref)" }), ref, list]),
        el("div", { class: "col-12" }, [el("label", { class: "form-label small mb-0", for: "final-reason", text: "Reason" }), reason]),
      ]),
      error,
      el("div", { class: "d-flex gap-2 mt-2" }, [save, remove].filter(Boolean))
    );
    function send(url, body, removing) {
      error.textContent = "";
      save.disabled = true;
      if (remove) remove.disabled = true;
      return fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrfMeta.content },
        body: JSON.stringify(body),
      })
        .then((r) => r.json().then((data) => ({ ok: r.ok, data })))
        .then(({ ok, data }) => {
          if (!ok) throw new Error(data.error || "Not saved.");
          applySaved({ ...data, removed: Boolean(removing) });
        })
        .catch((e) => {
          error.textContent = e.message;
          save.disabled = false;
          if (remove) remove.disabled = false;
        });
    }
    const url = host.dataset.finalUrl.replace("__TR__", encodeURIComponent(d.trans_number));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!select.value) return void (error.textContent = "Choose a final status.");
      send(url, { status: select.value, bank_ref: ref.value, reason: reason.value, version: d.decision ? d.decision.version : null });
    });
    if (remove) {
      remove.addEventListener("click", () => {
        send(`${url}/remove`, { reason: reason.value }, true);
      });
    }
    return form;
  }

  function applySaved(data) {
    const d = data.trade;
    const node = api.getRowNode(String(d.id));
    if (node) {
      const keep = {};
      Object.keys(node.data).forEach((k) => (keep[k] = k in d ? d[k] : node.data[k]));
      node.setData(keep);
    }
    api.onFilterChanged();
    if (openBadge) {
      openBadge.textContent = `${data.open_total} not finalised`;
      openBadge.className = `badge border ms-2 ${data.open_total ? "bg-warning-subtle text-warning-emphasis border-warning-subtle" : "bg-success-subtle text-success-emphasis border-success-subtle"}`;
    }
    const f = d.final_status ? `${d.final_status}${d.final_remarks ? " · " + d.final_remarks : ""}` : "not final";
    render(d, data.removed ? `Decision removed. Final status: ${f}.` : `Saved. Final status: ${f}.`);
  }

  function render(d, saved) {
    const group = d.group;
    const row = (group && group.row) || {};
    const parts = [
      el("div", { class: "d-flex align-items-center gap-2 mb-2" }, [
        el("span", { class: "small text-muted", text: "Program result" }),
        statusBadge(d.program_status),
        d.reason_code ? el("span", { class: "badge text-bg-light", text: d.reason_code }) : null,
      ]),
      d.reason ? el("p", { class: "small", text: d.reason }) : null,
      section("Final status", [
        saved ? el("div", { class: "alert alert-success py-1 px-2 small mb-2", role: "status", text: saved }) : null,
        finalSummary(d),
        canDecide ? finalForm(d) : null,
      ]),
      facts([
        ["Dealer account", d.dealer_account],
        ["Dealer", d.dealer_name],
        ["Fund", d.fund],
        ["TD / SD", `${G.formatDate(d.td)} / ${G.formatDate(d.sd)}`],
        ["Gross", d.gross != null ? `${G.formatMoney(d.gross)} ${d.currency || ""}` : null],
        ["Net", d.net != null ? `${G.formatMoney(d.net)} ${d.currency || ""}` : null],
        ["Remarks (bank ref)", d.remarks || "—"],
        ["Suggested bank ref", (d.suggested_refs || []).join(", ")],
        ["P&R Status (program)", d.pr_status || "—"],
        ["P&R row", d.pr_row],
      ]),
    ];
    if (group) {
      parts.push(
        section(`Group ${group.key}`, [
          facts([
            ["Status", group.status],
            ["Rule", row["Rule"] || [row["Match Key Type"], row["Match Key"]].filter(Boolean).join(": ")],
            row["Group By"] ? ["Grouped by", row["Group By"]] : ["Settlement cycle", row["Settlement Cycle"]],
            ["Trades", `${group.trades.length}: ${group.trades.join(", ")}`],
            ["Group total", G.formatMoney(group.total)],
            ["Bank ref", group.bank_ref],
          ]),
          group.checks.length ? checksTable(group.checks) : null,
        ])
      );
    }
    if (d.sources && d.sources.length) parts.push(section("Bank and source rows", d.sources.map(sourceTable)));
    panelBody.replaceChildren(...parts.filter(Boolean));
  }

  function openDetail(transNumber) {
    panelTitle.textContent = `Match detail · TR ${transNumber}`;
    panelBody.replaceChildren(el("p", { class: "text-muted", text: "Loading…" }));
    bootstrap.Offcanvas.getOrCreateInstance(panelNode).show();
    G.fetchJson(host.dataset.detailUrl.replace("__TR__", encodeURIComponent(transNumber)))
      .then(render)
      .catch((error) => panelBody.replaceChildren(el("p", { class: "text-danger", text: error.message })));
  }
})();
