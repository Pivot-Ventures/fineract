"use strict";
/* Minimal browser-ish sandbox for Desk unit tests (node:test, no browser). */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

function storage() {
  const m = new Map();
  return {
    getItem: (k) => (m.has(k) ? m.get(k) : null),
    setItem: (k, v) => { m.set(k, String(v)); },
    removeItem: (k) => { m.delete(k); },
    clear: () => m.clear(),
    _map: m
  };
}

/* A tiny DOM: enough for createElement/appendChild/textContent/attributes/querySelectorAll by attribute. */
class El {
  constructor(tag, doc) {
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.childNodes = [];
    this.attributes = {};
    this.style = { setProperty: (k, v) => { this.style[k] = v; } };
    this.hidden = false;
    this.className = "";
    this._listeners = {};
    this.parentNode = null;
  }
  get children() { return this.childNodes.filter((n) => n instanceof El); }
  get textContent() { return this.childNodes.map((n) => (n instanceof El ? n.textContent : n.data)).join(""); }
  set textContent(v) { this.childNodes = [{ nodeType: 3, data: String(v) }]; }
  set innerHTML(v) { throw new Error("innerHTML used: " + String(v).slice(0, 80)); }
  get innerHTML() { throw new Error("innerHTML read"); }
  appendChild(n) { if (n instanceof El) n.parentNode = this; this.childNodes.push(n); return n; }
  append(...ns) { ns.forEach((n) => this.appendChild(typeof n === "string" ? { nodeType: 3, data: n } : n)); }
  get firstChild() { return this.childNodes[0] || null; }
  removeChild(n) { this.childNodes = this.childNodes.filter((c) => c !== n); return n; }
  replaceChildren(...ns) { this.childNodes = []; ns.forEach((n) => this.appendChild(n)); }
  remove() { if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this); }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
  hasAttribute(k) { return k in this.attributes; }
  removeAttribute(k) { delete this.attributes[k]; }
  addEventListener(t, f) { (this._listeners[t] = this._listeners[t] || []).push(f); }
  click() { (this._listeners.click || []).forEach((f) => f({ target: this })); }
  get classList() {
    const self = this;
    return {
      add: (c) => { const s = new Set(self.className.split(/\s+/).filter(Boolean)); s.add(c); self.className = [...s].join(" "); },
      remove: (c) => { self.className = self.className.split(/\s+/).filter((x) => x && x !== c).join(" "); },
      contains: (c) => self.className.split(/\s+/).indexOf(c) >= 0,
      toggle: (c, on) => { if (on === undefined) on = !self.classList.contains(c); if (on) self.classList.add(c); else self.classList.remove(c); return on; }
    };
  }
  _all() { return this.children.reduce((acc, c) => acc.concat([c], c._all()), []); }
  querySelectorAll(sel) {
    /* supports "[attr]", "tag[attr]", "[attr=value]" */
    const m = /^([a-z]*)\[([a-z-]+)(?:="?([^"\]]*)"?)?\]$/i.exec(sel.trim());
    if (!m) return [];
    return this._all().filter((e) => (!m[1] || e.tagName === m[1].toUpperCase()) && e.hasAttribute(m[2]) &&
      (m[3] === undefined || e.getAttribute(m[2]) === m[3]));
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function makeDocument() {
  const doc = {
    readyState: "complete",
    title: "",
    createElement: (t) => new El(t, doc),
    createTextNode: (t) => ({ nodeType: 3, data: String(t) }),
    addEventListener: () => {},
    getElementById: (id) => doc.body._all().filter((e) => e.getAttribute("id") === id)[0] || null
  };
  doc.documentElement = new El("html", doc);
  doc.body = new El("body", doc);
  doc.documentElement.appendChild(doc.body);
  doc.querySelectorAll = (s) => doc.documentElement.querySelectorAll(s);
  doc.querySelector = (s) => doc.documentElement.querySelector(s);
  return doc;
}

function load(files, extra) {
  const doc = makeDocument();
  const sandbox = Object.assign({
    console, setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {}, URL, Promise, JSON, Date, Math,
    Blob: typeof Blob !== "undefined" ? Blob : function () {},
    sessionStorage: storage(),
    localStorage: storage(),
    location: { href: "https://desk.test/dashboard.html", origin: "https://desk.test", pathname: "/dashboard.html", search: "", replace() {}, reload() {} },
    document: doc,
    fetch: () => Promise.reject(new Error("no fetch")),
    __deskBrandNoAutostart: true
  }, extra || {});
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  (Array.isArray(files) ? files : [files]).forEach((f) => {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../../assets", f), "utf8"), sandbox, { filename: f });
  });
  return sandbox;
}

function response(status, body, headers) {
  const text = body === undefined || body === null ? "" : (typeof body === "string" ? body : JSON.stringify(body));
  return {
    ok: status >= 200 && status < 300, status,
    headers: { get: (k) => (headers || {})[k] || (headers || {})[k.toLowerCase()] || null },
    text: () => Promise.resolve(text),
    json: () => Promise.resolve(JSON.parse(text)),
    blob: () => Promise.resolve(text)
  };
}

module.exports = { load, response, El, makeDocument, storage };
