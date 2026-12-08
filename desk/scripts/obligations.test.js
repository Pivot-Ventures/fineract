"use strict";
/* node --test desk/scripts/obligations.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const ob = require("../assets/obligations.js");
const PAGES = ["obligations", "contributions", "share-register", "finance-dashboard", "scheme-settings"];

test("CSV cells are quoted and cannot start a spreadsheet formula", function () {
  assert.equal(ob.csvCell('Nakato, "Grace"'), '"Nakato, ""Grace"""');
  assert.equal(ob.csvCell("line\nbreak"), '"line\nbreak"');
  assert.equal(ob.csvCell("=HYPERLINK(\"x\")"), "\"'=HYPERLINK(\"\"x\"\")\"");
  assert.equal(ob.csvCell("@SUM(A1)"), "'@SUM(A1)");
  assert.equal(ob.csvCell("-cmd"), "'-cmd");
  assert.equal(ob.csvCell(-5000), "-5000");
  assert.equal(ob.csvCell(null), "");
  assert.equal(ob.toCSV(["a", "b"], [[1, "x"]]), "a,b\r\n1,x\r\n");
});

test("obligation rows for CSV", function () {
  const rows = ob.csvRows([{ memberNo: "001", name: "Grace", memberType: "individual", joinedOn: "2025-12-20", status: "overdue",
    joiningFee: { status: "outstanding", outstanding: 50000 },
    subscription: { status: "overdue", outstanding: 20000, arrears: 20000, dueDate: "2026-10-01", graceEndsOn: "2026-10-31", renewalDate: "2027-10-01" },
    shares: { held: 0, required: 1 } }]);
  assert.deepEqual(rows[0], ["001", "Grace", "individual", "2025-12-20", "Outstanding", 50000, "Overdue", "2026-10-01",
    "2026-10-31", "2027-10-01", 40000, 0, 1, "overdue"]);
  assert.deepEqual(ob.subLabel("weird"), ["weird", "gray"]);
  assert.deepEqual(ob.joinLabel("not_raised"), ["Not raised", "amber"]);
  assert.equal(ob.query({ status: "all", q: "", month: "2026-11", x: null }), "?status=all&month=2026-11");
  assert.equal(ob.query({}), "");
});

test("Scheme pages: shell, nav key, own script, no inline script, no innerHTML", function () {
  for (const p of PAGES) {
    const html = fs.readFileSync(path.join(__dirname, "..", p + ".html"), "utf8");
    assert.match(html, new RegExp('<body data-page="' + p + '">'));
    assert.match(html, new RegExp('<script src="assets/' + p + '.js"></script>'));
    assert.match(html, /<script src="assets\/api.js"><\/script>\s*<script src="assets\/brand.js"><\/script>\s*<script src="assets\/app.js"><\/script>/);
    assert.doesNotMatch(html, /<script>(?!<)|<script(?![^>]*src=)[^>]*>/, p + " has an inline script");
    assert.doesNotMatch(html, /\son[a-z]+="/, p + " has an inline event handler");
    const js = fs.readFileSync(path.join(__dirname, "..", "assets", p + ".js"), "utf8");
    assert.doesNotMatch(js, /innerHTML|insertAdjacentHTML|document\.write|eval\(/, p + ".js builds markup from strings");
    assert.match(js, /X-Staff-Authorization/);
    assert.doesNotMatch(js, /sessionStorage|localStorage/);
  }
});
