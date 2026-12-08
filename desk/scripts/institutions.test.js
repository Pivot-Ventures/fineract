"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "../assets/institutions.js"), "utf8");
const html = fs.readFileSync(path.join(__dirname, "../institutions.html"), "utf8");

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
  assert.doesNotMatch(html, /<script>(?!<\/script>)|<script(?![^>]*src=)[^>]*>|\son[a-z]+=/i);
  assert.match(html, /data-page="institutions"/);
  assert.match(html, /<script src="assets\/institutions\.js"><\/script>/);
});

test("every element id the script looks up exists in the page", () => {
  const ids = new Set([...src.matchAll(/\$\("([a-z0-9-]+)"\)/g)].map((m) => m[1]));
  ids.add("inst-table");
  for (const id of ids) {
    if (id.startsWith("in-doc-")) continue;
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
  for (const k of ["certificate", "constitution", "resolution"]) assert.match(html, new RegExp(`id="in-doc-${k}"`));
});

test("query building and client id parsing", () => {
  const I = load().Institutions;
  assert.equal(I.buildQuery({}), "");
  assert.equal(I.buildQuery({ status: "active", kind: "", q: " Kampala & Co " }), "?status=active&q=Kampala%20%26%20Co");
  assert.deepEqual(Array.from(I.parseClientIds("12, 15 ,x, 15;7 0")), [12, 15, 7]);
  assert.deepEqual(Array.from(I.parseClientIds("")), []);
});

test("registration and signatory-change bodies", () => {
  const I = load().Institutions;
  const b = I.registrationBody({ kind: "legal", category: "business", name: " Traders ", registrationNo: "8002",
    applicant: "4", signatories: "2,3", members: "9", approvals: "2", documents: [{ kind: "certificate" }] });
  assert.equal(JSON.stringify(b), JSON.stringify({ kind: "legal", category: "business", name: "Traders", approvalsRequired: 2,
    signatories: [{ clientId: 2, title: "signatory" }, { clientId: 3, title: "signatory" }], members: [],
    documents: [{ kind: "certificate" }], registrationNo: "8002", applicantClientId: 4 }));
  const g = I.registrationBody({ kind: "informal", category: "fellowship", name: "Savers", signatories: "2", members: "3 4", approvals: "" });
  assert.equal(g.approvalsRequired, 2);
  assert.equal(JSON.stringify(g.members), JSON.stringify([{ clientId: 3 }, { clientId: 4 }]));
  const s = I.signatoryChangeBody({ add: "4", title: "", limit: "UGX 500,000", remove: "3", approvals: "3", reason: " resolution " });
  assert.equal(JSON.stringify(s), JSON.stringify({ add: [{ clientId: 4, title: "signatory", mandateLimit: 500000 }],
    remove: [3], reason: "resolution", approvalsRequired: 3 }));
});

test("labels", () => {
  const I = load().Institutions;
  assert.equal(I.flagLabel("missing_documents"), "Missing documents");
  assert.equal(I.flagLabel("new_flag"), "new flag");
  assert.deepEqual(Array.from(I.statusChip("suspended")), ["Suspended", "red"]);
  assert.equal(I.roleText({ representative: true, signatory: true, title: "treasurer" }), "Representative, Signatory (treasurer)");
  assert.equal(I.actionLabel("signatory_change"), "Signatory change");
});

test("gateway calls carry the staff session header and surface the gateway message", async () => {
  const calls = [];
  const I = load((url, opts) => {
    calls.push({ url, opts });
    if (opts.method === "POST") return Promise.resolve({ ok: false, status: 422, json: () => Promise.resolve({ message: "Resolve before approving." }) });
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ total: 0, institutions: [] }) });
  }).Institutions;
  const res = await I.call("GET", "?status=active");
  assert.equal(res.total, 0);
  assert.equal(calls[0].url, "/mobile/api/v1/admin/institutions?status=active");
  assert.equal(calls[0].opts.headers["X-Staff-Authorization"], "Basic dGVsbGVyOnB3");
  assert.equal(calls[0].opts.body, undefined);
  await assert.rejects(I.call("POST", "/5/approve", { override: [] }), /Resolve before approving/);
  assert.equal(calls[1].opts.body, '{"override":[]}');
  assert.equal(calls[1].opts.headers["Content-Type"], "application/json");
  const down = load(() => Promise.reject(new TypeError("net"))).Institutions;
  await assert.rejects(down.call("GET", ""), /Cannot reach the member gateway/);
});
