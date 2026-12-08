"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const co = require("../assets/contributions.js");

test("row status and compliance rate", function () {
  assert.deepEqual(co.rowStatus({ held: false, met: true }), ["Not held to minimum", "gray"]);
  assert.deepEqual(co.rowStatus({ held: true, met: false }), ["Below minimum", "red"]);
  assert.deepEqual(co.rowStatus({ held: true, met: true }), ["Met", "green"]);
  assert.equal(co.complianceRate({ held: 3, met: 2 }), 66.7);
  assert.equal(co.complianceRate({ held: 0, met: 0 }), null);
});

test("CSV rows carry the month and missed months", function () {
  const rows = co.csvRows({ month: "2026-11", items: [{ memberNo: "002", name: "James", memberType: "individual", deposited: 0,
    minimum: 20000, held: true, met: false, lastDepositOn: null, inactive: false, missedMonths: ["2026-10", "2026-11"],
    commencedOn: "2026-10-01", eligibleOn: "2027-10-01" }] });
  assert.deepEqual(rows[0], ["002", "James", "individual", "2026-11", 0, 20000, "Below minimum", null, "no", "2026-10 2026-11",
    "2026-10-01", "2027-10-01"]);
  assert.match(co.toCSV(["a"], [[rows[0][9]]]), /2026-10 2026-11/);
});
