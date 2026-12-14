# Member notifications: `notify_member`

Scope: 6 (basic SMS/e-mail payment notifications, MVP), 5.4 (reminders, goals, opportunities), 3.6 (announcements).
Code: `mobile_gateway/app/notify.py` (fan-out and senders), tables and member endpoints in
`mobile_gateway/app/routers/engagement.py`.

## Calling it (any gateway module)

```python
from app.notify import notify_member          # also re-exported by app.routers.engagement

notify_member(client_id, "payments", "payment_received",
              {"amount": 50000, "reference": "ZCS-7Q2K9D", "memberName": "Grace"},
              idempotency_key=f"payment_received:{intent_id}")
```

| Argument | Meaning |
|---|---|
| `client_id` | Fineract client id of the member |
| `category` | one of `transactions`, `payments`, `reminders`, `goals`, `announcements`, `opportunities`, `education`, `support`, `security` — the switches the member controls |
| `alert_type` | alerts-service event type (PLATFORM.md "Alert types"), e.g. `payment_received`, `payment_failed`, `subscription_due`, `subscription_overdue`, `savings_reminder`, `contribution_missed`, `goal_reached`, `announcement`. Also selects the push / e-mail wording (`MESSAGES` in `app/notify.py`) |
| `context` | only `amount`, `account`, `balance`, `reference`, `memberName`, `title`, `dueDate`, `period`, `goalName`, `target`, `enquiryRef`, `url` are passed on; anything else is dropped. **Never** PINs, OTPs, activation codes, tokens or device keys |
| `idempotency_key` | the same key is delivered at most once per channel (`engagement_notify_log`, primary key `(key, channel)`). Always pass one derived from the business event |
| `client` | optional Fineract client record if the caller already has it (saves a Fineract read) |

It returns immediately with the list of channels that will be tried (`[]` if the member turned the category
off) and delivers in the background. Failures are logged without phone numbers or addresses and never raise
into the caller. It raises `ValueError` only for an unknown category (a programming error).

Scheduled jobs (WS-D reminders, renewals) call it the same way from their `JOBS`.

## Channels

| Channel | Transport | Off when |
|---|---|---|
| `sms`, `whatsapp` | alerts service `POST {ALERTS_URL}/v1/events` with `X-Alerts-Service-Key`; body `{type, idempotencyKey, memberId, phone, context, channels}` | `ALERTS_URL` or `ALERTS_SERVICE_KEY` unset, or the member has no `mobileNo` |
| `push` | Firebase Cloud Messaging HTTP v1 (`FCM_SERVICE_ACCOUNT_FILE`, `FCM_PROJECT_ID` optional) to every token from `POST /v1/devices/push-token` (max 5 per member; tokens FCM reports as unregistered are disabled) | no service-account file: **mock** mode, the push is only logged |
| `email` | SMTP (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_STARTTLS`) to the Fineract client's `emailAddress` | no `SMTP_HOST`: e-mail is only logged |

Alerts-service expectations (WS-A, `alerts/`): accept the new service event types listed above, and honour the
optional `channels` array (only send on the channels the member allowed). Until then the service rejects
unknown types (logged as `rejected` in `engagement_notify_log`) and ignores `channels`.

## Defaults and member control

`GET /v1/notifications/preferences` / `PUT /v1/notifications/preferences {"preferences": {"payments": {"email": false}}}`.

| Category | SMS | WhatsApp | Push | E-mail |
|---|---|---|---|---|
| transactions | on | off | on | off |
| payments | on | off | on | on |
| reminders | on | off | on | off |
| goals | off | off | on | off |
| announcements | off | off | on | off |
| opportunities | off | off | on | off |
| education | off | off | off | off |
| support | off | off | on | on |
| security | **always on** | off | on | off |

Announcements published with "notify" fan out once per post to every active member in the audience
(`app/routers/content.py`, job `content_fan_out` for scheduled posts), through `notify_member` with category
`announcements`, `opportunities` or `education`.
