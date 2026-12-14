"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const { load, response } = require("./lib/sandbox");

const DESK = path.join(__dirname, "..");
const zera = JSON.parse(fs.readFileSync(path.join(DESK, "assets/brands/zera.json"), "utf8"));
const pivot = JSON.parse(fs.readFileSync(path.join(DESK, "assets/brands/pivot.json"), "utf8"));

test("presets are valid and brand.json is one of them", () => {
  const sb = load("brand.js");
  for (const p of [zera, pivot]) {
    const b = sb.DeskBrand.normalize(p);
    assert.ok(b && b.name && b.logo && b.markImage, p.id);
    assert.equal(Object.keys(b.colors).length, Object.keys(p.colors).length, p.id + " colours");
    assert.ok(fs.existsSync(path.join(DESK, b.logo)), b.logo);
    assert.ok(fs.existsSync(path.join(DESK, b.markImage)), b.markImage);
  }
  const active = JSON.parse(fs.readFileSync(path.join(DESK, "assets/brand.json"), "utf8"));
  assert.ok([zera.id, pivot.id].includes(active.id));
});

test("normalize rejects unsafe values", () => {
  const sb = load("brand.js");
  const b = sb.DeskBrand.normalize({ name: "X", logo: "https://evil/x.png", markImage: "assets/../secret.png",
    colors: { primary: "red;background:url(x)", accent: "#abc" } });
  assert.equal(b.logo, "");
  assert.equal(b.markImage, "");
  assert.deepEqual(Object.keys(b.colors), ["accent"]);
  assert.equal(sb.DeskBrand.normalize({}), null);
});

test("apply sets text, logo, mark, CSS vars and title", () => {
  const sb = load("brand.js");
  const doc = sb.document;
  const strong = doc.createElement("strong"); strong.setAttribute("data-brand", "name"); strong.textContent = "Phaneroo SACCO";
  const foot = doc.createElement("div"); foot.setAttribute("data-brand", "name"); foot.setAttribute("data-brand-if-default", "");
  foot.textContent = "Tenant: default · anna";
  const foot2 = doc.createElement("div"); foot2.setAttribute("data-brand", "name"); foot2.setAttribute("data-brand-if-default", "");
  foot2.textContent = "Phaneroo SACCO";
  const img = doc.createElement("img"); img.setAttribute("data-brand-logo", "");
  const mark = doc.createElement("div"); mark.setAttribute("data-brand-mark", ""); mark.textContent = "P";
  [strong, foot, foot2, img, mark].forEach((e) => doc.body.appendChild(e));
  doc.title = "Clients · Phaneroo SACCO";
  sb.DeskBrand.apply(sb.DeskBrand.normalize(zera));
  assert.equal(strong.textContent, "Zera Covenant Scheme");
  assert.equal(foot.textContent, "Tenant: default · anna");
  assert.equal(foot2.textContent, "Zera Covenant Scheme");
  assert.equal(img.getAttribute("src"), "/assets/zera-logo.svg");
  assert.equal(img.getAttribute("alt"), "Zera Covenant Scheme");
  assert.equal(mark.textContent, "Z");
  assert.match(mark.style.backgroundImage, /zera-mark\.svg/);
  assert.equal(doc.documentElement.style["--teal"], zera.colors.primary);
  assert.equal(doc.documentElement.style["--navy"], zera.colors.sidebarBg);
  assert.equal(doc.title, "Clients · Zera Covenant Scheme");
  assert.equal(sb.DeskBrand.retitle("Pivot SACCO Desk", sb.DeskBrand.normalize(zera)), "Zera Covenant Scheme Desk");
});

test("load fetches brand.json without cache and caches it", async () => {
  const calls = [];
  const sb = load("brand.js", { fetch: (u, o) => { calls.push([u, o]); return Promise.resolve(response(200, pivot)); } });
  const b = await sb.DeskBrand.load();
  assert.equal(b.name, "Phaneroo SACCO");
  assert.equal(calls[0][0], "/assets/brand.json");
  assert.equal(calls[0][1].cache, "no-store");
  assert.ok(sb.sessionStorage.getItem("desk_brand"));
});

test("every Desk page loads brand.js after api.js and has no hard-coded sidebar brand without a hook", () => {
  const pages = fs.readdirSync(DESK).filter((f) => f.endsWith(".html") && f !== "index.html");
  for (const f of pages) {
    const html = fs.readFileSync(path.join(DESK, f), "utf8");
    const api = html.indexOf('src="assets/api.js"');
    const brand = html.indexOf('src="assets/brand.js"');
    assert.ok(api > 0 && brand > api, f + ": brand.js after api.js");
    assert.doesNotMatch(html, /<strong>Phaneroo SACCO<\/strong>/, f);
    assert.doesNotMatch(html, /<script>(?!<)/, f + ": inline script");
    assert.doesNotMatch(html, /\son[a-z]+="/i, f + ": inline handler");
  }
});
