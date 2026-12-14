# Zera Covenant Scheme: finance configuration

Puts the Zera Covenant Scheme's ledger, charges and products into a **fresh** Fineract tenant, and gives the member gateway the ids it needs.

| File | Purpose |
|---|---|
| `zera-config.json` | Source of truth for the tenant: chart of accounts, payment types, joining fee and subscription charges, share products (ordinary and founder), savings products (member, children, institutions), scheduler jobs, and the first `scheme.json` values. |
| `REVIEW.md` | Board sign-off sheet, generated from the config. **Every value is a draft until it is signed.** |
| `apply_zera.py` | Applies the config through the Fineract API. It reuses `../apply_config.py` (idempotent, matches by name or GL code, never modifies existing products, reports `DRIFT`) and prints the `scheme.json` fragment. |
| `test_apply_zera.py` | Runs the script against an in-memory fake Fineract that checks what the real validators check. It needs no network. |
| `datatables.json` | Member profile datatables. This file is owned by the Registration workstream. |

## Workflow

```bash
cd deploy/finance/zera
python3 apply_zera.py --review > REVIEW.md          # after any config edit
python3 test_apply_zera.py                          # config still valid for Fineract?
python3 apply_zera.py --url https://<DESK_DOMAIN>/fineract-provider/api/v1 --tenant <tenant> --user mifos --cacert caddy-root.crt --dry-run
python3 apply_zera.py --url https://<DESK_DOMAIN>/fineract-provider/api/v1 --tenant <tenant> --user mifos --cacert caddy-root.crt \
    --scheme-out scheme-fragment.json
```

1. **Load the ids into the gateway.** Paste the fragment's `fineract` block into Desk → **Scheme settings** → *Fineract ids* and save. Alternatively, merge the whole fragment into `/data/scheme.json` before the gateway's first start. Until the ids are set, the gateway raises no charges and reports `not_configured`.
2. **Run it after `deploy/production/scripts/harden-tenant.sh`, before members hold accounts.** Savings products cannot change accounting or ledger accounts once accounts exist.

## What it creates

- **Ledger.** Each financial category has its own GL account, so savings, share capital, joining fees and subscriptions never merge:

  | Category | GL account |
  |---|---|
  | Member savings | 2110 |
  | Children's savings | 2120 |
  | Institutional savings | 2130 |
  | Ordinary share capital | 3110 |
  | Founder share capital | 3120 |
  | Joining fees | 4110 |
  | Annual subscriptions | 4120 |
  | Interest expense, per savings product | 5110 to 5130 |
  | Interest payable, per savings product | 2210 to 2230 |
  | MTN collections clearing | 1140 |
  | Airtel collections clearing | 1150 |
  | Card collections clearing | 1160 |
  | Bank transfer collections clearing | 1130 |
  | Fee and share receipts clearing | 1170 |
  | Suspense for unmatched receipts | 2390 |

  Savings use accrual (periodic) accounting. Shares use cash accounting, because that is the only option Fineract has for shares.
- **Payment types:**
  - Cash, MTN Mobile Money, Airtel Money, Card and Bank transfer, each mapped to its clearing account for savings deposits.
  - The `paymentTypeIds` in the fragment are used by the Payments module when it posts.
- **Charges.** Both are client charges, specified due date, flat:
  - *ZCS joining fee*, UGX 50,000, Cr 4110. Added on approval.
  - *ZCS annual subscription*, UGX 20,000, Cr 4120. Raised by the gateway's daily job on each renewal date.
- **Share products.** *ZCS Ordinary Shares* and *ZCS Founder Shares*:
  - UGX 50,000 a share, minimum 1, maximum 100 per account.
  - The Scheme limit lives in `scheme.json` and is checked by the gateway. Keep the product maximum at or above it.
- **Savings products.** *ZCS Member Savings*, *ZCS Children's Savings* and *ZCS Institutional Savings*:
  - 5% p.a. on the daily balance, compounded and posted monthly (draft).
  - 12-month lock-in. This is the scope's 12-month eligibility period, and Fineract enforces it on withdrawals and transfers out.
  - Opening balance 0 and no product charges. Both are deliberate; see the Fineract notes below.
  - The UGX 20,000 monthly minimum is **not** a Fineract rule. The gateway tracks it, reminds members on the 25th and lists shortfalls in Desk → *Savings compliance*.
- **Scheduler jobs.** *Post Interest For Savings* (the interest calculation and posting) and *Add Accrual Transactions For Savings* are on. Fineract's own SMS and e-mail jobs are off, because member alerts go through the alerts service.

## Fineract behaviours this config works around

These apply to the 1.16.0-SNAPSHOT build. See `../README.md` for the full list.

1. **Client charges have been seen to lose their income account**, so paying one posts no journal entry. `apply_zera.py` reads every client charge back, tries to set the account once, and reports `DRIFT` if it is still missing.
   - The collections dashboard (`GET /v1/admin/finance/summary`) compares gateway-posted payments with ledger credits per category, and flags any difference as `unexplained`.
   - If the bug shows on staging, post a monthly journal Dr 1170 / Cr 4110 or 4120 from the dashboard figures until Fineract is fixed.
   - The alternative is to model the fees as savings charges, as Pivot SACCO does. That would break "separate categories", because the fee would be paid out of savings.
2. **Charges in `POST /savingsaccounts` crash the server**, so the savings products carry no charges.
3. **A minimum opening balance is booked as a cash deposit on activation**, so it is set to 0.
4. **Fund source for fees and shares.** Fineract books client-charge payments to the *fund source* mapping, and share purchases to the share product's reference account. In both cases this happens whatever the channel. Both point at **1170**, and reconciliation reclassifies 1170 to the channel accounts (1130–1160) it settles against.

## Interest and dividends (scope 3.4, 6.2)

- **Savings interest.**
  - Fineract calculates it per product: rate, daily-balance method, compounding and posting period.
  - The nightly *Post Interest For Savings* job posts it to each member's account: Dr 2210–2230 interest payable, Cr 2110–2130.
  - The accrual job books the expense: Dr 5110–5130, Cr 2210–2230.
  - Members see interest earned this year and in total in the app (`GET /v1/savings/summary`, from the interest-posting transactions). Staff see the period's interest expense on the collections dashboard.
  - If the Board decides that withholding tax applies, attach a Fineract tax group to the products before the first posting.
- **Share dividends (Phase 3, nothing built yet).** Fineract's share dividend flow works like this:
  1. The accountant journals the Board-declared amount: Dr 3200 *Retained earnings*, Cr 2350 *Dividends payable*.
  2. Staff create a dividend run with `POST /shareproduct/{productId}/dividend`, giving the period and the amount. Fineract splits it across holders pro rata by shares held over the period.
     - Holders who held their shares for less than the product's minimum active period get nothing.
     - Founder and ordinary shares are separate products, so the Board can declare different amounts for each.
  3. A second staff member reviews the run and approves it: `PUT /shareproduct/{productId}/dividend/{id}?command=approve`.
  4. The *Post Dividends For Shares* scheduler job pays each member into the savings account linked to their share account. It posts Dr 2350, Cr 2110/2120/2130, and the member sees a *Dividend* transaction.
  5. Withholding tax on dividends, if the Board applies it, is a separate journal until Fineract's tax groups cover share dividends.

## Gateway service user

The gateway's Fineract service user needs these permissions for this module, on top of those in `mobile_gateway/README.md`:

| Permission | Used for |
|---|---|
| `READ_CLIENT` | Member list and client records. |
| `READ_CLIENTCHARGE` | Joining-fee and subscription status. |
| `CREATE_CLIENTCHARGE` | The daily job raises the annual subscription. |
| `READ_SAVINGSACCOUNT` | Balances, deposits and interest. |
| `READ_SHAREACCOUNT` and `READ_SHAREPRODUCT` | Holdings and the share register. |
| `READ_GLACCOUNT` and `READ_JOURNALENTRY` | Collections dashboard. |

Changing a fee's Fineract charge (`UPDATE_CHARGE`) is done with the **administrator's own Desk credentials**, not the service user's, and only when they confirm it in Scheme settings.
