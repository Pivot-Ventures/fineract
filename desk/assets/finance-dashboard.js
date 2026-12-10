/* Zera Desk: Collections dashboard (finance-dashboard.html).
 * Total collections by financial category (joining fees, subscriptions, share capital, savings by
 * product) for a period, read from Fineract journal entries through the gateway
 * (GET /mobile/api/v1/admin/finance/summary), with the payment-channel split from posted gateway
 * payments and a monthly trend chart drawn as inline SVG (no external libraries). */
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
  var COLORS = ["#1b6f8a", "#d08a1e", "#2f8f5b", "#7a4fb0", "#c0453a", "#5a6b7d", "#8c7a2e", "#2b4f9e"];
  var CHANNELS = ["mtn", "airtel", "card", "bank"];

  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  function iso(d) { return d.getUTCFullYear() + "-" + pad2(d.getUTCMonth() + 1) + "-" + pad2(d.getUTCDate()); }
  /* Period presets for a given local date (yyyy-mm-dd). */
  function presets(todayIso) {
    var y = +todayIso.slice(0, 4), m = +todayIso.slice(5, 7);
    var start12 = new Date(Date.UTC(y, m - 12, 1));
    return {
      month: { from: todayIso.slice(0, 8) + "01", to: todayIso },
      year: { from: y + "-01-01", to: todayIso },
      last12: { from: iso(start12), to: todayIso }
    };
  }
  function niceStep(span, n) {
    var raw = span / Math.max(1, n), mag = Math.pow(10, Math.floor(Math.log10(raw || 1)));
    var r = raw / mag;
    return (r <= 1 ? 1 : r <= 2 ? 2 : r <= 5 ? 5 : 10) * mag;
  }
  /* Line-chart geometry: months on x, one polyline per series, y from min(0, data) to max. */
  function chartGeometry(months, series, w, h, padL, padB) {
    padL = padL || 70; padB = padB || 28;
    var padT = 10, padR = 10;
    var all = [0];
    series.forEach(function (s) { s.values.forEach(function (v) { all.push(Number(v) || 0); }); });
    var lo = Math.min.apply(null, all), hi = Math.max.apply(null, all);
    if (hi === lo) hi = lo + 1;
    var step = niceStep(hi - lo, 4);
    lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
    var plotW = w - padL - padR, plotH = h - padT - padB;
    var x = function (i) { return padL + (months.length > 1 ? (plotW * i) / (months.length - 1) : plotW / 2); };
    var y = function (v) { return padT + plotH - ((v - lo) / (hi - lo)) * plotH; };
    var ticks = [];
    for (var v = lo; v <= hi + step / 2; v += step) ticks.push({ value: v, y: Math.round(y(v) * 10) / 10 });
    return {
      lo: lo, hi: hi, ticks: ticks, zeroY: y(0), plot: { x: padL, y: padT, w: plotW, h: plotH },
      xs: months.map(function (_, i) { return Math.round(x(i) * 10) / 10; }),
      lines: series.map(function (s) {
        return { key: s.key, points: s.values.map(function (v, i) { return Math.round(x(i) * 10) / 10 + "," + Math.round(y(Number(v) || 0) * 10) / 10; }).join(" ") };
      })
    };
  }
  function shortMoney(v) {
    var a = Math.abs(v);
    return (v < 0 ? "-" : "") + (a >= 1e9 ? (a / 1e9).toFixed(1) + "B" : a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? Math.round(a / 1e3) + "k" : String(Math.round(a)));
  }
  var CSV_HEADER = ["Category", "GL accounts", "Credits", "Debits", "Net", "Gateway posted", "MTN", "Airtel", "Card", "Bank", "Not in ledger"];
  function csvRows(rep) {
    var rows = rep.categories.map(function (c) {
      return [c.label, c.glCodes.join(" "), c.credits, c.debits, c.net, c.gateway == null ? "" : c.gateway]
        .concat(CHANNELS.map(function (k) { return (c.channels || {})[k] || 0; })).concat([c.unexplained || 0]);
    });
    rows.push(["Total", "", rep.totals.credits, rep.totals.debits, rep.totals.net, "", "", "", "", "", ""]);
    rows.push(["Interest expense on savings", "", "", rep.interestExpense, "", "", "", "", "", "", ""]);
    return rows;
  }

  var api = typeof window !== "undefined" ? window.FineractAPI : null;
  if (typeof module === "object" && module.exports) {
    module.exports = { toCSV: toCSV, csvRows: csvRows, chartGeometry: chartGeometry, presets: presets, niceStep: niceStep, shortMoney: shortMoney };
  }
  if (typeof document === "undefined" || !api || document.body.getAttribute("data-page") !== "finance-dashboard") return;

  var $ = function (id) { return document.getElementById(id); };
  var state = { rep: null };
  function money(v) { return api.formatMoney(v, (state.rep && state.rep.currency) || "UGX"); }
  var SVGNS = "http://www.w3.org/2000/svg";
  function svg(tag, attrs, text) {
    var n = document.createElementNS(SVGNS, tag);
    Object.keys(attrs).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (text != null) n.textContent = text;
    return n;
  }

  function drawChart(rep) {
    var box = $("fd-chart");
    box.textContent = "";
    var w = Math.max(480, box.clientWidth || 760), h = 260;
    var series = rep.categories.map(function (c) { return { key: c.key, label: c.label, values: c.trend }; });
    var g = chartGeometry(rep.months, series, w, h);
    var root = svg("svg", { viewBox: "0 0 " + w + " " + h, width: "100%", height: String(h), role: "img",
      "aria-label": "Net collections per month by category" });
    g.ticks.forEach(function (t) {
      root.appendChild(svg("line", { x1: g.plot.x, x2: g.plot.x + g.plot.w, y1: t.y, y2: t.y, stroke: "#e3e7ec" }));
      root.appendChild(svg("text", { x: g.plot.x - 6, y: t.y + 4, "text-anchor": "end", "font-size": "11", fill: "#5a6b7d" }, shortMoney(t.value)));
    });
    root.appendChild(svg("line", { x1: g.plot.x, x2: g.plot.x + g.plot.w, y1: g.zeroY, y2: g.zeroY, stroke: "#9aa6b2" }));
    var every = Math.max(1, Math.ceil(rep.months.length / Math.max(2, Math.floor(g.plot.w / 64))));
    rep.months.forEach(function (m, i) {
      if (i % every === 0) root.appendChild(svg("text", { x: g.xs[i], y: h - 8, "text-anchor": "middle", "font-size": "11", fill: "#5a6b7d" }, m));
    });
    g.lines.forEach(function (l, i) {
      var color = COLORS[i % COLORS.length];
      root.appendChild(svg("polyline", { points: l.points, fill: "none", stroke: color, "stroke-width": "2" }));
      l.points.split(" ").forEach(function (p, j) {
        var xy = p.split(",");
        var dot = svg("circle", { cx: xy[0], cy: xy[1], r: "3", fill: color });
        dot.appendChild(svg("title", {}, series[i].label + " " + rep.months[j] + ": " + money(series[i].values[j])));
        root.appendChild(dot);
      });
    });
    box.appendChild(root);
    var legend = $("fd-legend");
    legend.textContent = "";
    series.forEach(function (s, i) {
      var sw = el("span", { class: "fd-swatch", "aria-hidden": "true" });
      sw.style.cssText = "display:inline-block;width:10px;height:10px;margin-right:4px;background:" + COLORS[i % COLORS.length];
      legend.appendChild(el("span", { style: "margin-right:14px;white-space:nowrap" }, [sw, s.label]));
    });
  }

  function render(rep) {
    state.rep = rep;
    $("kpi-credits").textContent = money(rep.totals.credits);
    $("kpi-credits-meta").textContent = rep.from + " to " + rep.to;
    $("kpi-net").textContent = money(rep.totals.net);
    $("kpi-interest").textContent = money(rep.interestExpense);
    var gwTotal = Object.keys(rep.channels || {}).reduce(function (a, k) { return a + rep.channels[k]; }, 0);
    $("kpi-gateway").textContent = rep.gatewayAvailable ? money(gwTotal) : "—";
    $("kpi-gateway-meta").textContent = rep.gatewayAvailable ? CHANNELS.map(function (k) { return k.toUpperCase() + " " + shortMoney((rep.channels || {})[k] || 0); }).join(" · ")
      : "payments module not deployed";
    var warn = [];
    if (rep.missingGlCodes && rep.missingGlCodes.length) warn.push("GL accounts not found in Fineract: " + rep.missingGlCodes.join(", ") + ". Check Scheme settings → finance categories.");
    rep.categories.forEach(function (c) {
      if (c.unexplained > 0) warn.push(c.label + ": " + money(c.unexplained) + " posted by the gateway has no ledger credit (check the charge's income account and reconciliation).");
    });
    $("fd-warn").hidden = !warn.length;
    $("fd-warn").textContent = warn.join(" ");
    fillTable($("fd-table").querySelector("tbody"), rep.categories.map(function (c) {
      return el("tr", {}, [el("td", { text: c.label }), el("td", { class: "mono", text: c.glCodes.join(", ") }),
        el("td", { class: "text-right", text: money(c.credits) }), el("td", { class: "text-right", text: money(c.debits) }),
        el("td", { class: "text-right", text: money(c.net) }),
        el("td", { class: "text-right", text: c.gateway == null ? "—" : money(c.gateway) })]
        .concat(CHANNELS.map(function (k) { return el("td", { class: "text-right", text: shortMoney((c.channels || {})[k] || 0) }); }))
        .concat([el("td", {}, [c.unexplained > 0 ? chip(["Not in ledger", "red"]) : chip(["OK", "green"])])]));
    }), 12, "No categories configured.");
    drawChart(rep);
  }

  function params() { return { from: $("fd-from").value, to: $("fd-to").value }; }
  async function load() {
    $("fd-error").textContent = "";
    try { render(await gw("GET", "/admin/finance/summary" + query(params()))); } catch (e) { api.showError($("fd-error"), e); }
  }
  var today = new Date().toLocaleDateString("en-CA", { timeZone: "Africa/Kampala" });
  var P = presets(today);
  $("fd-from").value = P.year.from; $("fd-to").value = P.year.to;
  document.querySelectorAll("[data-preset]").forEach(function (b) {
    b.addEventListener("click", function () {
      var p = P[b.getAttribute("data-preset")];
      $("fd-from").value = p.from; $("fd-to").value = p.to; load();
    });
  });
  $("fd-filter").addEventListener("submit", function (e) { e.preventDefault(); load(); });
  $("fd-csv").addEventListener("click", function () {
    if (!state.rep) return;
    saveBlob(new Blob([toCSV(CSV_HEADER, csvRows(state.rep))], { type: "text/csv" }), "collections-" + state.rep.from + "-" + state.rep.to + ".csv");
  });
  $("fd-pdf").addEventListener("click", function () {
    downloadPdf("finance-summary", params()).catch(function (e) { api.showError($("fd-error"), e); });
  });
  window.addEventListener("resize", function () { if (state.rep) drawChart(state.rep); });
  load();
})();
