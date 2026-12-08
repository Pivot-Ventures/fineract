/* Small DOM + formatting helpers shared by the scheme pages (announcements, support, audit trail).
 * Everything builds DOM nodes with text content: no innerHTML with data. */
(function (global) {
  "use strict";
  var TZ = "Africa/Kampala";
  var KAMPALA_OFFSET_MIN = 180; /* UTC+3 all year, no daylight saving */

  /* h("button", {class: "btn", type: "button", dataset: {id: 3}, on: {click: fn}}, "Text", childNode, ...) */
  function h(tag, attrs) {
    var doc = global.document;
    var el = doc.createElement(tag);
    attrs = attrs || {};
    Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === "class") el.className = String(v);
      else if (k === "text") el.textContent = String(v);
      else if (k === "dataset") Object.keys(v).forEach(function (d) { el.setAttribute("data-" + d, String(v[d])); });
      else if (k === "on") Object.keys(v).forEach(function (ev) { el.addEventListener(ev, v[ev]); });
      else if (k === "hidden") el.hidden = !!v;
      else if (k === "value") el.value = String(v);
      else if (k === "checked" || k === "disabled" || k === "selected") el[k] = !!v;
      else el.setAttribute(k, v === true ? "" : String(v));
    });
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }

  function add(el, child) {
    if (child === null || child === undefined || child === false) return;
    if (Array.isArray(child)) { child.forEach(function (c) { add(el, c); }); return; }
    if (typeof child === "string" || typeof child === "number") el.appendChild(global.document.createTextNode(String(child)));
    else el.appendChild(child);
  }

  function clear(el) {
    if (!el) return el;
    if (typeof el.replaceChildren === "function") el.replaceChildren();
    else while (el.firstChild) el.removeChild(el.firstChild);
    return el;
  }

  function fill(el, children) {
    clear(el);
    add(el, children);
    return el;
  }

  /* "2026-12-08T13:30" (Kampala wall time, from <input type=datetime-local>) -> "2026-12-08T10:30:00Z" */
  function kampalaLocalToIso(value) {
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(String(value || "").trim());
    if (!m) return null;
    var ms = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0)) - KAMPALA_OFFSET_MIN * 60000;
    if (isNaN(ms)) return null;
    return new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");
  }

  /* ISO -> "2026-12-08T13:30" for a datetime-local input (Kampala wall time) */
  function isoToKampalaLocal(iso) {
    var ms = Date.parse(iso || "");
    if (isNaN(ms)) return "";
    return new Date(ms + KAMPALA_OFFSET_MIN * 60000).toISOString().slice(0, 16);
  }

  function when(iso) {
    var ms = typeof iso === "number" ? iso * 1000 : Date.parse(iso || "");
    if (!iso || isNaN(ms)) return "—";
    try {
      return new Date(ms).toLocaleString("en-UG", { timeZone: TZ, dateStyle: "medium", timeStyle: "short" });
    } catch (e) {
      return isoToKampalaLocal(new Date(ms).toISOString()).replace("T", " ");
    }
  }

  function chip(text, tone) {
    return h("span", { class: "chip" + (tone ? " " + tone : "") }, text);
  }

  /* Pager: calls onPage(newOffset). */
  function pager(el, offset, limit, shown, total, onPage) {
    if (!el) return;
    clear(el);
    if (!total && !shown) return;
    var from = total ? offset + 1 : 0;
    var to = offset + shown;
    add(el, [
      h("span", { class: "pager-info" }, "Showing " + from + "–" + to + " of " + total),
      h("button", { type: "button", class: "btn btn-sm btn-ghost", disabled: offset <= 0,
        on: { click: function () { onPage(Math.max(0, offset - limit)); } } }, "‹ Prev"),
      h("button", { type: "button", class: "btn btn-sm btn-ghost", disabled: to >= total,
        on: { click: function () { onPage(offset + limit); } } }, "Next ›")
    ]);
  }

  function messageRow(tbody, cols, text) {
    fill(tbody, h("tr", { class: "empty-row" }, h("td", { colspan: cols, class: "text-muted" }, text)));
  }

  function qs(params) {
    var parts = [];
    Object.keys(params).forEach(function (k) {
      var v = params[k];
      if (v === null || v === undefined || v === "" || v === false) return;
      parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(String(v)));
    });
    return parts.length ? "?" + parts.join("&") : "";
  }

  function friendlyError(err) {
    if (err && err.status === 403) return "Your role cannot see this. Ask an administrator for the needed permission.";
    return (err && err.message) || String(err);
  }

  global.SchemeUI = {
    h: h, add: add, clear: clear, fill: fill, chip: chip, pager: pager, messageRow: messageRow, qs: qs,
    kampalaLocalToIso: kampalaLocalToIso, isoToKampalaLocal: isoToKampalaLocal, when: when, friendlyError: friendlyError
  };
})(window);
