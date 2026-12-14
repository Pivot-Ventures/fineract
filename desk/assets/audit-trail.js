/* Desk -> Audit trail: Fineract command log (/audits) + member gateway audit (/v1/admin/audit). */
(function (global) {
  "use strict";
  var api = global.FineractAPI;
  var ui = global.SchemeUI;
  var h = ui.h;
  var PAGE = 50;
  var EXPORT_MAX = 5000;

  /* Fineract filters -> /audits query string. Dates are yyyy-MM-dd (whole days, tenant time). */
  function coreQuery(f, offset, limit) {
    return "/audits" + ui.qs({
      paged: "true", includeJson: "true", orderBy: "id", sortOrder: "DESC",
      offset: offset || 0, limit: limit || PAGE,
      actionName: f.actionName, entityName: f.entityName, makerId: f.makerId, status: f.status, clientId: f.clientId,
      makerDateTimeFrom: f.from, makerDateTimeTo: f.to,
      dateFormat: f.from || f.to ? "yyyy-MM-dd" : "", locale: f.from || f.to ? "en" : ""
    });
  }

  function gatewayQuery(f, offset, limit) {
    return "/v1/admin/audit" + ui.qs({ from: f.from, to: f.to, actor: f.actor, action: f.action, clientId: f.clientId, q: f.q,
      limit: limit || PAGE, offset: offset || 0 });
  }

  /* Fineract date-times arrive as ISO strings or [y, m, d, h, mi, s] arrays. */
  function fineractTime(v) {
    if (!v) return "";
    if (Array.isArray(v)) {
      var p = function (n) { return String(n || 0).padStart(2, "0"); };
      return v[0] + "-" + p(v[1]) + "-" + p(v[2]) + (v.length > 3 ? " " + p(v[3]) + ":" + p(v[4]) + ":" + p(v[5]) : "");
    }
    return String(v).replace("T", " ").replace(/(\.\d+)?(Z|[+-]\d\d:\d\d(\[.*\])?)$/, "");
  }

  function prettyJson(s) {
    if (!s) return "";
    try { return JSON.stringify(typeof s === "string" ? JSON.parse(s) : s, null, 2); } catch (e) { return String(s); }
  }

  function where(a) {
    return [a.officeName, a.clientName, a.loanAccountNo ? "Loan " + a.loanAccountNo : "", a.savingsAccountNo ? "Savings " + a.savingsAccountNo : "",
      a.groupName].filter(Boolean).join(" · ");
  }

  var CORE_COLUMNS = ["Id", "Made on", "Maker", "Action", "Entity", "Resource id", "Office / member / account", "Checker", "Checked on", "Result", "Changes submitted"];
  function coreRow(a) {
    return [a.id, fineractTime(a.madeOnDate), a.maker || "", a.actionName || "", a.entityName || "", a.resourceId == null ? "" : a.resourceId,
      where(a), a.checker || "", fineractTime(a.checkedOnDate), a.processingResult || "", a.commandAsJson || ""];
  }
  var GW_COLUMNS = ["Id", "When (UTC)", "Actor", "Action", "Client id", "Detail", "IP"];
  function gatewayRow(a) {
    return [a.id, a.ts || "", a.actor || "", a.action || "", a.clientId == null ? "" : a.clientId,
      a.detail == null ? "" : (typeof a.detail === "string" ? a.detail : JSON.stringify(a.detail)), a.ip || ""];
  }

  global.AuditTrailPage = { coreQuery: coreQuery, gatewayQuery: gatewayQuery, fineractTime: fineractTime, prettyJson: prettyJson,
    coreRow: coreRow, gatewayRow: gatewayRow, CORE_COLUMNS: CORE_COLUMNS, GW_COLUMNS: GW_COLUMNS };
  if (!api || !global.document || global.document.body.getAttribute("data-page") !== "audit-trail") return;
  if (!api.isLoggedIn()) return;

  function $(id) { return global.document.getElementById(id); }
  var coreOffset = 0;
  var gwOffset = 0;

  function showError(err) {
    var el = $("aud-error");
    var text = "";
    if (err) text = err.status === 403 ? "Viewing the audit trail needs the READ_AUDIT permission. Ask an administrator to add it to your role." : ui.friendlyError(err);
    el.textContent = text;
    el.hidden = !text;
  }

  function options(select, list, label, value) {
    ui.fill(select, [h("option", { value: "" }, select.options && select.options[0] ? select.options[0].textContent : "Any")].concat(
      (list || []).map(function (x) { return h("option", { value: value(x) }, label(x)); })));
  }

  function coreFilters() {
    return { from: $("core-from").value, to: $("core-to").value, actionName: $("core-action").value, entityName: $("core-entity").value,
      makerId: $("core-maker").value, status: $("core-result").value, clientId: $("core-client").value };
  }
  function gwFilters() {
    return { from: $("gw-from").value, to: $("gw-to").value, actor: $("gw-actor").value.trim(), action: $("gw-action").value,
      clientId: $("gw-client").value, q: $("gw-q").value.trim() };
  }

  function coreTr(a) {
    var detail = null;
    var tr = h("tr", { class: "aud-row", tabindex: "0", "aria-expanded": "false" },
      h("td", { class: "mono" }, String(a.id)),
      h("td", null, fineractTime(a.madeOnDate)),
      h("td", null, a.maker || "—"),
      h("td", null, a.actionName || ""),
      h("td", null, a.entityName || ""),
      h("td", { class: "mono" }, a.resourceId == null ? "" : String(a.resourceId)),
      h("td", null, where(a) || "—"),
      h("td", null, a.checker || "—"),
      h("td", null, fineractTime(a.checkedOnDate) || "—"),
      h("td", null, a.processingResult === "processed" ? ui.chip("Processed", "green") :
        ui.chip(a.processingResult || "—", /reject/i.test(a.processingResult || "") ? "red" : "amber")));
    function toggle() {
      if (detail) { detail.remove(); detail = null; tr.setAttribute("aria-expanded", "false"); return; }
      detail = h("tr", { class: "aud-detail-row" }, h("td", { colspan: 10 },
        h("p", { class: "text-muted small-note" }, "Changes submitted" + (a.url ? " · " + a.url : "") + (a.ip ? " · from " + a.ip : "")),
        h("pre", { class: "aud-json" }, prettyJson(a.commandAsJson) || "(no changes recorded)")));
      tr.parentNode.insertBefore(detail, tr.nextSibling);
      tr.setAttribute("aria-expanded", "true");
    }
    tr.addEventListener("click", toggle);
    tr.addEventListener("keydown", function (e) { if (e.key === "Enter") toggle(); });
    return tr;
  }

  function gwTr(a) {
    var detail = a.detail == null ? "" : (typeof a.detail === "string" ? a.detail : JSON.stringify(a.detail));
    return h("tr", null,
      h("td", { class: "mono" }, String(a.id)),
      h("td", null, ui.when(a.ts)),
      h("td", null, a.actor || ""),
      h("td", null, a.action || ""),
      h("td", null, a.clientId == null ? "—" : h("a", { href: "client-detail.html?id=" + encodeURIComponent(a.clientId) }, String(a.clientId))),
      h("td", { class: "aud-detail" }, detail || "—"),
      h("td", { class: "mono" }, a.ip || ""));
  }

  async function loadCore(offset) {
    coreOffset = Math.max(0, offset || 0);
    var tbody = $("core-table").querySelector("tbody");
    try {
      var res = await api.get(coreQuery(coreFilters(), coreOffset, PAGE));
      var items = (res && res.pageItems) || (Array.isArray(res) ? res : []);
      showError(null);
      if (!items.length) { ui.messageRow(tbody, 10, "No commands match."); ui.pager($("core-pager"), 0, PAGE, 0, 0, loadCore); return; }
      ui.fill(tbody, items.map(coreTr));
      ui.pager($("core-pager"), coreOffset, PAGE, items.length, (res && res.totalFilteredRecords) || items.length, loadCore);
    } catch (err) {
      ui.messageRow(tbody, 10, "Could not load the command log.");
      showError(err);
    }
  }

  async function loadGateway(offset) {
    gwOffset = Math.max(0, offset || 0);
    var tbody = $("gw-table").querySelector("tbody");
    try {
      var res = await api.gateway("GET", gatewayQuery(gwFilters(), gwOffset, PAGE));
      var items = res.items || [];
      showError(null);
      if (!items.length) { ui.messageRow(tbody, 7, "No gateway events match."); ui.pager($("gw-pager"), 0, PAGE, 0, 0, loadGateway); return; }
      ui.fill(tbody, items.map(gwTr));
      ui.pager($("gw-pager"), gwOffset, PAGE, items.length, res.total || items.length, loadGateway);
    } catch (err) {
      ui.messageRow(tbody, 7, "Could not load the gateway audit log.");
      showError(err);
    }
  }

  async function exportCore() {
    var out = [];
    while (out.length < EXPORT_MAX) {
      var res = await api.get(coreQuery(coreFilters(), out.length, 500));
      var items = (res && res.pageItems) || [];
      out = out.concat(items);
      if (!items.length || out.length >= ((res && res.totalFilteredRecords) || 0)) break;
    }
    return out.slice(0, EXPORT_MAX).map(coreRow);
  }
  async function exportGateway() {
    var out = [];
    while (out.length < EXPORT_MAX) {
      var res = await api.gateway("GET", gatewayQuery(gwFilters(), out.length, 500));
      var items = res.items || [];
      out = out.concat(items);
      if (!items.length || out.length >= (res.total || 0)) break;
    }
    return out.slice(0, EXPORT_MAX).map(gatewayRow);
  }

  $("core-filter").addEventListener("submit", function (e) { e.preventDefault(); loadCore(0); });
  $("gw-filter").addEventListener("submit", function (e) { e.preventDefault(); loadGateway(0); });
  $("core-csv").addEventListener("click", function () { exportCore().then(function (r) { return api.exportCsv("core-audit", CORE_COLUMNS, r); }).catch(showError); });
  $("core-xlsx").addEventListener("click", function () { exportCore().then(function (r) { return api.exportXlsx("Core banking audit", CORE_COLUMNS, r); }).catch(showError); });
  $("gw-csv").addEventListener("click", function () { exportGateway().then(function (r) { return api.exportCsv("gateway-audit", GW_COLUMNS, r); }).catch(showError); });
  $("gw-xlsx").addEventListener("click", function () { exportGateway().then(function (r) { return api.exportXlsx("Gateway audit", GW_COLUMNS, r); }).catch(showError); });

  api.get("/audits/searchtemplate").then(function (t) {
    t = t || {};
    options($("core-action"), (t.actionNames || []).slice().sort(), String, String);
    options($("core-entity"), (t.entityNames || []).slice().sort(), String, String);
    options($("core-maker"), t.appUsers || [], function (u) { return u.username; }, function (u) { return String(u.id); });
    options($("core-result"), t.processingResults || [], function (r) { return r.processingResult; }, function (r) { return String(r.id); });
  }).catch(function () { /* filters stay free of options; the list still loads */ });
  api.gateway("GET", "/v1/admin/audit/actions").then(function (res) {
    options($("gw-action"), (res.actions || []).slice().sort(), String, String);
  }).catch(function () {});

  loadCore(0);
  loadGateway(0);
})(window);
