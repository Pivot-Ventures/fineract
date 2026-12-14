# WhatsApp channel (LipaChat) - Phase 1

Code: `mobile_gateway/app/routers/whatsapp.py`. Tests: `mobile_gateway/tests/test_whatsapp.py`.
It is a conversation layer over the gateway's own registration, payments and obligations APIs (called in-process), so every rule of the web/app channels applies.

## Journeys
**Individual (Phase 1, SoW 3.1-3.6):** consent -> nationality (Ugandan / foreign, ID rules from scheme config) -> OTP (SMS or email) -> details one question at a time -> ID photos -> review -> submit (pending staff approval). If staff ask for more information the member sends the extra photos in the same chat and the application goes back for review.
**After approval (numbered menu):** 1 pay joining fee / subscription / shares (MTN or Airtel, card link, or bank-transfer instructions) - 2 balances - 3 save - 4 payment history and receipt PDFs - 5 savings statement PDFs - 6 family - 7 group or organisation - 8 update phone/email, address, next of kin (staff approve the sensitive ones) - 9 Scheme news - 10 talk to a person.
**Family (Phase 2, SoW 4.2):** register a child (parent or guardian), send the birth certificate (and guardianship proof), staff verify; then save into each child's separate account.
**Groups (Phase 2, SoW 4.1):** registered organisation or informal group: name, registration number, beneficial owners, signatories and members by member number, certificate/constitution photos; staff approve. Payment *approvals* by signatories are deliberately NOT done in chat: they need the member's PIN, so the bot points to the app.
Commands anywhere: MENU, BACK, RESEND, STATUS, HELP, STOP, START.
PDFs are sent as WhatsApp documents from a one-time link (10 minutes) served by the gateway; the public address comes from the request, or `WA_PUBLIC_URL` (needed when the gateway sits under a path prefix such as `/mobile/api`).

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
Reminder messages by approved template (outside the 24-hour window), withdrawals (Phase 3), WhatsApp Flows forms (response payload undocumented), a list-style menu (LipaChat list API unconfirmed), group-member removal and signatory changes, group payments in chat, children's statements. Media download auth is unconfirmed: the API key is sent only to LipaChat's own host.

## Demo on a Mac
`mobile_gateway/scripts/wa-demo.sh` starts the real gateway on a fake core banking (`tests/demo_whatsapp.py`), connected to LipaChat with the key and number you type in (kept in `~/.config/zera-wa-demo.env`). Registration codes arrive on WhatsApp itself in the demo. LipaChat has one inbound URL per number: pointing it at the demo pauses any other app (e.g. Sales Hunter) using that number until you point it back, so copy the existing URLs first.
