/* Pivot SACCO Desk — Zera member applications (self-registration review queue).
 * Talks to the member gateway (/mobile/api/v1/admin/applications) with the staff header; the gateway re-checks
 * the Desk credentials and permission (READ_CLIENT to view, ACTIVATE_CLIENT to decide) on every call and audits
 * every view. Everything is built with textContent (CSP-safe, no inline script). */
(function (root) {
  "use strict";

  /* ---------------------------------------------------------------- pure helpers (node-tested) */

  var STATUS = {
    applied: ["Code sent", "gray"],
    otp_verified: ["Phone verified", "gray"],
    submitted: ["Submitted", "amber"],
    verified: ["ID verified", "amber"],
    info_requested: ["Waiting for applicant", "gray"],
    active: ["Approved", "green"],
    rejected: ["Rejected", "red"],
    suspended: ["Suspended", "red"]
  };
  var DOC_LABELS = { id_front: "ID (front)", id_back: "ID (back)", passport: "Passport", selfie: "Photo / selfie", other: "Other" };

  function statusChip(status) {
    var s = STATUS[status];
    return s ? { label: s[0], color: s[1] } : { label: String(status || "—"), color: "gray" };
  }

  function fullName(details) {
    if (!details) return "";
    return [details.firstName, details.middleName, details.lastName].filter(function (p) { return p; }).join(" ");
  }

  function when(ts) {
    if (!ts) return "—";
    return new Date(ts * 1000).toLocaleString("en-UG", { timeZone: "Africa/Kampala", dateStyle: "medium", timeStyle: "short" });
  }

  function queueQuery(filters) {
    var f = filters || {};
    var parts = ["status=" + encodeURIComponent(f.status || "queue")];
    var q = String(f.q || "").trim().slice(0, 60);
    if (q) parts.push("q=" + encodeURIComponent(q));
    parts.push("limit=" + (f.limit || 50));
    parts.push("offset=" + (f.offset || 0));
    return "?" + parts.join("&");
  }

  /* Which decisions make sense for an application in this state (the gateway enforces them again). */
  function allowedActions(app) {
    var s = app && app.status;
    return {
      verify: s === "submitted",
      approve: s === "submitted" || s === "verified",
      requestInfo: s === "submitted" || s === "verified",
      reject: ["applied", "otp_verified", "submitted", "verified", "info_requested"].indexOf(s) >= 0
    };
  }

  function needsFounderConfirmation(app) {
    return !!app && app.category === "founder" && !app.founderConfirmed;
  }

  function checkLines(checks) {
    return (checks || []).map(function (c) { return { ok: !!c.ok, text: (c.ok ? "✓ " : "✗ ") + c.message }; });
  }

  function duplicateLines(dups) {
    return (dups || []).map(function (d) {
      var what = d.kind === "id" ? "Same ID number" : "Same phone number";
      if (d.source === "core") return what + " as client #" + d.clientId + (d.name ? " (" + d.name + ")" : "");
      return what + " as application " + d.applicationId;
    });
  }

  function flags(item) {
    var out = [];
    if (item.duplicates) out.push("possible duplicate");
    if (item.failedChecks) out.push(item.failedChecks + " check" + (item.failedChecks === 1 ? "" : "s") + " failed");
    if (item.category === "founder" && !item.founderConfirmed) out.push("founder to confirm");
    return out.join(", ");
  }

  function personalRows(d) {
    if (!d) return [];
    var addr = d.residentialAddress || {};
    var kin = d.nextOfKin || {};
    var ph = d.phaneroo || {};
    var id = d.identification || {};
    return [
      ["Name", fullName(d)],
      ["Date of birth", d.dateOfBirth],
      ["Gender", d.gender],
      ["Nationality", d.nationality],
      ["Phone", d.phone],
      ["Email", d.email || "—"],
      ["Address", [addr.street, addr.district, addr.country].filter(Boolean).join(", ")],
      ["ID", [String(id.type || "").replace(/_/g, " "), id.number, id.country].filter(Boolean).join(" · ")],
      ["ID expiry", id.expiry || "—"],
      ["Next of kin", [kin.name, kin.relationship, kin.phone].filter(Boolean).join(" · ")],
      ["Phaneroo member", [ph.memberNo, ph.branch].filter(Boolean).join(" · ") || "—"],
      ["Category", d.memberCategory],
      ["Referral", d.referralSource || "—"]
    ];
  }

  function docLabel(kind) { return DOC_LABELS[kind] || kind; }

  var helpers = {
    statusChip: statusChip, fullName: fullName, queueQuery: queueQuery, allowedActions: allowedActions,
    needsFounderConfirmation: needsFounderConfirmation, checkLines: checkLines, duplicateLines: duplicateLines,
    flags: flags, personalRows: personalRows, docLabel: docLabel, when: when
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = helpers;
    return;
  }
  root.ZeraApplications = helpers;

  /* ---------------------------------------------------------------- page */

  var api = root.FineractAPI;
  var doc = root.document;
  if (!api || !doc || !doc.getElementById("apps-table")) return;
  var GATEWAY = "/mobile/api/v1/admin";
  var el = function (id) { return doc.getElementById(id); };
  var state = { status: "queue", q: "", offset: 0, limit: 50, current: null, urls: [] };
  var canDecide = api.can(["ACTIVATE_CLIENT", "ACTIVATE_CLIENT_CHECKER"]);

  function staffHeaders(extra) {
    var sess = api.getSession() || {};
    return Object.assign({ Accept: "application/json", "X-Staff-Authorization": "Basic " + sess.base64EncodedAuthenticationKey }, extra || {});
  }

  async function gw(method, path, body) {
    var res;
    try {
      res = await fetch(GATEWAY + path, {
        method: method,
        headers: staffHeaders(body ? { "Content-Type": "application/json" } : null),
        body: body ? JSON.stringify(body) : undefined,
        credentials: "same-origin"
      });
    } catch (e) {
      throw new Error("Cannot reach the member gateway.");
    }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty */ }
    if (!res.ok) {
      var err = new Error((data && data.message) || ("Member gateway returned HTTP " + res.status));
      err.status = res.status;
      err.data = data;
      throw err;
    }
    if (res.status === 202 && data) data.held = true;
    return data;
  }

  async function gwBlob(path) {
    var res = await fetch(GATEWAY + path, { headers: staffHeaders({ Accept: "*/*" }), credentials: "same-origin" });
    if (!res.ok) throw new Error("Could not load the document (HTTP " + res.status + ").");
    return res.blob();
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  function make(tag, text, cls) {
    var n = doc.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = String(text);
    if (cls) n.className = cls;
    return n;
  }

  function setChip(node, status) {
    var c = statusChip(status);
    node.textContent = c.label;
    node.className = "chip " + c.color;
  }

  function showError(msg) {
    var box = el("apps-error");
    box.textContent = msg || "";
    box.hidden = !msg;
  }

  /* ---------- queue */

  async function loadQueue() {
    var tbody = el("apps-table").querySelector("tbody");
    clear(tbody);
    var loading = make("tr", null, "loading-row");
    var td = make("td", "Loading…");
    td.colSpan = 7;
    loading.appendChild(td);
    tbody.appendChild(loading);
    try {
      var data = await gw("GET", "/applications" + queueQuery(state));
      showError("");
      clear(tbody);
      el("apps-total").textContent = String(data.total);
      if (!data.items.length) {
        var empty = make("tr");
        var cell = make("td", "No applications here.", "text-muted");
        cell.colSpan = 7;
        empty.appendChild(cell);
        tbody.appendChild(empty);
      }
      data.items.forEach(function (item) {
        var tr = make("tr");
        tr.tabIndex = 0;
        tr.style.cursor = "pointer";
        tr.appendChild(make("td", when(item.submittedAt || item.createdAt)));
        var nameCell = make("td");
        var a = make("a", item.name || item.id);
        a.href = "#" + item.id;
        nameCell.appendChild(a);
        tr.appendChild(nameCell);
        tr.appendChild(make("td", item.phone, "mono"));
        tr.appendChild(make("td", item.nationality || "—"));
        tr.appendChild(make("td", item.category || "—"));
        var st = make("td");
        var chip = make("span");
        setChip(chip, item.accountStatus === "suspended" ? "suspended" : item.status);
        st.appendChild(chip);
        tr.appendChild(st);
        tr.appendChild(make("td", flags(item), "small-note"));
        var open = function (e) { if (e) e.preventDefault(); openDetail(item.id); };
        tr.addEventListener("click", open);
        tr.addEventListener("keydown", function (e) { if (e.key === "Enter") open(e); });
        tbody.appendChild(tr);
      });
      renderPager(data.total);
    } catch (e) {
      clear(tbody);
      showError(e.message);
    }
  }

  function renderPager(total) {
    var pager = el("apps-pager");
    clear(pager);
    if (total <= state.limit) return;
    var prev = make("button", "Previous", "btn btn-sm btn-ghost");
    prev.type = "button";
    prev.disabled = state.offset === 0;
    prev.addEventListener("click", function () { state.offset = Math.max(0, state.offset - state.limit); loadQueue(); });
    var next = make("button", "Next", "btn btn-sm btn-ghost");
    next.type = "button";
    next.disabled = state.offset + state.limit >= total;
    next.addEventListener("click", function () { state.offset += state.limit; loadQueue(); });
    pager.appendChild(prev);
    pager.appendChild(make("span", (state.offset + 1) + "–" + Math.min(total, state.offset + state.limit) + " of " + total, "small-note"));
    pager.appendChild(next);
  }

  /* ---------- detail */

  function revokePreviews() {
    state.urls.forEach(function (u) { URL.revokeObjectURL(u); });
    state.urls = [];
    clear(el("app-preview"));
  }

  function metaItems(container, rows) {
    clear(container);
    rows.forEach(function (r) {
      var item = make("div", null, "meta-item");
      item.appendChild(make("div", r[0], "k"));
      item.appendChild(make("div", r[1] === undefined || r[1] === null || r[1] === "" ? "—" : r[1], "v"));
      container.appendChild(item);
    });
  }

  async function preview(d) {
    revokePreviews();
    var box = el("app-preview");
    box.appendChild(make("p", "Loading " + docLabel(d.kind) + "…", "text-muted"));
    try {
      var blob = await gwBlob(d.url);
      var url = URL.createObjectURL(blob);
      state.urls.push(url);
      clear(box);
      if (/^image\//.test(d.contentType)) {
        var img = make("img");
        img.src = url;
        img.alt = docLabel(d.kind);
        img.style.maxWidth = "100%";
        img.style.borderRadius = "8px";
        box.appendChild(img);
      } else {
        var link = make("a", "Download " + docLabel(d.kind) + " (PDF)", "btn btn-sm");
        link.href = url;
        link.download = d.kind + ".pdf";
        box.appendChild(link);
      }
    } catch (e) {
      clear(box);
      box.appendChild(make("p", e.message, "text-muted"));
    }
  }

  function renderDetail(app) {
    state.current = app;
    revokePreviews();
    el("app-detail").hidden = false;
    el("app-title").textContent = (app.name || "Application") + " · " + app.id;
    setChip(el("app-status"), app.accountStatus === "suspended" ? "suspended" : app.status);

    var dupBox = el("app-duplicates");
    var dl = duplicateLines(app.duplicates);
    if (app.duplicateCheckError) dl.push("Duplicate check could not run: " + app.duplicateCheckError);
    dupBox.textContent = dl.length ? "Possible duplicate: " + dl.join("; ") + "." : "";
    dupBox.hidden = !dl.length;

    var acts = allowedActions(app);
    el("act-verify").hidden = !(canDecide && acts.verify);
    el("act-approve").hidden = !(canDecide && acts.approve);
    el("act-info").hidden = !(canDecide && acts.requestInfo);
    el("act-reject").hidden = !(canDecide && acts.reject);

    var checks = el("app-checks");
    clear(checks);
    checkLines(app.checks).forEach(function (c) {
      var li = make("li", c.text);
      if (!c.ok) li.style.color = "var(--danger)";
      checks.appendChild(li);
    });
    if (!app.checks || !app.checks.length) checks.appendChild(make("li", "Details not completed yet.", "text-muted"));

    metaItems(el("app-personal"), personalRows(app.details));

    var docs = el("app-docs");
    clear(docs);
    (app.documents || []).forEach(function (d) {
      var li = make("li");
      var b = make("button", docLabel(d.kind) + (d.replaced ? " (replaced)" : ""), "btn btn-sm btn-ghost");
      b.type = "button";
      b.addEventListener("click", function () { preview(d); });
      li.appendChild(b);
      li.appendChild(make("span", " " + d.contentType + ", " + Math.ceil(d.size / 1024) + " KB · " + when(d.uploadedAt), "small-note"));
      docs.appendChild(li);
    });
    if (!(app.documents || []).length) docs.appendChild(make("li", "No documents uploaded.", "text-muted"));

    var t = app.terms || {};
    metaItems(el("app-terms"), [
      ["Terms version", t.version], ["Accepted", when(t.acceptedAt)], ["From IP", t.ip],
      ["Rules / privacy", (t.rules ? "rules ✓" : "rules ✗") + " · " + (t.privacy ? "privacy ✓" : "privacy ✗")],
      ["Member no.", app.status === "active" ? app.accountNo : "on approval"],
      ["Verified", app.verified && app.verified.by ? app.verified.by + " · " + when(app.verified.at) : "—"]
    ]);
    var hist = el("app-history");
    clear(hist);
    (app.history || []).forEach(function (h) {
      hist.appendChild(make("li", when(h.at) + " — " + h.status + " by " + h.actor + (h.reason ? ": " + h.reason : "")));
    });
    var w = el("app-warnings");
    w.textContent = (app.warnings || []).length ? "Setup notes: " + app.warnings.join("; ") : "";
    w.hidden = !(app.warnings || []).length;
  }

  async function openDetail(id) {
    try {
      renderDetail(await gw("GET", "/applications/" + encodeURIComponent(id)));
      el("app-detail").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) {
      api.toast(e.message, "error");
    }
  }

  async function afterDecision(result, message) {
    var warnings = (result && result.warnings) || [];
    api.toast(message + (warnings.length ? " Notes: " + warnings.join("; ") : ""), warnings.length ? "warning" : "success");
    await loadQueue();
    if (state.current) await openDetail(state.current.id);
  }

  /* ---------- actions (each with confirmation) */

  el("act-verify").addEventListener("click", function () {
    var app = state.current;
    var fields = [{ key: "note", label: "Verification note (what you checked)", type: "textarea", required: true }];
    if (needsFounderConfirmation(app)) fields.push({ key: "confirmFounder", label: "Founder category confirmed", type: "checkbox" });
    api.openDialog({
      title: "Mark ID verified",
      message: "Confirm that the documents match the applicant (" + app.name + ").",
      fields: fields,
      submitLabel: "Mark verified",
      onSubmit: function (v) {
        return gw("POST", "/applications/" + app.id + "/verify", { note: v.note, confirmFounder: !!v.confirmFounder });
      }
    }).then(function (r) { if (r) afterDecision(r, "Marked verified."); });
  });

  function approve(ack) {
    var app = state.current;
    var fields = [{ key: "note", label: "Note (optional)", type: "textarea" }];
    if (needsFounderConfirmation(app)) fields.push({ key: "confirmFounder", label: "Confirm founder membership category", type: "checkbox" });
    api.openDialog({
      title: ack ? "Approve despite possible duplicate" : "Approve membership",
      message: "This activates " + app.name + " in Fineract, adds the joining fee, opens the savings account and a share account. It cannot be undone from here.",
      fields: fields,
      submitLabel: "Approve",
      validate: function (v) {
        return needsFounderConfirmation(app) && !v.confirmFounder ? "Confirm the founder category, or ask the applicant to apply as ordinary." : "";
      },
      onSubmit: function (v) {
        return gw("POST", "/applications/" + app.id + "/approve",
          { note: v.note || "", confirmFounder: !!v.confirmFounder, acknowledgeDuplicates: !!ack })
          .catch(function (e) {
            if (e.status === 409 && e.data && e.data.code === "duplicate") return { duplicate: e.data };
            throw e;
          });
      }
    }).then(function (r) {
      if (!r) return;
      if (r.duplicate) {
        api.confirmDialog({
          title: "Possible duplicate member",
          message: duplicateLines(r.duplicate.duplicates).join("; ") + ". Approve anyway?",
          confirmLabel: "Review approval"
        }).then(function (ok) { if (ok) approve(true); });
        return;
      }
      if (r.held) { api.toast(r.message || "Activation is waiting for a checker in Fineract.", "warning"); loadQueue(); return; }
      afterDecision(r, "Approved. Membership number " + r.membershipNumber + ".");
    });
  }
  el("act-approve").addEventListener("click", function () { approve(false); });

  el("act-info").addEventListener("click", function () {
    var app = state.current;
    api.openDialog({
      title: "Request more information",
      message: "The applicant sees this message in the app and can upload documents again.",
      fields: [
        { key: "message", label: "Message to the applicant", type: "textarea", required: true },
        { key: "documents", label: "Documents to upload again", type: "checkboxes",
          options: Object.keys(DOC_LABELS).map(function (k) { return { value: k, label: DOC_LABELS[k] }; }) }
      ],
      submitLabel: "Send request",
      onSubmit: function (v) {
        return gw("POST", "/applications/" + app.id + "/request-info", { message: v.message, documents: v.documents || [] });
      }
    }).then(function (r) { if (r) afterDecision(r, "Request sent to the applicant."); });
  });

  el("act-reject").addEventListener("click", function () {
    var app = state.current;
    api.openDialog({
      title: "Reject application",
      message: "Rejecting " + app.name + " also rejects the pending client in Fineract and signs the applicant out. It cannot be undone.",
      fields: [{ key: "reason", label: "Reason (shown to the applicant)", type: "textarea", required: true }],
      submitLabel: "Reject",
      validate: function (v) { return String(v.reason || "").trim().length < 3 ? "Give a reason." : ""; },
      confirm: function (v) { return { title: "Reject " + app.name + "?", lines: [["Reason", v.reason]], confirmLabel: "Reject application" }; },
      onSubmit: function (v) { return gw("POST", "/applications/" + app.id + "/reject", { reason: v.reason }); }
    }).then(function (r) { if (r) afterDecision(r, "Application rejected."); });
  });

  el("app-close").addEventListener("click", function () {
    revokePreviews();
    state.current = null;
    el("app-detail").hidden = true;
  });
  el("apps-filter").addEventListener("submit", function (e) {
    e.preventDefault();
    state.status = el("apps-status").value;
    state.q = el("apps-search").value;
    state.offset = 0;
    loadQueue();
  });
  el("apps-status").addEventListener("change", function () {
    state.status = el("apps-status").value;
    state.offset = 0;
    loadQueue();
  });
  el("apps-refresh").addEventListener("click", function () { loadQueue(); });
  root.addEventListener("pagehide", revokePreviews);

  loadQueue();
  var hash = (root.location.hash || "").slice(1);
  if (/^app_[0-9a-f]{20}$/.test(hash)) openDetail(hash);
})(typeof window !== "undefined" ? window : globalThis);
