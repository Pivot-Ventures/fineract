/* Zera Desk — Children's accounts (children.html).
 * Verification queue, all children, children turning 18, withdrawal requests and guardian links,
 * through the member gateway (/mobile/api/v1/admin/children). Data is written with textContent only (CSP). */
(function (root) {
  "use strict";

  var GATEWAY = "/mobile/api/v1/admin/children";
  var STATUS = {
    submitted: ["Waiting for verification", "amber"],
    active: ["Active", "green"],
    transition_due: ["Turned 18 — handover due", "amber"],
    transitioned: ["Handed over (adult member)", "gray"],
    rejected: ["Rejected", "red"]
  };
  var FLAGS = {
    missing_identity_document: "No birth certificate / ID",
    missing_guardianship_proof: "No proof of guardianship",
    no_active_guardian: "No active guardian",
    transition_due: "Turned 18",
    core_sync_failed: "Fineract record not updated"
  };
  var TRANSITION_WINDOW_DAYS = 90;

  function statusChip(s) { return STATUS[s] || [String(s || "—"), "gray"]; }
  function flagLabel(f) { return FLAGS[f] || String(f).replace(/_/g, " "); }

  function listQuery(f) {
    var p = [];
    ["status", "q", "guardianClientId", "transitionsWithinDays"].forEach(function (k) {
      var v = f && f[k] != null ? String(f[k]).trim() : "";
      if (v) p.push(k + "=" + encodeURIComponent(v));
    });
    return p.length ? "?" + p.join("&") : "";
  }

  function guardianSummary(gs) {
    var live = (gs || []).filter(function (g) { return g.status !== "ended"; });
    if (!live.length) return "—";
    return live.map(function (g) {
      return "#" + g.clientId + " (" + g.relationship + (g.status === "pending" ? ", unverified" : "") + ")";
    }).join(", ");
  }

  function transitionText(t) {
    if (!t) return "—";
    if (t.daysLeft > 0) return "Turns 18 in " + t.daysLeft + " day" + (t.daysLeft === 1 ? "" : "s") + " (" + t.adultOn + ")";
    return "Turned 18 on " + t.adultOn;
  }

  function childBody(v) {
    var body = {
      guardianClientId: parseInt(String(v.guardian || "").replace(/\D/g, ""), 10) || null,
      relationship: v.relationship === "guardian" ? "guardian" : "parent",
      firstName: String(v.firstName || "").trim(), lastName: String(v.lastName || "").trim(),
      dateOfBirth: v.dateOfBirth, documents: v.documents || []
    };
    if (String(v.middleName || "").trim()) body.middleName = String(v.middleName).trim();
    return body;
  }

  function validateChild(b) {
    if (!b.guardianClientId) return "Enter the parent or guardian's client number.";
    if (!b.firstName || !b.lastName) return "Enter the child's first and last names.";
    if (!/^\d{4}-\d{2}-\d{2}$/.test(b.dateOfBirth || "")) return "Enter the child's date of birth.";
    var kinds = b.documents.map(function (d) { return d.kind; });
    if (kinds.indexOf("birth_certificate") < 0) return "Attach the birth certificate.";
    if (b.relationship === "guardian" && kinds.indexOf("guardianship_proof") < 0) return "Attach proof of guardianship.";
    return null;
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

  root.Children = {
    GATEWAY: GATEWAY, statusChip: statusChip, flagLabel: flagLabel, listQuery: listQuery, guardianSummary: guardianSummary,
    transitionText: transitionText, childBody: childBody, validateChild: validateChild, call: call, fileToDoc: fileToDoc
  };

  var doc = root.document;
  if (!doc || !doc.getElementById || !doc.getElementById("ch-queue")) return;
  var api = root.FineractAPI;
  if (!api) return;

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
  function openBtn(id) {
    var b = el("button", "Open", "btn btn-sm btn-ghost");
    b.type = "button";
    b.addEventListener("click", function () { openDetail(id); });
    return b;
  }
  function flagsEl(flags) {
    var span = el("span");
    (flags || []).forEach(function (f) { span.appendChild(chip(flagLabel(f), "amber")); span.appendChild(doc.createTextNode(" ")); });
    return span;
  }
  function when(ts) {
    return ts ? new Date(ts * 1000).toLocaleString("en-UG", { timeZone: "Africa/Kampala", dateStyle: "medium", timeStyle: "short" }) : "—";
  }

  /* ---------------------------------------------------------------- lists */
  async function loadQueue() {
    var tbody = $("ch-queue").querySelector("tbody");
    try {
      var data = await call("GET", listQuery({ status: "submitted" }));
      $("ch-count-queue").textContent = data.total ? "(" + data.total + ")" : "";
      fill(tbody, data.children.map(function (c) {
        return row([c.displayName, String(c.ageYears), guardianSummary(c.guardians), flagsEl(c.flags), openBtn(c.clientId)]);
      }), "Nothing waiting for verification.", 5);
    } catch (e) { fill(tbody, [], e.message, 5); }
  }

  async function loadAll() {
    var tbody = $("ch-all").querySelector("tbody");
    try {
      var data = await call("GET", listQuery({ status: $("ch-status").value, q: $("ch-q").value,
        guardianClientId: String($("ch-guardian").value).replace(/\D/g, "") }));
      fill(tbody, data.children.map(function (c) {
        var st = statusChip(c.status);
        return row([c.displayName, String(c.ageYears), guardianSummary(c.guardians), chip(st[0], st[1]), openBtn(c.clientId)]);
      }), "No children match.", 5);
    } catch (e) { fill(tbody, [], e.message, 5); }
  }

  async function loadTransitions() {
    var tbody = $("ch-transitions").querySelector("tbody");
    try {
      var data = await call("GET", listQuery({ transitionsWithinDays: TRANSITION_WINDOW_DAYS }));
      var due = data.children.filter(function (c) { return c.status === "transition_due"; }).length;
      $("ch-count-transitions").textContent = data.total ? "(" + data.total + (due ? ", " + due + " due" : "") + ")" : "";
      fill(tbody, data.children.map(function (c) {
        var st = statusChip(c.status);
        var tr = row([c.displayName, c.transition.adultOn, String(Math.max(0, c.transition.daysLeft)), chip(st[0], st[1]), openBtn(c.clientId)]);
        tr.children[2].className = "text-right";
        return tr;
      }), "No child turns 18 in the next " + TRANSITION_WINDOW_DAYS + " days.", 5);
    } catch (e) { fill(tbody, [], e.message, 5); }
  }

  async function loadRequests() {
    var tbody = $("ch-requests").querySelector("tbody");
    try {
      var data = await call("GET", "/requests?status=pending_staff");
      $("ch-count-requests").textContent = data.requests.length ? "(" + data.requests.length + ")" : "";
      fill(tbody, data.requests.map(function (r) {
        var box = el("span", null, "btn-group");
        [["approve", "Approve & pay to guardian", "btn btn-sm btn-amber"], ["reject", "Reject", "btn btn-sm btn-ghost"]].forEach(function (d) {
          var b = el("button", d[1], d[2]);
          b.type = "button";
          b.addEventListener("click", async function () {
            var reason = root.prompt(d[0] === "approve" ? "Purpose confirmed with the guardian (recorded):" : "Reason for rejecting:");
            if (!reason || reason.trim().length < 3) return;
            b.disabled = true;
            try {
              var res = await call("POST", "/requests/" + encodeURIComponent(r.id) + "/" + d[0], { reason: reason.trim() });
              api.toast(res.status === "executed" ? "Paid to the guardian's account" : "Request " + String(res.status).replace(/_/g, " "),
                res.status === "failed" ? "error" : "success");
              loadRequests();
            } catch (e) { api.toast(e.message, "error"); b.disabled = false; }
          });
          box.appendChild(b);
        });
        var tr = row([r.id + (r.reason ? " — " + r.reason : ""), String(r.childClientId), String(r.guardianClientId),
          api.formatMoney(r.amount), box]);
        tr.children[3].className = "text-right";
        return tr;
      }), "No withdrawal requests waiting.", 5);
    } catch (e) { fill(tbody, [], e.message, 5); }
  }

  function refreshAll() { loadQueue(); loadAll(); loadTransitions(); loadRequests(); }
  $("ch-filter").addEventListener("submit", function (ev) { ev.preventDefault(); loadAll(); });

  /* ---------------------------------------------------------------- detail */
  var current = null;

  function renderDetail(d) {
    current = d;
    $("ch-detail").hidden = false;
    $("cd-title").textContent = d.displayName;
    $("cd-client-link").href = "client-detail.html?id=" + encodeURIComponent(d.clientId);
    var st = statusChip(d.status);
    $("cd-status").textContent = st[0];
    $("cd-status").className = "chip " + st[1];
    var flags = $("cd-flags");
    flags.textContent = "";
    flags.appendChild(flagsEl(d.flags));
    var meta = $("cd-meta");
    meta.textContent = "";
    [["Client #", d.clientId], ["Date of birth", d.dateOfBirth], ["Age", d.ageYears], ["Adulthood", transitionText(d.transition)],
      ["Adult notice sent", when(d.transition.noticeSentAt)], ["Handover started", when(d.transition.handoverStartedAt)],
      ["Savings balance", d.savings ? api.formatMoney(d.savings.balance) : "—"], ["Shares", d.shares ? String(d.shares.shares) : "—"],
      ["Withdrawals", d.restrictions.withdrawalsAllowed ? "Guardian request + staff approval" : "Blocked by scheme rules"],
      ["Contributions from", d.restrictions.contributionsFrom === "guardians" ? "Guardians only" : "Any member"],
      ["Registered by", d.createdBy], ["Verified", d.verifiedBy ? d.verifiedBy + " · " + when(d.verifiedAt) : "—"],
      ["Reason", d.reason]].forEach(function (kv) {
      var item = el("div", null, "meta-item");
      item.appendChild(el("div", kv[0], "k"));
      item.appendChild(el("div", kv[1] == null || kv[1] === "" ? "—" : kv[1], "v"));
      meta.appendChild(item);
    });
    fill($("cd-guardians").querySelector("tbody"), d.guardians.map(function (g) {
      var end = el("span");
      if (g.status !== "ended" && api.can("UPDATE_CLIENT")) {
        var b = el("button", "End link", "btn btn-sm btn-ghost");
        b.type = "button";
        b.addEventListener("click", async function () {
          var reason = root.prompt("Why is this guardian link ending? (kept in the history)");
          if (!reason || reason.trim().length < 3) return;
          b.disabled = true;
          try {
            renderDetail(await call("POST", "/" + d.clientId + "/guardians/" + g.clientId + "/end", { reason: reason.trim() }));
            api.toast("Guardian link ended", "success");
          } catch (e) { api.toast(e.message, "error"); b.disabled = false; }
        });
        end.appendChild(b);
      }
      return row([String(g.clientId), g.name, g.relationship, g.status + (g.endReason ? " — " + g.endReason : ""), end]);
    }), "No guardians.", 5);
    var docs = $("cd-docs");
    docs.textContent = "";
    if (!d.documents.length) docs.appendChild(el("li", "No documents yet.", "text-muted"));
    d.documents.forEach(function (x) {
      docs.appendChild(el("li", String(x.kind).replace(/_/g, " ") + " — " + x.fileName + " (" + when(x.uploadedAt) +
        (x.fineractDocumentId ? ", Fineract document #" + x.fineractDocumentId : "") + ")"));
    });
    $("cd-verify").hidden = d.status !== "submitted" || !api.can("ACTIVATE_CLIENT");
    $("cd-reject").hidden = d.status !== "submitted" || !api.can("ACTIVATE_CLIENT");
    $("cd-start").hidden = d.status !== "transition_due" || !!d.transition.handoverStartedAt || !api.can("UPDATE_CLIENT");
    $("cd-complete").hidden = d.status !== "transition_due" || !api.can("UPDATE_CLIENT");
  }

  async function openDetail(id) {
    try {
      renderDetail(await call("GET", "/" + encodeURIComponent(id)));
      $("ch-detail").scrollIntoView({ behavior: "smooth" });
    } catch (e) { api.toast(e.message, "error"); }
  }

  async function act(btn, path, body, done) {
    btn.disabled = true;
    try {
      var res = await call("POST", "/" + encodeURIComponent(current.clientId) + path, body);
      api.toast(done, "success");
      if (res && res.clientId) renderDetail(res); else await openDetail(current.clientId);
      refreshAll();
    } catch (e) {
      api.toast(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  $("cd-verify").addEventListener("click", function () {
    if (!root.confirm("Have you checked the birth certificate and that " + guardianSummary(current.guardians) +
        " is the child's parent or legal guardian? This activates the child in Fineract and opens the child's savings account.")) return;
    act(this, "/verify", {}, "Guardianship verified — accounts opened");
  });
  $("cd-reject").addEventListener("click", function () {
    var reason = root.prompt("Reason for rejecting (shared with the guardian):");
    if (!reason || reason.trim().length < 3) return;
    act(this, "/reject", { reason: reason.trim() }, "Registration rejected");
  });
  $("cd-start").addEventListener("click", function () { act(this, "/transition/start", undefined, "Handover started"); });
  $("cd-complete").addEventListener("click", function () {
    if (!root.confirm("Confirm the young adult has completed KYC as an adult (national ID or passport uploaded, own phone number recorded on the client). Guardian links will end and the account becomes theirs.")) return;
    act(this, "/transition/complete", { kycConfirmed: true }, "Handed over — issue a mobile banking code from the client page");
  });
  $("cd-close").addEventListener("click", function () { $("ch-detail").hidden = true; current = null; });

  $("cd-guardian-form").addEventListener("submit", function (ev) {
    ev.preventDefault();
    var id = parseInt(String($("cg-client").value).replace(/\D/g, ""), 10);
    var reason = String($("cg-reason").value || "").trim();
    if (!id || reason.length < 3) { api.toast("Enter the member's client number and the reason.", "error"); return; }
    act(ev.target.querySelector("button[type=submit]"), "/guardians",
      { guardianClientId: id, relationship: $("cg-rel").value, reason: reason }, "Guardian linked");
    ev.target.reset();
  });
  $("cd-doc-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    try {
      var d = await fileToDoc($("cdoc-kind").value, $("cdoc-file").files[0]);
      if (!d) { api.toast("Choose a file.", "error"); return; }
      await act(ev.target.querySelector("button[type=submit]"), "/documents", d, "Document uploaded");
      ev.target.reset();
    } catch (e) { api.toast(e.message, "error"); }
  });

  /* ---------------------------------------------------------------- registration */
  $("ch-new-btn").addEventListener("click", function () { $("ch-new").hidden = false; $("cn-guardian").focus(); });
  $("ch-new-cancel").addEventListener("click", function () { $("ch-new").hidden = true; });
  $("ch-new-form").addEventListener("submit", async function (ev) {
    ev.preventDefault();
    var btn = ev.target.querySelector("button[type=submit]");
    btn.disabled = true;
    try {
      var docs = (await Promise.all([fileToDoc("birth_certificate", $("cn-doc-id").files[0]),
        fileToDoc("guardianship_proof", $("cn-doc-proof").files[0])])).filter(Boolean);
      var body = childBody({ guardian: $("cn-guardian").value, relationship: $("cn-relationship").value,
        firstName: $("cn-first").value, middleName: $("cn-middle").value, lastName: $("cn-last").value,
        dateOfBirth: $("cn-dob").value, documents: docs });
      var problem = validateChild(body);
      if (problem) { api.toast(problem, "error"); return; }
      var res = await call("POST", "", body);
      api.toast("Child registered — waiting for verification", "success");
      ev.target.reset();
      $("ch-new").hidden = true;
      refreshAll();
      renderDetail(res);
    } catch (e) {
      api.toast(e.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  refreshAll();
  var initial = api.qs && api.qs("id");
  if (initial) openDetail(initial);
})(typeof window !== "undefined" ? window : this);
