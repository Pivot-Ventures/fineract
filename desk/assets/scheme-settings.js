/* Zera Desk: Scheme settings (scheme-settings.html).
 * Edits every scheme rule (fees, renewal, share price and limits, savings minimum and eligibility,
 * reminders, eligibility rules, terms, children/institution defaults, Fineract ids) through
 * PUT /mobile/api/v1/admin/scheme-config: validated here and again by the gateway, previewed as a
 * diff, versioned with who/when/why. Only Desk administrators (ALL_FUNCTIONS) can save. */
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
  var SECTIONS = {
    brand: "Scheme", fees: "Membership fees & subscriptions", shares: "Share capital", savings: "Savings rules",
    reminders: "Reminders", eligibility: "Eligibility", terms: "Terms & policies", children: "Children",
    institutions: "Groups & institutions", finance: "Collections dashboard", fineract: "Fineract ids"
  };
  var HELP = {
    "brand.currency": "Fixed: every account and ledger entry is in this currency.",
    "fees.joiningFee": "One-time, whole UGX.",
    "fees.annualSubscription": "Raised on each renewal date; new charges use the new amount.",
    "fees.renewalMonths": "Renewal period, counted from the joining date.",
    "fees.graceDays": "Days after the due date before a subscription is overdue.",
    "fees.firstSubscriptionAtJoining": "Off: the first subscription falls due one renewal period after joining.",
    "fees.reminderDaysBefore": "Send the 'subscription due' reminder this many days before.",
    "shares.nearLimitPercent": "Share register flags holders at or above this % of their limit.",
    "savings.monthlyMinimum": "Tracked and reminded; never blocks a deposit.",
    "savings.eligibilityMonths": "Months after savings start before withdrawals / borrowing (policy).",
    "savings.inactiveAfterMonths": "No deposit for this many months = inactive account.",
    "savings.reminderDay": "Day of the month for the savings reminder (1-28).",
    "reminders.runAtHour": "Hour (Kampala time) of the daily pass that raises subscriptions and sends reminders.",
    "eligibility.nationalities": "\"any\" or 2-letter country codes, comma separated.",
    "finance.categories": "JSON list of {key, label, glCodes, purposes}.",
    "fineract.paymentTypeIds.mtn": "From apply_zera.py's scheme.json fragment."
  };

  function ruleFor(rules, path) {
    if (rules[path]) return rules[path];
    var i = path.lastIndexOf(".");
    return i > 0 ? rules[path.slice(0, i) + ".*"] || null : null;
  }
  /* Leaves of the config that the form edits: [{path, value, rule}] (lists and "categories" are leaves). */
  function flatten(cfg, rules, prefix) {
    var out = [];
    Object.keys(cfg).forEach(function (k) {
      var path = (prefix ? prefix + "." : "") + k, v = cfg[k], rule = ruleFor(rules, path);
      if (v && typeof v === "object" && !Array.isArray(v) && !(rule && rule.type !== "object")) out = out.concat(flatten(v, rules, path));
      else out.push({ path: path, value: v, rule: rule || { type: inferType(v) } });
    });
    return out;
  }
  function inferType(v) {
    if (typeof v === "boolean") return "bool";
    if (typeof v === "number") return "int";
    if (Array.isArray(v)) return "json";
    if (v === null) return "id";
    return "str";
  }
  function humanize(path) {
    var last = path.split(".").pop();
    return last.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/ Id$/, " ID").replace(/^./, function (c) { return c.toUpperCase(); });
  }
  function fmtValue(v) {
    if (v === null || v === undefined) return "—";
    if (typeof v === "object") return JSON.stringify(v);
    return String(v);
  }
  function toRaw(rule, v) {
    if (rule.type === "bool") return !!v;
    if (rule.type === "strlist") return (v || []).join(", ");
    if (rule.type === "nationalities") return Array.isArray(v) ? v.join(", ") : String(v);
    if (rule.type === "categories" || rule.type === "json") return JSON.stringify(v, null, 2);
    return v === null || v === undefined ? "" : String(v);
  }
  /* Raw form value -> {value} or {error}, using the same rules as the gateway. */
  function parseField(rule, raw) {
    var t = rule.type, s = typeof raw === "string" ? raw.trim() : raw;
    if (t === "bool") return { value: !!raw };
    if (t === "int" || t === "id") {
      if (t === "id" && s === "") return { value: null };
      if (!/^-?\d+$/.test(String(s))) return { error: "Enter a whole number" + (t === "id" ? " or leave empty" : "") };
      var n = parseInt(s, 10);
      if (t === "id" && n < 1) return { error: "A Fineract id is a positive number" };
      if (t === "int" && (n < rule.min || n > rule.max)) return { error: "Between " + rule.min.toLocaleString("en-UG") + " and " + rule.max.toLocaleString("en-UG") };
      return { value: n };
    }
    if (t === "url") return s && !/^https:\/\/\S{3,500}$/.test(s) ? { error: "Use an https:// link or leave empty" } : { value: s };
    if (t === "strlist") {
      var items = s ? s.split(/\s*,\s*/).filter(Boolean) : [];
      var re = new RegExp(rule.pattern);
      var bad = items.filter(function (x) { return !re.test(x); });
      return bad.length ? { error: "Invalid: " + bad.join(", ") } : { value: items };
    }
    if (t === "nationalities") {
      if (s.toLowerCase() === "any") return { value: "any" };
      var codes = s.toUpperCase().split(/\s*,\s*/).filter(Boolean);
      return codes.length && codes.every(function (c) { return /^[A-Z]{2}$/.test(c); }) ? { value: codes } : { error: "\"any\" or codes like UG, KE" };
    }
    if (t === "categories" || t === "json") {
      try { return { value: JSON.parse(s) }; } catch (e) { return { error: "Not valid JSON" }; }
    }
    if (rule.pattern && !new RegExp(rule.pattern).test(s)) return { error: "Invalid format" };
    if (rule.min && s.length < rule.min) return { error: "Required" };
    if (rule.max && s.length > rule.max) return { error: "At most " + rule.max + " characters" };
    return { value: s };
  }
  function same(a, b) { return JSON.stringify(a) === JSON.stringify(b); }
  function getPath(obj, path) {
    return path.split(".").reduce(function (o, k) { return o == null ? undefined : o[k]; }, obj);
  }
  /* Minimal nested update holding only the leaves whose value changed. */
  function buildUpdate(original, values) {
    var upd = {};
    Object.keys(values).forEach(function (path) {
      if (same(getPath(original, path), values[path])) return;
      var keys = path.split("."), o = upd;
      keys.slice(0, -1).forEach(function (k) { o = o[k] = o[k] || {}; });
      o[keys[keys.length - 1]] = values[path];
    });
    return upd;
  }

  var api = typeof window !== "undefined" ? window.FineractAPI : null;
  if (typeof module === "object" && module.exports) {
    module.exports = { flatten: flatten, parseField: parseField, buildUpdate: buildUpdate, humanize: humanize, toRaw: toRaw, ruleFor: ruleFor };
  }
  if (typeof document === "undefined" || !api || document.body.getAttribute("data-page") !== "scheme-settings") return;

  var $ = function (id) { return document.getElementById(id); };
  var state = { data: null, fields: [], pending: null };

  function fieldId(path) { return "f-" + path.replace(/[^a-zA-Z0-9]/g, "-"); }

  function renderForm(data) {
    var form = $("ss-fields");
    form.textContent = "";
    state.fields = flatten(data.config, data.rules, "");
    var groups = {};
    state.fields.forEach(function (f) {
      var sec = f.path.split(".")[0];
      if (!groups[sec]) {
        groups[sec] = el("div", { class: "form-grid" });
        form.appendChild(el("fieldset", { class: "card" }, [el("legend", { class: "card-h", text: SECTIONS[sec] || humanize(sec) }),
          el("div", { class: "card-b" }, [groups[sec]])]));
      }
      var id = fieldId(f.path), r = f.rule, input;
      if (r.type === "bool") {
        input = el("input", { id: id, type: "checkbox" });
        input.checked = !!f.value;
      } else if (r.type === "categories" || r.type === "json") {
        input = el("textarea", { id: id, rows: "8", spellcheck: "false", class: "mono" });
        input.value = toRaw(r, f.value);
      } else {
        input = el("input", { id: id, type: r.type === "int" || r.type === "id" ? "number" : "text" });
        if (r.type === "int") { input.min = r.min; input.max = r.max; input.step = "1"; }
        input.value = toRaw(r, f.value);
      }
      if (f.path === "brand.currency") input.disabled = true;
      var help = el("div", { class: "field-help", id: id + "-help", text: HELP[f.path] || "" });
      input.setAttribute("aria-describedby", id + "-help");
      var row = r.type === "bool"
        ? el("div", { class: "form-row" }, [el("label", { class: "check", for: id }, [input, humanize(f.path)]), help])
        : el("div", { class: "form-row" + (r.type === "categories" || r.type === "json" ? " full" : "") },
          [el("label", { for: id, text: humanize(f.path) + "  (" + f.path + ")" }), input, help]);
      groups[sec].appendChild(row);
    });
  }

  function collect() {
    var values = {}, errors = 0;
    state.fields.forEach(function (f) {
      if (f.path === "brand.currency") return;
      var input = $(fieldId(f.path)), help = $(fieldId(f.path) + "-help");
      var res = parseField(f.rule, f.rule.type === "bool" ? input.checked : input.value);
      help.classList.toggle("is-error", !!res.error);
      help.textContent = res.error || HELP[f.path] || "";
      if (res.error) errors++; else values[f.path] = res.value;
    });
    return { values: values, errors: errors };
  }

  function renderDiff(res) {
    var box = $("ss-review");
    box.hidden = false;
    fillTable($("ss-diff").querySelector("tbody"), (res.changes || []).map(function (c) {
      return el("tr", {}, [el("td", { class: "mono", text: c.path }), el("td", { text: fmtValue(c.from) }), el("td", { text: fmtValue(c.to) })]);
    }), 3, "No changes.");
    var warn = $("ss-warnings");
    warn.textContent = "";
    (res.warnings || []).forEach(function (w) { warn.appendChild(el("li", { text: w })); });
    var feeChanged = (res.changes || []).some(function (c) { return c.path === "fees.joiningFee" || c.path === "fees.annualSubscription"; });
    $("ss-sync-row").hidden = !feeChanged;
    $("ss-save").disabled = !(res.changes || []).length;
  }

  async function review() {
    $("ss-error").textContent = "";
    var c = collect();
    if (c.errors) { api.toast(c.errors + " setting(s) need fixing.", "error"); return; }
    var update = buildUpdate(state.data.config, c.values);
    if (!Object.keys(update).length) { api.toast("Nothing changed.", "info"); return; }
    try {
      var res = await gw("PUT", "/admin/scheme-config", { update: update, dryRun: true, baseVersion: state.data.version });
      state.pending = update;
      renderDiff(res);
    } catch (e) { showServerError(e); }
  }

  function showServerError(e) {
    api.showError($("ss-error"), e);
    if (e.data && e.data.errors) {
      var ul = el("ul", {});
      e.data.errors.forEach(function (m) { ul.appendChild(el("li", { text: m })); });
      $("ss-error").appendChild(ul);
    }
  }

  async function save() {
    if (!state.pending) return;
    $("ss-save").disabled = true;
    try {
      var res = await gw("PUT", "/admin/scheme-config", { update: state.pending, baseVersion: state.data.version,
        reason: $("ss-reason").value.trim(), syncFineract: !$("ss-sync-row").hidden && $("ss-sync").checked });
      var msg = "Saved as version " + res.version + ".";
      (res.fineract || []).forEach(function (s) { msg += " Fineract charge " + s.chargeId + ": " + (s.pendingApproval ? "waiting for a checker" : "updated") + "."; });
      api.toast(msg, "success");
      state.pending = null;
      $("ss-review").hidden = true;
      $("ss-reason").value = "";
      await load();
    } catch (e) { showServerError(e); $("ss-save").disabled = false; }
  }

  function renderHistory(items) {
    fillTable($("ss-history").querySelector("tbody"), items.map(function (h) {
      var list = el("ul", { class: "small-note" });
      h.changes.forEach(function (c) { list.appendChild(el("li", { text: c.path + ": " + fmtValue(c.from) + " → " + fmtValue(c.to) })); });
      (h.fineract || []).forEach(function (s) { list.appendChild(el("li", { text: "Fineract charge " + s.chargeId + " amount → " + s.amount })); });
      return el("tr", {}, [el("td", { text: "v" + h.version }), el("td", { text: when(h.at) }), el("td", { text: h.by }),
        el("td", { text: h.reason || "" }), el("td", {}, [list])]);
    }), 5, "No changes yet: the scheme runs on its initial settings.");
  }

  async function load() {
    $("ss-error").textContent = "";
    try {
      state.data = await gw("GET", "/admin/scheme-config");
      $("ss-version").textContent = "Version " + state.data.version + " · changes are validated, versioned and audited.";
      renderForm(state.data);
      renderHistory((await gw("GET", "/admin/scheme-config/history")).items);
    } catch (e) { showServerError(e); }
  }
  $("ss-review-btn").addEventListener("click", review);
  $("ss-save").addEventListener("click", save);
  $("ss-cancel").addEventListener("click", function () { state.pending = null; $("ss-review").hidden = true; });
  $("ss-reset").addEventListener("click", function () { if (state.data) renderForm(state.data); });
  load();
})();
