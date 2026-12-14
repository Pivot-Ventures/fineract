/* Pivot SACCO Desk — Reconciliation (scheme module, scope 3.8).
 * Talks to the member gateway (/mobile/api/v1/admin/recon/*) with the staff's own Desk session in
 * X-Staff-Authorization; the gateway re-checks the Fineract permission on every call:
 *   READ_JOURNALENTRY view · CREATE_JOURNALENTRY import/propose · CREATE_JOURNALENTRY_CHECKER approve/close
 *   REVERSE_JOURNALENTRY approve reversals · ALL_FUNCTIONS reopen / change a closed day.
 * Pure helpers are exported (module.exports / window.ReconHelpers) for node tests.
 * DOM is built with textContent only: statement text never becomes markup. */
(function (root) {
  "use strict";

  var GATEWAY = "/mobile/api/v1/admin/recon";

  var BUCKETS = {
    reconciled: ["Reconciled", "green"],
    unreconciled: ["Unreconciled", "amber"],
    disputed: ["Disputed", "red"],
    failed: ["Failed / reversed", "gray"],
    resolved: ["Resolved", "gray"]
  };
  var ACTIONS = {
    allocate: "Allocate to member",
    link: "Link to payment",
    not_ours: "Not ours",
    refund_due: "Refund due",
    write_off: "Write off",
    accept: "Accept with reason",
    reverse_posting: "Reverse Fineract posting"
  };
  var PURPOSES = [
    ["savings_deposit", "Savings deposit", "savings"],
    ["share_purchase", "Share purchase", "share"],
    ["joining_fee", "Joining fee", "charge"],
    ["annual_subscription", "Annual subscription", "charge"],
    ["child_savings_deposit", "Child savings deposit", "savings"],
    ["institution_savings_deposit", "Institution savings deposit", "savings"]
  ];
  var KINDS = {
    missing: "No statement line",
    fineract_missing: "Not found in Fineract",
    fineract_reversed: "Reversed in Fineract"
  };

  /* ---------------------------------------------------------------- pure helpers */

  function fmtUGX(n) {
    if (n === null || n === undefined || n === "" || isNaN(Number(n))) return "—";
    var v = Math.round(Number(n));
    var s = String(Math.abs(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return "UGX " + (v < 0 ? "-" : "") + s;
  }

  function query(params) {
    var parts = [];
    Object.keys(params || {}).forEach(function (k) {
      var v = params[k];
      if (v === undefined || v === null || v === "") return;
      parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(String(v)));
    });
    return parts.length ? "?" + parts.join("&") : "";
  }

  function bucketChip(bucket) {
    var b = BUCKETS[bucket] || [String(bucket || "—"), "gray"];
    return { label: b[0], cls: "chip " + b[1] };
  }

  function actionLabel(action) { return ACTIONS[action] || String(action || ""); }

  function isDay(v) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(v || "")) return false;
    var d = new Date(v + "T00:00:00Z");
    return !isNaN(d.getTime()) && d.toISOString().slice(0, 10) === v;
  }

  function validatePeriod(from, to) {
    if (!isDay(from) || !isDay(to)) return "Choose a valid start and end date.";
    if (from > to) return "The start date is after the end date.";
    return "";
  }

  function detectFormat(filename, text) {
    var name = String(filename || "").toLowerCase();
    var head = String(text || "").slice(0, 2000);
    if (/\.xml$/.test(name) || /<Document[\s>]/.test(head) || /camt\.053/.test(head)) return "camt053";
    if (/\.(sta|mt940|940)$/.test(name) || /(^|\n|\{4:\s*\n?):(20|61):/.test(head)) return "mt940";
    return "csv";
  }

  function canApprove(p, username, perms) {
    if (!p || (p.status !== "proposed" && p.status !== "failed")) return false;
    if (!username || p.maker === username) return false;
    perms = perms || [];
    if (!perms.length || perms.indexOf("ALL_FUNCTIONS") >= 0) return true;
    var need = p.action === "reverse_posting" ? "REVERSE_JOURNALENTRY" : "CREATE_JOURNALENTRY_CHECKER";
    return perms.indexOf(need) >= 0;
  }

  function editableMapping(profile) {
    if (!profile) return null;
    var out = { provider: profile.provider, channel: profile.channel, currency: profile.currency || "UGX",
      columns: profile.columns || {} };
    ["directionMap", "statusMap", "extraNarration", "dateFormats", "delimiter", "skipRows"].forEach(function (k) {
      if (profile[k] !== undefined) out[k] = profile[k];
    });
    return out;
  }

  function parseMapping(text) {
    var m;
    try { m = JSON.parse(String(text || "")); } catch (e) { return { error: "The mapping is not valid JSON." }; }
    if (!m || typeof m !== "object" || Array.isArray(m)) return { error: "The mapping must be a JSON object." };
    if (["mtn", "airtel", "card", "bank"].indexOf(m.channel) < 0) return { error: "Set channel to mtn, airtel, card or bank." };
    var cols = m.columns || {};
    if (!cols.date) return { error: "Map the date column (columns.date)." };
    if (!cols.amount && !cols.credit && !cols.debit) return { error: "Map columns.amount, or columns.credit / columns.debit." };
    return { mapping: m };
  }

  function lineRef(line) {
    if (!line) return "";
    return line.providerRef || ("line #" + line.id);
  }

  function proposalItem(p) {
    if (p.line) return "Line #" + p.line.id + " · " + p.line.channel + " · " + lineRef(p.line);
    if (p.intent) return "Payment " + (p.intent.reference || p.intent.id) + " · " + p.intent.channel;
    if (p.lineId) return "Line #" + p.lineId;
    return "Payment " + (p.intentId || "");
  }

  function proposalAmount(p) {
    if (p.line) return p.line.amount;
    if (p.intent) return p.intent.amount;
    return (p.payload && p.payload.amount) || null;
  }

  function kpiMeta(b) {
    if (!b) return "";
    var parts = [b.count + (b.count === 1 ? " line" : " lines"), fmtUGX(b.credit) + " in"];
    if (b.debit) parts.push(fmtUGX(b.debit) + " out");
    return parts.join(" · ");
  }

  function targetTypeFor(purpose) {
    for (var i = 0; i < PURPOSES.length; i++) if (PURPOSES[i][0] === purpose) return PURPOSES[i][2];
    return "";
  }

  function kindLabel(kind) { return KINDS[kind] || String(kind || ""); }

  var H = {
    GATEWAY: GATEWAY, fmtUGX: fmtUGX, query: query, bucketChip: bucketChip, actionLabel: actionLabel,
    isDay: isDay, validatePeriod: validatePeriod, detectFormat: detectFormat, canApprove: canApprove,
    editableMapping: editableMapping, parseMapping: parseMapping, proposalItem: proposalItem,
    proposalAmount: proposalAmount, kpiMeta: kpiMeta, targetTypeFor: targetTypeFor, kindLabel: kindLabel,
    lineRef: lineRef
  };
  if (typeof module !== "undefined" && module.exports) module.exports = H;
  root.ReconHelpers = H;

  /* ---------------------------------------------------------------- page */

  var api = root.FineractAPI;
  var doc = root.document;
  if (!api || !doc || !doc.getElementById("rc-lines")) return;

  var sess = api.getSession() || {};
  var me = sess.username || "";
  var perms = sess.permissions || [];
  var $ = function (id) { return doc.getElementById(id); };
  var state = { from: "", to: "", offset: 0, limit: 50, line: null, profiles: [], file: null, previewOk: false };

  function el(tag, opts, children) {
    var n = doc.createElement(tag);
    opts = opts || {};
    if (opts.text !== undefined && opts.text !== null) n.textContent = String(opts.text);
    if (opts.cls) n.className = opts.cls;
    if (opts.attrs) Object.keys(opts.attrs).forEach(function (k) { n.setAttribute(k, opts.attrs[k]); });
    (children || []).forEach(function (c) { if (c) n.appendChild(c); });
    return n;
  }
  function td(text, cls) { return el("td", { text: text === undefined || text === null ? "" : text, cls: cls }); }
  function chip(bucket) { var c = bucketChip(bucket); return el("span", { cls: c.cls, text: c.label }); }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function emptyRow(tbody, cols, text) {
    clear(tbody);
    tbody.appendChild(el("tr", {}, [el("td", { text: text, attrs: { colspan: String(cols) }, cls: "text-muted" })]));
  }
  function when(ts) {
    return ts ? new Date(ts * 1000).toLocaleString("en-UG", { timeZone: "Africa/Kampala", dateStyle: "medium", timeStyle: "short" }) : "";
  }

  async function call(method, path, body) {
    var res;
    try {
      res = await fetch(GATEWAY + path, {
        method: method,
        headers: Object.assign({ Accept: "application/json", "X-Staff-Authorization": "Basic " + (sess.base64EncodedAuthenticationKey || "") },
          body !== undefined ? { "Content-Type": "application/json" } : {}),
        body: body !== undefined ? JSON.stringify(body) : undefined,
        credentials: "same-origin"
      });
    } catch (e) {
      throw new Error("Cannot reach the reconciliation service.");
    }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty body */ }
    if (!res.ok) throw new Error((data && data.message) || ("Reconciliation service returned HTTP " + res.status));
    return data;
  }

  async function download(path, filename) {
    var res = await fetch(GATEWAY + path, {
      headers: { "X-Staff-Authorization": "Basic " + (sess.base64EncodedAuthenticationKey || "") },
      credentials: "same-origin"
    });
    if (!res.ok) {
      var msg = "Download failed (HTTP " + res.status + ")";
      try { msg = (await res.json()).message || msg; } catch (e) { /* not json */ }
      throw new Error(msg);
    }
    var url = URL.createObjectURL(await res.blob());
    var a = el("a", { attrs: { href: url, download: filename } });
    doc.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
  }

  function guard(fn) {
    return function () {
      var args = arguments;
      return Promise.resolve().then(function () { return fn.apply(null, args); })
        .catch(function (e) { api.toast(e.message || String(e), "error"); });
    };
  }

  function period() { return { from: state.from, to: state.to }; }

  /* ----- summary */

  async function loadSummary() {
    var s = await call("GET", "/summary" + query(period()));
    ["reconciled", "unreconciled", "disputed", "failed", "resolved"].forEach(function (b) {
      $("kpi-" + b).textContent = fmtUGX(s.buckets[b].credit);
      $("kpi-" + b + "-meta").textContent = kpiMeta(s.buckets[b]);
    });
    $("kpi-missing").textContent = String(s.missing.count);
    $("kpi-missing-meta").textContent = fmtUGX(s.missing.amount) + " posted · " + s.fineract.count + " Fineract exception(s)";
    var tbody = $("rc-channels").querySelector("tbody");
    clear(tbody);
    var chans = Object.keys(s.byChannel || {});
    if (!chans.length) emptyRow(tbody, 6, "No statement lines in this period.");
    chans.forEach(function (ch) {
      var v = s.byChannel[ch];
      tbody.appendChild(el("tr", {}, [td(ch.toUpperCase())].concat(["reconciled", "unreconciled", "disputed", "failed", "resolved"].map(function (b) {
        return td(v[b].count + " · " + fmtUGX(v[b].credit), "text-right mono");
      }))));
    });
    var note = $("rc-closed-note");
    note.hidden = !(s.closedDays && s.closedDays.length);
    note.textContent = s.closedDays && s.closedDays.length ? "Closed (locked) days in this period: " + s.closedDays.join(", ") : "";
    $("rc-approvals-count").textContent = String(s.openProposals || 0);
  }

  /* ----- lines */

  async function loadLines() {
    var tbody = $("rc-lines").querySelector("tbody");
    var res = await call("GET", "/lines" + query(Object.assign(period(), {
      bucket: $("rc-bucket").value, channel: $("rc-channel").value, q: $("rc-q").value.trim(),
      limit: state.limit, offset: state.offset
    })));
    clear(tbody);
    if (!res.items.length) emptyRow(tbody, 7, "No lines match.");
    res.items.forEach(function (l) {
      var tr = el("tr", { cls: "clickable", attrs: { tabindex: "0", "data-id": String(l.id) } }, [
        td(l.valueDate), td(l.channel.toUpperCase() + (l.direction === "debit" ? " · out" : "")), td(lineRef(l), "mono"),
        td(l.payer || ""), td(fmtUGX(l.amount), "text-right mono"),
        el("td", {}, [chip(l.bucket), el("span", { text: " " + l.matchStatus, cls: "text-muted small-note" })]),
        td((l.resolution ? actionLabel(l.resolution) + ": " + (l.resolutionReason || "") : l.matchReason || "").slice(0, 140), "small-note")
      ]);
      tr.addEventListener("click", guard(function () { return showLine(l.id); }));
      tr.addEventListener("keydown", function (e) { if (e.key === "Enter") guard(function () { return showLine(l.id); })(); });
      tbody.appendChild(tr);
    });
    var pager = $("rc-pager");
    clear(pager);
    pager.appendChild(el("span", { cls: "pager-info", text: (res.total ? (state.offset + 1) + "–" + Math.min(state.offset + state.limit, res.total) : 0) + " of " + res.total }));
    var prev = el("button", { cls: "btn btn-sm btn-ghost", text: "Previous", attrs: { type: "button" } });
    var next = el("button", { cls: "btn btn-sm btn-ghost", text: "Next", attrs: { type: "button" } });
    prev.disabled = state.offset === 0;
    next.disabled = state.offset + state.limit >= res.total;
    prev.addEventListener("click", guard(function () { state.offset = Math.max(0, state.offset - state.limit); return loadLines(); }));
    next.addEventListener("click", guard(function () { state.offset += state.limit; return loadLines(); }));
    pager.appendChild(prev);
    pager.appendChild(next);
  }

  function metaItem(k, v) {
    return el("div", { cls: "meta-item" }, [el("div", { cls: "k", text: k }), el("div", { cls: "v", text: v === null || v === undefined || v === "" ? "—" : v })]);
  }

  function intentSummary(it) {
    if (!it) return "None";
    return [it.reference, it.purpose, it.targetType + " " + it.targetId, "member " + it.clientId, fmtUGX(it.amount),
      "status " + it.status, it.fineractTxnId ? "Fineract txn " + it.fineractTxnId : ""].filter(Boolean).join(" · ");
  }

  async function showLine(id) {
    var l = await call("GET", "/lines/" + encodeURIComponent(id));
    state.line = l;
    $("rc-detail").hidden = false;
    $("rc-detail-title").textContent = "Line #" + l.id + " · " + l.channel.toUpperCase() + " · " + fmtUGX(l.amount);
    var meta = $("rc-detail-meta");
    clear(meta);
    [["Value date", l.valueDate], ["Reference", l.providerRef], ["Direction", l.direction], ["Payer", l.payer],
      ["Provider status", l.txnStatus], ["Match status", l.matchStatus], ["Narration", l.narration],
      ["Statement", l.statement ? "#" + l.statement.id + " · " + l.statement.source + " · " + (l.statement.filename || "") : ""],
      ["Day", l.dayClosed ? "Closed (locked)" : "Open"]].forEach(function (p) { meta.appendChild(metaItem(p[0], p[1])); });
    $("rc-detail-reason").textContent = l.resolution
      ? "Resolved as " + actionLabel(l.resolution) + ": " + (l.resolutionReason || "")
      : (l.matchReason || "");
    $("rc-detail-intent").textContent = intentSummary(l.intent);
    var tbody = $("rc-candidates").querySelector("tbody");
    clear(tbody);
    if (!l.candidates.length) emptyRow(tbody, 7, "No candidates.");
    l.candidates.forEach(function (c) {
      var it = c.intent || {};
      var btn = el("button", { cls: "btn btn-sm", text: "Link…", attrs: { type: "button" } });
      btn.hidden = !api.can("CREATE_JOURNALENTRY") || l.matchStatus === "matched" || l.matchStatus === "allocated" || !!l.resolution;
      btn.addEventListener("click", guard(function () { return propose("link", { linkIntentId: c.intentId }); }));
      tbody.appendChild(el("tr", {}, [td(c.intentId, "mono"), td(c.reference), td(c.status), td(fmtUGX(c.amount), "text-right mono"),
        td(it.payer || ""), td((c.payerMatch ? "payer ✓ " : "") + "score " + c.score), el("td", {}, [btn])]));
    });
    var open = !l.resolution && l.matchStatus !== "matched" && l.matchStatus !== "allocated";
    var pending = l.proposals.some(function (p) { return p.status === "proposed" || p.status === "failed"; });
    $("rc-actions").querySelectorAll("[data-propose]").forEach(function (b) {
      var a = b.getAttribute("data-propose");
      b.hidden = !open || pending || (a === "allocate" && (l.direction !== "credit" || l.txnStatus !== "success"));
    });
    $("rc-actions-note").textContent = pending ? "A proposal for this line is waiting for a second person (Approvals tab)." :
      (!open ? "Nothing to resolve on this line." : "");
    $("rc-reverse").hidden = !(l.intent && l.intent.status === "posted" && (l.intent.targetType === "savings" || l.intent.targetType === "charge"));
    var hist = $("rc-history");
    clear(hist);
    if (!l.proposals.length) hist.appendChild(el("li", { cls: "text-muted", text: "No proposals yet." }));
    l.proposals.forEach(function (p) {
      hist.appendChild(el("li", { text: "#" + p.id + " " + actionLabel(p.action) + " · " + p.status + " · by " + p.maker + " " + when(p.madeAt) +
        (p.checker ? " · " + (p.status === "withdrawn" ? "withdrawn" : "decided by " + p.checker) + " " + when(p.checkedAt) : "") + " · " + p.reason }));
    });
    $("rc-detail").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function reasonField(label) {
    return { key: "reason", label: label || "Reason (shown to the approver and kept in the audit trail)", type: "textarea", required: true };
  }

  async function submitProposal(body) {
    var p = await call("POST", "/proposals", body);
    api.toast("Proposal #" + p.id + " sent for approval by a second person.", "success");
    await refreshAll();
    if (state.line && body.lineId) await showLine(state.line.id);
    return p;
  }

  async function propose(action, extra) {
    var l = state.line;
    if (!l) return;
    if (action === "allocate") return allocate(l);
    var title = actionLabel(action) + " · line #" + l.id + " · " + fmtUGX(l.amount);
    await api.openDialog({
      title: title,
      message: action === "link" ? "Link this statement line to payment " + extra.linkIntentId + ". A second person must approve." :
        "A second person must approve before this takes effect.",
      fields: [reasonField()],
      submitLabel: "Send for approval",
      validate: function (v) { return v.reason.trim().length < 5 ? "Give a reason of at least 5 characters." : ""; },
      onSubmit: function (v) {
        return submitProposal(Object.assign({ lineId: l.id, action: action, reason: v.reason.trim() }, extra || {}));
      }
    });
  }

  async function allocate(l) {
    var first = await api.openDialog({
      title: "Allocate " + fmtUGX(l.amount) + " to a member",
      fields: [
        { key: "clientId", label: "Member", type: "search", required: true, search: api.searchClients },
        { key: "purpose", label: "Purpose", type: "select", required: true, value: "savings_deposit",
          options: PURPOSES.map(function (p) { return { value: p[0], label: p[1] }; }) }
      ],
      submitLabel: "Next"
    });
    if (!first) return;
    var clientId = Number(first.clientId);
    var type = targetTypeFor(first.purpose);
    var options = [];
    if (type === "charge") {
      var charges = await api.get("/clients/" + encodeURIComponent(clientId) + "/charges?pendingPayment=true");
      (Array.isArray(charges) ? charges : (charges && charges.pageItems) || []).forEach(function (c) {
        options.push({ value: c.id, label: (c.name || "Charge") + " · due " + fmtUGX(c.amountOutstanding) });
      });
    } else {
      var acc = await api.get("/clients/" + encodeURIComponent(clientId) + "/accounts");
      var list = type === "share" ? (acc.shareAccounts || []) : (acc.savingsAccounts || []);
      list.filter(function (a) { return a.status && a.status.active; }).forEach(function (a) {
        options.push({ value: a.id, label: a.accountNo + " · " + (a.productName || a.shortProductName || "") });
      });
    }
    if (!options.length) throw new Error("This member has no active " + (type === "charge" ? "unpaid charge" : type + " account") + " for that purpose.");
    await api.openDialog({
      title: "Allocate " + fmtUGX(l.amount) + " · " + (first.clientIdLabel || ("member " + clientId)),
      fields: [
        { key: "targetId", label: type === "charge" ? "Charge" : "Account", type: "select", required: true, options: options, value: options[0].value },
        reasonField("How do you know this payment belongs to this member?")
      ],
      submitLabel: "Send for approval",
      confirm: function (v) {
        return { title: "Check before sending", lines: [["Line", "#" + l.id + " · " + lineRef(l)], ["Amount", fmtUGX(l.amount)],
          ["Member", first.clientIdLabel || String(clientId)], ["Purpose", first.purpose], ["Target", type + " " + v.targetId]],
          note: "Nothing is posted until a different user approves.", confirmLabel: "Send for approval" };
      },
      onSubmit: function (v) {
        return submitProposal({ lineId: l.id, action: "allocate", reason: v.reason.trim(), clientId: clientId,
          purpose: first.purpose, targetId: Number(v.targetId) });
      }
    });
  }

  async function proposeReversal(intent) {
    await api.openDialog({
      title: "Reverse Fineract posting · " + (intent.reference || intent.id),
      message: "Undoes Fineract transaction " + intent.fineractTxnId + " (" + fmtUGX(intent.amount) + " to " + intent.targetType + " " +
        intent.targetId + "). The statement line is then re-opened for allocation. Needs approval by a user with REVERSE_JOURNALENTRY.",
      fields: [reasonField("Why is this posting wrong?")],
      submitLabel: "Send for approval",
      onSubmit: function (v) {
        return submitProposal({ intentId: intent.id, action: "reverse_posting", reason: v.reason.trim() });
      }
    });
  }

  /* ----- approvals */

  async function loadProposals() {
    var res = await call("GET", "/proposals?status=open");
    var tbody = $("rc-proposals").querySelector("tbody");
    clear(tbody);
    $("rc-approvals-count").textContent = String(res.items.length);
    if (!res.items.length) emptyRow(tbody, 8, "Nothing waiting for approval.");
    res.items.forEach(function (p) {
      var cell = el("td", { cls: "btn-group" });
      if (canApprove(p, me, perms)) {
        var ok = el("button", { cls: "btn btn-sm btn-amber", text: "Approve", attrs: { type: "button" } });
        ok.addEventListener("click", guard(function () { return decide(p, "approve"); }));
        cell.appendChild(ok);
      }
      if (p.maker === me || canApprove(p, me, perms)) {
        var no = el("button", { cls: "btn btn-sm btn-ghost", text: p.maker === me ? "Withdraw" : "Reject", attrs: { type: "button" } });
        no.addEventListener("click", guard(function () { return decide(p, "reject"); }));
        cell.appendChild(no);
      }
      var detail = p.payload && p.payload.clientId ? " → member " + p.payload.clientId + (p.payload.purpose ? " · " + p.payload.purpose : "") +
        (p.payload.targetId ? " · " + (p.payload.targetType || "") + " " + p.payload.targetId : "") : "";
      tbody.appendChild(el("tr", {}, [td("#" + p.id), td(actionLabel(p.action) + detail), td(proposalItem(p)),
        td(fmtUGX(proposalAmount(p)), "text-right mono"), td(p.reason, "small-note"), td(p.maker + " · " + when(p.madeAt)),
        td(p.status + (p.result && p.result.error ? ": " + p.result.error : "")), cell]));
    });
  }

  async function decide(p, verb) {
    var approve = verb === "approve";
    await api.openDialog({
      title: (approve ? "Approve" : (p.maker === me ? "Withdraw" : "Reject")) + " proposal #" + p.id,
      review: { title: actionLabel(p.action), lines: [["Item", proposalItem(p)], ["Amount", fmtUGX(proposalAmount(p))],
        ["Proposed by", p.maker], ["Reason", p.reason]],
        note: approve ? (p.action === "allocate" ? "Approving posts the money to the member in Fineract." :
          p.action === "reverse_posting" ? "Approving undoes the Fineract transaction." : "Approving records the decision.") : "" },
      fields: approve ? [] : [{ key: "reason", label: "Reason", type: "textarea", required: true }],
      submitLabel: approve ? "Approve" : "Confirm",
      onSubmit: function (v) {
        return call("POST", "/proposals/" + p.id + "/" + verb, approve ? undefined : { reason: v.reason.trim() }).then(function (r) {
          api.toast("Proposal #" + p.id + ": " + r.status, r.status === "failed" ? "error" : "success");
          return refreshAll();
        });
      }
    });
  }

  /* ----- intent exceptions */

  async function loadExceptions() {
    var res = await call("GET", "/exceptions" + query(period()));
    var tbody = $("rc-exceptions").querySelector("tbody");
    clear(tbody);
    if (!res.items.length) emptyRow(tbody, 7, "No open intent exceptions.");
    res.items.forEach(function (e) {
      var it = e.intent || {};
      var cell = el("td", { cls: "btn-group" });
      if (api.can("CREATE_JOURNALENTRY")) {
        var acc = el("button", { cls: "btn btn-sm btn-ghost", text: "Accept…", attrs: { type: "button" } });
        acc.addEventListener("click", guard(function () {
          return api.openDialog({
            title: "Accept exception · " + (it.reference || e.intentId), fields: [reasonField()], submitLabel: "Send for approval",
            onSubmit: function (v) { return submitProposal({ intentId: e.intentId, exceptionId: e.id, action: "accept", reason: v.reason.trim() }); }
          });
        }));
        cell.appendChild(acc);
        if (it.status === "posted" && (it.targetType === "savings" || it.targetType === "charge")) {
          var rev = el("button", { cls: "btn btn-sm btn-ghost", text: "Reverse posting…", attrs: { type: "button" } });
          rev.addEventListener("click", guard(function () { return proposeReversal(it); }));
          cell.appendChild(rev);
        }
      }
      tbody.appendChild(el("tr", {}, [td(e.day), td(kindLabel(e.kind)), td((it.reference || "") + " · " + e.intentId, "mono"),
        td(it.channel || ""), td(fmtUGX(it.amount), "text-right mono"), td(e.detail, "small-note"), cell]));
    });
  }

  /* ----- import */

  async function loadProfiles() {
    var res = await call("GET", "/profiles");
    state.profiles = res.items;
    var sel = $("im-profile");
    clear(sel);
    res.items.forEach(function (p) {
      sel.appendChild(el("option", { text: (p.label || p.name) + (p.builtIn ? "" : " (saved)"), attrs: { value: p.name } }));
    });
    showProfile();
  }

  function showProfile() {
    var p = state.profiles.filter(function (x) { return x.name === $("im-profile").value; })[0];
    $("im-mapping").value = p ? JSON.stringify(editableMapping(p), null, 2) : "";
    invalidatePreview();
  }

  function syncFormat() {
    var csvFmt = $("im-format").value === "csv";
    ["im-profile-row", "im-mapping-row", "im-save-row"].forEach(function (id) { $(id).hidden = !csvFmt; });
    $("im-save").hidden = !csvFmt;
    $("im-channel-row").hidden = csvFmt;
    $("im-provider-row").hidden = csvFmt;
    invalidatePreview();
  }

  function invalidatePreview() {
    state.previewOk = false;
    $("im-import").disabled = true;
  }

  function importBody() {
    if (!state.file) throw new Error("Choose a statement file first.");
    var body = { format: $("im-format").value, content: state.file.text, filename: state.file.name };
    if (body.format === "csv") {
      var parsed = parseMapping($("im-mapping").value);
      if (parsed.error) throw new Error(parsed.error);
      body.profile = $("im-profile").value;
      body.mapping = parsed.mapping;
    } else {
      body.channel = $("im-channel").value;
      body.provider = $("im-provider").value.trim().toLowerCase();
    }
    return body;
  }

  function showResult(lines, warn) {
    var box = $("im-result");
    clear(box);
    box.hidden = false;
    box.className = "recon-box " + (warn ? "warn" : "ok");
    lines.forEach(function (l) { box.appendChild(el("div", { cls: "recon-line" }, [el("span", { text: l[0] }), el("span", { cls: "mono", text: l[1] })])); });
  }

  async function preview() {
    var p = await call("POST", "/imports/preview", importBody());
    var tbody = $("im-preview-table").querySelector("tbody");
    clear(tbody);
    $("im-preview-wrap").hidden = false;
    p.lines.forEach(function (l) {
      tbody.appendChild(el("tr", {}, [td(l.valueDate), td(l.providerRef, "mono"), td(l.direction === "credit" ? "In" : "Out"),
        td(fmtUGX(l.amount), "text-right mono"), td(l.payer), td(l.txnStatus), td(l.narration, "small-note")]));
    });
    var errs = $("im-errors");
    clear(errs);
    p.errors.forEach(function (e) { errs.appendChild(el("li", { text: "Row " + e.row + ": " + e.error })); });
    showResult([["Lines", String(p.count)], ["Period", (p.periodFrom || "—") + " to " + (p.periodTo || "—")],
      ["Money in", fmtUGX(p.credits)], ["Money out", fmtUGX(p.debits)], ["Failed / reversed lines", String(p.notSuccessful)], ["Already imported lines", String(p.alreadyImportedLines)],
      ["Rows skipped", String(p.errorCount)]].concat(p.alreadyImportedFile ? [["This file", "already imported as #" + p.alreadyImportedFile]] : []),
      !!(p.errorCount || p.alreadyImportedFile));
    state.previewOk = p.count > 0 && !p.alreadyImportedFile;
    $("im-import").disabled = !state.previewOk;
  }

  async function doImport() {
    var r = await call("POST", "/imports", importBody());
    showResult([["Statement", "#" + r.statementId], ["New lines", String(r.newLines)], ["Already seen", String(r.duplicateLines)],
      ["Skipped (closed day)", String(r.skippedClosedDay)], ["Matched now", String(r.matching.matched || 0)],
      ["Still unmatched", String(r.matching.unmatched || 0)]], !!r.skippedClosedDay);
    api.toast("Statement imported", "success");
    invalidatePreview();
    await refreshAll();
  }

  async function saveMapping() {
    var name = $("im-save-name").value.trim();
    if (!/^[a-z0-9_]{3,40}$/.test(name)) throw new Error("Name the mapping with 3-40 lowercase letters, digits or _.");
    var parsed = parseMapping($("im-mapping").value);
    if (parsed.error) throw new Error(parsed.error);
    await call("POST", "/profiles", { name: name, mapping: parsed.mapping });
    api.toast("Mapping saved", "success");
    await loadProfiles();
    $("im-profile").value = name;
    showProfile();
  }

  async function loadImports() {
    var res = await call("GET", "/imports?limit=20");
    var tbody = $("rc-imports").querySelector("tbody");
    clear(tbody);
    if (!res.items.length) emptyRow(tbody, 9, "No statements imported yet.");
    res.items.forEach(function (s) {
      tbody.appendChild(el("tr", {}, [td("#" + s.id), td(when(s.created_at)), td(s.source + " · " + s.provider), td(s.filename),
        td((s.period_from || "") + " – " + (s.period_to || "")), td(String(s.line_count), "text-right"), td(String(s.new_lines), "text-right"),
        td(String(s.dup_lines), "text-right"), td(s.uploaded_by)]));
    });
  }

  /* ----- days */

  async function loadDays() {
    var res = await call("GET", "/days" + query(period()));
    var tbody = $("rc-days").querySelector("tbody");
    clear(tbody);
    res.items.slice().reverse().forEach(function (d) {
      var cell = el("td", { cls: "btn-group" });
      var csvBtn = el("button", { cls: "btn btn-sm btn-ghost", text: "CSV", attrs: { type: "button" } });
      csvBtn.addEventListener("click", guard(function () { return download("/report.csv" + query({ from: d.day, to: d.day }), "recon-" + d.day + ".csv"); }));
      var pdfBtn = el("button", { cls: "btn btn-sm btn-ghost", text: "PDF", attrs: { type: "button" } });
      pdfBtn.addEventListener("click", guard(function () { return download("/report.pdf" + query({ from: d.day, to: d.day }), "recon-" + d.day + ".pdf"); }));
      cell.appendChild(csvBtn);
      cell.appendChild(pdfBtn);
      if (d.status !== "closed" && api.can("CREATE_JOURNALENTRY_CHECKER")) {
        var close = el("button", { cls: "btn btn-sm btn-amber", text: "Close day…", attrs: { type: "button" } });
        close.disabled = d.open.total > 0;
        close.title = d.open.total > 0 ? "Resolve or accept every exception first" : "";
        close.addEventListener("click", guard(function () {
          return api.openDialog({
            title: "Close " + d.day,
            message: "Closing locks the day: later changes need an administrator and are audited. The report is stored as it stands now.",
            fields: [{ key: "note", label: "Note", type: "textarea" }], submitLabel: "Close day",
            onSubmit: function (v) { return call("POST", "/days/" + d.day + "/close", { note: v.note || "" }).then(refreshAll); }
          });
        }));
        cell.appendChild(close);
      }
      if (d.status === "closed" && perms.indexOf("ALL_FUNCTIONS") >= 0) {
        var reopen = el("button", { cls: "btn btn-sm btn-ghost", text: "Reopen…", attrs: { type: "button" } });
        reopen.addEventListener("click", guard(function () {
          return api.openDialog({
            title: "Reopen " + d.day, fields: [reasonField("Why must this closed day change?")], submitLabel: "Reopen",
            onSubmit: function (v) { return call("POST", "/days/" + d.day + "/reopen", { reason: v.reason.trim() }).then(refreshAll); }
          });
        }));
        cell.appendChild(reopen);
      }
      var open = d.open.total ? d.open.lines + " lines · " + d.open.intentExceptions + " payments · " + d.open.openProposals + " proposals" : "0";
      tbody.appendChild(el("tr", {}, [td(d.day), el("td", {}, [el("span", { cls: "chip " + (d.status === "closed" ? "green" : "gray"), text: d.status })]),
        td(String(d.lines), "text-right"), td(open, "text-right small-note"), td(d.closedBy ? d.closedBy + " · " + when(d.closedAt) : ""), cell]));
    });
  }

  /* ----- wiring */

  async function refreshAll() {
    var err = validatePeriod(state.from, state.to);
    if (err) throw new Error(err);
    var jobs = [loadSummary(), loadLines(), loadProposals(), loadExceptions(), loadDays()];
    if (api.can("CREATE_JOURNALENTRY")) jobs.push(loadImports());
    var results = await Promise.allSettled(jobs);
    var failed = results.filter(function (r) { return r.status === "rejected"; });
    if (failed.length) throw failed[0].reason;
  }

  var today = api.todayISO();
  var weekAgo = new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10);
  state.from = api.qs("from") && isDay(api.qs("from")) ? api.qs("from") : weekAgo;
  state.to = api.qs("to") && isDay(api.qs("to")) ? api.qs("to") : today;
  $("rc-from").value = state.from;
  $("rc-to").value = state.to;

  $("rc-period").addEventListener("submit", function (e) {
    e.preventDefault();
    state.from = $("rc-from").value;
    state.to = $("rc-to").value;
    state.offset = 0;
    guard(refreshAll)();
  });
  $("rc-line-filter").addEventListener("submit", function (e) { e.preventDefault(); state.offset = 0; guard(loadLines)(); });
  $("rc-refresh").addEventListener("click", guard(refreshAll));
  $("rc-detail-close").addEventListener("click", function () { $("rc-detail").hidden = true; state.line = null; });
  $("rc-match").addEventListener("click", guard(async function () {
    var r = await call("POST", "/match");
    api.toast("Matching done: " + r.processed + " line(s) checked", "success");
    await refreshAll();
  }));
  $("rc-pull").addEventListener("click", guard(async function () {
    var r = await call("POST", "/pull", period());
    var n = r.pulled.reduce(function (s, p) { return s + (p.newLines || 0); }, 0);
    api.toast("Pulled " + n + " new line(s) from " + r.pulled.length + " provider(s)", "success");
    await refreshAll();
  }));
  $("rc-fcheck").addEventListener("click", guard(async function () {
    var r = await call("POST", "/fineract-check", period());
    api.toast(r.error ? r.error : "Checked " + r.checked + " posting(s), " + r.exceptions + " new exception(s)", r.error ? "error" : "success");
    await refreshAll();
  }));
  $("rc-csv").addEventListener("click", guard(function () { return download("/report.csv" + query(period()), "recon-" + state.from + "-" + state.to + ".csv"); }));
  $("rc-pdf").addEventListener("click", guard(function () { return download("/report.pdf" + query(period()), "recon-" + state.from + "-" + state.to + ".pdf"); }));
  $("rc-actions").querySelectorAll("[data-propose]").forEach(function (b) {
    b.addEventListener("click", guard(function () { return propose(b.getAttribute("data-propose")); }));
  });
  $("rc-reverse").addEventListener("click", guard(function () { return state.line && state.line.intent ? proposeReversal(state.line.intent) : null; }));

  $("im-format").addEventListener("change", syncFormat);
  $("im-profile").addEventListener("change", showProfile);
  $("im-mapping").addEventListener("input", invalidatePreview);
  $("im-file").addEventListener("change", function () {
    var f = $("im-file").files[0];
    invalidatePreview();
    state.file = null;
    if (!f) return;
    if (f.size > 5 * 1024 * 1024) { api.toast("Statements are limited to 5 MB.", "error"); return; }
    var reader = new FileReader();
    reader.onload = function () {
      state.file = { name: f.name, text: String(reader.result || "") };
      $("im-format").value = detectFormat(f.name, state.file.text);
      syncFormat();
    };
    reader.onerror = function () { api.toast("Could not read that file.", "error"); };
    reader.readAsText(f);
  });
  $("im-preview").addEventListener("click", guard(preview));
  $("im-import").addEventListener("click", guard(doImport));
  $("im-save").addEventListener("click", guard(saveMapping));

  syncFormat();
  if (api.can("CREATE_JOURNALENTRY")) guard(loadProfiles)();
  guard(refreshAll)();
})(typeof window !== "undefined" ? window : globalThis);
