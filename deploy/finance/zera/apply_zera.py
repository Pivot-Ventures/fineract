#!/usr/bin/env python3
"""Apply the Zera Covenant Scheme finance configuration (zera-config.json) to a Fineract tenant.

Reuses ../apply_config.py (same idempotent, match-by-name/GL-code approach; existing items are never
modified, differences are reported as DRIFT). Zera differs from Pivot SACCO in: two share products
(ordinary, founder), client-level joining fee and annual subscription charges, no loans, and it
prints the "fineract" ids for the gateway's scheme.json.

  python3 apply_zera.py --review > REVIEW.md                     # Board sheet, no API calls
  python3 apply_zera.py --url https://desk.example/fineract-provider/api/v1 --user mifos \
      [--tenant zera] [--cacert root.crt] [--dry-run] [--scheme-out scheme-fragment.json]

Then load the fragment into the gateway: Desk -> Scheme settings -> "Fineract ids" (or merge it into
/data/scheme.json before the first start). The password is read from $FINERACT_PASSWORD or prompted.
Standard library only.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import apply_config as base  # noqa: E402

POSTING = {1: "daily", 4: "monthly", 5: "quarterly", 6: "twice a year", 7: "annually"}
COMPOUNDING = {1: "daily", 4: "monthly", 5: "quarterly", 6: "twice a year", 7: "annually"}


class ZeraApplier(base.Applier):
    def __init__(self, api, cfg: dict):
        super().__init__(api, cfg)
        self.share_ids: dict[str, int | None] = {}
        self.savings_ids: dict[str, int | None] = {}

    @staticmethod
    def real_id(v):
        return v if isinstance(v, int) and v > 0 else None   # dry-run "creates" return id 0

    # Zera's chart has no loan accounts: take the deposit accounting codes from the config.
    def deposit_accounting(self, gl, charge_keys):
        d = self.cfg["depositAccounting"]
        fees, penalties = self.fee_mappings(charge_keys)
        return {
            "accountingRule": 3,
            "savingsReferenceAccountId": self.gl[self.cfg["defaultFundSource"]],
            "savingsControlAccountId": self.gl[gl["control"]],
            "transfersInSuspenseAccountId": self.gl[d["transfersInSuspense"]],
            "interestOnSavingsAccountId": self.gl[gl["interestExpense"]],
            "interestPayableAccountId": self.gl[gl["interestPayable"]],
            "incomeFromFeeAccountId": self.gl[d["incomeFromFees"]],
            "incomeFromPenaltyAccountId": self.gl[d["incomeFromPenalties"]],
            "feesReceivableAccountId": self.gl[d["feesReceivable"]],
            "penaltiesReceivableAccountId": self.gl[d["penaltiesReceivable"]],
            "interestReceivableAccountId": self.gl[d["interestReceivable"]],
            "overdraftPortfolioControlId": self.gl[d["overdraftPortfolio"]],
            "incomeFromInterestId": self.gl[d["incomeFromInterest"]],
            "writeOffAccountId": self.gl[d["writeOff"]],
            "escheatLiabilityId": self.gl[d["escheatLiability"]],
            "paymentChannelToFundSourceMappings": self.channel_mappings(),
            "feeToIncomeAccountMappings": fees,
            "penaltyToIncomeAccountMappings": penalties,
        }

    def charges(self):
        super().charges()
        # This Fineract build has been seen not to keep incomeAccountId on client charges; a payment
        # would then post no journal entry. Check, try to set it once, and report if it still is not there.
        for ch in self.cfg["charges"]:
            cid = self.real_id(self.charge.get(ch["key"]))
            if ch["appliesTo"] != "client" or cid is None:
                continue
            want = self.gl[ch["incomeGl"]]
            got = (self.api.get(f"/charges/{cid}").get("incomeOrLiabilityAccount") or {}).get("id")
            if got == want:
                self.log(f"  = {ch['name']}: income account {ch['incomeGl']}")
                continue
            self.api.put(f"/charges/{cid}", {"incomeAccountId": want, "locale": base.LOCALE})
            got = (self.api.get(f"/charges/{cid}").get("incomeOrLiabilityAccount") or {}).get("id")
            if got == want or self.api.dry_run:
                self.made(f"{ch['name']}: income account set to {ch['incomeGl']}")
            else:
                self.drift.append(f"Charge '{ch['name']}' has no income account in Fineract (Fineract bug): paying it posts no "
                                  f"journal entry. The collections dashboard flags the gap; post Dr 1170 / Cr {ch['incomeGl']} "
                                  "monthly from the gateway's posted payments until fixed.")

    def share_product(self):
        self.log("Share products")
        existing = {p["name"]: p for p in base.items(self.api.get("/products/share"))}
        code = self.cfg["currency"]["code"]
        for sp in self.cfg["shareProducts"]:
            if sp["name"] in existing:
                e = existing[sp["name"]]
                self.share_ids[sp["key"]] = e.get("id")
                if float(e.get("unitPrice") or 0) and float(e["unitPrice"]) != float(sp["unitPrice"]):
                    self.drift.append(f"Share product '{sp['name']}': tenant price {e['unitPrice']}, config {sp['unitPrice']}")
                self.log(f"  = {sp['name']}")
                continue
            g = sp["gl"]
            res = self.api.post("/products/share", {
                "name": sp["name"], "shortName": sp["shortName"], "description": sp["description"],
                "currencyCode": code, "digitsAfterDecimal": 0, "inMultiplesOf": 1,
                "totalShares": sp["totalShares"], "sharesIssued": sp["sharesIssued"], "unitPrice": sp["unitPrice"],
                "shareCapital": sp["unitPrice"] * sp["sharesIssued"],
                "minimumShares": sp["minimumShares"], "nominalShares": sp["nominalShares"], "maximumShares": sp["maximumShares"],
                "allowDividendCalculationForInactiveClients": False,
                "lockinPeriodFrequency": sp["lockinPeriod"], "lockinPeriodFrequencyType": sp["lockinPeriodType"],
                "minimumActivePeriodForDividends": sp["minimumActivePeriodForDividends"], "minimumactiveperiodFrequencyType": 0,
                "accountingRule": 2,
                "shareReferenceId": self.gl[g["shareReference"]], "shareSuspenseId": self.gl[g["shareSuspense"]],
                "shareEquityId": self.gl[g["shareEquity"]], "incomeFromFeeAccountId": self.gl[g["incomeFromFees"]],
                "marketPricePeriods": [], "chargesSelected": [], "locale": base.LOCALE,
            })
            self.share_ids[sp["key"]] = self.real_id(res.get("resourceId"))
            self.made(f"share product {sp['name']} (cash accounting: the only option Fineract offers for shares)")

    def savings_products(self):
        super().savings_products()
        by_name = {p["name"]: p.get("id") for p in self.api.get("/savingsproducts")}
        for sp in self.cfg["savingsProducts"]:
            self.savings_ids[sp["key"]] = self.real_id(by_name.get(sp["name"]))

    def run(self):
        for step in (self.currency, self.global_configs, self.codes, self.gl_accounts, self.financial_activities,
                     self.payment_types, self.charges, self.share_product, self.savings_products, self.jobs):
            step()
        self.log(f"\nDone: {self.created} item(s) created or changed.")
        if self.drift:
            self.log("\nDRIFT (existing tenant data differs from config, or needs attention):")
            for d in self.drift:
                self.log(f"  ! {d}")

    def scheme_fragment(self) -> dict:
        """The gateway scheme.json keys this tenant provides (null = not created, e.g. in a dry run)."""
        pay = {p["key"]: self.real_id(self.pay.get(p["name"])) for p in self.cfg["paymentTypes"] if p["key"] != "cash"}
        frag = {k: v for k, v in self.cfg["scheme"].items() if not k.startswith("_")}
        frag["fineract"] = {
            "joiningFeeChargeId": self.real_id(self.charge.get("joiningFee")),
            "annualSubscriptionChargeId": self.real_id(self.charge.get("annualSubscription")),
            "savingsProductId": self.savings_ids.get("member"),
            "childSavingsProductId": self.savings_ids.get("children"),
            "institutionSavingsProductId": self.savings_ids.get("institution"),
            "shareProductIdOrdinary": self.share_ids.get("ordinary"),
            "shareProductIdFounder": self.share_ids.get("founder"),
            "paymentTypeIds": pay,
        }
        return frag


def review(cfg: dict) -> str:
    gl = {a["code"]: a["name"] for a in cfg["glAccounts"]}
    s = cfg["scheme"]
    out = [
        "# Zera Covenant Scheme: finance configuration sign-off",
        "",
        f"Config version `{cfg['version']}`. Every value is a **draft default** until the Zera Board confirms or corrects it. "
        "Regenerate with `python3 apply_zera.py --review > REVIEW.md` after editing `zera-config.json`. Savings product terms "
        "cannot be changed freely once members hold accounts (create a new product version instead).",
        "",
        f"Currency {cfg['currency']['code']}, {cfg['currency']['decimals']} decimals. Accounting: **accrual (periodic)** for savings; "
        "cash for share capital (the only option Fineract has for shares). Every collection posts a double-entry journal in Fineract.",
        "",
        "## Decisions needed from the Board",
        "",
        *[f"{i}. {d} ☐" for i, d in enumerate(cfg["boardDecisions"], start=1)],
        "",
        "## Membership fees (scope 3.2)",
        "",
        "| Charge | Type | Amount (UGX) | Income GL | ✔ |",
        "|---|---|---|---|---|",
    ]
    for c in cfg["charges"]:
        out.append(f"| {c['name']} | client charge, specified due date | {c['amount']:,} | {c['incomeGl']} {gl[c['incomeGl']]} | ☐ |")
    f = s["fees"]
    out += ["", f"- Renewal every **{f['renewalMonths']} months** from the joining date; first subscription "
            f"{'due at joining' if f['firstSubscriptionAtJoining'] else 'one period after joining'}; **{f['graceDays']} days** grace, "
            "then overdue. The gateway raises each subscription charge on its renewal date and sends reminders. ☐",
            "- Fee amounts, renewal period and grace days are editable later in Desk -> Scheme settings (versioned, audited). ☐",
            "", "## Share capital (scope 3.3)", "",
            "| Product | Unit price | Min / max per member | Equity GL | ✔ |", "|---|---|---|---|---|"]
    for sp in cfg["shareProducts"]:
        out.append(f"| {sp['name']} | UGX {sp['unitPrice']:,} | {sp['minimumShares']} / {s['shares']['maxShares'][sp['key']]} "
                   f"| {sp['gl']['shareEquity']} {gl[sp['gl']['shareEquity']]} | ☐ |")
    out += ["", f"- Minimum **{s['shares']['minSharesForMembership']} share(s)** for membership. Limits "
            "come from Scheme settings: the payments module refuses a purchase over the limit and the share register flags holders "
            "near or over it. Each Fineract product's maximum is a backstop and must stay at or above the Scheme limit. ☐",
            "", "## Savings (scope 3.4, 6.2)", "",
            "| Product | Interest | Compounding / posting | Lock-in | Liability GL | Interest expense / payable | ✔ |",
            "|---|---|---|---|---|---|---|"]
    for sp in cfg["savingsProducts"]:
        lock = f"{sp['lockinPeriod']} months" if sp.get("lockinPeriod") else "none"
        out.append(f"| {sp['name']} | {sp['nominalAnnualInterestRate']}% p.a. ({'daily balance' if sp['calculation'] == 1 else 'average daily balance'}) "
                   f"| {COMPOUNDING[sp['compounding']]} / {POSTING[sp['posting']]} | {lock} | {sp['gl']['control']} | "
                   f"{sp['gl']['interestExpense']} / {sp['gl']['interestPayable']} | ☐ |")
    sv = s["savings"]
    out += ["", f"- Monthly minimum **UGX {sv['monthlyMinimum']:,}**: tracked and reminded by the gateway, never enforced by Fineract "
            "(members may deposit any amount, any number of times). ☐",
            f"- Eligibility for withdrawals/borrowing **{sv['eligibilityMonths']} months** after savings start; an account with no deposit "
            f"for {sv['inactiveAfterMonths']} months is listed as inactive. ☐",
            "- Interest is calculated and posted by Fineract's nightly *Post Interest For Savings* job; members see it in the app "
            "(GET /v1/savings/summary) and on statements. ☐",
            "", "## Payment channels", "", "| Payment type | Collections GL | ✔ |", "|---|---|---|"]
    for p in cfg["paymentTypes"]:
        out.append(f"| {p['name']} | {p['gl']} {gl[p['gl']]} | ☐ |")
    out += ["", "Fineract books joining fees, subscriptions and share purchases against **1170** whatever the channel "
            "(client charges and share products have no per-channel mapping). Reconciliation reclassifies 1170 to the channel accounts.",
            "", "## Chart of accounts", "", "| Code | Account | Type |", "|---|---|---|"]
    for a in cfg["glAccounts"]:
        name = f"**{a['name']}**" if a.get("usage") == "HEADER" else a["name"]
        out.append(f"| {a['code']} | {name} | {a['type'].title()} |")
    notes = [f"- **{n.get('name') or n.get('code')}**: {n['_board']}" for n in
             cfg["glAccounts"] + cfg["shareProducts"] + cfg["savingsProducts"] if n.get("_board")]
    out += ["", "## Reviewer notes", "", *notes, "",
            "Dividends (Phase 3): the declared amount is journalled Dr 3200 / Cr 2350; Fineract's share dividend run splits it "
            "pro rata across holders and the *Post Dividends For Shares* job pays it into each member's linked savings account "
            "(Dr 2350 / Cr savings). No build needed now; see README.md.",
            "", "Approved by: ____________________  Title: ______________  Date: ___________", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "zera-config.json"))
    ap.add_argument("--review", action="store_true", help="print the Board sign-off sheet (Markdown) and exit")
    ap.add_argument("--url", help="Fineract API base, e.g. https://desk.example/fineract-provider/api/v1")
    ap.add_argument("--tenant", default="default")
    ap.add_argument("--user", default="mifos")
    ap.add_argument("--cacert", help="CA bundle, e.g. Caddy's internal root.crt")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification (localhost only)")
    ap.add_argument("--dry-run", action="store_true", help="read the tenant and show what would be created")
    ap.add_argument("--scheme-out", help="write the gateway scheme.json fragment here (default: print it)")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text())
    if args.review:
        print(review(cfg))
        return 0
    if not args.url:
        ap.error("--url is required (or use --review)")
    password = os.environ.get("FINERACT_PASSWORD") or getpass.getpass(f"Password for {args.user}: ")
    api = base.Fineract(args.url, args.tenant, args.user, password, args.cacert, args.insecure, args.dry_run)
    applier = ZeraApplier(api, cfg)
    try:
        applier.run()
    except base.ApiError as e:
        print(f"\nFAILED: {e}\nNothing after this step was applied. Fix the cause and re-run; completed steps are skipped.", file=sys.stderr)
        return 1
    frag = json.dumps(applier.scheme_fragment(), indent=2)
    if args.scheme_out:
        Path(args.scheme_out).write_text(frag + "\n")
        print(f"\nscheme.json fragment written to {args.scheme_out}")
    else:
        print("\nscheme.json fragment for the gateway:\n" + frag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
