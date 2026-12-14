# Zera Covenant Scheme: finance configuration sign-off

Config version `2026-12-08`. Every value is a **draft default** until the Zera Board confirms or corrects it. Regenerate with `python3 apply_zera.py --review > REVIEW.md` after editing `zera-config.json`. Savings product terms cannot be changed freely once members hold accounts (create a new product version instead).

Currency UGX, 0 decimals. Accounting: **accrual (periodic)** for savings; cash for share capital (the only option Fineract has for shares). Every collection posts a double-entry journal in Fineract.

## Decisions needed from the Board

1. Savings interest rate per product (draft 5% p.a.), calculation basis (daily balance) and posting frequency (draft monthly). Changing them later needs a new product version once members hold accounts. ☐
2. Withholding tax on savings interest (URA, currently 15% for most members): configure a Fineract tax group before the first interest posting if it applies. ☐
3. Founder share limit (draft 100) and who is a founder member; ordinary limit (100 per scope 3.3). ☐
4. Grace days after a subscription falls due before it is 'overdue' (draft 30) and reminder lead time (draft 14 days). ☐
5. Whether the first annual subscription is due at joining (draft yes) or one year after joining. ☐
6. Whether joining fee / subscription / monthly minimum apply to institutions (draft yes) and children (draft no). ☐
7. Savings lock-in / eligibility period (draft 12 months from account activation) and whether it also applies to children and institutions. ☐
8. Which months count for 'missed contribution': draft = every calendar month that starts after the savings account opened. ☐
9. Day of the month for the savings reminder (draft 25th) and when an account is 'inactive' (draft no deposit in 3 months). ☐
10. Dividend policy (Phase 3): declared amount per share class, minimum holding period, withholding tax. Fineract pays dividends via 2350 Dividends payable into members' linked savings accounts. ☐

## Membership fees (scope 3.2)

| Charge | Type | Amount (UGX) | Income GL | ✔ |
|---|---|---|---|---|
| ZCS joining fee | client charge, specified due date | 50,000 | 4110 Joining fees | ☐ |
| ZCS annual subscription | client charge, specified due date | 20,000 | 4120 Annual subscriptions | ☐ |

- Renewal every **12 months** from the joining date; first subscription due at joining; **30 days** grace, then overdue. The gateway raises each subscription charge on its renewal date and sends reminders. ☐
- Fee amounts, renewal period and grace days are editable later in Desk -> Scheme settings (versioned, audited). ☐

## Share capital (scope 3.3)

| Product | Unit price | Min / max per member | Equity GL | ✔ |
|---|---|---|---|---|
| ZCS Ordinary Shares | UGX 50,000 | 1 / 100 | 3110 Share capital - ordinary | ☐ |
| ZCS Founder Shares | UGX 50,000 | 1 / 100 | 3120 Share capital - founder | ☐ |

- Minimum **1 share(s)** for membership. Limits come from Scheme settings: the payments module refuses a purchase over the limit and the share register flags holders near or over it. Each Fineract product's maximum is a backstop and must stay at or above the Scheme limit. ☐

## Savings (scope 3.4, 6.2)

| Product | Interest | Compounding / posting | Lock-in | Liability GL | Interest expense / payable | ✔ |
|---|---|---|---|---|---|---|
| ZCS Member Savings | 5% p.a. (daily balance) | monthly / monthly | 12 months | 2110 | 5110 / 2210 | ☐ |
| ZCS Children's Savings | 5% p.a. (daily balance) | monthly / monthly | 12 months | 2120 | 5120 / 2220 | ☐ |
| ZCS Institutional Savings | 5% p.a. (daily balance) | monthly / monthly | 12 months | 2130 | 5130 / 2230 | ☐ |

- Monthly minimum **UGX 20,000**: tracked and reminded by the gateway, never enforced by Fineract (members may deposit any amount, any number of times). ☐
- Eligibility for withdrawals/borrowing **12 months** after savings start; an account with no deposit for 3 months is listed as inactive. ☐
- Interest is calculated and posted by Fineract's nightly *Post Interest For Savings* job; members see it in the app (GET /v1/savings/summary) and on statements. ☐

## Payment channels

| Payment type | Collections GL | ✔ |
|---|---|---|
| Cash | 1110 Cash on hand | ☐ |
| MTN Mobile Money | 1140 MTN MoMo collections clearing | ☐ |
| Airtel Money | 1150 Airtel Money collections clearing | ☐ |
| Card | 1160 Card collections clearing | ☐ |
| Bank transfer | 1130 Bank transfer collections clearing | ☐ |

Fineract books joining fees, subscriptions and share purchases against **1170** whatever the channel (client charges and share products have no per-channel mapping). Reconciliation reclassifies 1170 to the channel accounts.

## Chart of accounts

| Code | Account | Type |
|---|---|---|
| 1000 | **ASSETS** | Asset |
| 1100 | **Cash, bank and collections** | Asset |
| 1110 | Cash on hand | Asset |
| 1120 | Bank - operating account | Asset |
| 1130 | Bank transfer collections clearing | Asset |
| 1140 | MTN MoMo collections clearing | Asset |
| 1150 | Airtel Money collections clearing | Asset |
| 1160 | Card collections clearing | Asset |
| 1170 | Fee and share receipts clearing | Asset |
| 1300 | **Receivables** | Asset |
| 1310 | Interest receivable | Asset |
| 1320 | Fees receivable | Asset |
| 1330 | Penalties receivable | Asset |
| 1340 | Overdraft portfolio (unused) | Asset |
| 1900 | **Suspense and transfers** | Asset |
| 1910 | Asset transfers in suspense | Asset |
| 2000 | **LIABILITIES** | Liability |
| 2100 | **Member deposits** | Liability |
| 2110 | Member savings | Liability |
| 2120 | Children's savings | Liability |
| 2130 | Institutional savings | Liability |
| 2200 | **Interest payable** | Liability |
| 2210 | Interest payable - member savings | Liability |
| 2220 | Interest payable - children's savings | Liability |
| 2230 | Interest payable - institutional savings | Liability |
| 2300 | **Other liabilities** | Liability |
| 2340 | Savings transfers in suspense | Liability |
| 2350 | Dividends payable | Liability |
| 2360 | Share purchases awaiting approval | Liability |
| 2370 | Escheat liability | Liability |
| 2390 | Suspense - unmatched receipts | Liability |
| 3000 | **EQUITY** | Equity |
| 3100 | **Share capital** | Equity |
| 3110 | Share capital - ordinary | Equity |
| 3120 | Share capital - founder | Equity |
| 3200 | Retained earnings | Equity |
| 3900 | Opening balances contra | Equity |
| 4000 | **INCOME** | Income |
| 4100 | **Membership income** | Income |
| 4110 | Joining fees | Income |
| 4120 | Annual subscriptions | Income |
| 4190 | Other fee income | Income |
| 4240 | Penalty income | Income |
| 4330 | Overdraft interest income (unused) | Income |
| 5000 | **EXPENSES** | Expense |
| 5100 | **Interest on savings** | Expense |
| 5110 | Interest expense - member savings | Expense |
| 5120 | Interest expense - children's savings | Expense |
| 5130 | Interest expense - institutional savings | Expense |
| 5220 | Write-offs | Expense |

## Reviewer notes

- **Bank - operating account**: Which bank holds the Scheme's operating account (one GL account per bank account).
- **ZCS Ordinary Shares**: Share price UGX 50,000; minimum 1 share for membership; maximum 100 shares per ordinary member (scope 3.3). Resale/transfer is Phase 3.
- **ZCS Founder Shares**: Founder limit: draft 100 shares, same as ordinary. The Board sets the founder limit and who qualifies as a founder.
- **ZCS Member Savings**: Interest 5% p.a. on the daily balance, compounded and posted monthly (draft). Withdrawals locked for 12 months from account activation (Fineract lock-in = the scope's 12-month eligibility period).
- **ZCS Children's Savings**: Interest rate and lock-in for children's savings (draft: same as member savings). Withdrawals before 18 are refused by policy (children.withdrawalsAllowed = false).
- **ZCS Institutional Savings**: Interest rate, lock-in and monthly minimum for institutions (draft: same as members).

Dividends (Phase 3): the declared amount is journalled Dr 3200 / Cr 2350; Fineract's share dividend run splits it pro rata across holders and the *Post Dividends For Shares* job pays it into each member's linked savings account (Dr 2350 / Cr savings). No build needed now; see README.md.

Approved by: ____________________  Title: ______________  Date: ___________

