"""Member notification fan-out: one call, every channel the member has allowed.

    from app.notify import notify_member
    notify_member(client_id, "payments", "payment_received",
                  {"amount": 50000, "reference": "ZCS-7Q2K9D", "memberName": "Grace"},
                  idempotency_key=f"payment_received:{intent_id}")

* `category` is one of CATEGORIES (the member's switches in GET/PUT /v1/notifications/preferences).
* `alert_type` is the alerts-service event type (docs/zera/PLATFORM.md "Alert types") used for SMS and
  WhatsApp, and also picks the push / e-mail wording in MESSAGES.
* `context` carries only the whitelisted CONTEXT_KEYS. Never put PINs, OTPs, activation codes, session
  tokens or device keys in it: it is sent to the alerts service, Firebase and the mail server.
* Returns at once with the channels that will be tried; delivery runs in the background and never raises
  into the caller (failures are logged without phone numbers or e-mail addresses).
* The same idempotency key is delivered at most once per channel (table engagement_notify_log).

Channels:
  sms / whatsapp -> alerts service POST /v1/events (ALERTS_URL + ALERTS_SERVICE_KEY; off when unset),
                    with "channels": [...] so the service only uses the ones the member allowed
  push           -> Firebase Cloud Messaging HTTP v1 to every device token the member registered
                    (FCM_SERVICE_ACCOUNT_FILE; without it pushes are only logged: "mock" mode)
  email          -> SMTP (SMTP_HOST ...; without it e-mails are only logged)
Tables live in app/routers/engagement.py (SCHEMA): engagement_prefs, engagement_push_tokens,
engagement_notify_log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import smtplib
import ssl
import time
from dataclasses import dataclass, field
from email.message import EmailMessage

import httpx

log = logging.getLogger("gateway.notify")

CHANNELS = ("sms", "whatsapp", "push", "email")

# category -> default switches (sms, whatsapp, push, email)
CATEGORIES: dict[str, dict[str, bool]] = {
    "transactions":  {"sms": True,  "whatsapp": False, "push": True,  "email": False},
    "payments":      {"sms": True,  "whatsapp": False, "push": True,  "email": True},
    "reminders":     {"sms": True,  "whatsapp": False, "push": True,  "email": False},
    "goals":         {"sms": False, "whatsapp": False, "push": True,  "email": False},
    "announcements": {"sms": False, "whatsapp": False, "push": True,  "email": False},
    "opportunities": {"sms": False, "whatsapp": False, "push": True,  "email": False},
    "education":     {"sms": False, "whatsapp": False, "push": False, "email": False},
    "support":       {"sms": False, "whatsapp": False, "push": True,  "email": True},
    "security":      {"sms": True,  "whatsapp": False, "push": True,  "email": False},
}
# Switches a member cannot turn off (security notices must reach the member).
LOCKED = {("security", "sms")}

CONTEXT_KEYS = ("amount", "account", "balance", "reference", "memberName", "title", "dueDate", "period",
                "goalName", "target", "enquiryRef", "url")

# Push / e-mail wording per alert type: (title, body). {key} placeholders come from the context.
MESSAGES: dict[str, tuple[str, str]] = {
    "payment_received": ("Payment received", "We received UGX {amount}. Reference {reference}."),
    "payment_failed": ("Payment not completed", "Your payment {reference} did not go through. No money was taken."),
    "subscription_due": ("Annual subscription due", "Your annual subscription of UGX {amount} is due on {dueDate}."),
    "subscription_overdue": ("Subscription overdue", "Your annual subscription of UGX {amount} is overdue."),
    "savings_reminder": ("Savings reminder", "Your monthly savings of UGX {amount} for {period} is due."),
    "contribution_missed": ("Savings contribution missed", "We did not receive your savings for {period}."),
    "goal_reached": ("Goal reached", "Well done! You reached your savings goal “{goalName}”."),
    "announcement": ("{title}", "{title}"),
    "support_reply": ("New reply to your enquiry", "There is a new reply on enquiry {enquiryRef}."),
    "registration_approved": ("Welcome", "Your membership has been approved."),
    "member_suspended": ("Membership suspended", "Your membership has been suspended. Contact the Scheme office."),
}


class _Blank(dict):
    def __missing__(self, key):
        return ""


def render(alert_type: str, context: dict, brand: str = "") -> tuple[str, str]:
    title, body = MESSAGES.get(alert_type, (brand or "Notification", context.get("title") or "You have a new notification."))
    ctx = _Blank({k: (f"{v:,.0f}" if isinstance(v, (int, float)) and k in ("amount", "balance", "target") else v)
                  for k, v in context.items()})
    return title.format_map(ctx)[:120] or (brand or "Notification"), body.format_map(ctx)[:400]


def sms_context(ctx: dict) -> dict:
    """Map the gateway's context onto the alerts service's whitelisted SMS fields
    (amount, balance, account, reference, memberName, headline, date)."""
    out = {k: ctx[k] for k in ("amount", "balance", "account", "reference", "memberName") if k in ctx}
    if "title" in ctx:
        out["headline"] = str(ctx["title"])[:100]
    if "enquiryRef" in ctx and "reference" not in out:
        out["reference"] = ctx["enquiryRef"]
    due = str(ctx.get("dueDate") or "")
    if len(due) == 10 and due[4] == "-" and due[7] == "-":
        out["date"] = due
    return out


def clean_context(context: dict | None) -> dict:
    return {k: context[k] for k in CONTEXT_KEYS if context and context.get(k) not in (None, "")}


# ---------------------------------------------------------------- senders

class FcmSender:
    """Firebase Cloud Messaging HTTP v1. Without a service-account file it runs in mock mode: nothing is
    sent, every message is appended to `self.sent` and logged (token never logged)."""

    SCOPE = "https://www.googleapis.com/auth/firebase.messaging"

    def __init__(self, service_account_file: str = "", project_id: str = "",
                 transport: httpx.AsyncBaseTransport | None = None):
        self.sent: list[dict] = []
        self._sa = None
        self._project = project_id
        self._token: tuple[str, float] | None = None
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(10.0), transport=transport)
        if service_account_file:
            try:
                with open(service_account_file) as f:
                    self._sa = json.load(f)
                self._project = project_id or self._sa.get("project_id", "")
            except (OSError, ValueError) as exc:
                log.warning("FCM service account unreadable (%s): push in mock mode", exc.__class__.__name__)
                self._sa = None

    @property
    def mode(self) -> str:
        return "live" if self._sa and self._project else "mock"

    async def _access_token(self) -> str:
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        import jwt  # PyJWT with cryptography (RS256)
        now = int(time.time())
        assertion = jwt.encode({"iss": self._sa["client_email"], "scope": self.SCOPE,
                                "aud": self._sa.get("token_uri", "https://oauth2.googleapis.com/token"),
                                "iat": now, "exp": now + 3600},
                               self._sa["private_key"], algorithm="RS256")
        res = await self._client.post(self._sa.get("token_uri", "https://oauth2.googleapis.com/token"),
                                      data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                            "assertion": assertion})
        res.raise_for_status()
        data = res.json()
        self._token = (data["access_token"], now + int(data.get("expires_in", 3600)))
        return self._token[0]

    async def send(self, token: str, title: str, body: str, data: dict | None = None) -> str:
        """Returns "ok", "unregistered" (drop the token) or "error"."""
        message = {"token": token, "notification": {"title": title, "body": body},
                   "data": {k: str(v) for k, v in (data or {}).items()},
                   "android": {"priority": "high"},
                   "apns": {"payload": {"aps": {"sound": "default"}}}}
        if self.mode == "mock":
            self.sent.append(message)
            log.info("push (mock) %s", json.dumps({"title": title, "data": message["data"]}))
            return "ok"
        try:
            res = await self._client.post(
                f"https://fcm.googleapis.com/v1/projects/{self._project}/messages:send",
                headers={"Authorization": f"Bearer {await self._access_token()}"},
                json={"message": message})
        except Exception as exc:  # network, token exchange
            log.warning("push failed: %s", exc.__class__.__name__)
            return "error"
        if res.status_code == 200:
            return "ok"
        status = ""
        try:
            status = (res.json().get("error") or {}).get("status", "")
        except ValueError:
            pass
        if res.status_code == 404 or status in ("NOT_FOUND", "UNREGISTERED") or (
                res.status_code == 400 and status == "INVALID_ARGUMENT"):
            return "unregistered"
        log.warning("push rejected: HTTP %s %s", res.status_code, status)
        return "error"

    async def close(self):
        await self._client.aclose()


@dataclass
class EmailSender:
    host: str = ""
    port: int = 587
    user: str = ""
    password: str = ""
    sender: str = ""
    starttls: bool = True
    sent: list = field(default_factory=list)

    @property
    def mode(self) -> str:
        return "live" if self.host and self.sender else "mock"

    def _send_sync(self, msg: EmailMessage):
        with smtplib.SMTP(self.host, self.port, timeout=15) as s:
            if self.starttls:
                s.starttls(context=ssl.create_default_context())
            if self.user:
                s.login(self.user, self.password)
            s.send_message(msg)

    async def send(self, to: str, subject: str, body: str) -> str:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender or "noreply@localhost", to, subject
        msg.set_content(body)
        if self.mode == "mock":
            self.sent.append(msg)
            log.info("email (mock) subject=%r", subject)
            return "ok"
        try:
            await asyncio.to_thread(self._send_sync, msg)
            return "ok"
        except Exception as exc:
            log.warning("email failed: %s", exc.__class__.__name__)
            return "error"


# ---------------------------------------------------------------- notifier

class Notifier:
    def __init__(self, fcm: FcmSender | None = None, email: EmailSender | None = None,
                 alerts_transport: httpx.AsyncBaseTransport | None = None):
        env = os.environ.get
        self.fcm = fcm or FcmSender(env("FCM_SERVICE_ACCOUNT_FILE", ""), env("FCM_PROJECT_ID", ""))
        self.email = email or EmailSender(env("SMTP_HOST", ""), int(env("SMTP_PORT", "587") or 587),
                                          env("SMTP_USER", ""), env("SMTP_PASSWORD", ""), env("SMTP_FROM", ""),
                                          env("SMTP_STARTTLS", "true").lower() != "false")
        self._alerts_transport = alerts_transport
        self._tasks: set[asyncio.Task] = set()

    # -- preferences -------------------------------------------------------------
    @staticmethod
    def preferences(client_id: int) -> dict[str, dict[str, bool]]:
        from .deps import store
        prefs = {c: dict(v) for c, v in CATEGORIES.items()}
        with store().conn() as c:
            for row in c.execute("SELECT * FROM engagement_prefs WHERE client_id=?", (client_id,)):
                if row["category"] in prefs:
                    prefs[row["category"]] = {ch: bool(row[ch]) for ch in CHANNELS}
        for cat, ch in LOCKED:
            prefs[cat][ch] = True
        return prefs

    def channels_for(self, client_id: int, category: str) -> list[str]:
        if category not in CATEGORIES:
            raise ValueError(f"unknown notification category {category}")
        allowed = self.preferences(client_id)[category]
        return [ch for ch in CHANNELS if allowed.get(ch)]

    # -- fan-out -----------------------------------------------------------------
    def notify(self, client_id: int, category: str, alert_type: str, context: dict | None = None,
               idempotency_key: str | None = None, client: dict | None = None) -> list[str]:
        channels = self.channels_for(client_id, category)
        if not channels:
            return []
        key = (idempotency_key or f"{alert_type}:{client_id}:{time.time_ns()}")[:100]
        ctx = clean_context(context)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # called from sync code outside the event loop (scripts, tests)
            asyncio.run(self._deliver(client_id, category, alert_type, ctx, key, channels, client))
            return channels
        task = loop.create_task(self._deliver(client_id, category, alert_type, ctx, key, channels, client))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return channels

    @staticmethod
    def _claim(key: str, client_id: int, channel: str, alert_type: str) -> bool:
        """Record (key, channel) once; False if it was already delivered."""
        from .deps import now, store
        with store().conn() as c:
            cur = c.execute("INSERT OR IGNORE INTO engagement_notify_log (idem_key, channel, client_id, alert_type, "
                            "status, created_at) VALUES (?,?,?,?, 'queued', ?)",
                            (key, channel, client_id, alert_type, now()))
            return cur.rowcount == 1

    @staticmethod
    def _mark(key: str, channel: str, status: str):
        from .deps import store
        with store().conn() as c:
            c.execute("UPDATE engagement_notify_log SET status=? WHERE idem_key=? AND channel=?", (status, key, channel))

    async def _deliver(self, client_id, category, alert_type, ctx, key, channels, client):
        from .deps import core, store
        from .scheme import get as scheme
        try:
            todo = [ch for ch in channels if self._claim(key, client_id, ch, alert_type)]
            if not todo:
                return
            if client is None and any(ch in ("sms", "whatsapp", "email") for ch in todo):
                client = await core().get(f"/clients/{int(client_id)}")
            brand = scheme()["brand"]["name"]
            title, body = render(alert_type, ctx, brand)
            if "sms" in todo or "whatsapp" in todo:
                sent = [ch for ch in ("sms", "whatsapp") if ch in todo]
                status = await self._alerts(client_id, alert_type, key, ctx, client, sent)
                for ch in sent:
                    self._mark(key, ch, status)
            if "push" in todo:
                with store().conn() as c:
                    tokens = [r["token"] for r in c.execute(
                        "SELECT token FROM engagement_push_tokens WHERE client_id=? AND disabled=0", (client_id,))]
                results = []
                for tok in tokens:
                    res = await self.fcm.send(tok, title, body, {"category": category, "type": alert_type,
                                                                 **({"reference": ctx["reference"]} if ctx.get("reference") else {})})
                    results.append(res)
                    if res == "unregistered":
                        with store().conn() as c:
                            c.execute("UPDATE engagement_push_tokens SET disabled=1 WHERE token=?", (tok,))
                self._mark(key, "push", "sent" if "ok" in results else ("no_device" if not tokens else "failed"))
            if "email" in todo:
                to = str((client or {}).get("emailAddress") or "").strip()
                if to and "@" in to:
                    status = await self.email.send(to, f"{brand}: {title}", f"{body}\n\n{brand}")
                    self._mark(key, "email", "sent" if status == "ok" else "failed")
                else:
                    self._mark(key, "email", "no_address")
        except Exception as exc:  # best effort: never affect the caller
            log.warning("notify %s for member %s failed: %s", alert_type, client_id, exc.__class__.__name__)

    async def _alerts(self, client_id, alert_type, key, ctx, client, channels) -> str:
        from .config import get_settings
        s = get_settings()
        if not (s.alerts_url and s.alerts_service_key):
            return "off"
        phone = str((client or {}).get("mobileNo") or "").strip()
        if not phone:
            return "no_phone"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(5.0), transport=self._alerts_transport,
                                         headers={"X-Alerts-Service-Key": s.alerts_service_key}) as http:
                res = await http.post(s.alerts_url.rstrip("/") + "/v1/events", json={
                    "type": alert_type, "idempotencyKey": key, "memberId": str(client_id), "phone": phone,
                    "context": sms_context(ctx),
                    "channels": [c for c in channels if c in ("sms", "whatsapp")]})
            if res.status_code >= 300:
                log.warning("alert %s for member %s rejected: HTTP %s", alert_type, client_id, res.status_code)
                return "rejected"
            return "sent"
        except Exception as exc:
            log.warning("alert %s for member %s not sent: %s", alert_type, client_id, exc.__class__.__name__)
            return "failed"

    async def drain(self, timeout: float = 10.0):
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=timeout)


_notifier: Notifier | None = None


def notifier() -> Notifier:
    global _notifier
    if _notifier is None:
        _notifier = Notifier()
    return _notifier


def configure(n: Notifier | None) -> None:
    """Replace the notifier (tests: inject mocked FCM / e-mail / alerts transport)."""
    global _notifier
    _notifier = n


def notify_member(client_id: int, category: str, alert_type: str, context: dict | None = None, *,
                  idempotency_key: str | None = None, client: dict | None = None) -> list[str]:
    """Send `alert_type` to a member on every channel their preferences allow for `category`.
    See the module docstring. Returns the channels that will be tried (possibly empty)."""
    return notifier().notify(client_id, category, alert_type, context, idempotency_key, client)
