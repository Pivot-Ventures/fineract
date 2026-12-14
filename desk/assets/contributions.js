/* Zera Desk: Savings compliance (contributions.html).
 * Monthly deposits per member against the scheme's monthly minimum, inactive accounts and missed
 * months, from the gateway snapshot (GET /mobile/api/v1/admin/contributions). CSV here; PDF from
 * GET /mobile/api/v1/admin/reports/contributions.pdf. */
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
  var CSV_HEADER = ["Member no", "Name", "Type", "Month", "Deposited", "Minimum", "Status", "Last deposit", "Inactive",
    "Missed months", "Savings started", "Eligible on"];
  function rowStatus(r) {
    if (!r.held) return ["Not held to minimum", "gray"];
    return r.met ? ["Met", "green"] : ["Below minimum", "red"];
  }
  function csvRows(rep) {
    return rep.items.map(function (r) {
      return [r.memberNo, r.name, r.memberType, rep.month, r.deposited, r.minimum, rowStatus(r)[0], r.lastDepositOn,
        r.inactive ? "yes" : "no", (r.missedMonths || []).join(" "), r.commencedOn, r.eligibleOn];
    });
  }
  function complianceRate(summary) {
    return summary.held ? Math.round(1000 * summary.met / summary.held) / 10 : null;
  }

  var api = typeof window !== "undefined" ? window.FineractAPI : null;
  if (typeof module === "object" && module.exports) {
    module.exports = { toCSV: toCSV, csvRows: csvRows, rowStatus: rowStatus, complianceRate: complianceRate, query: query };
  }
  if (typeof document === "undefined" || !api || document.body.getAttribute("data-page") !== "contributions") return;

  var $ = function (id) { return document.getElementById(id); };
  var state = { report: null };
  function money(v) { return api.formatMoney(v, (state.report && state.report.currency) || "UGX"); }

  function render(rep) {
    state.report = rep;
    var sel = $("co-month");
    if (!sel.options.length) {
      rep.months.forEach(function (m) { sel.appendChild(el("option", { value: m, text: m })); });
    }
    sel.value = rep.month;
    var s = rep.summary, rate = complianceRate(s);
    $("kpi-rate").textContent = rate === null ? "—" : rate + "%";
    $("kpi-rate-meta").textContent = s.met + " of " + s.held + " met UGX " + Number(rep.monthlyMinimum).toLocaleString("en-UG");
    $("kpi-below").textContent = String(s.below);
    $("kpi-inactive").textContent = String(s.inactive);
    $("kpi-inactive-meta").textContent = "no deposit in " + rep.inactiveAfterMonths + " months";
    $("kpi-missed").textContent = String(s.withMissed);
    $("kpi-deposited").textContent = money(s.deposited);
    $("co-asof").textContent = rep.asOf ? "Snapshot from " + when(rep.asOf) + ". Deposits to the member's savings product count; reversed deposits do not." :
      "No snapshot yet: refresh it from Fees & subscriptions.";
    fillTable($("co-table").querySelector("tbody"), rep.items.map(function (r) {
      return el("tr", {}, [
        el("td", { class: "mono", text: r.memberNo || "" }),
        el("td", {}, [el("a", { href: "client-detail.html?id=" + encodeURIComponent(r.clientId), text: r.name || ("#" + r.clientId) })]),
        el("td", { text: r.memberType }),
        el("td", { class: "text-right", text: money(r.deposited) }), el("td", { class: "text-right", text: money(r.minimum) }),
        el("td", {}, [chip(rowStatus(r))]),
        el("td", { text: r.lastDepositOn || "never" }),
        el("td", {}, [r.inactive ? chip(["Inactive", "amber"]) : document.createTextNode("")]),
        el("td", { text: (r.missedMonths || []).join(", ") || "—" })
      ]);
    }), 9, "No members match.");
  }

  function params() { return { month: $("co-month").value, status: $("co-status").value, q: $("co-q").value.trim() }; }
  async function load() {
    $("co-error").textContent = "";
    try { render(await gw("GET", "/admin/contributions" + query(params()))); } catch (e) { api.showError($("co-error"), e); }
  }
  $("co-filter").addEventListener("submit", function (e) { e.preventDefault(); load(); });
  $("co-month").addEventListener("change", load);
  $("co-status").addEventListener("change", load);
  $("co-csv").addEventListener("click", function () {
    if (!state.report) return;
    saveBlob(new Blob([toCSV(CSV_HEADER, csvRows(state.report))], { type: "text/csv" }), "contributions-" + state.report.month + ".csv");
  });
  $("co-pdf").addEventListener("click", function () {
    downloadPdf("contributions", params()).catch(function (e) { api.showError($("co-error"), e); });
  });
  load();
})();
