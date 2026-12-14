"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./lib/sandbox");

function page() { return load(["api.js", "scheme-ui.js", "announcements.js"]); }

test("Kampala datetime-local converts to UTC ISO and back", () => {
  const ui = page().SchemeUI;
  assert.equal(ui.kampalaLocalToIso("2026-12-08T13:30"), "2026-12-08T10:30:00Z");
  assert.equal(ui.kampalaLocalToIso("2027-01-01T01:00"), "2026-12-31T22:00:00Z");
  assert.equal(ui.kampalaLocalToIso(""), null);
  assert.equal(ui.kampalaLocalToIso("13:30 8/12/2026"), null);
  assert.equal(ui.isoToKampalaLocal("2026-12-08T10:30:00Z"), "2026-12-08T13:30");
  assert.equal(ui.isoToKampalaLocal(null), "");
});

test("blocks render as text nodes only, lists grouped, unsafe links dropped", () => {
  const sb = page();
  const nodes = sb.AnnouncementsPage.renderBlocks([
    { type: "h", spans: [{ text: "AGM <b>2026</b>" }] },
    { type: "p", spans: [{ text: "Hello " }, { text: "members", bold: true }, { text: " click", href: "javascript:alert(1)" }, { text: " here", href: "https://zera.ug" }] },
    { type: "li", spans: [{ text: "one" }] },
    { type: "li", spans: [{ text: "two", italic: true }] },
    { type: "quote", spans: [{ text: "<img src=x onerror=alert(1)>" }] }
  ]);
  assert.deepEqual([...nodes].map((n) => n.tagName), ["H4", "P", "UL", "BLOCKQUOTE"]);
  assert.equal(nodes[0].textContent, "AGM <b>2026</b>");
  assert.equal(nodes[2].children.length, 2);
  const p = nodes[1];
  assert.equal(p.children.filter((c) => c.tagName === "A").length, 1);
  assert.equal(p.children.find((c) => c.tagName === "A").getAttribute("href"), "https://zera.ug");
  assert.equal(p.children.find((c) => c.tagName === "A").getAttribute("rel"), "noopener noreferrer");
  assert.equal(nodes[3].textContent, "<img src=x onerror=alert(1)>");
  assert.equal(sb.AnnouncementsPage.safeHref("JAVASCRIPT:x"), "");
  assert.equal(sb.AnnouncementsPage.safeHref("mailto:a@b.c"), "mailto:a@b.c");
});

test("list query encodes filters and paging", () => {
  const sb = page();
  assert.equal(sb.AnnouncementsPage.listQuery({ status: "published", category: "", q: "AGM & co" }, 25, 25),
    "/v1/admin/content?status=published&q=AGM%20%26%20co&limit=25&offset=25");
});
