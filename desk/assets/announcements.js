/* Desk -> Announcements & content (gateway /v1/admin/content). */
(function (global) {
  "use strict";
  var api = global.FineractAPI;
  var ui = global.SchemeUI;
  var h = ui.h;

  var CATEGORIES = { announcement: "Announcement", opportunity: "Opportunity", education: "Education", agm_notice: "AGM notice" };
  var AUDIENCES = { all: "Everyone", members: "Members", applicants: "Applicants", institutions: "Institutions", guardians: "Guardians" };
  var STATUS_TONE = { draft: "gray", scheduled: "amber", published: "green", expired: "gray", archived: "red" };
  var MAX_PDF = 5 * 1024 * 1024;
  var PAGE = 25;

  function safeHref(href) {
    var t = String(href || "").trim();
    return /^(https?:\/\/|mailto:)/i.test(t) ? t : "";
  }

  /* Gateway blocks -> DOM nodes (text nodes only; links limited to http(s)/mailto). */
  function renderBlocks(blocks) {
    var out = [];
    var list = null;
    (blocks || []).forEach(function (b) {
      var spans = (b.spans || []).map(function (s) {
        var node = global.document.createTextNode(String(s.text || ""));
        if (s.bold) node = h("strong", null, node);
        if (s.italic) node = h("em", null, node);
        var href = safeHref(s.href);
        if (href) node = h("a", { href: href, target: "_blank", rel: "noopener noreferrer" }, node);
        return node;
      });
      if (b.type === "li") {
        if (!list) { list = h("ul"); out.push(list); }
        list.appendChild(h("li", null, spans));
        return;
      }
      list = null;
      if (b.type === "h") out.push(h("h4", null, spans));
      else if (b.type === "quote") out.push(h("blockquote", null, spans));
      else out.push(h("p", null, spans));
    });
    return out;
  }

  function listQuery(f, offset, limit) {
    return "/v1/admin/content" + ui.qs({ status: f.status, category: f.category, q: f.q, limit: limit || PAGE, offset: offset || 0 });
  }

  function statusChip(post) {
    return ui.chip(String(post.status || "draft").replace(/^./, function (c) { return c.toUpperCase(); }), STATUS_TONE[post.status] || "gray");
  }

  global.AnnouncementsPage = { renderBlocks: renderBlocks, listQuery: listQuery, safeHref: safeHref };
  if (!api || !global.document || global.document.body.getAttribute("data-page") !== "announcements") return;
  if (!api.isLoggedIn()) return;

  function $(id) { return global.document.getElementById(id); }
  var canWrite = api.can("CREATE_SMSCAMPAIGN");
  var editing = null;
  var offset = 0;
  var previewTimer = null;

  function showError(err) {
    var el = $("ann-error");
    el.textContent = err ? ui.friendlyError(err) : "";
    el.hidden = !err;
  }
  function formError(text) {
    var el = $("ann-form-error");
    el.textContent = text || "";
    el.hidden = !text;
  }
  function filters() {
    return { status: $("ann-f-status").value, category: $("ann-f-category").value, q: $("ann-f-q").value.trim() };
  }

  async function load(newOffset) {
    offset = Math.max(0, newOffset || 0);
    var tbody = $("ann-table").querySelector("tbody");
    try {
      var res = await api.gateway("GET", listQuery(filters(), offset, PAGE));
      var items = res.items || [];
      showError(null);
      if (!items.length) { ui.messageRow(tbody, 7, "No posts yet."); ui.pager($("ann-pager"), 0, PAGE, 0, 0, load); return; }
      ui.fill(tbody, items.map(row));
      ui.pager($("ann-pager"), offset, PAGE, items.length, res.total || items.length, load);
    } catch (err) {
      ui.messageRow(tbody, 7, "Could not load posts.");
      showError(err);
    }
  }

  function row(p) {
    var actions = [h("button", { type: "button", class: "btn btn-sm btn-ghost", on: { click: function () { open(p.id); } } }, canWrite ? "Edit" : "View")];
    if (canWrite && (p.status === "draft" || p.status === "expired")) actions.push(actionButton("Publish", p, "publish", {}));
    if (canWrite && (p.status === "published" || p.status === "scheduled")) actions.push(actionButton("Unpublish", p, "unpublish"));
    if (canWrite && p.status !== "archived") actions.push(actionButton("Archive", p, "archive"));
    return h("tr", null,
      h("td", null, h("span", { class: "row-title" }, p.pinned ? "📌 " : "", p.title || "(untitled)"),
        p.summary ? h("span", { class: "row-sub" }, p.summary) : null,
        p.attachment ? h("span", { class: "row-sub" }, "PDF: " + p.attachment.name) : null),
      h("td", null, CATEGORIES[p.category] || p.category || "—"),
      h("td", null, AUDIENCES[p.audience] || p.audience || "—"),
      h("td", null, statusChip(p), p.notify ? h("span", { class: "row-sub" }, p.notifiedAt ? "Notified " + ui.when(p.notifiedAt) : "Will notify") : null),
      h("td", null, h("span", null, ui.when(p.publishedAt || p.publishAt)), p.expiresAt ? h("span", { class: "row-sub" }, "Expires " + ui.when(p.expiresAt)) : null),
      h("td", { class: "mono" }, String(p.readCount || 0)),
      h("td", { class: "btn-group" }, actions));
  }

  function actionButton(label, p, action, body) {
    return h("button", { type: "button", class: "btn btn-sm btn-ghost", on: { click: function () {
      var go = action === "archive" ? api.confirmDialog({ title: "Archive post", message: "Members will no longer see “" + p.title + "”.", confirmLabel: "Archive" }) : Promise.resolve(true);
      go.then(function (ok) {
        if (!ok) return null;
        return api.gateway("POST", "/v1/admin/content/" + encodeURIComponent(p.id) + "/" + action, body || {}).then(function () {
          api.toast(label + " done", "success");
          return load(offset);
        });
      }).catch(showError);
    } } }, label);
  }

  function fillForm(p) {
    p = p || {};
    $("ann-title").value = p.title || "";
    $("ann-summary").value = p.summary || "";
    $("ann-body").value = p.body || "";
    $("ann-category").value = p.category || "announcement";
    $("ann-audience").value = p.audience || "members";
    $("ann-publish-at").value = ui.isoToKampalaLocal(p.publishAt);
    $("ann-expires-at").value = ui.isoToKampalaLocal(p.expiresAt);
    $("ann-notify").checked = !!p.notify;
    $("ann-pinned").checked = !!p.pinned;
    $("ann-editor-title").textContent = p.id ? "Edit post" : "New post";
    $("ann-editor-status").textContent = p.status ? p.status : "new";
    $("ann-attach").hidden = !p.id || !canWrite;
    $("ann-attach-current").textContent = p.attachment ? p.attachment.name + " (" + Math.ceil((p.attachment.size || 0) / 1024) + " KB)" : "No attachment.";
    $("ann-attach-download").hidden = !p.attachment;
    $("ann-attach-remove").hidden = !p.attachment || !canWrite;
    ["ann-save", "ann-publish", "ann-schedule"].forEach(function (id) { $(id).hidden = !canWrite; });
    formError("");
    if (p.blocks) ui.fill($("ann-preview"), renderBlocks(p.blocks)); else schedulePreview();
  }

  function payload() {
    var publishLocal = $("ann-publish-at").value;
    var expiresLocal = $("ann-expires-at").value;
    var body = {
      title: $("ann-title").value.trim(),
      summary: $("ann-summary").value.trim(),
      body: $("ann-body").value,
      category: $("ann-category").value,
      audience: $("ann-audience").value,
      publishAt: publishLocal ? ui.kampalaLocalToIso(publishLocal) : null,
      expiresAt: expiresLocal ? ui.kampalaLocalToIso(expiresLocal) : null,
      notify: $("ann-notify").checked,
      pinned: $("ann-pinned").checked
    };
    if (!body.title) throw new Error("Enter a title.");
    if (!body.body.trim()) throw new Error("Enter the text of the post.");
    if (body.publishAt && body.expiresAt && Date.parse(body.expiresAt) <= Date.parse(body.publishAt)) throw new Error("The expiry must be after the publish time.");
    return body;
  }

  async function save() {
    var body = payload();
    editing = editing && editing.id
      ? await api.gateway("PUT", "/v1/admin/content/" + encodeURIComponent(editing.id), body)
      : await api.gateway("POST", "/v1/admin/content", body);
    return editing;
  }

  function run(fn) {
    return function (e) {
      if (e && e.preventDefault) e.preventDefault();
      formError("");
      Promise.resolve().then(fn).catch(function (err) { formError(ui.friendlyError(err)); });
    };
  }

  async function open(id) {
    editing = id ? await api.gateway("GET", "/v1/admin/content/" + encodeURIComponent(id)) : null;
    fillForm(editing);
    $("ann-editor").hidden = false;
    $("ann-editor-title").focus();
  }

  function schedulePreview() {
    if (previewTimer) global.clearTimeout(previewTimer);
    previewTimer = global.setTimeout(function () {
      var text = $("ann-body").value;
      if (!text.trim()) { ui.clear($("ann-preview")); return; }
      api.gateway("POST", "/v1/admin/content/preview", { body: text }).then(function (res) {
        ui.fill($("ann-preview"), renderBlocks(res.blocks));
      }).catch(function () { ui.fill($("ann-preview"), h("p", { class: "text-muted" }, "Preview unavailable.")); });
    }, 400);
  }

  $("ann-new").addEventListener("click", function () { open(null).catch(showError); });
  $("ann-close").addEventListener("click", function () { $("ann-editor").hidden = true; editing = null; });
  $("ann-body").addEventListener("input", schedulePreview);
  $("ann-form").addEventListener("submit", run(async function () {
    await save();
    fillForm(editing);
    api.toast("Draft saved", "success");
    await load(offset);
  }));
  $("ann-publish").addEventListener("click", run(async function () {
    await save();
    editing = await api.gateway("POST", "/v1/admin/content/" + encodeURIComponent(editing.id) + "/publish", { publishAt: null });
    fillForm(editing);
    api.toast("Published" + (editing.notify ? " — members will be notified" : ""), "success");
    await load(offset);
  }));
  $("ann-schedule").addEventListener("click", run(async function () {
    var at = ui.kampalaLocalToIso($("ann-publish-at").value);
    if (!at || Date.parse(at) <= Date.now()) throw new Error("Choose a publish time in the future to schedule.");
    await save();
    editing = await api.gateway("POST", "/v1/admin/content/" + encodeURIComponent(editing.id) + "/publish", { publishAt: at });
    fillForm(editing);
    api.toast("Scheduled for " + ui.when(at), "success");
    await load(offset);
  }));
  $("ann-attach-file").addEventListener("change", run(async function () {
    var input = $("ann-attach-file");
    var file = input.files && input.files[0];
    input.value = "";
    if (!file || !editing) return;
    if (file.type && file.type !== "application/pdf") throw new Error("Only PDF files can be attached.");
    if (file.size > MAX_PDF) throw new Error("The PDF is larger than 5 MB.");
    editing = await api.gateway("PUT", "/v1/admin/content/" + encodeURIComponent(editing.id) + "/attachment", file,
      { contentType: "application/pdf", headers: { "X-Filename": String(file.name || "attachment.pdf").replace(/[^\w .()-]/g, "_").slice(0, 120) } });
    fillForm(editing);
    api.toast("Attachment uploaded", "success");
    await load(offset);
  }));
  $("ann-attach-remove").addEventListener("click", run(async function () {
    if (!editing) return;
    editing = await api.gateway("DELETE", "/v1/admin/content/" + encodeURIComponent(editing.id) + "/attachment");
    fillForm(editing);
    await load(offset);
  }));
  $("ann-attach-download").addEventListener("click", run(async function () {
    if (!editing) return;
    var res = await api.gateway("GET", "/v1/admin/content/" + encodeURIComponent(editing.id) + "/attachment.pdf", null, { raw: true, accept: "application/pdf" });
    await api.downloadBlob(res, (editing.attachment && editing.attachment.name) || "attachment.pdf");
  }));
  $("ann-filter").addEventListener("submit", function (e) { e.preventDefault(); load(0); });
  $("ann-f-status").addEventListener("change", function () { load(0); });
  $("ann-f-category").addEventListener("change", function () { load(0); });

  load(0);
})(window);
