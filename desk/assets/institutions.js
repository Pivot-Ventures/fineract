/* Zera Desk — Groups & institutions (institutions.html).
 * Talks to the member gateway (/mobile/api/v1/admin/institutions), which re-checks the signed-in staff
 * member's Fineract permissions on every call. Data is written with textContent only (CSP). */
(function (root) {
  "use strict";

  var GATEWAY = "/mobile/api/v1/admin/institutions";
  var CATEGORIES = {
    legal: [["business", "Business"], ["ministry_department", "Ministry department"],
      ["registered_organisation", "Registered organisation"], ["ngo", "NGO"], ["church", "Church"], ["other", "Other"]],
    informal: [["savings_group", "Savings group"], ["fellowship", "Fellowship"], ["ministry_group", "Ministry group"], ["other", "Other"]]
  };
  var FLAGS = {
    missing_documents: "Missing documents",
    beneficial_owners_incomplete: "Beneficial owners incomplete",
    signatories_below_mandate: "Too few signatories",
    dormant: "Dormant",
    pep: "Politically exposed owner",
    core_sync_failed: "Fineract record not updated"
  };
  var STATUS = {
    submitted: ["Waiting for review", "amber"],
    active: ["Active", "green"],
    suspended: ["Suspended", "red"],
    rejected: ["Rejected", "gray"]
  };
  var ACTIONS = {
    internal_transfer: "Transfer between own accounts",
    share_purchase_from_savings: "Share purchase",
    signatory_change: "Signatory change"
  };

  function flagLabel(f) { return FLAGS[f] || String(f).replace(/_/g, " "); }
  function statusChip(s) { return STATUS[s] || [String(s || "—"), "gray"]; }
  function actionLabel(a) { return ACTIONS[a] || String(a).replace(/_/g, " "); }

  function buildQuery(f) {
    var p = [];
    ["status", "kind", "flag", "q"].forEach(function (k) {
      var v = f && f[k] != null ? String(f[k]).trim() : "";
      if (v) p.push(k + "=" + encodeURIComponent(v));
    });
    return p.length ? "?" + p.join("&") : "";
  }

  /* "12, 15 ,x, 15" -> [12, 15] */
  function parseClientIds(text) {
    var seen = {};
    return String(text || "").split(/[\s,;]+/).map(function (s) { return s.trim(); })
      .filter(function (s) { return /^\d{1,12}$/.test(s); })
      .map(Number).filter(function (n) { if (n < 1 || seen[n]) return false; seen[n] = true; return true; });
  }

  function registrationBody(v) {
    var body = {
      kind: v.kind, category: v.category, name: String(v.name || "").trim(),
      approvalsRequired: parseInt(v.approvals, 10) || 2,
      signatories: parseClientIds(v.signatories).map(function (id) { return { clientId: id, title: "signatory" }; }),
      members: v.kind === "informal" ? parseClientIds(v.members).map(function (id) { return { clientId: id }; }) : [],
      documents: v.documents || []
    };
    if (v.registrationNo) body.registrationNo = String(v.registrationNo).trim();
    if (v.incorporationDate) body.incorporationDate = v.incorporationDate;
    if (v.mainBusiness) body.mainBusiness = String(v.mainBusiness).trim();
    var applicant = parseClientIds(v.applicant)[0];
    if (applicant) body.applicantClientId = applicant;
    return body;
  }

  function signatoryChangeBody(v) {
    var body = { add: [], remove: [], reason: String(v.reason || "").trim() };
    var add = parseClientIds(v.add)[0];
    if (add) {
      var entry = { clientId: add, title: String(v.title || "").trim() || "signatory" };
      var limit = String(v.limit || "").replace(/[^\d]/g, "");
      if (limit) entry.mandateLimit = Number(limit);
      body.add.push(entry);
    }
    var rem = parseClientIds(v.remove)[0];
    if (rem) body.remove.push(rem);
    var n = parseInt(v.approvals, 10);
    if (n > 0) body.approvalsRequired = n;
    return body;
  }

  function roleText(p) {
    var r = [];
    if (p.representative) r.push("Representative");
    if (p.signatory) r.push("Signatory" + (p.title && p.title !== "signatory" ? " (" + p.title + ")" : ""));
    if (p.member) r.push("Member");
    return r.join(", ") || "—";
  }

  async function call(method, path, body) {
    var api = root.FineractAPI;
    var sess = (api && api.getSession && api.getSession()) || {};
    var opts = {
      method: method,
      headers: { Accept: "application/json", "X-Staff-Authorization": "Basic " + sess.base64EncodedAuthenticationKey },
      credentials: "same-origin"
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    var res;
    try {
      res = await root.fetch(GATEWAY + (path || ""), opts);
    } catch (e) {
      throw new Error("Cannot reach the member gateway.");
    }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (!res.ok) throw new Error((data && data.message) || ("Member gateway returned HTTP " + res.status));
    return data;
  }

  function fileToDoc(kind, file) {
    return new Promise(function (resolve, reject) {
      if (!file) { resolve(null); return; }
      if (file.size > 5000000) { reject(new Error(file.name + " is larger than 5 MB.")); return; }
      var reader = new root.FileReader();
      reader.onload = function () {
        var s = String(reader.result || "");
        resolve({ kind: kind, fileName: file.name, contentType: file.type, dataBase64: s.slice(s.indexOf(",") + 1) });
      };
      reader.onerror = function () { reject(new Error("Could not read " + file.name)); };
      reader.readAsDataURL(file);
    });
  }

  var exported = {
    GATEWAY: GATEWAY, CATEGORIES: CATEGORIES, flagLabel: flagLabel, statusChip: statusChip, actionLabel: actionLabel,
    buildQuery: buildQuery, parseClientIds: parseClientIds, registrationBody: registrationBody,
    signatoryChangeBody: signatoryChangeBody, roleText: roleText, call: call, fileToDoc: fileToDoc
  };
  root.Institutions = exported;

  var doc = root.document;
  if (!doc || !doc.getElementById || !doc.getElementById("inst-table")) return;
  var api = root.FineractAPI;
  if (!api) return;

  /* ---------------------------------------------------------------- DOM helpers */
  function $(id) { return doc.getElementById(id); }
  function el(tag, text, cls) {
    var e = doc.createElement(tag);
    if (text != null) e.textContent = String(text);
    if (cls) e.className = cls;
    return e;
  }
  function row(cells) {
    var tr = doc.createElement("tr");
    cells.forEach(function (c) {
      var td = doc.createElement("td");
      if (c && c.nodeType) td.appendChild(c); else td.textContent = c == null ? "—" : String(c);
      tr.appendChild(td);
    });
    return tr;
  }
  function fill(tbody, rows, empty, cols) {
    tbody.textContent = "";
    if (!rows.length) {
      var tr = doc.createElement("tr");
      var td = el("td", empty, "text-muted");
      td.colSpan = cols;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }
    rows.forEach(function (r) { tbody.appendChild(r); });
  }
  function chip(label, color) { return el("span", label, "chip " + color); }
  function money(n) { return n == null ? "No limit" : api.formatMoney(n); }
  function when(ts) {
    return ts ? new Date(ts * 1000).toLocaleString("en-UG", { timeZone: "Africa/Kampala", dateStyle: "medium", timeStyle: "short" }) : "—";
  }

  /* ---------------------------------------------------------------- list */
  var flagSelect = $("inst-flag");
  Object.keys(FLAGS).forEach(function (f) {
    var o = el("option", FLAGS[f]);
    o.value = f;
    flagSelect.appendChild(o);
  });

  async function loadList() {
    var tbody = $("inst-table").querySelector("tbody");
    try {
      var data = await call("GET", buildQuery({
        status: $("inst-status").value, kind: $("inst-kind").value, flag: flagSelect.value, q: $("inst-q").value
      }));
      fill(tbody, data.institutions.map(function (i) {
        var st = statusChip(i.status);
        var flags = el("span");
        i.flags.forEach(function (f) { flags.appendChild(chip(flagLabel(f), f === "dormant" ? "gray" : "amber")); flags.appendChild(doc.createTextNode(" ")); });
        var open = el("button", "Open", "btn btn-sm btn-ghost");
        open.type = "button";
        open.addEventListener("click", function () { openDetail(i.id); });
        var tr = row([i.name, i.kind === "legal" ? "Legal" : "Informal group", chip(st[0], st[1]), String(i.signatories),
          flags, String(i.pendingApprovals), open]);
        tr.children[3].className = "text-right";
        tr.children[5].className = "text-right";
        return tr;
      }), "No institutions match.", 7);
    } catch (e) {
      fill(tbody, [], e.message, 7);
    }
  }
  $("inst-filter").addEventListener("submit", function (ev) { ev.preventDefault(); loadList(); });

  /* ---------------------------------------------------------------- detail */
  var current = null;

  function renderDetail(d) {
    current = d;
    $("inst-detail").hidden = false;
    $("id-title").textContent = d.name;
    var st = statusChip(d.status);
    $("id-status").textContent = st[0];
    $("id-status").className = "chip " + st[1];
    var flags = $("id-flags");
    flags.textContent = "";
    d.flags.forEach(function (f) { flags.appendChild(chip(flagLabel(f), "amber")); flags.appendChild(doc.createTextNode(" ")); });

    var meta = $("id-meta");
    meta.textContent = "";
    [["Kind", d.kind === "legal" ? "Legal institution" : "Informal group"], ["Category", String(d.category).replace(/_/g, " ")],
      ["Registration no.", d.registrationNo], ["Incorporated", d.incorporationDate], ["Main business", d.mainBusiness],
      ["Phone", d.phone], ["Email", d.email], ["Approvals required", d.approvalsRequired],
      ["Fineract", d.fineractClientId ? "Client #" + d.fineractClientId : (d.fineractGroupId ? "Group #" + d.fineractGroupId : "—")],
      ["Savings balance", d.savings ? api.formatMoney(d.savings.balance) : "—"],
      ["Shares", d.shares ? String(d.shares.shares) : "—"], ["Last transaction", d.lastTxnDate],
      ["Registered by", d.createdBy], ["Decision", d.decidedBy ? d.decidedBy + " · " + when(d.decidedAt) : "—"],
      ["Reason", d.reason]].forEach(function (kv) {
      var item = el("div", null, "meta-item");
      item.appendChild(el("div", kv[0], "k"));
      item.appendChild(el("div", kv[1] == null || kv[1] === "" ? "—" : kv[1], "v"));
      meta.appendChild(item);
    });

    fill($("id-people").querySelector("tbody"), d.people.map(function (p) {
      var tr = row([String(p.clientId), p.name, roleText(p), p.signatory ? money(p.mandateLimit) : "—"]);
      tr.children[3].className = "text-right";
      return tr;
    }), "No people linked.", 4);
    fill($("id-owners").querySelector("tbody"), d.beneficialOwners.map(function (o) {
      var tr = row([o.name, o.idNumber, o.nationality, String(o.ownershipPct), o.pep ? "Yes" : "No"]);
      tr.children[3].className = "text-right";
      return tr;
    }), d.kind === "legal" ? "No beneficial owners recorded." : "Not applicable to informal groups.", 5);

    var docs = $("id-docs");
    docs.textContent = "";
    if (!d.documents.length) docs.appendChild(el("li", "No documents yet.", "text-muted"));
    d.documents.forEach(function (x) {
      docs.appendChild(el("li", String(x.kind).replace(/_/g, " ") + " — " + x.fileName + " (" + Math.round(x.size / 1024) +
        " KB, " + when(x.uploadedAt) + (x.fineractDocumentId ? ", Fineract document #" + x.fineractDocumentId : "") + ")"));
    });

    fill($("id-approvals").querySelector("tbody"), (d.approvals || []).map(function (a) {
      var tr = row([a.id, actionLabel(a.action), a.amount == null ? "—" : api.formatMoney(a.amount),
        a.approvals + " of " + a.required, String(a.status).replace(/_/g, " ") + (a.error ? " — " + a.error : ""), when(a.createdAt)]);
      tr.children[2].className = "text-right";
      return tr;
    }), "No requests yet.", 6);

    $("id-approve").hidden = d.status !== "submitted";
    $("id-reject").hidden = d.status !== "submitted";
    $("id-suspend").hidden = d.status !== "active";
    $("id-reinstate").hidden = d.status !== "suspended";
    $("sig-n").value = d.approvalsRequired;
    if (!api.can(["ACTIVATE_CLIENT", "ACTIVATE_GROUP"])) {
      ["id-approve", "id-reject", "id-suspend", "id-reinstate"].forEach(function (id) { $(id).hidden = true; });
    }
  }

  async function openDetail(id) {
    try {
      renderDetail(await call("GET", "/" + encodeURIComponent(id)));
      $("inst-detail").scrollIntoView({ behavior: "smooth" });
    } catch (e) { api.toast(e.message, "error"); }
  }

  async function act(btn, path, body, done) {
    btn.disabled = true;
    try {
      var res = await call("POST", "/" + encodeURIComponent(current.id) + path, body);
      api.toast(done, "success");
      await openDetail(current.id);
      loadList();
      return res;
    } catch (e) {
      api.toast(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  $("id-approve").addEventListener("click", function () {
    var override = [];
    if (current.flags.indexOf("missing_documents") >= 0 &&
        root.confirm("Documents are missing. Approve anyway? This is recorded in the audit trail.")) override.push("missing_documents");
    if (current.flags.indexOf("beneficial_owners_incomplete") >= 0 &&
        root.confirm("Beneficial owner details are incomplete. Approve anyway? This is recorded in the audit trail.")) override.push("beneficial_owners_incomplete");
    if (!root.confirm("Approve " + current.name + "? This activates it in Fineract and opens its savings" +
        (current.kind === "legal" ? " and share accounts." : " account."))) return;
    act(this, "/approve", { override: override }, "Institution approved");
  });
  function withReason(btn, path, question, done) {
    var reason = root.prompt(question);
    if (!reason || reason.trim().length < 3) return;
    act(btn, path, { reason: reason.trim() }, done);
  }
  $("id-reject").addEventListener("click", function () { withReason(this, "/reject", "Reason for rejecting (shared with the applicant):", "Institution rejected"); });
  $("id-suspend").addEventListener("click", function () { withReason(this, "/suspend", "Reason for suspending (requests waiting for signatures are cancelled):", "Institution suspended"); });
  $("id-reinstate").addEventListener("click", function () { withReason(this, "/reinstate", "Reason for reinstating:", "Institution reinstated"); });
  $("id-close").addEventListener("click", function () { $("inst-detail").hidden = true; current = null; });

  $("id-sig-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var body = signatoryChangeBody({ add: $("sig-add").value, title: $("sig-title").value, limit: $("sig-limit").value,
      remove: $("sig-remove").value, approvals: $("sig-n").value, reason: $("sig-reason").value });
    if (body.reason.length < 3) { api.toast("Record the resolution or reason for this change.", "error"); return; }
    var btn = ev.target.querySelector("button[type=submit]");
    act(btn, "/signatories", body, "Signatories updated").then(function (res) { if (res) ev.target.reset(); });
  });

  $("id-doc-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var btn = ev.target.querySelector("button[type=submit]");
    try {
      var d = await fileToDoc($("doc-kind").value, $("doc-file").files[0]);
      if (!d) { api.toast("Choose a file.", "error"); return; }
      await act(btn, "/documents", d, "Document uploaded");
      ev.target.reset();
    } catch (e) { api.toast(e.message, "error"); }
  });

  /* ---------------------------------------------------------------- registration */
  function fillCategories() {
    var sel = $("in-category");
    sel.textContent = "";
    CATEGORIES[$("in-kind").value].forEach(function (c) {
      var o = el("option", c[1]);
      o.value = c[0];
      sel.appendChild(o);
    });
  }
  $("in-kind").addEventListener("change", fillCategories);
  fillCategories();
  $("inst-new-btn").addEventListener("click", function () { $("inst-new").hidden = false; $("in-name").focus(); });
  $("inst-new-cancel").addEventListener("click", function () { $("inst-new").hidden = true; });
  $("inst-new-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var btn = ev.target.querySelector("button[type=submit]");
    btn.disabled = true;
    try {
      var docs = (await Promise.all(["certificate", "constitution", "resolution"].map(function (k) {
        return fileToDoc(k, $("in-doc-" + k).files[0]);
      }))).filter(Boolean);
      var body = registrationBody({
        kind: $("in-kind").value, category: $("in-category").value, name: $("in-name").value,
        registrationNo: $("in-regno").value, incorporationDate: $("in-incorp").value, mainBusiness: $("in-business").value,
        applicant: $("in-applicant").value, signatories: $("in-signatories").value, members: $("in-members").value,
        approvals: $("in-approvals").value, documents: docs
      });
      var res = await call("POST", "", body);
      api.toast("Institution registered — waiting for review", "success");
      ev.target.reset();
      fillCategories();
      $("inst-new").hidden = true;
      loadList();
      openDetail(res.id);
    } catch (e) {
      api.toast(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  var initial = api.qs && api.qs("id");
  loadList();
  if (initial) openDetail(initial);
})(typeof window !== "undefined" ? window : this);
