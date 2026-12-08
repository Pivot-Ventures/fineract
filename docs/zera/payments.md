# Zera payments: provider onboarding and operations

Code: `mobile_gateway/app/payments/` (adapters, posting) and `mobile_gateway/app/routers/payments.py` (API, poller).
Contract: [PLATFORM.md](PLATFORM.md), section "Payment intents". Tests: `mobile_gateway/tests/test_payments.py`.

## How a payment works

1. The member calls `POST /v1/payments` with `{purpose, targetId?, amount, channel, payer, idempotencyKey}`.
   The gateway checks the target and the amount, then creates an intent (`pi_<ulid>`) with a unique reference (`ZCS-XXXXXX`).
2. The provider adapter starts the collection:
   - **MTN / Airtel:** a prompt appears on the member's phone.
   - **Card:** a hosted checkout link (`checkoutUrl`).
   - **Bank:** account details and the reference to quote (`bankInstructions`).
3. The gateway learns the result in one of four ways: a provider callback, the member polling `GET /v1/payments/{id}`, the poller job (every 60 s), or Reconciliation (for bank).
   In every case it **re-queries the provider's status API**. A callback body is never trusted. Amount, currency and our reference must match. If they don't, the intent goes to `verifying` and is held for staff.
4. `posting.post_intent` posts to Fineract exactly once (see "Posting" below). It assigns receipt `RCP-<yyyy>-<seq>`, sends a `payment_received` alert and writes an audit entry.

### Statuses

| Status | Meaning |
|---|---|
| `created` | Row written; provider not called yet |
| `pending` | Waiting for the member or provider |
| `succeeded` | Provider confirmed; Fineract post pending |
| `posted` | Money is in Fineract. **Only this counts as collected.** |
| `post_failed` | Confirmed, but the Fineract post failed. Retried with backoff (1, 2, 4 … 60 min, max `PAYMENTS_MAX_POST_ATTEMPTS`=8), then waits for staff recheck. |
| `posted_pending_approval` | **New.** Fineract maker-checker accepted the command (commandId, no resourceId) but a checker has not approved it. Never shown as posted. The poller promotes it to `posted` when the transaction appears. |
| `verifying` | Provider says paid, but the amount, currency or reference does not match. Not posted; staff or Reconciliation resolve it. |
| `failed` | The payment did not go through. No balance is created. |
| `expired` | Still pending after the channel's window (MoMo/Airtel 15 min, card 2 h, bank 14 days). The provider is checked one last time first. A later verified confirmation still posts it. |
| `reversed` | The provider reversed it before it was posted. If the reversal arrives after posting, the status stays `posted`, `reversalFlag` is set, and an audit entry `payment_reversed_after_posting` is written. Staff must reverse it in Fineract. |

## Posting (Fineract API, checked against the 1.16 source)

| Purpose | Fineract call |
|---|---|
| `savings_deposit`, `child_savings_deposit`, `institution_savings_deposit` | `POST /savingsaccounts/{id}/transactions?command=deposit`, with `paymentTypeId` from `scheme.fineract.paymentTypeIds[channel]`. `receiptNumber` and `externalId` are both set to the intent reference. |
| `joining_fee`, `annual_subscription` | `POST /clients/{clientId}/charges/{clientChargeId}?command=paycharge` with `{amount, transactionDate, paymentTypeId, receiptNumber, externalId}`. `{clientChargeId}` is the client charge **instance**, not the charge definition (`ClientChargesApiResource`, `ClientChargeWritePlatformServiceImpl.payCharge`). The instance is the oldest active one with `chargeId == fineract.joiningFeeChargeId` / `annualSubscriptionChargeId` and `amountOutstanding > 0`. The member must pay exactly `amountOutstanding`. The transaction id comes from `subResourceId`. |
| `share_purchase`, active account | `POST /accounts/share/{id}?command=applyadditionalshares` `{requestedDate, requestedShares}`, then `...?command=approveadditionalshares` `{requestedShares:[{id}]}`. The purchase id comes from `changes.additionalshares` and is stored on the intent as soon as it is known. |
| `share_purchase`, account still *submitted and pending approval* | This is the first subscription, opened at member approval. The paid amount must equal the application's shares × unit price. The calls are `?command=approve` then `?command=activate`. |

How double posting is prevented:
- A per-intent lock.
- A DB claim (`post_lock`, compare-and-set).
- `externalId = reference`. Fineract enforces UNIQUE `uk_m_sat_external_id` on savings transactions and UNIQUE `m_client_transaction.external_id`.
- After any earlier attempt, the post looks the reference up first: `GET /savingsaccounts/{id}/transactions/external-id/{ref}` or `GET /clients/{id}/transactions/external-id/{ref}`.
- Share purchases have no external id. A retry continues from the stored purchase id. If the outcome was unknown, it claims an unclaimed applied purchase with the same share count.
- UNIQUE `provider_ref`, `reference`, `(target_type, fineract_txn_id)` and `share_txn_id`.

A share purchase's money posts to the share product's "share reference" GL account. A share product has one such account, so card, MoMo and bank collections for shares all land in that one account. Reconciliation should treat that account as a clearing account.

### Fineract permissions for the gateway service user

Read permissions: `READ_CLIENT`, `READ_SAVINGSACCOUNT`, `READ_CLIENTCHARGE` (also covers client transactions), `READ_SHAREACCOUNT`.

Write permissions: `DEPOSIT_SAVINGSACCOUNT`, `PAY_CLIENTCHARGE`, `APPLYADDITIONALSHARES_SHAREACCOUNT`, `APPROVEADDITIONALSHARES_SHAREACCOUNT`, `APPROVE_SHAREACCOUNT`, `ACTIVATE_SHAREACCOUNT`.

Any of these write commands can be placed under maker-checker. The gateway handles that by setting `posted_pending_approval`.

Fineract payment types must be created for each channel (MTN MoMo, Airtel Money, Card, Bank transfer) and their ids set in Scheme settings at `fineract.paymentTypeIds`. If an id is missing, posting is refused (`post_failed`), so money never lands on the wrong GL account.

Staff routes accept `ALL_FUNCTIONS` or these custom permissions:
- `READ_PAYMENTINTENT` or `READ_CLIENT` (list and detail).
- `RECHECK_PAYMENTINTENT` (recheck). Create it in `m_permission` and grant it to the finance role.

## Configuration

Each channel has a mode, `PAYMENTS_<CHANNEL>_MODE` = `mock` (the default, deterministic and in-process) | `sandbox` | `live`. Live always needs an explicit setting.

In production, set `PAYMENTS_REQUIRE_LIVE=true`. A channel left in mock or sandbox mode then refuses to start: its payments return 503, and nothing falls back silently.

`PAYMENTS_CHANNELS` lists the channels offered to members (default `mtn,airtel,card,bank`).

Other settings:
- Limits: `PAYMENTS_MIN_AMOUNT` (1000, applies to deposits), `PAYMENTS_MAX_MOBILE` (5,000,000), `PAYMENTS_MAX_CARD` (20,000,000), `PAYMENTS_MAX_BANK`.
- Poller: `PAYMENTS_POLL_SECONDS` (60). It only runs with `GATEWAY_JOBS=true`.

Callback URLs are public, throttled, and must be reached through Caddy at `/mobile/api`:

| Provider | Callback URL |
|---|---|
| MTN | `https://<host>/mobile/api/v1/payments/callbacks/mtn` (PUT or POST) |
| Airtel | `https://<host>/mobile/api/v1/payments/callbacks/airtel` |
| Card | `https://<host>/mobile/api/v1/payments/callbacks/card` |

### MTN MoMo (Collection, Request to Pay)

Credentials needed (MTN MoMo Developer portal, then the MTN Uganda go-live process):
- Collection product subscription key: `MTN_SUBSCRIPTION_KEY`.
- API user (UUID) and API key: `MTN_API_USER`, `MTN_API_KEY`.
  - In sandbox, create them yourself with `POST /v1_0/apiuser` and `POST /v1_0/apiuser/{id}/apikey`.
  - For live, MTN issues them in the partner portal after KYC and the contract.
- `MTN_TARGET_ENVIRONMENT`: `sandbox`, or `mtnuganda` for live.
- `MTN_BASE_URL`: defaults to `https://sandbox.momodeveloper.mtn.com` in sandbox and `https://proxy.momoapi.mtn.com` in live.
- `MTN_CURRENCY`: `EUR` in sandbox (the only currency it accepts), `UGX` in live.
- `MTN_CALLBACK_URL`: optional, sent as `X-Callback-Url`. Its host must match the callback host registered with MTN.
- `MTN_CALLBACK_IPS`: optional allowlist. MTN callbacks are unsigned. They only trigger a status re-query, so a forged one can't move money.

Sandbox steps:
1. Subscribe to Collections and create the API user and key.
2. Set `PAYMENTS_MTN_MODE=sandbox` plus the variables above.
3. Pay from one of MTN's sandbox test numbers. MTN's documentation lists numbers that return each status.

### Airtel Money (Airtel Africa Open API, Collections)

Credentials needed (Airtel Africa developer portal; the Uganda merchant account is set up with Airtel):
- `AIRTEL_CLIENT_ID`, `AIRTEL_CLIENT_SECRET`.
- `AIRTEL_COUNTRY` / `AIRTEL_CURRENCY`: `UG` / `UGX`.
- `AIRTEL_BASE_URL`: defaults to `https://openapiuat.airtel.africa` in sandbox and `https://openapi.airtel.africa` in live.
- `AIRTEL_CALLBACK_HMAC_KEY`: optional. If you enable "callback authentication" for the app in the portal, set this. Callbacks without a valid `hash` are then rejected.

The gateway calls:
- `POST /auth/oauth2/token`
- `POST /merchant/v1/payments/` (msisdn in national format)
- `GET /standard/v1/payments/{id}`

Status mapping: `TS` succeeded; `TF` failed; `TIP` and `TA` stay pending.

**To confirm with Airtel during onboarding:** the exact string the callback HMAC is computed over. The gateway uses compact JSON of the `transaction` object (`app/payments/airtel.py: signature`). The status is re-queried in any case.

### Card (Visa / Mastercard, local and international): Flutterwave Standard

No card data reaches the gateway or the app, because the member pays on Flutterwave's hosted page. This puts the Scheme in PCI DSS SAQ-A scope.

Credentials needed (Flutterwave dashboard, business account verified for Uganda, international cards enabled):
- `CARD_PROVIDER=flutterwave`.
- `FLW_SECRET_KEY`: `FLWSECK_TEST-…` in sandbox. Live mode refuses a test key, and sandbox mode refuses a live key.
- `FLW_WEBHOOK_HASH`: the "secret hash" you set under Settings → Webhooks. Flutterwave sends it back in the `verif-hash` header, and a wrong or missing value gets a 401.
- `CARD_REDIRECT_URL`: the member app's payment-result page. It then polls `GET /v1/payments/{id}`.
- `CARD_PAYMENT_OPTIONS`: default `card`.

Verification:
- Before Flutterwave tells us its transaction id: `GET /v3/transactions/verify_by_reference?tx_ref=<reference>`.
- After a webhook: `GET /v3/transactions/{id}/verify`.
- Either way, `status == successful`, `amount`, `currency` (UGX) and `tx_ref` must all match.

`list_transactions` (`GET /v3/transactions?from&to`) feeds Reconciliation.

Sandbox: use test keys and Flutterwave's published test cards on the hosted page.

#### Adding a card provider (Pesapal, DPO)

1. Write `class PesapalProvider(Provider)` in `app/payments/card.py` (or a new module in `app/payments/`). It needs `channel = "card"` and these methods:
   - `assign_ref(intent)`: return our reference, so the provider echoes it back.
   - `initiate(intent)`: return `Initiated(provider_ref, "pending", checkout_url=...)`.
     - Pesapal: `SubmitOrderRequest` returns `redirect_url`.
     - DPO: `createToken`, then the `payv2.php?ID=<token>` URL.
   - `status(ref)`: return `ProviderStatus` with `amount`, `currency`, `reference`.
     - Pesapal: `GetTransactionStatus?orderTrackingId=`.
     - DPO: `verifyToken`.
   - `verify_callback(headers, body, ip)`: authenticate and return the reference.
     - Pesapal's IPN is unsigned, so register the IPN URL and use an IP allowlist.
     - DPO: use the allowlist plus the token.
   - `list_transactions(from, to)` if the provider has a listing API.
2. Register it: `CARD_PROVIDERS["pesapal"] = PesapalProvider`, then set `CARD_PROVIDER=pesapal`.
3. Copy the Flutterwave tests in `tests/test_payments.py`, using a mocked `httpx` transport.

### Bank transfer

Settings: `BANK_ACCOUNT_NAME`, `BANK_ACCOUNT_NO`, `BANK_NAME`, `BANK_BRANCH`, `BANK_SWIFT`, `BANK_EXPIRE_DAYS` (14). Live mode requires the account number and bank name.

The member gets the account details and the `ZCS-XXXXXX` reference to quote. The intent only becomes `succeeded` when Reconciliation matches a statement line and calls:

```python
from app.routers.payments import mark_bank_confirmed
await mark_bank_confirmed(intent_id, statement_line_ref="STMT-<statementId>:<line>", staff="recon.officer", amount=1500000)
```

How it behaves:
- `statement_line_ref` becomes `provider_ref` (UNIQUE), so one line can never confirm two intents.
- A wrong amount raises `ValueError`.
- An expired bank intent can still be confirmed.
- Calling it again with the same line is a no-op.

## Interfaces for other workstreams

- **Reconciliation:**
  - `post_intent(intent_id)` is idempotent.
  - `mark_bank_confirmed(...)`.
  - `refresh_intent(intent_id, "recon")`.
  - `app.payments.provider(channel).list_transactions(from_iso, to_iso)` returns `TxnLine` objects. It raises `NotSupported` for MTN, Airtel and bank, where you import a statement file instead.
  - Read `payments_intents` and `payments_events` directly.
- **Children / Institutions:** call `register_target_authoriser(fn)` with `fn(client_id, purpose, target_id) -> bool` (sync or async). Purposes are `child_savings_deposit`, `institution_savings_deposit` and `share_purchase` (for an account the member does not own). The default is deny.
- **Statements:** use the intent's `receipt_no`, `reference`, `posted_at` and `fineract_txn_id`.

## Mock mode (tests, demos)

Each channel's `MockProvider` decides the outcome from the payer's last digits:

| Payer ends in | Outcome |
|---|---|
| `000` | Failed |
| `999` | Stays pending, then expires |
| `555` | Reversed |
| Anything else | Succeeds on the first status check |

Callbacks must carry `X-Mock-Signature` = hex HMAC-SHA256(`MOCK_CALLBACK_SECRET`, body). No money moves, but posting to Fineract still happens. Use mock only against a demo tenant.
