"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { load } = require("./lib/sandbox");

function page() { return load(["api.js", "scheme-ui.js", "audit-trail.js"]); }

test("Fineract audit query: paging, JSON, filters and date format only when dates are set", () => {
  const a = page().AuditTrailPage;
  assert.equal(a.coreQuery({}, 0, 50), "/audits?paged=true&includeJson=true&orderBy=id&sortOrder=DESC&offset=0&limit=50");
  const q = a.coreQuery({ from: "2026-12-01", to: "2026-12-08", actionName: "CREATE", entityName: "CLIENT", makerId: "3", status: "1", clientId: "9" }, 50, 50);
  assert.match(q, /actionName=CREATE&entityName=CLIENT&makerId=3&status=1&clientId=9/);
  assert.match(q, /makerDateTimeFrom=2026-12-01&makerDateTimeTo=2026-12-08&dateFormat=yyyy-MM-dd&locale=en$/);
});

test("gateway audit query", () => {
  const a = page().AuditTrailPage;
  assert.equal(a.gatewayQuery({ from: "2026-12-01", actor: "staff:anna", action: "", clientId: "", q: "x y" }, 0, 100),
    "/v1/admin/audit?from=2026-12-01&actor=staff%3Aanna&q=x%20y&limit=100&offset=0");
});

test("time and JSON formatting, export rows", () => {
  const a = page().AuditTrailPage;
  assert.equal(a.fineractTime([2026, 12, 8, 9, 5, 7]), "2026-12-08 09:05:07");
  assert.equal(a.fineractTime("2026-12-08T09:05:07.123+03:00"), "2026-12-08 09:05:07");
  assert.equal(a.prettyJson('{"a":1}'), '{\n  "a": 1\n}');
  assert.equal(a.prettyJson("not json"), "not json");
  const row = a.coreRow({ id: 5, madeOnDate: [2026, 1, 2], maker: "mifos", actionName: "CREATE", entityName: "CLIENT", resourceId: 9,
    officeName: "HQ", clientName: "Grace", processingResult: "processed", commandAsJson: "{}" });
  assert.equal(row.length, a.CORE_COLUMNS.length);
  assert.equal(row[6], "HQ · Grace");
  const g = a.gatewayRow({ id: 1, ts: "2026-12-08T10:00:00Z", actor: "member", action: "pin_failed", clientId: 2, detail: { failures: 1 }, ip: "1.2.3.4" });
  assert.equal(g.length, a.GW_COLUMNS.length);
  assert.equal(g[5], '{"failures":1}');
});
