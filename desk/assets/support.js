/* Desk -> Member enquiries (gateway /v1/admin/support/*). */
(function (global) {
  "use strict";
  var api = global.FineractAPI;
  var ui = global.SchemeUI;
  var h = ui.h;

  var STATUSES = [["open", "Open"], ["in_progress", "In progress"], ["pending_member", "Waiting for member"], ["resolved", "Resolved"], ["closed", "Closed"]];
  var STATUS_LABEL = {};
  STATUSES.forEach(function (s) { STATUS_LABEL[s[0]] = s[1]; });
  var DUE_SOON_MS = 4 * 60 * 60 * 1000;
  var PAGE = 25;
  var EXPORT_MAX = 5000;

  /* -> {tone: "red"|"amber"|"green"|"gray", label} for the SLA badge. */
  function slaState(e, nowMs) {
    nowMs = nowMs === undefined ? Date.now() : nowMs;
    if (e.status === "resolved" || e.status === "closed") return { tone: "gray", label: "Done" };
    if (e.firstResponseAt) return { tone: "green", label: "Responded" };
    var due = Date.parse(e.slaDueAt || "");
    if (e.overdue || (!isNaN(due) && due <= nowMs)) return { tone: "red", label: "Overdue" };
    if (!isNaN(due) && due - nowMs <= DUE_SOON_MS) {
      var mins = Math.max(1, Math.round((due - nowMs) / 60000));
      return { tone: "amber", label: "Due in " + (mins >= 60 ? Math.round(mins / 60) + " h" : mins + " min") };
    }
    return { tone: "gray", label: isNaN(due) ? "—" : "Due " + ui.when(e.slaDueAt) };
  }

  function listQuery(f, me, offset, limit) {
    var assignee = f.assignee === "__me" ? me : (f.assignee === "__none" ? "-" : f.assignee);
    return "/v1/admin/support/enquiries" + ui.qs({ status: f.status, assignee: assignee, q: f.q, overdue: f.overdue ? "true" : "", limit: limit || PAGE, offset: offset || 0 });
  }

  function exportRows(items) {
    return items.map(function (e) {
      return [e.ref, e.memberNo || "", e.memberName || "", e.subject || "", e.category || "", STATUS_LABEL[e.status] || e.status,
        e.priority || "", e.assignee || "", e.createdAt || "", e.firstResponseAt || "", e.slaDueAt || "", e.overdue ? "yes" : "no"];
    });
  }
  var EXPORT_COLUMNS = ["Reference", "Member no", "Member", "Subject", "Category", "Status", "Priority", "Assignee", "Created (UTC)", "First response (UTC)", "SLA due (UTC)", "Overdue"];

  global.SupportPage = { slaState: slaState, listQuery: listQuery, exportRows: exportRows, EXPORT_COLUMNS: EXPORT_COLUMNS };
  if (!api || !global.document || global.document.body.getAttribute("data-page") !== "support") return;
  if (!api.isLoggedIn()) return;

  function $(id) { return global.document.getElementById(id); }
  var me = (api.getSession() || {}).username || "";
  var state = { status: "open", offset: 0, current: null };

  function showError(err) {
    var el = $("sup-error");
    el.textContent = err ? ui.friendlyError(err) : "";
    el.hidden = !err;
  }
  function filters() {
    return { status: state.status, assignee: $("sup-assignee").value, q: $("sup-q").value.trim(), overdue: $("sup-overdue").checked };
  }

  function paintTabs(counts) {
    counts = counts || {};
    var tabs = STATUSES.map(function (s) {
      return h("button", { type: "button", role: "tab", class: "tab" + (state.status === s[0] ? " active" : ""), "aria-selected": state.status === s[0] ? "true" : "false",
        on: { click: function () { state.status = s[0]; load(0); } } }, s[1], h("span", { class: "count" }, String(counts[s[0]] || 0)));
    });
    tabs.push(h("button", { type: "button", role: "tab", class: "tab" + (state.status === "" ? " active" : ""), "aria-selected": state.status === "" ? "true" : "false",
      on: { click: function () { state.status = ""; load(0); } } }, "All", counts.overdue ? h("span", { class: "count" }, counts.overdue + " overdue") : null));
    ui.fill($("sup-tabs"), tabs);
  }

  async function load(offset) {
    state.offset = Math.max(0, offset || 0);
    var tbody = $("sup-table").querySelector("tbody");
    try {
      var res = await api.gateway("GET", listQuery(filters(), me, state.offset, PAGE));
      showError(null);
      paintTabs(res.counts);
      var items = res.items || [];
      if (!items.length) { ui.messageRow(tbody, 8, "No enquiries here."); ui.pager($("sup-pager"), 0, PAGE, 0, 0, load); return; }
      ui.fill(tbody, items.map(row));
      ui.pager($("sup-pager"), state.offset, PAGE, items.length, res.total || items.length, load);
    } catch (err) {
      ui.messageRow(tbody, 8, "Could not load enquiries.");
      showError(err);
    }
  }

  function row(e) {
    var sla = slaState(e);
    return h("tr", { class: state.current && state.current.id === e.id ? "selected" : "", tabindex: "0",
      on: { click: function () { openThread(e.id); }, keydown: function (ev) { if (ev.key === "Enter") openThread(e.id); } } },
      h("td", { class: "mono" }, e.ref || String(e.id)),
      h("td", null, e.memberName || "—", h("span", { class: "row-sub" }, e.memberNo || "")),
      h("td", null, h("span", { class: "row-title" }, e.subject || "—"), e.category ? h("span", { class: "row-sub" }, e.category) : null),
      h("td", null, STATUS_LABEL[e.status] || e.status),
      h("td", null, e.priority === "high" ? ui.chip("High", "red") : (e.priority || "normal")),
      h("td", null, e.assignee || h("span", { class: "text-muted" }, "Unassigned")),
      h("td", null, ui.chip(sla.label, sla.tone)),
      h("td", null, ui.when(e.lastMessageAt), h("span", { class: "row-sub" }, e.lastAuthor === "member" ? "from member" : (e.lastAuthor ? "from staff" : ""))));
  }

  function attachmentLink(a) {
    return h("button", { type: "button", class: "btn btn-sm btn-ghost", on: { click: function () {
      api.gateway("GET", "/v1/admin/support/attachments/" + encodeURIComponent(a.id), null, { raw: true, accept: "*/*" })
        .then(function (res) { return api.downloadBlob(res, a.name || "attachment"); }).catch(showError);
    } } }, "📎 " + (a.name || "attachment") + (a.size ? " (" + Math.ceil(a.size / 1024) + " KB)" : ""));
  }

  function paintThread(e) {
    state.current = e;
    $("sup-thread").hidden = false;
    $("sup-thread-title").textContent = (e.ref || "Enquiry") + " · " + (e.subject || "");
    var sla = slaState(e);
    ui.fill($("sup-thread-sla"), ui.chip(sla.label, sla.tone));
    ui.fill($("sup-thread-meta"), [
      h("span", null, h("strong", null, "Member: "), e.memberName || "—", " ", e.memberNo ? "(" + e.memberNo + ")" : ""),
      e.clientId ? h("a", { href: "client-detail.html?id=" + encodeURIComponent(e.clientId) }, "Open member") : null,
      h("span", null, h("strong", null, "Opened: "), ui.when(e.createdAt)),
      h("span", null, h("strong", null, "SLA due: "), ui.when(e.slaDueAt)),
      e.firstResponseAt ? h("span", null, h("strong", null, "First response: "), ui.when(e.firstResponseAt)) : null
    ]);
    $("sup-status").value = e.status || "open";
    $("sup-priority").value = e.priority || "normal";
    $("sup-assign").value = e.assignee || "";
    ui.fill($("sup-messages"), (e.messages || []).map(function (m) {
      var kind = m.author === "member" ? "member" : (m.internal ? "internal" : "staff");
      var who = m.author === "member" ? (e.memberName || "Member") : (m.staff || "Staff") + (m.internal ? " · internal note" : "");
      return h("li", { class: "sup-msg " + kind },
        h("div", { class: "sup-msg-head" }, who + " · " + ui.when(m.createdAt)),
        h("div", null, m.body || ""),
        (m.attachments || []).length ? h("div", { class: "sup-msg-atts" }, m.attachments.map(attachmentLink)) : null);
    }));
    $("sup-thread-title").focus();
  }

  async function openThread(id) {
    try {
      paintThread(await api.gateway("GET", "/v1/admin/support/enquiries/" + encodeURIComponent(id)));
    } catch (err) {
      showError(err);
    }
  }

  async function update(body) {
    if (!state.current) return;
    paintThread(await api.gateway("PUT", "/v1/admin/support/enquiries/" + encodeURIComponent(state.current.id), body));
    api.toast("Enquiry updated", "success");
    await load(state.offset);
  }

  async function allForExport() {
    var out = [];
    var offset = 0;
    while (out.length < EXPORT_MAX) {
      var res = await api.gateway("GET", listQuery(filters(), me, offset, 100));
      var items = res.items || [];
      out = out.concat(items);
      offset += items.length;
      if (!items.length || offset >= (res.total || 0)) break;
    }
    return out.slice(0, EXPORT_MAX);
  }

  $("sup-filter").addEventListener("submit", function (e) { e.preventDefault(); load(0); });
  $("sup-assignee").addEventListener("change", function () { load(0); });
  $("sup-overdue").addEventListener("change", function () { load(0); });
  $("sup-save").addEventListener("click", function () {
    update({ status: $("sup-status").value, priority: $("sup-priority").value, assignee: $("sup-assign").value.trim() }).catch(showError);
  });
  $("sup-assign-me").addEventListener("click", function () {
    $("sup-assign").value = me;
    update({ assignee: me }).catch(showError);
  });
  $("sup-close-thread").addEventListener("click", function () { $("sup-thread").hidden = true; state.current = null; });
  $("sup-reply-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var text = $("sup-reply").value.trim();
    var err = $("sup-reply-error");
    err.hidden = true;
    if (!text || !state.current) { err.textContent = "Write a reply first."; err.hidden = false; return; }
    api.gateway("POST", "/v1/admin/support/enquiries/" + encodeURIComponent(state.current.id) + "/messages", { body: text, internal: $("sup-internal").checked })
      .then(function (res) {
        $("sup-reply").value = "";
        $("sup-internal").checked = false;
        paintThread(res);
        return load(state.offset);
      })
      .catch(function (x) { err.textContent = ui.friendlyError(x); err.hidden = false; });
  });
  $("sup-export-csv").addEventListener("click", function () {
    allForExport().then(function (items) { return api.exportCsv("member-enquiries", EXPORT_COLUMNS, exportRows(items)); }).catch(showError);
  });
  $("sup-export-xlsx").addEventListener("click", function () {
    allForExport().then(function (items) { return api.exportXlsx("Member enquiries", EXPORT_COLUMNS, exportRows(items)); }).catch(showError);
  });

  load(0);
})(window);
