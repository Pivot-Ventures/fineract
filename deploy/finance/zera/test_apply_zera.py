#!/usr/bin/env python3
"""Dry runs of apply_zera.py against an in-memory fake Fineract (no network).

    python3 deploy/finance/zera/test_apply_zera.py

The fake checks what the real validators check for these calls (GL types and parents, client
charge time/calculation types, share/savings accounting accounts, payment channel mappings), so
a config edit that Fineract would refuse fails here first.
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import apply_zera  # noqa: E402

GL_TYPE = {1: "ASSET", 2: "LIABILITY", 3: "EQUITY", 4: "INCOME", 5: "EXPENSE"}
ACTIVITY_TYPE = {100: "ASSET", 101: "ASSET", 102: "ASSET", 103: "ASSET", 200: "LIABILITY", 201: "LIABILITY", 300: "EQUITY"}
JOBS = ["Post Interest For Savings", "Add Accrual Transactions For Savings", "Purge Processed Commands",
        "Update SMS Outbound with Campaign Message", "Send Messages to SMS Gateway", "Get Delivery Reports from SMS Gateway",
        "Execute Email", "Update Email Outbound with campaign message", "Execute Report Mailing Jobs"]


class Refused(AssertionError):
    pass


class FakeFineract:
    """In-memory tenant behind the three calls Applier makes: get / post / put."""

    def __init__(self, dry_run=False, drop_client_income=False):
        self.dry_run = dry_run
        self.drop_client_income = drop_client_income
        self.next_id = 1
        self.currencies = ["USD"]
        self.gl, self.activities, self.paytypes, self.charges = {}, {}, {}, {}
        self.share_products, self.savings_products = {}, {}
        # Fineract ships some codes with values already (e.g. Customer Identifier: Passport, Id, ...).
        self.codes = {"Gender": [], "Customer Identifier": ["Passport", "Id"], "ClientRejectReason": []}
        self.jobs = {i + 1: {"jobId": i + 1, "displayName": n, "active": n.startswith("Send")} for i, n in enumerate(JOBS)}
        self.writes = []

    def _id(self):
        self.next_id += 1
        return self.next_id

    def need(self, cond, msg):
        if not cond:
            raise Refused(msg)

    def gl_of(self, gid, kind, what):
        self.need(gid in self.gl, f"{what}: GL id {gid} does not exist")
        self.need(self.gl[gid]["type"]["value"].upper() == kind, f"{what}: GL {self.gl[gid]['glCode']} is not {kind}")
        self.need(self.gl[gid]["usage"]["value"] == "Detail", f"{what}: GL {self.gl[gid]['glCode']} is a header")

    # ------------------------------------------------------------ reads
    def get(self, path):
        if path == "/currencies":
            return {"selectedCurrencyOptions": [{"code": c} for c in self.currencies]}
        if path == "/configurations":
            return {"globalConfiguration": []}
        if path == "/codes":
            return [{"id": i + 1, "name": n} for i, n in enumerate(self.codes)]
        if path.startswith("/codes/") and path.endswith("/codevalues"):
            name = list(self.codes)[int(path.split("/")[2]) - 1]
            return [{"id": i + 1, "name": v} for i, v in enumerate(self.codes[name])]
        if path == "/glaccounts":
            return list(self.gl.values())
        if path == "/financialactivityaccounts":
            return list(self.activities.values())
        if path == "/paymenttypes":
            return list(self.paytypes.values())
        if path == "/charges":
            return list(self.charges.values())
        if path.startswith("/charges/"):
            c = dict(self.charges[int(path.split("/")[2])])
            if self.drop_client_income and c["chargeAppliesTo"]["id"] == 3:
                c.pop("incomeOrLiabilityAccount", None)
            return c
        if path == "/products/share":
            return {"pageItems": list(self.share_products.values())}
        if path == "/savingsproducts":
            return list(self.savings_products.values())
        if path == "/jobs":
            return list(self.jobs.values())
        raise Refused(f"unexpected GET {path}")

    # ------------------------------------------------------------ writes
    def post(self, path, body):
        self.writes.append(("POST", path))
        if self.dry_run:
            return {"resourceId": 0}
        if path == "/glaccounts":
            self.need(body["type"] in GL_TYPE, "GL type")
            self.need(all(g["glCode"] != body["glCode"] for g in self.gl.values()), f"GL {body['glCode']} duplicate")
            if "parentId" in body:
                self.need(body["parentId"] in self.gl and self.gl[body["parentId"]]["usage"]["value"] == "Header",
                          f"GL {body['glCode']}: parent must be a header")
                self.need(self.gl[body["parentId"]]["type"]["id"] == body["type"], f"GL {body['glCode']}: parent type differs")
            gid = self._id()
            self.gl[gid] = {"id": gid, "glCode": body["glCode"], "name": body["name"],
                            "type": {"id": body["type"], "value": GL_TYPE[body["type"]].title()},
                            "usage": {"value": "Header" if body["usage"] == 2 else "Detail"}}
            return {"resourceId": gid}
        if path == "/financialactivityaccounts":
            act = body["financialActivityId"]
            self.gl_of(body["glAccountId"], ACTIVITY_TYPE[act], f"financial activity {act}")
            self.need(act not in {a["financialActivityData"]["id"] for a in self.activities.values()}, "activity mapped twice")
            mid = self._id()
            self.activities[mid] = {"id": mid, "financialActivityData": {"id": act},
                                    "glAccountData": {"id": body["glAccountId"], "glCode": self.gl[body["glAccountId"]]["glCode"]}}
            return {"resourceId": mid}
        if path == "/paymenttypes":
            pid = self._id()
            self.paytypes[pid] = {"id": pid, "name": body["name"]}
            return {"resourceId": pid}
        if path == "/charges":
            applies = body["chargeAppliesTo"]
            self.need(body["currencyCode"] in self.currencies, "charge currency not enabled")
            if applies == 3:
                self.need(body["chargeTimeType"] == 2, "client charges must be 'specified due date'")
                self.need(body["chargeCalculationType"] == 1, "client charges must be flat")
                self.gl_of(body["incomeAccountId"], "INCOME", f"charge {body['name']}")
            cid = self._id()
            self.charges[cid] = {"id": cid, "name": body["name"], "amount": body["amount"],
                                 "chargeAppliesTo": {"id": applies},
                                 "incomeOrLiabilityAccount": {"id": body.get("incomeAccountId")} if body.get("incomeAccountId") else None}
            return {"resourceId": cid}
        if path == "/products/share":
            for k in ("name", "shortName", "currencyCode", "totalShares", "sharesIssued", "unitPrice", "shareCapital",
                      "minimumShares", "nominalShares", "maximumShares", "accountingRule"):
                self.need(k in body, f"share product: {k} is mandatory")
            self.need(body["accountingRule"] == 2, "share products support cash accounting only")
            self.need(body["minimumShares"] <= body["nominalShares"] <= body["maximumShares"], "share min <= nominal <= max")
            self.gl_of(body["shareReferenceId"], "ASSET", "shareReference")
            self.gl_of(body["shareSuspenseId"], "LIABILITY", "shareSuspense")
            self.gl_of(body["shareEquityId"], "EQUITY", "shareEquity")
            self.gl_of(body["incomeFromFeeAccountId"], "INCOME", "share fee income")
            self.need(len(body["shortName"]) <= 4, "shortName max 4")
            pid = self._id()
            self.share_products[pid] = {"id": pid, "name": body["name"], "unitPrice": body["unitPrice"]}
            return {"resourceId": pid}
        if path == "/savingsproducts":
            self.need(body["accountingRule"] == 3, "expected accrual periodic")
            self.need(len(body["shortName"]) <= 4, "shortName max 4")
            self.need(body["interestPostingPeriodType"] in (1, 4, 5, 6, 7), "posting period")
            self.need(body["interestCompoundingPeriodType"] in (1, 4, 5, 6, 7), "compounding period")
            self.need(body["minRequiredOpeningBalance"] == 0, "opening balance must be 0 (Fineract books it as cash)")
            self.need(body["charges"] == [], "no charges on savings products (Fineract 500 on account create)")
            if body.get("lockinPeriodFrequency"):
                self.need(body["lockinPeriodFrequencyType"] in (0, 1, 2, 3), "lock-in type")
            self.gl_of(body["savingsReferenceAccountId"], "ASSET", "savingsReference")
            self.gl_of(body["savingsControlAccountId"], "LIABILITY", "savingsControl")
            self.gl_of(body["transfersInSuspenseAccountId"], "LIABILITY", "transfersInSuspense")
            self.gl_of(body["interestOnSavingsAccountId"], "EXPENSE", "interestOnSavings")
            self.gl_of(body["interestPayableAccountId"], "LIABILITY", "interestPayable")
            self.gl_of(body["incomeFromFeeAccountId"], "INCOME", "incomeFromFee")
            self.gl_of(body["incomeFromPenaltyAccountId"], "INCOME", "incomeFromPenalty")
            for m in body["paymentChannelToFundSourceMappings"]:
                self.need(m["paymentTypeId"] in self.paytypes, "payment type")
                self.gl_of(m["fundSourceAccountId"], "ASSET", "fund source")
            pid = self._id()
            self.savings_products[pid] = {"id": pid, "name": body["name"], "nominalAnnualInterestRate": body["nominalAnnualInterestRate"],
                                          "accountingRule": {"id": 3}}
            return {"resourceId": pid}
        if path == "/codes":
            self.codes[body["name"]] = []
            return {"resourceId": len(self.codes)}
        if path.startswith("/codes/") and path.endswith("/codevalues"):
            name = list(self.codes)[int(path.split("/")[2]) - 1]
            self.need(body["name"] not in self.codes[name], f"code value {name}: {body['name']} twice")
            self.codes[name].append(body["name"])
            return {"resourceId": self._id()}
        raise Refused(f"unexpected POST {path}")

    def put(self, path, body):
        self.writes.append(("PUT", path))
        if self.dry_run:
            return {}
        if path == "/currencies":
            self.currencies = list(body["currencies"])
            return {}
        if path.startswith("/charges/"):
            c = self.charges[int(path.split("/")[2])]
            if not self.drop_client_income and "incomeAccountId" in body:
                c["incomeOrLiabilityAccount"] = {"id": body["incomeAccountId"]}
            return {}
        if path.startswith("/jobs/"):
            self.jobs[int(path.split("/")[2])]["active"] = body["active"]
            return {}
        raise Refused(f"unexpected PUT {path}")


def load_cfg():
    return json.loads((HERE / "zera-config.json").read_text())


def real_drift(a):
    # a fresh Fineract tenant ships with USD enabled; the script adds UGX and reports USD, by design
    return [d for d in a.drift if not d.startswith("Currencies ['USD']")]


def apply(api, cfg=None):
    a = apply_zera.ZeraApplier(api, cfg or load_cfg())
    with redirect_stdout(io.StringIO()) as out:
        a.run()
    return a, out.getvalue()


class ApplyZeraTest(unittest.TestCase):
    def test_fresh_tenant_then_rerun_is_a_no_op(self):
        api = FakeFineract()
        a, _ = apply(api)
        self.assertEqual(real_drift(a), [], a.drift)
        frag = a.scheme_fragment()
        f = frag["fineract"]
        for k in ("joiningFeeChargeId", "annualSubscriptionChargeId", "savingsProductId", "childSavingsProductId",
                  "institutionSavingsProductId", "shareProductIdOrdinary", "shareProductIdFounder"):
            self.assertIsInstance(f[k], int, k)
        self.assertEqual(set(f["paymentTypeIds"]), {"mtn", "airtel", "card", "bank"})
        self.assertTrue(all(isinstance(v, int) for v in f["paymentTypeIds"].values()))
        self.assertIn("UGX", api.currencies)
        self.assertTrue(all(j["active"] for j in api.jobs.values() if j["displayName"] in load_cfg()["jobs"]["activate"]))
        self.assertFalse(any(j["active"] for j in api.jobs.values() if j["displayName"] in load_cfg()["jobs"]["deactivate"]))
        # separate ledgers: each savings product and share class has its own GL account
        codes = {g["glCode"] for g in api.gl.values()}
        self.assertTrue({"2110", "2120", "2130", "3110", "3120", "4110", "4120", "2390", "1140", "1150", "1160", "1130"} <= codes)
        n = len(api.writes)
        b, _ = apply(api)
        self.assertEqual(b.created, 0)
        self.assertEqual(real_drift(b), [])
        self.assertEqual(b.scheme_fragment(), frag)
        self.assertEqual([w for w in api.writes[n:] if w[0] == "POST"], [])

    def test_fragment_is_valid_gateway_scheme_config(self):
        a, _ = apply(FakeFineract())
        gw = HERE.parent.parent.parent / "mobile_gateway"
        if sys.version_info < (3, 10) or not gw.exists():
            self.skipTest("gateway source not available")
        sys.path.insert(0, str(gw))
        from app import scheme
        merged = scheme._merge(scheme.DEFAULTS, a.scheme_fragment())
        self.assertEqual(scheme.validate(merged), [])
        self.assertEqual(scheme.unknown_keys(a.scheme_fragment()), [])

    def test_dry_run_creates_nothing_and_leaves_ids_empty(self):
        api = FakeFineract(dry_run=True)
        a, out = apply(api)
        self.assertGreater(a.created, 0)
        self.assertEqual(api.gl, {})
        self.assertIsNone(a.scheme_fragment()["fineract"]["joiningFeeChargeId"])

    def test_client_charge_without_income_account_is_reported(self):
        a, _ = apply(FakeFineract(drop_client_income=True))
        self.assertEqual(len([d for d in a.drift if "no income account" in d]), 2)

    def test_existing_product_with_other_values_is_drift_not_change(self):
        api = FakeFineract()
        apply(api)
        cfg = load_cfg()
        cfg["shareProducts"][0]["unitPrice"] = 60000
        cfg["charges"][0]["amount"] = 70000
        a, _ = apply(api, cfg)
        self.assertEqual(a.created, 0)
        self.assertTrue(any("ZCS Ordinary Shares" in d for d in a.drift))
        self.assertTrue(any("ZCS joining fee" in d for d in a.drift))

    def test_review_sheet(self):
        md = apply_zera.review(load_cfg())
        self.assertIn("## Decisions needed from the Board", md)
        self.assertIn("ZCS joining fee | client charge, specified due date | 50,000 | 4110 Joining fees", md)
        self.assertIn("ZCS Founder Shares", md)
        self.assertEqual(md.rstrip("\n"), (HERE / "REVIEW.md").read_text().rstrip("\n"), "REVIEW.md is stale: regenerate it")


if __name__ == "__main__":
    unittest.main()
