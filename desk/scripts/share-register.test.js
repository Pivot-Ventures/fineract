"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const sr = require("../assets/share-register.js");

const holders = [
  { clientId: 1, name: "Grace Nakato", kind: "ordinary", flag: "ok", shares: 2, value: 100000, paidUp: 100000, limit: 100,
    percentOfLimit: 2, accounts: [{ id: 31, accountNo: "000000031" }] },
  { clientId: 3, name: "Fiona", kind: "founder", flag: "near_limit", shares: 95, value: 4750000, paidUp: 4750000, limit: 100,
    percentOfLimit: 95, accounts: [{ id: 32, accountNo: "000000032" }] },
  { clientId: 4, name: "Okello", kind: "ordinary", flag: "over_limit", shares: 120, value: 6e6, paidUp: 6e6, limit: 100,
    percentOfLimit: 120, accounts: [{ id: 33, accountNo: "000000033" }] }
];

test("filter by flag, class and search", function () {
  assert.deepEqual(sr.filterHolders(holders, "all", "all", "").map(h => h.clientId), [1, 3, 4]);
  assert.deepEqual(sr.filterHolders(holders, "attention", "all", "").map(h => h.clientId), [3, 4]);
  assert.deepEqual(sr.filterHolders(holders, "over_limit", "all", "").map(h => h.clientId), [4]);
  assert.deepEqual(sr.filterHolders(holders, "all", "founder", "").map(h => h.clientId), [3]);
  assert.deepEqual(sr.filterHolders(holders, "all", "all", "GRACE").map(h => h.clientId), [1]);
  assert.deepEqual(sr.filterHolders(holders, "all", "all", "032").map(h => h.clientId), [3]);
});

test("register CSV", function () {
  const rows = sr.csvRows([holders[1]]);
  assert.deepEqual(rows[0], [3, "Fiona", "founder", "000000032", 95, 4750000, 4750000, undefined, undefined, 100, 95, "Near limit"]);
  assert.deepEqual(sr.flagLabel("x"), ["x", "gray"]);
});
