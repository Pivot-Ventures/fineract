/* Zera Desk: Share register (share-register.html).
 * Every member's shareholding (shares, value, paid-up capital, purchase dates), totals issued and
 * paid-up per class, and holders near or over their class limit. Data comes from Fineract share
 * accounts through the gateway (GET /mobile/api/v1/admin/share-register). */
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
  var FLAGS = { ok: ["Within limits", "green"], near_limit: ["Near limit", "amber"], over_limit: ["Over limit", "red"],
    below_minimum: ["Below minimum", "amber"] };
  function flagLabel(f) { return FLAGS[f] || [f || "—", "gray"]; }
  function filterHolders(holders, flag, kind, q) {
    q = (q || "").trim().toLowerCase();
    return holders.filter(function (h) {
      if (flag && flag !== "all" && (flag === "attention" ? h.flag === "ok" : h.flag !== flag)) return false;
      if (kind && kind !== "all" && h.kind !== kind) return false;
      if (q && (h.name || "").toLowerCase().indexOf(q) < 0 &&
          !h.accounts.some(function (a) { return String(a.accountNo || "").indexOf(q) >= 0; })) return false;
      return true;
    });
  }
  var CSV_HEADER = ["Client id", "Name", "Class", "Share accounts", "Shares", "Value", "Paid-up", "First purchase",
    "Last purchase", "Limit", "% of limit", "Flag"];
  function csvRows(holders) {
    return holders.map(function (h) {
      return [h.clientId, h.name, h.kind, h.accounts.map(function (a) { return a.accountNo; }).join(" "), h.shares, h.value,
        h.paidUp, h.firstPurchase, h.lastPurchase, h.limit, h.percentOfLimit, flagLabel(h.flag)[0]];
    });
  }

  var api = typeof window !== "undefined" ? window.FineractAPI : null;
  if (typeof module === "object" && module.exports) {
    module.exports = { toCSV: toCSV, csvRows: csvRows, filterHolders: filterHolders, flagLabel: flagLabel };
  }
  if (typeof document === "undefined" || !api || document.body.getAttribute("data-page") !== "share-register") return;

  var $ = function (id) { return document.getElementById(id); };
  var state = { reg: null };
  function money(v) { return api.formatMoney(v, (state.reg && state.reg.currency) || "UGX"); }

  function kpi(id, t) {
    $(id).textContent = money(t.paidUp);
    $(id + "-meta").textContent = t.shares.toLocaleString("en-UG") + " shares · " + t.holders + " holder(s) · value " + money(t.value);
  }

  function renderHolders() {
    var reg = state.reg;
    var rows = filterHolders(reg.holders, $("sr-flag").value, $("sr-kind").value, $("sr-q").value);
    fillTable($("sr-table").querySelector("tbody"), rows.map(function (h) {
      var accs = el("td", {});
      h.accounts.forEach(function (a, i) {
        if (i) accs.appendChild(document.createTextNode(", "));
        accs.appendChild(el("a", { href: "share-detail.html?id=" + encodeURIComponent(a.id), title: "Share statement", text: a.accountNo || ("#" + a.id) }));
      });
      return el("tr", {}, [
        el("td", {}, [el("a", { href: "client-detail.html?id=" + encodeURIComponent(h.clientId), text: h.name || ("#" + h.clientId) })]),
        el("td", { text: h.kind === "founder" ? "Founder" : "Ordinary" }), accs,
        el("td", { class: "text-right", text: String(h.shares) }), el("td", { class: "text-right", text: money(h.value) }),
        el("td", { class: "text-right", text: money(h.paidUp) }),
        el("td", { text: h.firstPurchase || "—" }), el("td", { text: h.lastPurchase || "—" }),
        el("td", { class: "text-right", text: h.percentOfLimit == null ? "—" : h.percentOfLimit + "% of " + h.limit }),
        el("td", {}, [chip(flagLabel(h.flag))])
      ]);
    }), 10, "No shareholders match.");
    state.rows = rows;
  }

  function render(reg) {
    state.reg = reg;
    kpi("kpi-all", reg.totals.all);
    kpi("kpi-ord", reg.totals.ordinary);
    kpi("kpi-fnd", reg.totals.founder);
    $("kpi-flagged").textContent = String(reg.flagged);
    $("kpi-flagged-meta").textContent = "at ≥" + reg.nearLimitPercent + "% of limit (ordinary " + reg.limits.ordinary + ", founder " + reg.limits.founder + ")";
    $("sr-sub").textContent = "Unit price " + money(reg.unitPrice) + " · minimum " + reg.minShares + " share(s) for membership · from Fineract share accounts.";
    fillTable($("sr-products").querySelector("tbody"), reg.products.map(function (p) {
      return el("tr", {}, [el("td", { text: p.name || ("#" + p.id) }), el("td", { text: p.kind }),
        el("td", { class: "text-right", text: money(p.unitPrice) }), el("td", { class: "text-right", text: String(p.authorised) }),
        el("td", { class: "text-right", text: String(p.limit) })]);
    }), 5, "No share products configured.");
    renderHolders();
  }

  async function load() {
    $("sr-error").textContent = "";
    try { render(await gw("GET", "/admin/share-register")); } catch (e) { api.showError($("sr-error"), e); }
  }
  $("sr-filter").addEventListener("submit", function (e) { e.preventDefault(); if (state.reg) renderHolders(); });
  ["sr-flag", "sr-kind"].forEach(function (id) { $(id).addEventListener("change", function () { if (state.reg) renderHolders(); }); });
  $("sr-csv").addEventListener("click", function () {
    if (!state.rows) return;
    saveBlob(new Blob([toCSV(CSV_HEADER, csvRows(state.rows))], { type: "text/csv" }),
      "share-register-" + new Date().toISOString().slice(0, 10) + ".csv");
  });
  $("sr-pdf").addEventListener("click", function () {
    downloadPdf("share-register", {}).catch(function (e) { api.showError($("sr-error"), e); });
  });
  load();
})();
