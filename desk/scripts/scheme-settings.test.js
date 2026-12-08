"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const ss = require("../assets/scheme-settings.js");

const RULES = {
  "brand.currency": { type: "str", pattern: "^[A-Z]{3}$" },
  "fees.joiningFee": { type: "int", min: 0, max: 10000000 },
  "fees.firstSubscriptionAtJoining": { type: "bool" },
  "fees.appliesTo.*": { type: "bool" },
  "eligibility.nationalities": { type: "nationalities" },
  "eligibility.idTypesUganda": { type: "strlist", pattern: "^[A-Z_]{2,40}$" },
  "terms.rulesUrl": { type: "url" },
  "finance.categories": { type: "categories" },
  "fineract.joiningFeeChargeId": { type: "id" },
  "fineract.paymentTypeIds.*": { type: "id" }
};
const CFG = {
  brand: { currency: "UGX" },
  fees: { joiningFee: 50000, firstSubscriptionAtJoining: true, appliesTo: { individual: true, child: false } },
  eligibility: { nationalities: "any", idTypesUganda: ["NATIONAL_ID"] },
  terms: { rulesUrl: "" },
  finance: { categories: [{ key: "joining_fee", label: "Joining fees", glCodes: ["4110"] }] },
  fineract: { joiningFeeChargeId: null, paymentTypeIds: { mtn: null } }
};

test("flatten walks to leaves, keeps lists and categories whole", function () {
  const f = ss.flatten(CFG, RULES, "");
  assert.deepEqual(f.map(x => x.path), ["brand.currency", "fees.joiningFee", "fees.firstSubscriptionAtJoining",
    "fees.appliesTo.individual", "fees.appliesTo.child", "eligibility.nationalities", "eligibility.idTypesUganda",
    "terms.rulesUrl", "finance.categories", "fineract.joiningFeeChargeId", "fineract.paymentTypeIds.mtn"]);
  assert.equal(f.find(x => x.path === "fees.appliesTo.child").rule.type, "bool");
  assert.equal(f.find(x => x.path === "fineract.paymentTypeIds.mtn").rule.type, "id");
});

test("parseField mirrors the gateway rules", function () {
  const r = RULES;
  assert.deepEqual(ss.parseField(r["fees.joiningFee"], "60000"), { value: 60000 });
  assert.ok(ss.parseField(r["fees.joiningFee"], "-1").error);
  assert.ok(ss.parseField(r["fees.joiningFee"], "12.5").error);
  assert.ok(ss.parseField(r["fees.joiningFee"], "99999999").error);
  assert.deepEqual(ss.parseField(r["fineract.joiningFeeChargeId"], ""), { value: null });
  assert.ok(ss.parseField(r["fineract.joiningFeeChargeId"], "0").error);
  assert.deepEqual(ss.parseField(r["eligibility.nationalities"], "ANY"), { value: "any" });
  assert.deepEqual(ss.parseField(r["eligibility.nationalities"], "ug, ke"), { value: ["UG", "KE"] });
  assert.ok(ss.parseField(r["eligibility.nationalities"], "Uganda").error);
  assert.deepEqual(ss.parseField(r["eligibility.idTypesUganda"], "NATIONAL_ID, REFUGEE_ID"), { value: ["NATIONAL_ID", "REFUGEE_ID"] });
  assert.ok(ss.parseField(r["eligibility.idTypesUganda"], "national id").error);
  assert.ok(ss.parseField(r["terms.rulesUrl"], "http://zera.test/rules").error);
  assert.deepEqual(ss.parseField(r["terms.rulesUrl"], " https://zera.test/rules "), { value: "https://zera.test/rules" });
  assert.ok(ss.parseField(r["finance.categories"], "[{").error);
  assert.deepEqual(ss.parseField(r["fees.firstSubscriptionAtJoining"], false), { value: false });
  assert.ok(ss.parseField(r["brand.currency"], "usd").error);
});

test("buildUpdate sends only changed leaves, nested", function () {
  const values = { "fees.joiningFee": 60000, "fees.firstSubscriptionAtJoining": true, "fees.appliesTo.child": true,
    "eligibility.idTypesUganda": ["NATIONAL_ID"], "fineract.paymentTypeIds.mtn": 4,
    "finance.categories": [{ key: "joining_fee", label: "Joining fees", glCodes: ["4110"] }] };
  assert.deepEqual(ss.buildUpdate(CFG, values),
    { fees: { joiningFee: 60000, appliesTo: { child: true } }, fineract: { paymentTypeIds: { mtn: 4 } } });
  assert.deepEqual(ss.buildUpdate(CFG, { "fees.joiningFee": 50000 }), {});
});

test("labels and raw values", function () {
  assert.equal(ss.humanize("fees.annualSubscription"), "Annual Subscription");
  assert.equal(ss.humanize("fineract.joiningFeeChargeId"), "Joining Fee Charge ID");
  assert.equal(ss.toRaw({ type: "strlist" }, ["A", "B"]), "A, B");
  assert.equal(ss.toRaw({ type: "id" }, null), "");
  assert.equal(ss.toRaw({ type: "nationalities" }, ["UG"]), "UG");
});
