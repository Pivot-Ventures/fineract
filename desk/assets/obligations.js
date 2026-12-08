/* Zera Desk: Fees & subscriptions (obligations.html).
 * Lists joining fees outstanding, subscriptions due / in grace / overdue and the renewal calendar,
 * from the member gateway's nightly snapshot (GET /mobile/api/v1/admin/obligations).
 * CSV is built here; PDF comes from GET /mobile/api/v1/admin/reports/obligations.pdf. */
(function () {
  "use strict";

  /* ---------------- shared helpers (same in each Scheme page) ---------------- */
  var GW = "/mobile/api/v1";
  function staffHeader() {
    var s = (typeof window !== "undefined" && window.FineractAPI && window.FineractAPI.getSession()) || {};
    return "Basic " + (s.base64EncodedAuthenticationKey || "");
  }
  function query(params) {
    var q = Object.keys(params || {}).filter(function (k) { return params[k] !== "" && params[k] != null; })
      .map(function (k) { return encodeURIComponent(k) + "=" + encodeURIComponent(params[k]); }).join("&");
    return q ? "?" + q : "";
  }
  async function gw(method, path, body) {
    var init = { method: method, credentials: "same-origin",
      headers: { Accept: "application/json", "X-Staff-Authorization": staffHeader() } };
    if (body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
    var res;
    try { res = await fetch(GW + path, init); } catch (e) { throw new Error("Cannot reach the member gateway."); }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (!res.ok) {
      var err = new Error((data && data.message) || ("Member gateway returned HTTP " + res.status));
      err.status = res.status; err.data = data;
      throw err;
    }
    return data;
  }
  function csvCell(v) {
    var s = v === null || v === undefined ? "" : String(v);
    if (/^[=+@\t\r]/.test(s) || /^-[^0-9.]/.test(s)) s = "'" + s;   // no spreadsheet formulas from data
    return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }
  function toCSV(header, rows) {
    return [header].concat(rows).map(function (r) { return r.map(csvCell).join(","); }).join("\r\n") + "\r\n";
  }
  function saveBlob(blob, filename) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
  }
  async function downloadPdf(name, params) {
    var res;
    try {
      res = await fetch(GW + "/admin/reports/" + name + ".pdf" + query(params),
        { headers: { "X-Staff-Authorization": staffHeader() }, credentials: "same-origin" });
    } catch (e) { throw new Error("Cannot reach the member gateway."); }
    if (!res.ok) throw new Error("The PDF export failed (HTTP " + res.status + ").");
    saveBlob(await res.blob(), name + "-" + new Date().toISOString().slice(0, 10) + ".pdf");
  }
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "class") n.className = attrs[k];
      else n.setAttribute(k, attrs[k]);
    });
    (kids || []).forEach(function (c) { if (c != null) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function chip(pair) { return el("span", { class: "chip " + pair[1], text: pair[0] }); }
  function when(ts) {
    return ts ? new Date(ts * 1000).toLocaleString("en-UG", { timeZone: "Africa/Kampala", dateStyle: "medium", timeStyle: "short" }) : "never";
  }
  function fillTable(tbody, rows, cols, empty) {
    tbody.textContent = "";
    if (!rows.length) { tbody.appendChild(el("tr", {}, [el("td", { colspan: String(cols), class: "text-muted", text: empty })])); return; }
    rows.forEach(function (r) { tbody.appendChild(r); });
  }

  /* ---------------- page logic ---------------- */
  var SUB = {
    paid: ["Paid", "green"], due: ["Due", "amber"], grace: ["In grace", "amber"], overdue: ["Overdue", "red"],
    not_due: ["Not yet due", "gray"], not_required: ["Not required", "gray"]
  };
  var JOIN = {
    paid: ["Paid", "green"], outstanding: ["Outstanding", "red"], not_raised: ["Not raised", "amber"],
    not_required: ["Not required", "gray"], not_configured: ["Not configured", "gray"]
  };
  function subLabel(s) { return SUB[s] || [s || "—", "gray"]; }
  function joinLabel(s) { return JOIN[s] || [s || "—", "gray"]; }
  function owed(o) {
    var s = o.subscription || {};
    return Number(s.outstanding || 0) + Number(s.arrears || 0);
  }

  var CSV_HEADER = ["Member no", "Name", "Type", "Joined", "Joining fee", "Joining fee outstanding", "Subscription",
    "Due date", "Grace ends", "Renewal date", "Subscription owed", "Shares held", "Shares required", "Standing"];
  function csvRows(items) {
    return items.map(function (o) {
      var s = o.subscription || {}, j = o.joiningFee || {}, sh = o.shares || {};
      return [o.memberNo, o.name, o.memberType, o.joinedOn, joinLabel(j.status)[0], j.outstanding || 0, subLabel(s.status)[0],
        s.dueDate, s.graceEndsOn, s.renewalDate, owed(o), sh.held, sh.required, o.status];
    });
  }

  var api = typeof window !== "undefined" ? window.FineractAPI : null;
  var exportsObj = { toCSV: toCSV, csvCell: csvCell, csvRows: csvRows, subLabel: subLabel, joinLabel: joinLabel, owed: owed, query: query };
  if (typeof module === "object" && module.exports) module.exports = exportsObj;
  if (typeof document === "undefined" || !api || document.body.getAttribute("data-page") !== "obligations") return;

  var $ = function (id) { return document.getElementById(id); };
  var state = { report: null };

  function money(v) { return api.formatMoney(v, (state.report && state.report.currency) || "UGX"); }

  function render(rep) {
    state.report = rep;
    var s = rep.summary;
    $("kpi-members").textContent = api.formatNumber ? api.formatNumber(s.members) : String(s.members);
    $("kpi-good").textContent = s.goodStanding + " in good standing";
    $("kpi-joining").textContent = money(s.joiningOutstanding.amount);
    $("kpi-joining-meta").textContent = s.joiningOutstanding.count + " member(s)";
    $("kpi-subs").textContent = money(s.subscriptionOutstanding);
    $("kpi-subs-meta").textContent = s.subscriptions.due + " due · " + s.subscriptions.grace + " in grace · " + s.subscriptions.overdue + " overdue";
    $("kpi-shares").textContent = String(s.belowMinimumShares);
    $("ob-asof").textContent = rep.asOf ? "Snapshot from " + when(rep.asOf) + (rep.lastRun ? " · last daily run " + rep.lastRun.run_date : "") :
      "No snapshot yet: press Refresh to build one.";
    fillTable($("ob-table").querySelector("tbody"), rep.items.map(function (o) {
      var link = el("a", { href: "client-detail.html?id=" + encodeURIComponent(o.clientId), text: o.name || ("#" + o.clientId) });
      var s2 = o.subscription || {}, j = o.joiningFee || {}, sh = o.shares || {};
      return el("tr", {}, [
        el("td", { class: "mono", text: o.memberNo || "" }), el("td", {}, [link]), el("td", { text: o.memberType }),
        el("td", { text: o.joinedOn || "—" }),
        el("td", {}, [chip(joinLabel(j.status))]), el("td", { class: "text-right", text: money(j.outstanding) }),
        el("td", {}, [chip(subLabel(s2.status))]), el("td", { text: s2.dueDate || "—" }), el("td", { text: s2.renewalDate || "—" }),
        el("td", { class: "text-right", text: money(owed(o)) }),
        el("td", { class: "text-right", text: (sh.held || 0) + " / " + (sh.required || 0) })
      ]);
    }), 11, "No members match.");
    fillTable($("ob-calendar").querySelector("tbody"), rep.calendar.map(function (m) {
      return el("tr", {}, [el("td", { text: m.month }), el("td", { class: "text-right", text: String(m.count) }),
        el("td", { class: "text-right", text: money(m.amount) })]);
    }), 3, "No renewals in the next 12 months.");
  }

  function params() { return { status: $("ob-status").value, q: $("ob-q").value.trim() }; }

  async function load() {
    $("ob-error").textContent = "";
    try { render(await gw("GET", "/admin/obligations" + query(params()))); } catch (e) { api.showError($("ob-error"), e); }
  }

  $("ob-filter").addEventListener("submit", function (e) { e.preventDefault(); load(); });
  $("ob-status").addEventListener("change", load);
  $("ob-refresh").addEventListener("click", async function () {
    try {
      await gw("POST", "/admin/obligations/refresh");
      api.toast("Refreshing from Fineract; reload in a minute.", "info");
    } catch (e) { api.showError($("ob-error"), e); }
  });
  $("ob-csv").addEventListener("click", function () {
    if (!state.report) return;
    saveBlob(new Blob([toCSV(CSV_HEADER, csvRows(state.report.items))], { type: "text/csv" }),
      "obligations-" + new Date().toISOString().slice(0, 10) + ".csv");
  });
  $("ob-pdf").addEventListener("click", function () {
    downloadPdf("obligations", params()).catch(function (e) { api.showError($("ob-error"), e); });
  });
  load();
})();
