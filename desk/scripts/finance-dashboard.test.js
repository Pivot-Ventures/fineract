"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fd = require("../assets/finance-dashboard.js");

test("period presets", function () {
  assert.deepEqual(fd.presets("2026-12-08"), { month: { from: "2026-12-01", to: "2026-12-08" },
    year: { from: "2026-01-01", to: "2026-12-08" }, last12: { from: "2026-01-01", to: "2026-12-08" } });
  assert.equal(fd.presets("2026-03-31").last12.from, "2025-04-01");
  assert.equal(fd.presets("2024-02-29").month.from, "2024-02-01");
});

test("chart geometry covers negatives, zero line and one point per month", function () {
  const g = fd.chartGeometry(["2026-01", "2026-02", "2026-03"],
    [{ key: "a", values: [100000, 250000, -40000] }, { key: "b", values: [0, 0, 0] }], 600, 260);
  assert.ok(g.lo <= -40000 && g.hi >= 250000);
  assert.ok(g.ticks.some(t => t.value === 0));
  assert.equal(g.lines.length, 2);
  assert.equal(g.lines[0].points.split(" ").length, 3);
  assert.equal(g.xs[0], 70);
  assert.equal(g.xs[2], 590);
  const ys = g.lines[0].points.split(" ").map(p => +p.split(",")[1]);
  assert.ok(ys[1] < ys[0] && ys[2] > g.zeroY, "higher values are drawn higher; negatives below zero");
  const flat = fd.chartGeometry(["2026-01"], [{ key: "a", values: [0] }], 600, 260);
  assert.equal(flat.lines[0].points.split(" ").length, 1);
  assert.ok(Number.isFinite(flat.hi) && flat.hi > flat.lo);
});

test("money abbreviations and nice steps", function () {
  assert.equal(fd.shortMoney(1500000), "1.5M");
  assert.equal(fd.shortMoney(-20000), "-20k");
  assert.equal(fd.shortMoney(999), "999");
  assert.equal(fd.niceStep(1000, 4), 500);
  assert.equal(fd.niceStep(70000, 4), 20000);
});

test("CSV includes totals and interest", function () {
  const rows = fd.csvRows({ categories: [{ label: "Joining fees", glCodes: ["4110"], credits: 50000, debits: 0, net: 50000, gateway: 50000,
    channels: { mtn: 50000 }, unexplained: 0 }], totals: { credits: 50000, debits: 0, net: 50000 }, interestExpense: 400 });
  assert.deepEqual(rows[0], ["Joining fees", "4110", 50000, 0, 50000, 50000, 50000, 0, 0, 0, 0]);
  assert.equal(rows[1][0], "Total");
  assert.equal(rows[2][3], 400);
});
