"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const SRC = path.join(__dirname, "../assets/reconciliation.js");
const HTML = path.join(__dirname, "../reconciliation.html");
const H = require(SRC);
const src = fs.readFileSync(SRC, "utf8");
const html = fs.readFileSync(HTML, "utf8");

test("loads in node without a DOM and exports the helpers", function () {
  ["fmtUGX", "query", "bucketChip", "validatePeriod", "detectFormat", "canApprove", "editableMapping", "parseMapping",
    "proposalItem", "kpiMeta", "targetTypeFor"].forEach(function (k) { assert.equal(typeof H[k], "function", k); });
  assert.equal(H.GATEWAY, "/mobile/api/v1/admin/recon");
});

test("money formatting is whole UGX with thousands separators", function () {
  assert.equal(H.fmtUGX(1250000), "UGX 1,250,000");
  assert.equal(H.fmtUGX(0), "UGX 0");
  assert.equal(H.fmtUGX(-5000), "UGX -5,000");
  assert.equal(H.fmtUGX(null), "—");
  assert.equal(H.fmtUGX("x"), "—");
});

test("query strings skip empty values and encode the rest", function () {
  assert.equal(H.query({ from: "2026-12-01", to: "2026-12-02", bucket: "", channel: null, q: "ZCS-AB 12&x" }),
    "?from=2026-12-01&to=2026-12-02&q=ZCS-AB%2012%26x");
  assert.equal(H.query({}), "");
});

test("period validation", function () {
  assert.equal(H.validatePeriod("2026-12-01", "2026-12-05"), "");
  assert.match(H.validatePeriod("2026-12-05", "2026-12-01"), /after/);
  assert.match(H.validatePeriod("2026-02-30", "2026-03-01"), /valid/);
  assert.match(H.validatePeriod("", "2026-03-01"), /valid/);
});

test("format detection from name and content", function () {
  assert.equal(H.detectFormat("stmt.xml", ""), "camt053");
  assert.equal(H.detectFormat("x.txt", '<?xml version="1.0"?>\n<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02">'), "camt053");
  assert.equal(H.detectFormat("x.txt", ":20:STMT\n:25:123\n:61:261201C100,00NTRFNONREF"), "mt940");
  assert.equal(H.detectFormat("b.sta", ""), "mt940");
  assert.equal(H.detectFormat("momo.csv", "Id,Date,Amount\n1,2026-12-01,5"), "csv");
});

test("approval buttons: never for the maker, and reversals need REVERSE_JOURNALENTRY", function () {
  const p = { id: 1, status: "proposed", maker: "alice", action: "allocate" };
  assert.equal(H.canApprove(p, "alice", ["CREATE_JOURNALENTRY_CHECKER"]), false);
  assert.equal(H.canApprove(p, "bob", ["CREATE_JOURNALENTRY_CHECKER"]), true);
  assert.equal(H.canApprove(p, "bob", ["CREATE_JOURNALENTRY"]), false);
  assert.equal(H.canApprove(p, "bob", ["ALL_FUNCTIONS"]), true);
  const rev = Object.assign({}, p, { action: "reverse_posting" });
  assert.equal(H.canApprove(rev, "bob", ["CREATE_JOURNALENTRY_CHECKER"]), false);
  assert.equal(H.canApprove(rev, "bob", ["REVERSE_JOURNALENTRY"]), true);
  assert.equal(H.canApprove(Object.assign({}, p, { status: "executed" }), "bob", ["ALL_FUNCTIONS"]), false);
  assert.equal(H.canApprove(p, "", ["ALL_FUNCTIONS"]), false);
});

test("mapping editor round trip and validation", function () {
  const prof = { name: "mtn_momo_merchant", label: "MTN", builtIn: true, provider: "mtn", channel: "mtn", currency: "UGX",
    columns: { date: ["Date"], amount: ["Amount"] }, directionMap: { refund: "debit" } };
  const m = H.editableMapping(prof);
  assert.deepEqual(Object.keys(m).sort(), ["channel", "columns", "currency", "directionMap", "provider"]);
  assert.deepEqual(H.parseMapping(JSON.stringify(m)).mapping, m);
  assert.match(H.parseMapping("{").error, /JSON/);
  assert.match(H.parseMapping('{"channel":"x","columns":{}}').error, /channel/);
  assert.match(H.parseMapping('{"channel":"bank","columns":{"amount":"A"}}').error, /date/);
  assert.match(H.parseMapping('{"channel":"bank","columns":{"date":"D"}}').error, /amount/);
  assert.equal(H.parseMapping('{"channel":"bank","columns":{"date":"D","credit":"C"}}').error, undefined);
});

test("labels and summaries", function () {
  assert.deepEqual(H.bucketChip("disputed"), { label: "Disputed", cls: "chip red" });
  assert.equal(H.bucketChip("weird").cls, "chip gray");
  assert.equal(H.kpiMeta({ count: 1, credit: 50000, debit: 0 }), "1 line · UGX 50,000 in");
  assert.equal(H.kpiMeta({ count: 3, credit: 10, debit: 5 }), "3 lines · UGX 10 in · UGX 5 out");
  assert.equal(H.targetTypeFor("share_purchase"), "share");
  assert.equal(H.targetTypeFor("joining_fee"), "charge");
  assert.equal(H.proposalItem({ line: { id: 4, channel: "bank", providerRef: "FT1" } }), "Line #4 · bank · FT1");
  assert.equal(H.proposalItem({ intent: { id: "pi_1", reference: "ZCS-AAAAAA", channel: "mtn" } }), "Payment ZCS-AAAAAA · mtn");
  assert.equal(H.proposalAmount({ payload: { amount: 7 } }), 7);
});

test("page follows Desk conventions: no inline script, no innerHTML with data, staff header to the gateway", function () {
  assert.doesNotMatch(html, /<script>(?!\s*<\/script>)/);
  assert.doesNotMatch(html, /\son[a-z]+="/i);
  assert.match(html, /data-page="reconciliation"/);
  assert.match(html, /<script src="assets\/reconciliation.js"><\/script>/);
  assert.doesNotMatch(src, /innerHTML/);
  assert.doesNotMatch(src, /insertAdjacentHTML|document\.write/);
  assert.match(src, /X-Staff-Authorization/);
  assert.doesNotMatch(src, /sessionStorage|localStorage/);
});
