"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./lib/sandbox");

function page() { return load(["api.js", "scheme-ui.js", "support.js"]); }
const NOW = Date.parse("2026-12-08T10:00:00Z");

test("SLA badge: overdue, due soon, responded, done", () => {
  const s = page().SupportPage;
  assert.equal(s.slaState({ status: "open", slaDueAt: "2026-12-08T09:00:00Z" }, NOW).tone, "red");
  assert.equal(s.slaState({ status: "open", overdue: true, slaDueAt: "2026-12-09T09:00:00Z" }, NOW).label, "Overdue");
  const soon = s.slaState({ status: "open", slaDueAt: "2026-12-08T12:00:00Z" }, NOW);
  assert.equal(soon.tone, "amber");
  assert.equal(soon.label, "Due in 2 h");
  assert.equal(s.slaState({ status: "open", slaDueAt: "2026-12-08T10:20:00Z" }, NOW).label, "Due in 20 min");
  assert.equal(s.slaState({ status: "open", slaDueAt: "2026-12-10T10:00:00Z" }, NOW).tone, "gray");
  assert.equal(s.slaState({ status: "in_progress", firstResponseAt: "2026-12-08T08:00:00Z", slaDueAt: "2026-12-08T09:00:00Z" }, NOW).tone, "green");
  assert.equal(s.slaState({ status: "resolved", slaDueAt: "2026-12-01T09:00:00Z" }, NOW).label, "Done");
});

test("list query maps 'assigned to me' and 'unassigned'", () => {
  const s = page().SupportPage;
  assert.equal(s.listQuery({ status: "open", assignee: "__me", q: "", overdue: true }, "anna", 0, 25),
    "/v1/admin/support/enquiries?status=open&assignee=anna&overdue=true&limit=25&offset=0");
  assert.equal(s.listQuery({ status: "", assignee: "__none", q: "ENQ-1", overdue: false }, "anna", 25, 25),
    "/v1/admin/support/enquiries?assignee=-&q=ENQ-1&limit=25&offset=25");
});

test("export rows line up with the columns and the CSV guard applies", () => {
  const sb = page();
  const rows = sb.SupportPage.exportRows([{ ref: "ENQ-000001", memberNo: "001", memberName: "=HYPERLINK(1)", subject: "Hi", status: "open", overdue: true }]);
  assert.equal(rows[0].length, sb.SupportPage.EXPORT_COLUMNS.length);
  const csv = sb.FineractAPI.toCsv(sb.SupportPage.EXPORT_COLUMNS, rows);
  assert.match(csv, /'=HYPERLINK\(1\)/);
});
