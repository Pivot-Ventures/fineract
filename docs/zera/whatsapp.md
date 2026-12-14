# WhatsApp channel (LipaChat) - Phase 1

Code: `mobile_gateway/app/routers/whatsapp.py`. Tests: `mobile_gateway/tests/test_whatsapp.py`.
It is a conversation layer over the gateway's own registration, payments and obligations APIs (called in-process), so every rule of the web/app channels applies.

## Journey
consent -> nationality -> OTP (SMS or email) -> details (one question at a time) -> ID photos -> review -> submit (pending staff approval).
After approval, the same number gets a menu: pay joining fee / subscription / shares, deposit savings, balances. MoMo only (MTN, Airtel); the member approves on their handset. Results are sent by the `whatsapp_payment_watch` job (needs `GATEWAY_JOBS=true`).
Commands anywhere: MENU, BACK, RESEND, STATUS, HELP, STOP, START.

## Setup
| Variable | Meaning |
|---|---|
| `LIPACHAT_API_KEY` | LipaChat API key (secret) |
| `LIPACHAT_FROM` | sender number, digits with country code |
| `WA_WEBHOOK_SECRET` | 16+ random characters; derives the two callback paths |
| `WA_BALANCES` | `false` hides balances in chat (default true) |
| `WA_DRY_RUN` | `true` logs instead of sending (local dev) |
Then, as staff, `GET /v1/admin/whatsapp/callbacks` and paste the Inbound and Status paths (prefixed with the public gateway address) into the LipaChat dashboard.

## Decisions to confirm with Zera
- A WhatsApp number is accepted as proof of the phone number. It can start payments from the owner's own wallet and read balances. It cannot withdraw or transfer.
- Applications made on WhatsApp get a random PIN nobody knows. The member sets a real PIN with a staff-issued activation code when they install the app.
- ID photos and selfies travel over WhatsApp (data-protection sign-off).
- Forms are chat questions, not WhatsApp Flows, because LipaChat does not document the Flow response payload.

## Not built yet
Groups, children, reminders-by-template, statements/receipt files, card/bank payments in chat, "more information requested" replies, a list menu (LipaChat list API unconfirmed), media download auth (unknown whether LipaChat media links need the API key; the key is sent only to LipaChat's own host).

## Demo on a Mac
`mobile_gateway/scripts/wa-demo.sh` starts the real gateway on a fake core banking (`tests/demo_whatsapp.py`), connected to LipaChat with the key and number you type in (kept in `~/.config/zera-wa-demo.env`). Registration codes arrive on WhatsApp itself in the demo. LipaChat has one inbound URL per number: pointing it at the demo pauses any other app (e.g. Sales Hunter) using that number until you point it back, so copy the existing URLs first.
