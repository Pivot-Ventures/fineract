# Zera Covenant Scheme platform — Phases 1 & 2 build contract

Source of requirements: *ZCS Sacco Platform – Scope of Work, Draft v1.0 (23 Nov 2026)*, sections 3 (Phase 1 MVP), 4 (Phase 2), 5.4 (Phase 2 enhancements), 6 (MVP-rated items in the prioritisation table) and 7 (technical and security).
Everything is built on the existing Fineract stack. Nothing is a separate platform.

```
member (web / Android / iOS) ── Flutter app (mobile_flutter, one codebase) ──► /mobile/api ─► member gateway (mobile_gateway, FastAPI)
staff ── Desk (desk/, static JS) ──► /fineract-provider/api (Fineract) and /mobile/api/v1/admin/* (gateway, staff Basic auth)
gateway ──► Fineract (service user), alerts service (/v1/events, /v1/otp), payment providers (MTN, Airtel, card, bank)
Fineract = system of record: clients, groups, savings, shares, charges, double-entry GL, maker-checker, audit.
Gateway  = member identity, onboarding workflow, payment intents, reconciliation, content, scheduled jobs (SQLite /data).
```

## Rules for every workstream

- **Money is posted to Fineract only after the provider confirms it** (status query, not just the callback body). Failed or unverified payments never create balances. Each provider transaction id is posted at most once, enforced by a UNIQUE constraint, not just a check.
- Savings, share capital, joining fees and annual subscriptions stay separate. They are separate Fineract accounts or charges and post to separate GL accounts. Never merge them into one balance.
- **Gateway feature code** goes in `mobile_gateway/app/routers/<module>.py`. See `app/routers/__init__.py` for `router`, `SCHEMA` and `JOBS`.
  - Import shared helpers from `app.deps` only.
  - Store tables in that module's `SCHEMA`, using `CREATE TABLE IF NOT EXISTS` and table names prefixed with the module name.
  - Store any per-module env settings in a small dataclass inside the module, not in `config.py`.
  - Read scheme rules with `app.scheme.get()`.
- **Gateway URLs:**
  - Member routes are `/v1/...` and use `Depends(member_ctx)`.
  - Staff routes are `/v1/admin/...` and use `Depends(staff_with("PERMISSION"))`. Desk sends `X-Staff-Authorization: Basic <session key>`, as `desk/assets/mobile-banking.js` does.
  - Public routes (registration, provider callbacks) are throttled with `throttle()`.
- **Gateway tests** go in `mobile_gateway/tests/test_<module>.py`, using the `FakeCore` pattern from `tests/test_gateway.py` (copy and extend it in your own test file). No network calls.
  - Run with: `docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD":/src -w /src python:3.12-slim sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider"` from `mobile_gateway/`.
  - New pip dependencies go in `requirements.txt`, pinned.
- **Desk pages:**
  - Start each page as a copy of the `dashboard.html` shell, with `data-page` set to the nav key.
  - The nav link is already wired in `desk/assets/app.js` (Scheme group).
  - Page logic goes in `desk/assets/<page>.js`. No inline scripts (CSP), no `innerHTML` with data.
  - Gateway calls use the staff header. Fineract calls use `FineractAPI`.
  - Tests are `desk/scripts/<page>.test.js` (node, no browser).
- **Flutter:**
  - Feature code goes in `mobile_flutter/lib/features/<feature>/`.
  - API calls go in `lib/features/<feature>/<feature>_api.dart`, as an `extension on GatewayApi`.
  - Each feature exposes `lib/features/<feature>/entry.dart` with a `List<FeatureEntry>`. The integrator wires these into navigation; only touch shared screens where your brief says so.
  - Run `flutter analyze` and `flutter test` (`~/development/flutter/bin/flutter`).
- No secrets in git. Provider credentials come from the environment, and every provider has a `sandbox`/`mock` mode used by the tests and the demo.
- Phone numbers, ID numbers and documents are personal data under Uganda's Data Protection and Privacy Act:
  - Mask them in logs.
  - Never put them in URLs.
  - Audit every staff view or change through `store().audit(...)`.

## Member lifecycle (owned by Registration)

Statuses:
`applied → otp_verified → submitted → (verified) → active ⇄ suspended`, with `rejected` from `submitted` or `verified`.

Gateway table `registration_applications` holds the application. Fineract client states map as follows:
- `submitted` creates a Fineract client in **pending** state (`active: false`).
- Approval activates the client in Fineract.
- `suspended` is stored in the gateway, with a Fineract note and a `member_status` datatable row. The gateway refuses a suspended member's login and payments.

**On approval:**
1. The joining-fee charge (`fineract.joiningFeeChargeId`) is added.
2. The standard savings account (`savingsProductId`) is opened and activated.
3. A share account (ordinary or founder product) is opened.

This applies to individual members only. Institution and child onboarding reuse these steps with their own products.

Extra member fields not native to Fineract go in Fineract **datatables**, created by `deploy/finance/zera/datatables.json`:
- `m_member_profile`: nationality, residential address, Phanero membership number and branch, referral source, terms version and accepted-at time.
- `m_member_status`: status, reason, by, at.
- `m_guardian_link`, `m_institution_profile`, `m_signatory`, `m_beneficial_owner`.

## Payment intents (owned by Payments; read by Reconciliation, Obligations, Flutter)

Table `payments_intents`:

| Column | Type / values |
|---|---|
| `id` | TEXT, `pi_<ulid>` |
| `client_id` | INTEGER |
| `purpose` | TEXT: `joining_fee` \| `annual_subscription` \| `share_purchase` \| `savings_deposit` \| `child_savings_deposit` \| `institution_savings_deposit` |
| `target_type` | TEXT: `savings` \| `share` \| `charge` |
| `target_id` | INTEGER, the Fineract account or charge id |
| `amount` | INTEGER, whole UGX |
| `currency` | TEXT |
| `channel` | `mtn` \| `airtel` \| `card` \| `bank` |
| `payer_ref` | msisdn or email, masked in API responses |
| `provider` | TEXT |
| `provider_ref` | TEXT, UNIQUE when not null |
| `reference` | TEXT, UNIQUE, the human payment reference `ZCS-XXXXXX` used for bank transfers and on receipts |
| `status` | `created` \| `pending` \| `verifying` \| `succeeded` \| `failed` \| `expired` \| `reversed` \| `posted` \| `post_failed` |
| `fineract_txn_id` | INTEGER, UNIQUE when not null |
| `receipt_no` | TEXT |
| `idempotency_key` | TEXT, UNIQUE per client |
| `created_at`, `updated_at`, `posted_at` | INTEGER |

**Statuses:**
- `posted` means money is in Fineract.
- `succeeded` but not posted means the provider confirmed it and the Fineract post is pending or retrying.
- Only `posted` intents count as collected.

Gateway API:
- `POST /v1/payments` (member): `{purpose, targetId?, amount, channel, payer, idempotencyKey}` → intent. For a card payment it includes a `checkoutUrl`. For a bank payment it includes `bankInstructions`.
- `GET /v1/payments/{id}` and `GET /v1/payments` (member history).
- `POST /v1/payments/callbacks/{provider}`: public, signature or allowlist checked. It always re-verifies with the provider before acting.
- `GET /v1/admin/payments?status&channel&from&to&q&limit&offset` (staff).
- Python function `app.routers.payments.post_intent(intent_id)` is used by Reconciliation for manual allocation. It is idempotent.

Receipts are numbered `RCP-<yyyy>-<seq>` and rendered as PDF by Statements: `GET /v1/receipts/{intentId}.pdf`.

## Reconciliation (owned by Reconciliation)

Tables:
- `recon_statements`: one row per imported file or API pull.
- `recon_lines`: provider or bank lines with `provider_ref`, amount, date, msisdn or narration, and `match_status`: `matched` \| `unmatched` \| `duplicate` \| `failed` \| `reversed` \| `disputed` \| `allocated`.
- `recon_allocations`: manual allocations with maker and checker. The checker must be a different staff user.

The matcher links lines to `payments_intents` by `provider_ref`, then `reference`, then by amount, msisdn and time window. Staff routes are under `/v1/admin/recon/*`. The daily report is PDF + CSV. A daily job runs at 06:00 Africa/Kampala.

## Alert types (owned by Registration, in alerts/)

The service sends these types; the gateway calls them through `app.deps.alert(...)` or `app.alerts.Alerts.send`:

| Group | Types |
|---|---|
| Existing | `deposit` `withdrawal` `loan_disburse` `loan_repay` `transfer` `pin` `activation` `mobile_blocked` |
| Lifecycle | `registration_received` `registration_approved` `registration_rejected` `member_suspended` `member_reactivated` |
| Payments and fees | `payment_received` `payment_failed` `subscription_due` `subscription_overdue` |
| Savings | `savings_reminder` `contribution_missed` `goal_reached` |
| Institutions and children | `signatory_approval_needed` `child_adult_notice` |
| Content and support | `announcement` `support_reply` |
| Operations (monitor → on-call phone) | `ops_alert` |

Service events may carry `"channels": ["sms", "whatsapp"]` (the member's preferences from
`app/notify.py`); this can only narrow what the template enables. The gateway's own list is
`app/alerts.py` `TYPES` and must stay in step with `alerts/src/templates.js`.

**OTP** has a separate service-only endpoint, `POST /v1/otp {phone|email, purpose, code}`:
- The template is fixed and can't be edited.
- At most 5 per destination per hour.
- The code never appears in the delivery log.

## Workstreams and file ownership

| WS | Scope sections | Owns |
|---|---|---|
| A Registration & identity | 3.1, 3.7 member management, 7 OTP | `app/routers/registration.py`, `app/routers/profile.py`, `alerts/**`, `desk/applications.html` + js, member-status card on `client-detail.html`, `deploy/finance/zera/datatables.json` |
| B Payments | 3.5, 3.9 payment criteria | `app/routers/payments.py`, `app/payments/**` (provider adapters), payments tests |
| C Reconciliation | 3.7, 3.8 | `app/routers/reconciliation.py`, `desk/reconciliation.html` + js |
| D Fees, shares, savings rules | 3.2, 3.3, 3.4, 3.7 financial dashboard, 6.2 interest | `app/routers/obligations.py`, `app/scheme.py`, `deploy/finance/zera/**` except datatables.json, `desk/{obligations,contributions,share-register,finance-dashboard,scheme-settings}.html` + js |
| E Institutions & children | 4.1, 4.2 | `app/routers/institutions.py`, `app/routers/children.py`, `desk/{institutions,children}.html` + js |
| F Member app (web, Android, iOS) | 3.6, 4.3, 5.4 member-facing | `mobile_flutter/**` |
| G Platform, content, security | 3.6 announcements, 3.7 reporting / audit / users, 5.4, 7 | `app/routers/{content,statements,engagement}.py`, `desk/{announcements,support,audit-trail}.html` + js, Desk 2FA and branding (`desk/assets/api.js` login flow, `desk/login.html`, `desk/assets/brand.*`), `deploy/production/**` except `caddy/routes.caddy` member route, monitoring, RAT excludes |

Cross-workstream calls go through the contracts above. If you need something from another module that isn't here, write a minimal stub in your own test fakes and note it in your report. Don't edit their files.


## Integration status (feature/zera-platform)

All seven workstreams are merged. Cross-module decisions taken at integration:

- **Staff 2FA is enforced by the gateway too.** When Fineract's `/authentication` reports
  `isTwoFactorAuthenticationRequired`, every `/v1/admin/*` call needs a valid `X-Staff-TFA-Token`
  (checked with `GET /twofactor`). Only the gateway service user holds `BYPASS_TWOFACTOR`.
- **Suspension** (registration module) is enforced centrally in `app.main`: login, activation and
  every member call answer `423 suspended`, and suspending ends the member's sessions.
- **Fineract client**: modules use the public `put`, `delete`, `upload`, `get_bytes`, `post_v2` and
  `as_staff` (calls made with the Desk user's own credentials and 2FA token) — never private attributes.
- **Payments in production** refuse mock/sandbox adapters (`PAYMENTS_REQUIRE_LIVE=true`) and offer no
  channel until `PAYMENTS_CHANNELS` is set; credentials live in `deploy/production/gateway.env`.
- **Reconciliation ↔ Payments**: `app.payments.adapters()` lists provider adapters for statement
  pulls; manual allocations create `succeeded` intents that `posted.post_intent()` posts.
- **Datatables**: institutions and groups mirror onto the columns in `datatables.json`;
  `m_group_profile` and `m_group_signatory` hang off `m_group` (informal groups).
- **Caddy**: the strict CSP applies everywhere except `/member/*`, which needs `'wasm-unsafe-eval'`.

## Go-live checklist (needs Zera / production input)

1. **Fineract tenant setup**, in order: `deploy/finance/zera/apply_zera.py --apply` (chart, charges,
   share and savings products — rates are drafts pending Board decisions in `REVIEW.md`), then
   `apply_datatables.py --apply`, then write the printed fragment into the gateway's `scheme.json`.
2. Code values must exist: genders "Male"/"Female", identifier types "National ID"/"Passport", and
   at least one `ClientRejectReason`.
3. `scripts/create-gateway-user.sh` (re-run after the datatables exist, and before enabling 2FA);
   keep `CREATE_CLIENT` out of maker-checker for that role.
4. `scripts/enable-2fa.sh` once every staff user has an e-mail address.
5. Live payment accounts: MTN MoMo Collections, Airtel Money, Flutterwave, Scheme bank account →
   `gateway.env`, then `PAYMENTS_CHANNELS`. Confirm the statement column layouts in Desk ▸
   Reconciliation ▸ mappings against real exports.
6. SMTP (e-mail OTP, reports, notifications), Africa's Talking / LipeChat (`alerts.env`), Firebase
   project for push, Apple and Google signing for store builds, brand assets (`ug.zera.member` is a placeholder).
7. Verify on staging that paying a fee charge posts to income (the suspected Fineract 1.16 client-charge
   income-account bug; fallback is a monthly journal — see `deploy/finance/zera/README.md`).
8. Legal review of `data-protection.md` (DPPA 2019 sections and breach timing).
