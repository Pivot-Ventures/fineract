"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const h = require("../assets/applications.js");
const src = fs.readFileSync(path.join(__dirname, "../assets/applications.js"), "utf8");
const statusSrc = fs.readFileSync(path.join(__dirname, "../assets/member-status.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../applications.html"), "utf8");

test("status chips cover every application state", function () {
  ["applied", "otp_verified", "submitted", "verified", "info_requested", "active", "rejected", "suspended"].forEach(function (s) {
    assert.notEqual(h.statusChip(s).label, s, s);
  });
  assert.deepEqual(h.statusChip("weird"), { label: "weird", color: "gray" });
  assert.equal(h.statusChip("active").color, "green");
});

test("fullName skips empty parts", function () {
  assert.equal(h.fullName({ firstName: "Ada", middleName: "", lastName: "Okello" }), "Ada Okello");
  assert.equal(h.fullName(null), "");
});

test("queueQuery encodes filters and clips the search", function () {
  assert.equal(h.queueQuery({}), "?status=queue&limit=50&offset=0");
  const q = h.queueQuery({ status: "all", q: " a&b ", limit: 20, offset: 40 });
  assert.equal(q, "?status=all&q=a%26b&limit=20&offset=40");
  assert.ok(h.queueQuery({ q: "x".repeat(200) }).length < 120);
});

test("allowedActions follows the application state", function () {
  assert.deepEqual(h.allowedActions({ status: "submitted" }), { verify: true, approve: true, requestInfo: true, reject: true });
  assert.deepEqual(h.allowedActions({ status: "verified" }), { verify: false, approve: true, requestInfo: true, reject: true });
  assert.deepEqual(h.allowedActions({ status: "info_requested" }), { verify: false, approve: false, requestInfo: false, reject: true });
  assert.deepEqual(h.allowedActions({ status: "active" }), { verify: false, approve: false, requestInfo: false, reject: false });
  assert.deepEqual(h.allowedActions({ status: "rejected" }), { verify: false, approve: false, requestInfo: false, reject: false });
});

test("founder confirmation is needed only for unconfirmed founders", function () {
  assert.equal(h.needsFounderConfirmation({ category: "founder", founderConfirmed: false }), true);
  assert.equal(h.needsFounderConfirmation({ category: "founder", founderConfirmed: true }), false);
  assert.equal(h.needsFounderConfirmation({ category: "ordinary" }), false);
});

test("check, duplicate and flag lines read well", function () {
  assert.deepEqual(h.checkLines([{ ok: true, message: "Age 18+" }, { ok: false, message: "ID expired" }]),
    [{ ok: true, text: "✓ Age 18+" }, { ok: false, text: "✗ ID expired" }]);
  assert.deepEqual(h.duplicateLines([
    { kind: "id", source: "core", clientId: 12, name: "A B" },
    { kind: "phone", source: "application", applicationId: "app_1" }
  ]), ["Same ID number as client #12 (A B)", "Same phone number as application app_1"]);
  assert.equal(h.flags({ duplicates: 1, failedChecks: 2, category: "founder", founderConfirmed: false }),
    "possible duplicate, 2 checks failed, founder to confirm");
  assert.equal(h.flags({ duplicates: 0, failedChecks: 1 }), "1 check failed");
});

test("personalRows lists the applicant details", function () {
  const rows = h.personalRows({
    firstName: "Ada", lastName: "Okello", phone: "+256700000001",
    residentialAddress: { street: "Plot 1", district: "Kampala", country: "UG" },
    identification: { type: "NATIONAL_ID", number: "CM123", country: "UG" }, nextOfKin: {}, phaneroo: {}
  });
  const map = Object.fromEntries(rows);
  assert.equal(map.Name, "Ada Okello");
  assert.equal(map.Address, "Plot 1, Kampala, UG");
  assert.equal(map.ID, "NATIONAL ID · CM123 · UG");
  assert.deepEqual(h.personalRows(null), []);
});

test("pages never use innerHTML or put data in URLs", function () {
  [src, statusSrc].forEach(function (s) {
    assert.doesNotMatch(s, /innerHTML|insertAdjacentHTML|document\.write/);
    assert.match(s, /X-Staff-Authorization/);
    assert.doesNotMatch(s, /localStorage|sessionStorage/);
  });
  assert.doesNotMatch(html, /<script>(?!<\/script>)|on(click|load)=/i);
});

test("every element id the script uses exists in applications.html", function () {
  const ids = Array.from(src.matchAll(/el\("([a-z0-9-]+)"\)/g)).map(function (m) { return m[1]; });
  assert.ok(ids.length > 15);
  ids.forEach(function (id) { assert.match(html, new RegExp('id="' + id + '"'), id); });
});
