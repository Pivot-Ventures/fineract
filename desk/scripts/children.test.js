"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "../assets/children.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../children.html"), "utf8");

function load(fetchImpl) {
  const sandbox = {
    fetch: fetchImpl || (() => Promise.reject(new Error("no fetch"))),
    FineractAPI: { getSession: () => ({ base64EncodedAuthenticationKey: "dGVsbGVyOnB3" }) }
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);
  return sandbox;
}

test("CSP: no inline scripts or handlers, no innerHTML, page wired to its nav key", () => {
  assert.doesNotMatch(src, /innerHTML|insertAdjacentHTML|document\.write|eval\(/);
  assert.doesNotMatch(html, /<script(?![^>]*src=)[^>]*>|\son[a-z]+=/i);
  assert.match(html, /data-page="children"/);
  assert.match(html, /<script src="assets\/children\.js"><\/script>/);
});

test("every element id the script looks up exists in the page", () => {
  const ids = new Set([...src.matchAll(/\$\("([a-z0-9-]+)"\)/g)].map((m) => m[1]));
  ids.add("ch-queue");
  for (const id of ids) assert.match(html, new RegExp(`id="${id}"`), id);
});

test("list queries", () => {
  const C = load().Children;
  assert.equal(C.listQuery({ status: "submitted" }), "?status=submitted");
  assert.equal(C.listQuery({ status: "", q: "Joy N", guardianClientId: "", transitionsWithinDays: 90 }),
    "?q=Joy%20N&transitionsWithinDays=90");
  assert.equal(C.listQuery({}), "");
});

test("guardian and transition summaries", () => {
  const C = load().Children;
  assert.equal(C.guardianSummary([{ clientId: 1, relationship: "parent", status: "active" },
    { clientId: 2, relationship: "guardian", status: "pending" }, { clientId: 3, relationship: "parent", status: "ended" }]),
  "#1 (parent), #2 (guardian, unverified)");
  assert.equal(C.guardianSummary([]), "—");
  assert.equal(C.transitionText({ daysLeft: 1, adultOn: "2027-01-01" }), "Turns 18 in 1 day (2027-01-01)");
  assert.equal(C.transitionText({ daysLeft: 0, adultOn: "2026-12-08" }), "Turned 18 on 2026-12-08");
  assert.deepEqual(Array.from(C.statusChip("transition_due")), ["Turned 18 — handover due", "amber"]);
  assert.equal(C.flagLabel("missing_guardianship_proof"), "No proof of guardianship");
});

test("child registration body and validation", () => {
  const C = load().Children;
  const doc = (kind) => ({ kind: kind, fileName: "x.pdf", contentType: "application/pdf", dataBase64: "JVBERg==" });
  let b = C.childBody({ guardian: " 12 ", relationship: "parent", firstName: " Joy ", middleName: " ", lastName: "Nakato",
    dateOfBirth: "2018-04-02", documents: [doc("birth_certificate")] });
  assert.equal(b.guardianClientId, 12);
  assert.equal(b.firstName, "Joy");
  assert.equal("middleName" in b, false);
  assert.equal(C.validateChild(b), null);
  b = C.childBody({ guardian: "12", relationship: "guardian", firstName: "Joy", lastName: "N", dateOfBirth: "2018-04-02",
    documents: [doc("birth_certificate")] });
  assert.match(C.validateChild(b), /guardianship/);
  assert.match(C.validateChild(C.childBody({ guardian: "", firstName: "a", lastName: "b" })), /client number/);
  assert.match(C.validateChild(C.childBody({ guardian: "3", firstName: "a", lastName: "b", dateOfBirth: "" })), /date of birth/);
  assert.match(C.validateChild(C.childBody({ guardian: "3", firstName: "a", lastName: "b", dateOfBirth: "2019-01-01" })), /birth certificate/);
});

test("gateway calls use the staff header", async () => {
  const calls = [];
  const C = load((url, opts) => {
    calls.push({ url, opts });
    return Promise.resolve({ ok: opts.method === "GET", status: opts.method === "GET" ? 200 : 403,
      json: () => Promise.resolve(opts.method === "GET" ? { requests: [] } : { message: "Your role cannot do this." }) });
  }).Children;
  assert.equal((await C.call("GET", "/requests?status=pending_staff")).requests.length, 0);
  assert.equal(calls[0].url, "/mobile/api/v1/admin/children/requests?status=pending_staff");
  assert.equal(calls[0].opts.headers["X-Staff-Authorization"], "Basic dGVsbGVyOnB3");
  await assert.rejects(C.call("POST", "/5/verify", {}), /Your role cannot do this/);
});
