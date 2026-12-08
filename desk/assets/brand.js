/* Desk white-label branding.
 * The active brand is assets/brand.json (copy a preset from assets/brands/*.json over it). This script
 * runs early on every page: it applies the brand cached in sessionStorage at once (no flash on page
 * changes), then fetches brand.json and applies it again. It only sets text, image sources and CSS
 * custom properties, and validates every value (colours, asset paths) first.
 *   data-brand="name|short|deskTitle|tagline|poweredBy"  -> element text
 *   data-brand-if-default                               -> only replaced while it still shows a brand name
 *   img[data-brand-logo]                                -> src + alt
 *   [data-brand-mark]                                   -> letter mark + tile image
 *   <title>Page · Brand</title>                         -> the part after the last "·"
 */
(function (global) {
  "use strict";

  var CACHE_KEY = "desk_brand";
  var URL_PATH = "/assets/brand.json";
  var KNOWN_NAMES = ["Phaneroo SACCO", "Pivot SACCO", "Pivot SACCO Desk", "Zera Covenant Scheme"];
  var TEXT_KEYS = { name: "name", short: "shortName", shortName: "shortName", deskTitle: "deskTitle", tagline: "tagline", poweredBy: "poweredBy" };
  var COLOR_VARS = {
    primary: ["--teal"], primaryDark: ["--teal-deep"], primarySoft: ["--teal-soft"],
    accent: ["--amber"], accentHover: ["--amber-hover"], accentSoft: ["--amber-soft"],
    sidebarBg: ["--navy", "--brand-sidebar-bg"], sidebarBgMid: ["--navy-mid"], sidebarText: ["--brand-sidebar-text"]
  };
  var current = null;

  function clipText(v, max) {
    return typeof v === "string" ? v.replace(/[\u0000-\u001f\u007f]/g, "").trim().slice(0, max) : "";
  }
  function assetPath(v) {
    var t = clipText(v, 200);
    if (!/^\/?assets\/[A-Za-z0-9_\-./]+\.(svg|png|jpe?g|webp)$/.test(t) || t.indexOf("..") >= 0) return "";
    return t.charAt(0) === "/" ? t : "/" + t;
  }
  function color(v) {
    return typeof v === "string" && /^#[0-9a-fA-F]{3,8}$/.test(v) ? v : "";
  }

  /* Untrusted JSON -> a clean brand object (or null). */
  function normalize(raw) {
    if (!raw || typeof raw !== "object") return null;
    var name = clipText(raw.name, 80);
    if (!name) return null;
    var b = {
      id: clipText(raw.id, 40),
      name: name,
      shortName: clipText(raw.shortName, 40) || name,
      deskTitle: clipText(raw.deskTitle, 120) || name,
      tagline: clipText(raw.tagline, 80),
      poweredBy: clipText(raw.poweredBy, 120),
      currency: clipText(raw.currency, 8) || "UGX",
      logo: assetPath(raw.logo),
      markImage: assetPath(raw.markImage),
      mark: clipText(raw.mark, 3),
      colors: {}
    };
    var c = raw.colors || {};
    Object.keys(COLOR_VARS).forEach(function (k) { if (color(c[k])) b.colors[k] = c[k]; });
    return b;
  }

  function retitle(title, brand) {
    var t = String(title || "");
    var i = t.lastIndexOf("·");
    if (i >= 0) return t.slice(0, i + 1) + " " + brand.name;
    return KNOWN_NAMES.indexOf(t.trim()) >= 0 || !t.trim() ? brand.name + " Desk" : t;
  }

  function apply(brand, doc) {
    doc = doc || global.document;
    if (!brand || !doc) return;
    current = brand;
    var root = doc.documentElement;
    if (root && root.style && root.style.setProperty) {
      Object.keys(brand.colors).forEach(function (k) {
        COLOR_VARS[k].forEach(function (v) { root.style.setProperty(v, brand.colors[k]); });
      });
    }
    doc.querySelectorAll("[data-brand]").forEach(function (el) {
      var key = TEXT_KEYS[el.getAttribute("data-brand")];
      var value = key ? brand[key] : "";
      if (!value) return;
      if (el.hasAttribute("data-brand-if-default")) {
        var now = String(el.textContent || "").trim();
        if (now && KNOWN_NAMES.indexOf(now) < 0 && now !== brand.name && now !== brand.shortName) return;
      }
      el.textContent = value;
    });
    doc.querySelectorAll("img[data-brand-logo]").forEach(function (img) {
      if (brand.logo) img.setAttribute("src", brand.logo);
      img.setAttribute("alt", brand.name);
    });
    doc.querySelectorAll("[data-brand-mark]").forEach(function (el) {
      el.textContent = brand.mark || brand.shortName.charAt(0);
      if (el.style) {
        el.style.backgroundImage = brand.markImage ? 'url("' + brand.markImage + '")' : "none";
        if (brand.markImage) { el.style.backgroundSize = "contain"; el.style.backgroundColor = "#fff"; }
      }
    });
    doc.title = retitle(doc.title, brand);
    if (root && root.setAttribute) root.setAttribute("data-brand-id", brand.id || "");
  }

  function cached() {
    try { return normalize(JSON.parse(global.sessionStorage.getItem(CACHE_KEY) || "null")); } catch (e) { return null; }
  }

  function load() {
    if (typeof global.fetch !== "function") return Promise.resolve(null);
    return global.fetch(URL_PATH, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (res) { return res && res.ok ? res.json() : null; })
      .then(function (raw) {
        var b = normalize(raw);
        if (!b) return null;
        try { global.sessionStorage.setItem(CACHE_KEY, JSON.stringify(b)); } catch (e) { /* storage unavailable */ }
        var doc = global.document;
        if (doc && doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", function () { apply(b); });
        else apply(b);
        return b;
      })
      .catch(function () { return null; });
  }

  function start() {
    var b = cached();
    var doc = global.document;
    if (b && doc) {
      if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", function () { apply(b); });
      else apply(b);
    }
    return load();
  }

  global.DeskBrand = {
    normalize: normalize, apply: apply, retitle: retitle, load: load,
    current: function () { return current; }
  };
  if (!global.__deskBrandNoAutostart) start();
})(window);
