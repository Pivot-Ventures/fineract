"""WhatsApp channel (LipaChat): member onboarding, first payments and balances in a chat.

A thin conversation layer. It owns no member data and no money logic: every step calls the gateway's own
public API in-process (registration, payments, obligations), so the validation, throttles, audit trail,
duplicate checks and "money counts only after the provider confirms" rules are exactly those of the web
and app channels. See docs/zera/whatsapp.md.

Flow (Phase 1, SoW section 3): consent -> nationality -> OTP -> details -> ID photos -> review -> submit
(pending staff approval) -> after approval: pay joining fee / subscription / shares, savings deposit, balances.

LipaChat (https://docs.lipachat.com), header `apiKey`:
  POST /api/v1/whatsapp/message/text          { messageId, message, from, to }
  POST /api/v1/whatsapp/interactive/buttons   { messageId, from, to, text, buttons: [{id, title}] }  1..3 buttons
Inbound and status callbacks are unsigned, so the secret is in the URL path (derived from WA_WEBHOOK_SECRET):
  POST /v1/whatsapp/webhook/{token}/inbound      POST /v1/whatsapp/webhook/{token}/status

Trust model, decided deliberately: a message from a WhatsApp number is accepted as proof of that phone
number (WhatsApp registers numbers by SMS). So the number may start an application, see a member's balances,
and START A PAYMENT FROM THAT MEMBER'S OWN MOBILE-MONEY WALLET (which the owner still approves with their
wallet PIN on their handset). Nothing here can move money out of an account: no withdrawals, no transfers.
Set WA_BALANCES=false to stop balances being shown in chat.

Privacy: phone numbers are stored only as hashes in this module's tables, except `whatsapp_watch`, which
holds a number until the payment result has been sent (minutes) and is then deleted. The registration token
is kept in `whatsapp_sessions` only between turns and is cleared on submit, cancel and expiry. Message
bodies are never stored or logged. Opt-out (STOP) is honoured before anything else.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse

from .. import scheme
from ..deps import ApiError, client_ip, now, sha256, staff_with, store
from ..jobs import Job

log = logging.getLogger("gateway.whatsapp")
router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS whatsapp_sessions (
    phone_hash   TEXT PRIMARY KEY,
    state        TEXT NOT NULL,
    data         TEXT NOT NULL DEFAULT '{}',   -- answers collected so far (JSON)
    app_id       TEXT,
    reg_token    TEXT,                          -- registration token, cleared on submit / cancel / expiry
    updated_at   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS whatsapp_optin (
    phone_hash TEXT PRIMARY KEY,
    status     TEXT NOT NULL,                   -- in | out
    source     TEXT NOT NULL,
    at         INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS whatsapp_inbound (
    message_id TEXT PRIMARY KEY,                -- de-duplicates provider retries
    at         INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS whatsapp_watch (
    intent_id  TEXT PRIMARY KEY,                -- payment whose result we owe the member
    client_id  INTEGER NOT NULL,
    phone      TEXT NOT NULL,                   -- deleted as soon as the result is sent
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS whatsapp_status (
    message_id TEXT PRIMARY KEY,
    status     TEXT NOT NULL,
    at         INTEGER NOT NULL
);
"""

# Tests inject an httpx.MockTransport here. In production it stays None.
transport: httpx.AsyncBaseTransport | None = None
_locks: dict = {}


# ---------------------------------------------------------------- settings

def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class WaSettings:
    api_key: str
    sender: str            # digits with country code, e.g. 2567XXXXXXXX
    base_url: str
    secret: str
    dry_run: bool          # log instead of sending (local development without a LipaChat key)
    balances: bool
    session_hours: int
    otp_channel: str

    @classmethod
    def from_env(cls) -> "WaSettings":
        return cls(
            api_key=_env("LIPACHAT_API_KEY"),
            sender=re.sub(r"\D", "", _env("LIPACHAT_FROM")),
            base_url=_env("LIPACHAT_BASE_URL", "https://gateway.lipachat.com").rstrip("/"),
            secret=_env("WA_WEBHOOK_SECRET"),
            dry_run=_env("WA_DRY_RUN").lower() == "true",
            balances=_env("WA_BALANCES", "true").lower() != "false",
            session_hours=int(_env("WA_SESSION_HOURS", "24") or 24),
            otp_channel=_env("WA_OTP_CHANNEL", "sms").lower(),
        )

    @property
    def configured(self) -> bool:
        return len(self.secret) >= 16 and (self.dry_run or bool(self.api_key and self.sender))


def cfg() -> WaSettings:
    return WaSettings.from_env()


def webhook_token(secret: str, kind: str) -> str:
    return hmac.new(secret.encode(), f"whatsapp:{kind}".encode(), "sha256").hexdigest()[:40]


def _token_ok(token: str, kind: str) -> bool:
    c = cfg()
    return c.configured and hmac.compare_digest(token, webhook_token(c.secret, kind))


# ---------------------------------------------------------------- LipaChat client

class SendError(Exception):
    pass


async def _post_lipachat(path: str, body: dict) -> None:
    c = cfg()
    if c.dry_run:
        log.info("whatsapp dry-run send %s", path)
        _dry_outbox.append({"path": path, **body})
        return
    async with httpx.AsyncClient(transport=transport, timeout=15) as http:
        try:
            r = await http.post(c.base_url + path, json=body, headers={"apiKey": c.api_key})
        except httpx.HTTPError as exc:
            raise SendError("LipaChat could not be reached") from exc
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code >= 300 or str(j.get("status", "")).lower() in ("error", "failed"):
        raise SendError(f"LipaChat answered {r.status_code}")


_dry_outbox: list = []   # dev only (WA_DRY_RUN): what would have been sent


async def send_text(to: str, text: str) -> None:
    await _post_lipachat("/api/v1/whatsapp/message/text",
                         {"messageId": uuid.uuid4().hex, "message": text, "from": cfg().sender, "to": to})


async def send_buttons(to: str, text: str, buttons: list[tuple[str, str]]) -> None:
    """At most 3 quick-reply buttons (WhatsApp limit); titles at most 20 characters."""
    assert 1 <= len(buttons) <= 3
    await _post_lipachat("/api/v1/whatsapp/interactive/buttons", {
        "messageId": uuid.uuid4().hex, "from": cfg().sender, "to": to, "text": text,
        "buttons": [{"id": i, "title": t[:20]} for i, t in buttons]})


class Out:
    """Collects the replies of one turn so a failure to send never loses the state change."""

    def __init__(self, to: str):
        self.to, self.items = to, []

    def say(self, text: str):
        self.items.append(("text", text, None))

    def ask(self, text: str, *buttons: tuple[str, str]):
        self.items.append(("buttons", text, list(buttons)))

    async def flush(self):
        for kind, text, buttons in self.items:
            try:
                if kind == "text":
                    await send_text(self.to, text)
                else:
                    await send_buttons(self.to, text, buttons)
            except SendError as exc:
                log.warning("whatsapp send failed: %s", exc)
                break


# ---------------------------------------------------------------- inbound parsing

def _safe_https(url) -> str | None:
    """Only public https media links; no IP literals in private ranges, no internal host names."""
    try:
        u = urlparse(str(url))
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not host or host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
        return None
    try:
        ip = ipaddress.ip_address(host)
        if not ip.is_global:
            return None
    except ValueError:
        pass
    return str(url) if len(str(url)) <= 2000 else None


def parse_inbound(payload) -> list[dict]:
    """LipaChat inbound callback -> [{id, from_, type, text, button_id, media_url}]."""
    items = payload if isinstance(payload, list) else [payload]
    out = []
    for m in items:
        if not isinstance(m, dict) or m.get("event") == "MESSAGE_STATUS" or not m.get("from"):
            continue
        digits = re.sub(r"\D", "", str(m["from"]))
        if not 7 <= len(digits) <= 15:
            continue
        reply = (m.get("interactive") or {}).get("button_reply") or (m.get("interactive") or {}).get("list_reply") or {}
        nested = next((m.get(k) for k in ("image", "document", "video", "audio", "sticker") if isinstance(m.get(k), dict)), None)
        text = m.get("text") or m.get("body") or reply.get("title") or m.get("buttonText") or (nested or {}).get("caption")
        out.append({
            "id": str(m.get("messageId") or ""),
            "from_": digits,
            "type": str(m.get("type") or "TEXT").upper(),
            "text": str(text).strip()[:1000] if isinstance(text, str) else "",
            "button_id": str(reply.get("id") or "")[:40],
            "media_url": _safe_https(m.get("mediaUrl") or m.get("url") or (nested or {}).get("url")),
        })
    return out


# ---------------------------------------------------------------- gateway access (in-process)

def _gw() -> httpx.AsyncClient:
    from .. import main
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://gateway", timeout=60)


def _err(r: httpx.Response) -> tuple[str, str]:
    try:
        j = r.json()
    except ValueError:
        return "error", "Something went wrong. Please try again."
    return str(j.get("code") or "error"), str(j.get("message") or "Something went wrong. Please try again.")


def _device_key(client_id: int) -> str:
    return hmac.new(cfg().secret.encode(), f"wa-device:{client_id}".encode(), "sha256").hexdigest() + "wa"


async def _as_member(client_id: int, phone_digits: str, method: str, path: str, **kw) -> httpx.Response:
    """Call a member route as this member, with a one-request session that is deleted straight after."""
    st = store()
    dev = _device_key(client_id)
    token = st.create_session(client_id, sha256(dev))
    try:
        async with _gw() as http:
            return await http.request(method, path, headers={
                "Authorization": f"Bearer {token}", "X-Device-Key": dev,
                "X-Forwarded-For": _ip_for(phone_digits)}, **kw)
    finally:
        st.delete_session(token)


def _ip_for(phone_digits: str) -> str:
    """Throttles key on the caller's address; give every conversation its own, not the shared loopback."""
    return "wa-" + sha256("ip:" + phone_digits)[:12]


# ---------------------------------------------------------------- persistence

def _row(sql, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchone()


def _exec(sql, args=()):
    with store().conn() as c:
        return c.execute(sql, args)


def _load(ph: str) -> dict:
    row = _row("SELECT * FROM whatsapp_sessions WHERE phone_hash=?", (ph,))
    if row and row["updated_at"] >= now() - cfg().session_hours * 3600:
        return {"state": row["state"], "data": json.loads(row["data"]), "app_id": row["app_id"], "token": row["reg_token"]}
    return {"state": "idle", "data": {}, "app_id": None, "token": None}


def _save(ph: str, s: dict):
    _exec("""INSERT INTO whatsapp_sessions (phone_hash, state, data, app_id, reg_token, updated_at) VALUES (?,?,?,?,?,?)
             ON CONFLICT(phone_hash) DO UPDATE SET state=excluded.state, data=excluded.data, app_id=excluded.app_id,
             reg_token=excluded.reg_token, updated_at=excluded.updated_at""",
          (ph, s["state"], json.dumps(s["data"]), s["app_id"], s["token"], now()))


def _reset(s: dict, state="idle"):
    s.update(state=state, data={}, app_id=None, token=None)


def _optin(ph: str, status: str, source: str):
    _exec("""INSERT INTO whatsapp_optin (phone_hash, status, source, at) VALUES (?,?,?,?)
             ON CONFLICT(phone_hash) DO UPDATE SET status=excluded.status, source=excluded.source, at=excluded.at""",
          (ph, status, source, now()))
    store().audit("whatsapp", f"optin_{status}", None, {"source": source, "who": ph[:10]})


def _opted_out(ph: str) -> bool:
    row = _row("SELECT status FROM whatsapp_optin WHERE phone_hash=?", (ph,))
    return bool(row and row["status"] == "out")


def _member_for(e164: str):
    """The active member registered with this phone number, if any."""
    return _row("""SELECT client_id, account_no FROM registration_applications
                   WHERE phone=? AND status='active' AND client_id IS NOT NULL ORDER BY updated_at DESC LIMIT 1""", (e164,))


def _latest_application(e164: str):
    return _row("""SELECT id, status, decision_reason, info_request, account_no FROM registration_applications
                   WHERE phone=? AND kind='individual' ORDER BY updated_at DESC LIMIT 1""", (e164,))


# ---------------------------------------------------------------- answers: parsing and validation

class Bad(Exception):
    pass


NAME = re.compile(r"^[A-Za-zÀ-ÿ'’. -]{1,60}$")


def p_name(t: str) -> str:
    t = " ".join(t.split())
    if not NAME.match(t):
        raise Bad("Please use letters only, e.g. Achieng.")
    return t.title()


def p_text(min_len=2, max_len=100):
    def f(t: str) -> str:
        t = " ".join(t.split())
        if not min_len <= len(t) <= max_len:
            raise Bad(f"Please reply with {min_len} to {max_len} characters.")
        return re.sub(r"[\x00-\x1f\x7f]", " ", t)
    return f


def p_date(past=True):
    def f(t: str) -> str:
        m = re.fullmatch(r"\s*(\d{1,2})[/.\- ](\d{1,2})[/.\- ](\d{4})\s*", t) or None
        try:
            if m:
                d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            else:
                d = date.fromisoformat(t.strip())
        except ValueError:
            raise Bad("Please use the format DD/MM/YYYY, e.g. 17/05/1990.")
        if past and d >= date.today():
            raise Bad("That date is in the future. Please check it.")
        if not past and d < date.today():
            raise Bad("That date has passed. Please check it.")
        if past and d.year < 1900:
            raise Bad("Please check the year.")
        return d.isoformat()
    return f


def p_phone(t: str) -> str:
    from .registration import normalize_phone
    p = normalize_phone(t, tuple(["UG", "KE", "TZ", "RW", "GB", "US"]))
    if not p:
        raise Bad("Please send a valid phone number, e.g. 0772 123456.")
    return p


def p_email(t: str) -> str | None:
    if t.strip().lower() in ("skip", "none", "no", "-"):
        return None
    from .registration import normalize_email
    e = normalize_email(t)
    if not e:
        raise Bad("That does not look like an email address. Send it again, or reply SKIP.")
    return e


def p_optional(inner):
    def f(t: str):
        return None if t.strip().lower() in ("skip", "none", "no", "-") else inner(t)
    return f


def p_country(t: str) -> str:
    t = t.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", t):
        raise Bad("Please send the 2-letter country code, e.g. KE for Kenya, GB for the United Kingdom.")
    return t


def p_idnum(t: str) -> str:
    n = re.sub(r"\s", "", t).upper()
    if not re.fullmatch(r"[A-Z0-9/-]{4,30}", n):
        raise Bad("Please type the number exactly as printed, without spaces or symbols.")
    return n


def id_label(kind: str) -> str:
    return kind.replace("_", " ").title()


def steps(data: dict) -> list[dict]:
    """The questions still to ask, in order. A step is answered when its key is in data."""
    rules = scheme.get()["eligibility"]
    ugandan = data.get("nationality") == "UG"
    types = rules["idTypesUganda"] if ugandan else rules["idTypesForeign"]
    idtype = data.get("id_type") or (types[0] if len(types) == 1 else None)
    s = [
        {"k": "first_name", "q": "What is your *first name*?", "p": p_name},
        {"k": "last_name", "q": "And your *surname*?", "p": p_name},
        {"k": "dob", "q": "Your *date of birth*? (DD/MM/YYYY)", "p": p_date()},
        {"k": "gender", "q": "Are you male or female?", "buttons": [("male", "Male"), ("female", "Female")]},
        {"k": "street", "q": "Where do you live? Send your *area or street* (e.g. Plot 4 Kira Road).", "p": p_text(2, 120)},
        {"k": "district", "q": "Which *district or city*?", "p": p_text(2, 80)},
    ]
    if not ugandan:
        s.append({"k": "res_country", "q": "Which *country* do you live in? Send the 2-letter code (e.g. KE).", "p": p_country})
    if len(types) > 1:
        s.append({"k": "id_type", "q": "Which ID will you use? Reply with a number:\n" +
                  "\n".join(f"{i + 1}. {id_label(t)}" for i, t in enumerate(types)), "options": types})
    s.append({"k": "id_number", "q": f"Your *{id_label(idtype or types[0])} number*, exactly as printed?", "p": p_idnum})
    if idtype and idtype != "NATIONAL_ID":
        s.append({"k": "id_expiry", "q": f"When does your {id_label(idtype)} *expire*? (DD/MM/YYYY)", "p": p_date(past=False)})
    s += [
        {"k": "kin_name", "q": "Now your *next of kin*. What is their full name?", "p": p_text(2, 120)},
        {"k": "kin_rel", "q": "Their relationship to you? (e.g. Spouse, Parent, Sibling)", "p": p_text(2, 40)},
        {"k": "kin_phone", "q": "Their *phone number*?", "p": p_phone},
    ]
    need_ph = bool(rules.get("requirePhanerooMembership"))
    s.append({"k": "ph_no", "q": "Your *Phaneroo membership number*?" + ("" if need_ph else " Reply SKIP if you do not have one."),
              "p": p_text(2, 40) if need_ph else p_optional(p_text(2, 40))})
    s.append({"k": "ph_branch", "q": "Which *Phaneroo branch* do you attend? Or reply SKIP.", "p": p_optional(p_text(2, 100))})
    if not data.get("email"):
        s.append({"k": "email", "q": "Your *email address*? Or reply SKIP.", "p": p_email})
    return s


def next_step(data: dict) -> dict | None:
    return next((st for st in steps(data) if st["k"] not in data), None)


def build_details(d: dict, phone: str) -> dict:
    rules = scheme.get()["eligibility"]
    ugandan = d["nationality"] == "UG"
    types = rules["idTypesUganda"] if ugandan else rules["idTypesForeign"]
    idtype = d.get("id_type") or types[0]
    body = {
        "firstName": d["first_name"], "lastName": d["last_name"], "dateOfBirth": d["dob"], "gender": d["gender"],
        "nationality": d["nationality"], "phone": phone, "email": d.get("email"),
        "residentialAddress": {"street": d["street"], "district": d["district"],
                               "country": "UG" if ugandan else d.get("res_country", d["nationality"])},
        "nextOfKin": {"name": d["kin_name"], "relationship": d["kin_rel"], "phone": d["kin_phone"]},
        "phaneroo": {"memberNo": d.get("ph_no"), "branch": d.get("ph_branch")},
        "memberCategory": "ordinary",
        "identification": {"type": idtype, "number": d["id_number"], "country": d["nationality"],
                           "expiry": d.get("id_expiry")},
    }
    return body


# Which question to re-ask when the gateway rejects a field.
ERROR_FIELD = {"bad_email": "email", "bad_id_number": "id_number", "bad_date": "dob"}

DOC_PROMPT = {
    "id_front": "Send a clear photo of the *front* of your National ID.",
    "id_back": "Now the *back* of your National ID.",
    "passport": "Send a clear photo of your *passport photo page*.",
    "selfie": "Last one: a *selfie* of your face so we know it is you. (Do not hold the ID.)",
}


# ---------------------------------------------------------------- the conversation

def e164(digits: str) -> str:
    return "+" + digits


def money(n) -> str:
    return f"UGX {int(round(float(n or 0))):,}"


def brand() -> str:
    return scheme.get().get("brand", {}).get("name", "Zera Covenant Scheme")


def welcome(out: Out, s: dict, known: bool):
    _reset(s, "welcome")
    out.ask(f"Hello 👋 Welcome to *{brand()}*.\n\nJoin, pay and save from WhatsApp. By continuing you agree that we "
            "may message you here about your membership. Reply STOP at any time to stop messages.",
            ("join", "Join the Scheme"), ("member", "I'm already a member"), ("human", "Talk to a person"))


def human(out: Out):
    out.say("Our team will help you. Please call or visit the Scheme office, or write to us on the website. "
            "Reply MENU to come back here.")


async def handle(msg: dict, tasks: list | None = None):
    """One inbound message. Never raises into the webhook."""
    digits = msg["from_"]
    ph = sha256("wa:" + digits)
    lock = _locks.setdefault(ph, asyncio.Lock())
    async with lock:
        out = Out(digits)
        try:
            await _turn(msg, ph, out)
        except Exception:  # noqa: BLE001 -- the member must always get an answer
            log.exception("whatsapp turn failed")
            out.say("Sorry, something went wrong on our side. Please try again in a moment, or reply MENU.")
        await out.flush()


async def _turn(msg: dict, ph: str, out: Out):
    digits, text = msg["from_"], msg["text"]
    cmd = (msg["button_id"] or text).strip().lower()
    # 1. STOP / START come before everything.
    if cmd in ("stop", "unsubscribe"):
        _optin(ph, "out", "member_stop")
        out.say("You will not get more messages from us here. Reply START any time to join back.")
        return
    if cmd == "start":
        _optin(ph, "in", "member_start")
        s0 = _load(ph)
        welcome(out, s0, False)
        _save(ph, s0)
        return
    if _opted_out(ph):
        return
    if not _row("SELECT 1 FROM whatsapp_optin WHERE phone_hash=?", (ph,)):
        _optin(ph, "in", "member_wrote_first")      # they messaged us first: we may answer them
    s = _load(ph)
    phone = e164(digits)
    s["ctx"] = {"phone": phone, "ip": _ip_for(digits)}      # this turn only, never saved
    st = store()

    # 2. Global commands.
    if cmd in ("menu", "hi", "hello", "hey", "start over", "restart", "cancel") or cmd in ("startover",):
        await _home(out, s, phone, digits)
        _save(ph, s)
        return
    if cmd in ("help", "human"):
        human(out)
        return
    if cmd == "back" and s["state"] == "details":
        keys = [x["k"] for x in steps(s["data"]) if x["k"] in s["data"]]
        if keys:
            s["data"].pop(keys[-1], None)
        await _ask_next(out, s)
        _save(ph, s)
        return
    if cmd == "resend" and s["state"] == "otp":
        await _start_registration(out, s, phone, digits, resend=True)
        _save(ph, s)
        return
    if cmd == "status" and (member := _member_for(phone)):
        await _pay_status(out, member["client_id"], digits)
        return

    # 3. State handlers.
    handler = {
        "idle": _on_idle, "welcome": _on_welcome, "consent": _on_consent, "nationality": _on_nationality,
        "country": _on_country, "otp_channel": _on_otp_channel, "otp_email": _on_otp_email, "otp": _on_otp,
        "details": _on_details, "documents": _on_documents, "review": _on_review, "submitted": _on_submitted,
        "menu": _on_menu, "pay_choose": _on_pay_choose, "pay_amount": _on_pay_amount, "pay_payer": _on_pay_payer,
        "pay_number": _on_pay_number,
    }.get(s["state"], _on_idle)
    await handler(out, s, msg, phone, digits)
    _save(ph, s)


async def _home(out: Out, s: dict, phone: str, digits: str):
    """MENU: members get their menu, applicants their status, everyone else the welcome."""
    member = _member_for(phone)
    if member:
        return _member_menu(out, s, member)
    app = _latest_application(phone)
    if app and app["status"] in ("submitted", "verified", "info_requested", "rejected"):
        s["state"] = "submitted"
        return await _on_submitted(out, s, {"text": "", "button_id": ""}, phone, digits)
    welcome(out, s, False)


async def _on_idle(out, s, msg, phone, digits):
    await _home(out, s, phone, digits)


def _member_menu(out: Out, s: dict, member):
    s.update(state="menu", data={}, app_id=None, token=None)
    out.ask(f"Welcome back 👋 Member *{member['account_no']}*. What would you like to do?",
            ("pay", "Pay now"), ("balances", "My balances"), ("deposit", "Deposit savings"))


async def _on_welcome(out, s, msg, phone, digits):
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    if cmd in ("join", "join the scheme", "join zera", "1"):
        member = _member_for(phone)
        if member:
            out.say("This number already belongs to a member. Here is your menu.")
            return _member_menu(out, s, member)
        app = _latest_application(phone)
        if app and app["status"] in ("submitted", "verified", "info_requested", "rejected"):
            return await _on_submitted(out, s, msg, phone, digits)
        s["state"] = "consent"
        return _ask_consent(out)
    if cmd in ("member", "i'm already a member", "2"):
        member = _member_for(phone)
        if member:
            return _member_menu(out, s, member)
        out.say("We could not find a member with this WhatsApp number. Members must use the phone number on their "
                "application. Visit the Scheme office to update it, or reply MENU to start a new application.")
        return
    if cmd in ("human", "talk to a person", "3"):
        return human(out)
    welcome(out, s, False)


def _ask_consent(out: Out):
    t = scheme.get()["terms"]
    links = "\n".join(f"• {label}: {url}" for label, url in
                      (("Scheme rules", t.get("rulesUrl")), ("Privacy policy", t.get("privacyUrl")),
                       ("Membership terms", t.get("membershipTermsUrl"))) if url)
    out.ask("Before we start, please read and accept the *Scheme rules*, *privacy policy* and *membership terms*."
            + (f"\n{links}" if links else "\n(Ask the Scheme office if you would like a copy.)")
            + "\n\nWe will keep your details and ID photos safe and use them only to run your membership.",
            ("accept", "I accept"), ("read", "Read first"), ("decline", "No thanks"))


async def _on_consent(out, s, msg, phone, digits):
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    if cmd in ("accept", "i accept", "yes", "1"):
        s["data"] = {"terms": scheme.get()["terms"]["version"], "consent_at": now()}
        s["state"] = "nationality"
        out.ask("Thank you. Are you joining as a Ugandan or a foreign national?",
                ("ug", "Ugandan"), ("foreign", "Foreign national"))
    elif cmd in ("read", "read first"):
        _ask_consent(out)
    elif cmd in ("decline", "no thanks", "no"):
        _reset(s)
        out.say("No problem. Nothing was saved. Reply MENU whenever you are ready.")
    else:
        _ask_consent(out)


async def _on_nationality(out, s, msg, phone, digits):
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    if cmd in ("ug", "ugandan", "1"):
        s["data"]["nationality"] = "UG"
        return _ask_otp_channel(out, s)
    if cmd in ("foreign", "foreign national", "2"):
        s["state"] = "country"
        return out.say("Which *country* are you a citizen of? Send the 2-letter code (e.g. KE for Kenya, GB for the United Kingdom).")
    out.ask("Are you joining as a Ugandan or a foreign national?", ("ug", "Ugandan"), ("foreign", "Foreign national"))


async def _on_country(out, s, msg, phone, digits):
    try:
        c = p_country(msg["text"])
    except Bad as exc:
        return out.say(str(exc))
    s["data"]["nationality"] = c
    _ask_otp_channel(out, s)


def _ask_otp_channel(out: Out, s: dict):
    s["state"] = "otp_channel"
    out.ask("Your WhatsApp number will be your membership phone. Where should we send a *6-digit code* to confirm it?",
            ("sms", "SMS to this number"), ("email", "My email"))


async def _on_otp_channel(out, s, msg, phone, digits):
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    if cmd in ("sms", "sms to this number", "1"):
        s["data"]["otp_channel"] = "sms"
        return await _start_registration(out, s, phone, digits)
    if cmd in ("email", "my email", "2"):
        s["data"]["otp_channel"] = "email"
        s["state"] = "otp_email"
        return out.say("What is your *email address*?")
    _ask_otp_channel(out, s)


async def _on_otp_email(out, s, msg, phone, digits):
    try:
        e = p_email(msg["text"])
    except Bad as exc:
        return out.say(str(exc))
    if not e:
        return out.say("We need your email address for this option. Send it, or reply MENU to start over.")
    s["data"]["email"] = e
    await _start_registration(out, s, phone, digits)


async def _start_registration(out: Out, s: dict, phone: str, digits: str, resend=False):
    d = s["data"]
    channel = d.get("otp_channel", "sms")
    body = {"kind": "individual", "phone": phone, "channel": channel, "email": d.get("email")}
    async with _gw() as http:
        r = await http.post("/v1/register/start", json=body, headers={"X-Forwarded-For": _ip_for(digits)})
    if r.status_code != 200:
        code, message = _err(r)
        if code == "bad_email":
            s["state"] = "otp_email"
            return out.say(message)
        return out.say(message + " Reply MENU to start over.")
    j = r.json()
    s["app_id"], s["state"] = j["applicationId"], "otp"
    out.say(f"We sent a 6-digit code by {'SMS' if channel == 'sms' else 'email'} to *{j['destination']}*. Reply with the code. "
            "Reply RESEND for a new one.")


async def _on_otp(out, s, msg, phone, digits):
    code = re.sub(r"\D", "", msg["text"])
    if len(code) != 6:
        return out.say("Please reply with the 6-digit code, or RESEND for a new one.")
    async with _gw() as http:
        r = await http.post(f"/v1/register/{s['app_id']}/verify", json={"code": code},
                            headers={"X-Forwarded-For": _ip_for(digits)})
    if r.status_code != 200:
        c, message = _err(r)
        return out.say(message + (" Reply RESEND for a new code." if c == "code_expired" else ""))
    s["token"], s["state"] = r.json()["registrationToken"], "details"
    out.say("✅ Number confirmed. Now a few questions. Reply BACK to correct the last answer.")
    await _ask_next(out, s)


async def _ask_next(out: Out, s: dict):
    step = next_step(s["data"])
    if step is None:
        return await _send_details(out, s)
    s["state"] = "details"
    if step.get("buttons"):
        out.ask(step["q"], *step["buttons"])
    else:
        out.say(step["q"])


async def _on_details(out, s, msg, phone, digits):
    step = next_step(s["data"])
    if step is None:
        return await _send_details(out, s)
    raw = (msg["button_id"] or msg["text"]).strip()
    try:
        if step.get("buttons"):
            val = next((i for i, t in step["buttons"] if raw.lower() in (i, t.lower())), None)
            if val is None:
                raise Bad("Please tap one of the buttons.")
        elif step.get("options"):
            if not (raw.isdigit() and 1 <= int(raw) <= len(step["options"])):
                raise Bad(f"Please reply with a number from 1 to {len(step['options'])}.")
            val = step["options"][int(raw) - 1]
        else:
            val = step["p"](raw)
    except Bad as exc:
        return out.say(str(exc))
    s["data"][step["k"]] = val
    await _ask_next(out, s)


async def _send_details(out: Out, s: dict):
    d = s["data"]
    body = build_details(d, s["ctx"]["phone"])
    async with _gw() as http:
        r = await http.put(f"/v1/register/{s['app_id']}", json=body,
                           headers={"X-Registration-Token": s["token"] or "", "X-Forwarded-For": s["ctx"]["ip"]})
    if r.status_code != 200:
        code, message = _err(r)
        if code in ("session_expired", "unauthorized", "invalid_token") or r.status_code == 401:
            _reset(s)
            return out.say("Your session timed out. Reply MENU to start again; your number will be re-confirmed.")
        field = ERROR_FIELD.get(code)
        if field:
            d.pop(field, None)
        elif code == "bad_phone":
            d.pop("kin_phone", None)
        out.say(message)
        return await _ask_next(out, s)
    j = r.json()
    failed = [c for c in j.get("checks", []) if not c["ok"] and c["check"] != "documents"]
    if failed:
        _reset(s)
        return out.say("We are sorry, we cannot take this application: " + " ".join(c["message"] for c in failed)
                       + "\nPlease contact the Scheme office. Reply MENU to start over.")
    s["state"] = "documents"
    d["_missing"] = j.get("missingDocuments", [])
    out.say("Thank you. Now we need photos of your ID. Please send clear, well-lit photos (JPEG or PNG, under 5 MB).")
    _prompt_document(out, s)


def _prompt_document(out: Out, s: dict):
    missing = s["data"].get("_missing") or []
    if not missing:
        return _review(out, s)
    out.say(DOC_PROMPT.get(missing[0], "Send the next document."))


async def _fetch_media(url: str) -> tuple[bytes, str] | None:
    c = cfg()
    host = urlparse(url).hostname or ""
    headers = {"apiKey": c.api_key} if host == (urlparse(c.base_url).hostname or "-") else {}
    try:
        async with httpx.AsyncClient(transport=transport, timeout=30, follow_redirects=False) as http:
            async with http.stream("GET", url, headers=headers) as r:
                if r.status_code != 200:
                    return None
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > 5 * 1024 * 1024:
                        return None
    except httpx.HTTPError:
        return None
    from .registration import _sniff
    ctype = _sniff(bytes(buf))
    return (bytes(buf), ctype) if ctype else None


async def _on_documents(out, s, msg, phone, digits):
    missing = s["data"].get("_missing") or []
    if not missing:
        return _review(out, s)
    if not msg.get("media_url"):
        return out.say("Please send the photo as a picture or file here in the chat. " + DOC_PROMPT[missing[0]])
    got = await _fetch_media(msg["media_url"])
    if not got:
        return out.say("We could not read that file. Please send a JPEG or PNG photo (or PDF) under 5 MB. " + DOC_PROMPT[missing[0]])
    data, ctype = got
    kind = missing[0]
    async with _gw() as http:
        r = await http.post(f"/v1/register/{s['app_id']}/documents", files={kind: (f"{kind}.bin", data, ctype)},
                            headers={"X-Registration-Token": s["token"] or "", "X-Forwarded-For": s["ctx"]["ip"]})
    if r.status_code != 200:
        return out.say(_err(r)[1] + " Please try again.")
    s["data"]["_missing"] = r.json().get("missingDocuments", [])
    if s["data"]["_missing"]:
        out.say("Got it ✅")
        _prompt_document(out, s)
    else:
        out.say("Got it ✅ All documents received.")
        _review(out, s)


def _review(out: Out, s: dict):
    d = s["data"]
    s["state"] = "review"
    idnum = d["id_number"]
    out.ask("Please check your details:\n"
            f"*{d['first_name']} {d['last_name']}*, born {d['dob']}\n"
            f"ID: {'•••' + idnum[-4:]}\n"
            f"Lives in: {d['street']}, {d['district']}\n"
            f"Next of kin: {d['kin_name']} ({d['kin_rel']})\n\n"
            "Submit your application?", ("submit", "Submit"), ("restart", "Start over"))


async def _on_review(out, s, msg, phone, digits):
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    if cmd in ("restart", "start over"):
        _reset(s)
        return welcome(out, s, False)
    if cmd not in ("submit", "yes", "1"):
        return out.ask("Submit your application?", ("submit", "Submit"), ("restart", "Start over"))
    d = s["data"]
    # The application needs a PIN and device for the member app. The member never types a PIN into a chat,
    # so this one is random and unknown to everyone; the member sets a real PIN with a staff-issued
    # activation code when they install the app (README: Enrolment).
    pin = next(p for p in (f"{secrets.randbelow(10000):04d}" for _ in range(200)) if _pin_ok(p))
    body = {"acceptTerms": d["terms"], "acceptPrivacy": True, "acceptRules": True, "pin": pin,
            "deviceKey": secrets.token_urlsafe(32), "deviceName": "WhatsApp"}
    async with _gw() as http:
        r = await http.post(f"/v1/register/{s['app_id']}/submit", json=body,
                            headers={"X-Registration-Token": s["token"] or "", "X-Forwarded-For": s["ctx"]["ip"]})
    if r.status_code == 200:
        j = r.json()
        if j.get("token"):                         # restricted session issued with the PIN; we never use it
            store().delete_session(j["token"])
        ref = s["app_id"][-8:].upper()
        s.update(state="submitted", token=None, data={})
        return out.say(f"🎉 Application received. Reference *{ref}*.\nStatus: *pending review*. We will message you here "
                       "and by SMS when it is decided. Reply STATUS any time.")
    code, message = _err(r)
    if code == "terms_outdated":
        s["state"] = "consent"
        out.say("Our membership terms were updated. Please read and accept them again.")
        return _ask_consent(out)
    if code in ("not_eligible", "duplicate"):
        _reset(s)
        return out.say(message + "\nReply MENU to go back.")
    out.say(message)


def _pin_ok(pin: str) -> bool:
    from ..deps import check_new_pin
    try:
        check_new_pin(pin)
        return True
    except ApiError:
        return False


async def _on_submitted(out, s, msg, phone, digits):
    app = _latest_application(phone)
    member = _member_for(phone)
    if member:
        return _member_menu(out, s, member)
    if not app:
        return welcome(out, s, False)
    st = app["status"]
    if st in ("submitted", "verified"):
        out.say("Your application is *pending review*. We will message you here and by SMS when it is decided.")
    elif st == "info_requested":
        info = json.loads(app["info_request"] or "{}")
        out.say("We need a bit more from you: " + (info.get("message") or "please contact the Scheme office.")
                + "\nPlease send the extra information through the website or visit the Scheme office.")
    elif st == "rejected":
        out.say("We are sorry, your application was not approved." +
                (f" Reason: {app['decision_reason']}" if app["decision_reason"] else "")
                + "\nPlease contact the Scheme office if you have questions.")
    else:
        return welcome(out, s, False)
    s["state"] = "submitted"


# ---------------------------------------------------------------- member menu: balances and payments

async def _on_menu(out, s, msg, phone, digits):
    member = _member_for(phone)
    if not member:
        return await _home(out, s, phone, digits)
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    cid = member["client_id"]
    if cmd in ("balances", "my balances", "balance", "2"):
        return await _balances(out, cid, digits)
    if cmd in ("pay", "pay now", "1"):
        return await _pay_start(out, s, cid, digits)
    if cmd in ("deposit", "deposit savings", "3"):
        s["data"] = {"purpose": "savings_deposit", "label": "Savings deposit"}
        s["state"] = "pay_amount"
        return out.say("How much would you like to save? Send the amount in shillings, e.g. 20000.")
    _member_menu(out, s, member)


async def _balances(out: Out, cid: int, digits: str):
    if not cfg().balances:
        return out.say("For your security, balances are not shown on WhatsApp. Please use the Zera app or website.")
    r = await _as_member(cid, digits, "GET", "/v1/obligations")
    if r.status_code != 200:
        return out.say(_err(r)[1])
    o = r.json()
    sh, sv, sub, jf = o.get("shares", {}), o.get("savings", {}), o.get("subscription", {}), o.get("joiningFee", {})
    rs = await _as_member(cid, digits, "GET", "/v1/savings/summary")
    total = rs.json().get("totalBalance") if rs.status_code == 200 else None
    lines = [f"*{o.get('name', 'Member')}* · {o.get('memberNo', '')}",
             f"Savings balance: {money(total)}" if total is not None else "Savings balance: unavailable",
             f"Shares: {sh.get('held', 0)} (worth {money(sh.get('value', (sh.get('held', 0) or 0) * (sh.get('unitPrice') or 0)))})",
             f"This month's savings: {money(sv.get('thisMonth'))} of {money(sv.get('monthlyMinimum'))} minimum",
             f"Annual subscription: {str(sub.get('status', '—')).replace('_', ' ')}",
             f"Joining fee: {str(jf.get('status', '—')).replace('_', ' ')}"]
    out.say("\n".join(lines) + "\n\nReply PAY to make a payment or MENU for the menu.")


async def _pay_start(out: Out, s: dict, cid: int, digits: str):
    r = await _as_member(cid, digits, "GET", "/v1/obligations")
    if r.status_code != 200:
        return out.say(_err(r)[1])
    cfgv = scheme.get()
    opts = []
    for a in r.json().get("actions", []):
        amt = int(a.get("amount") or 0)
        if a["kind"] == "joining_fee" and amt > 0:
            opts.append({"purpose": "joining_fee", "amount": amt, "label": "Joining fee"})
        elif a["kind"] == "annual_subscription" and amt > 0:
            opts.append({"purpose": "annual_subscription", "amount": amt, "label": "Annual subscription"})
        elif a["kind"] == "shares" and amt > 0:
            opts.append({"purpose": "share_purchase", "amount": amt, "label": f"{a['shares']} share(s)"})
        elif a["kind"] == "savings" and amt > 0:
            opts.append({"purpose": "savings_deposit", "amount": amt, "label": "This month's savings"})
    unit = int(cfgv["shares"]["unitPrice"])
    opts.append({"purpose": "savings_deposit", "amount": None, "label": "Savings (other amount)"})
    opts.append({"purpose": "share_purchase", "amount": None, "label": f"Buy shares (UGX {unit:,} each)", "unit": unit})
    s["state"], s["data"] = "pay_choose", {"options": opts}
    out.say("What would you like to pay? Reply with a number:\n" +
            "\n".join(f"{i + 1}. {o['label']}" + (f" — {money(o['amount'])}" if o["amount"] else "") for i, o in enumerate(opts)))


async def _on_pay_choose(out, s, msg, phone, digits):
    opts = s["data"].get("options", [])
    raw = msg["text"].strip()
    if not (raw.isdigit() and 1 <= int(raw) <= len(opts)):
        return out.say(f"Please reply with a number from 1 to {len(opts)}, or MENU to go back.")
    o = opts[int(raw) - 1]
    s["data"] = {k: v for k, v in o.items()}
    if o["amount"] is None:
        s["state"] = "pay_amount"
        return out.say("How many shares?" if o.get("unit") else "How much? Send the amount in shillings, e.g. 20000.")
    await _ask_payer(out, s, phone, digits)


async def _on_pay_amount(out, s, msg, phone, digits):
    raw = re.sub(r"[,\s]|ugx", "", msg["text"].lower())
    if not raw.isdigit() or int(raw) <= 0:
        return out.say("Please send a whole number, e.g. 20000.")
    n = int(raw)
    if s["data"].get("unit"):
        if n > 1000:
            return out.say("Please send the *number of shares*, e.g. 2.")
        s["data"]["amount"] = n * s["data"]["unit"]
        s["data"]["label"] = f"{n} share(s)"
    else:
        s["data"]["amount"] = n
    await _ask_payer(out, s, phone, digits)


async def _ask_payer(out: Out, s: dict, phone: str, digits: str):
    from ..momo import network_for, normalize_msisdn
    s["state"] = "pay_payer"
    ms = normalize_msisdn(phone)
    net = network_for(ms) if ms else None
    s["data"]["payer"] = ms if net else None
    if net:
        out.ask(f"Pay *{money(s['data']['amount'])}* for {s['data']['label']} from your *{net.upper()}* number ending "
                f"{ms[-3:]}?", ("yes", "Yes, this number"), ("other", "Another number"), ("cancel", "Cancel"))
    else:
        s["state"] = "pay_number"
        out.say("Which *MTN or Airtel Money number* will you pay from? e.g. 0772 123456")


async def _on_pay_payer(out, s, msg, phone, digits):
    cmd = (msg["button_id"] or msg["text"]).strip().lower()
    if cmd in ("yes", "yes, this number", "1") and s["data"].get("payer"):
        return await _pay_go(out, s, phone, digits, msg)
    if cmd in ("other", "another number", "2"):
        s["state"] = "pay_number"
        return out.say("Which *MTN or Airtel Money number* will you pay from? e.g. 0772 123456")
    if cmd in ("cancel", "no", "3"):
        member = _member_for(phone)
        out.say("Cancelled. Nothing was charged.")
        return _member_menu(out, s, member) if member else None
    out.ask("Pay from this number?", ("yes", "Yes, this number"), ("other", "Another number"), ("cancel", "Cancel"))


async def _on_pay_number(out, s, msg, phone, digits):
    from ..momo import network_for, normalize_msisdn
    ms = normalize_msisdn(msg["text"])
    if not ms or not network_for(ms):
        return out.say("That is not a valid MTN or Airtel number. Please send it like 0772 123456, or MENU to go back.")
    s["data"]["payer"] = ms
    await _pay_go(out, s, phone, digits, msg)


async def _pay_go(out: Out, s: dict, phone: str, digits: str, msg: dict):
    from ..momo import network_for
    member = _member_for(phone)
    if not member:
        return await _home(out, s, phone, digits)
    d = s["data"]
    key = ("wa" + (msg.get("id") or secrets.token_hex(8)))[:64].ljust(8, "0")
    body = {"purpose": d["purpose"], "amount": int(d["amount"]), "channel": network_for(d["payer"]), "payer": d["payer"],
            "idempotencyKey": key}
    r = await _as_member(member["client_id"], digits, "POST", "/v1/payments", json=body)
    if r.status_code != 200:
        code, message = _err(r)
        out.say(f"We could not start that payment: {message}")
        return _member_menu(out, s, member)
    p = r.json()
    if p["status"] in ("failed", "expired"):
        out.say(f"The payment did not start: {p.get('failureReason') or p.get('message')}. No money was taken.")
        return _member_menu(out, s, member)
    _exec("INSERT OR REPLACE INTO whatsapp_watch (intent_id, client_id, phone, created_at) VALUES (?,?,?,?)",
          (p["id"], member["client_id"], digits, now()))
    out.say(f"📲 Check your phone: approve the *{money(p['amount'])}* request with your mobile-money PIN. "
            f"Reference *{p['reference']}*.\nWe will confirm here when it is received. "
            "We never ask for your PIN in this chat.")
    s.update(state="menu", data={})


async def _pay_status(out: Out, cid: int, digits: str):
    r = await _as_member(cid, digits, "GET", "/v1/payments", params={"limit": 1})
    items = (r.json().get("items") if r.status_code == 200 and isinstance(r.json(), dict) else r.json()) if r.status_code == 200 else []
    if not items:
        return out.say("You have no recent payments. Reply PAY to make one.")
    p = items[0]
    out.say(f"Latest payment *{p['reference']}*: {money(p['amount'])} for {p['purpose'].replace('_', ' ')}. {p['message'] or p['status']}")


# ---------------------------------------------------------------- payment results (background job)

TERMINAL_OK = ("posted",)
TERMINAL_BAD = ("failed", "expired", "reversed")


async def _watch_job():
    """Tell members how their payment ended. Runs every few seconds when GATEWAY_JOBS=true."""
    if not cfg().configured:
        return
    rows = []
    with store().conn() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM whatsapp_watch ORDER BY created_at LIMIT 50")]
    for w in rows:
        r = await _as_member(w["client_id"], w["phone"], "GET", f"/v1/payments/{w['intent_id']}")
        gone = r.status_code == 404 or now() - w["created_at"] > 24 * 3600
        if r.status_code == 200:
            p = r.json()
            if p["status"] in TERMINAL_OK:
                msg = (f"✅ *Payment received*: {money(p['amount'])} for {p['purpose'].replace('_', ' ')}.\n"
                       f"Reference {p['reference']}" + (f", receipt {p['receiptNo']}" if p.get("receiptNo") else "")
                       + ".\nReply MENU for more.")
            elif p["status"] in TERMINAL_BAD:
                msg = (f"❌ Your payment {p['reference']} was not completed. No money was taken from you."
                       + (f" {p['failureReason']}" if p.get("failureReason") else "") + "\nReply PAY to try again.")
            else:
                msg = None
            if msg:
                out = Out(w["phone"])
                out.say(msg)
                await out.flush()
                gone = True
        if gone:
            _exec("DELETE FROM whatsapp_watch WHERE intent_id=?", (w["intent_id"],))


JOBS = [Job("whatsapp_payment_watch", 10, _watch_job)]


# ---------------------------------------------------------------- webhooks

async def _process(messages: list[dict]):
    for m in messages:
        with store().conn() as c:
            try:
                c.execute("INSERT INTO whatsapp_inbound (message_id, at) VALUES (?,?)",
                          (m["id"] or uuid.uuid4().hex, now()))
            except Exception:  # noqa: BLE001 -- UNIQUE: the provider retried a message we already handled
                continue
        await handle(m)


@router.post("/v1/whatsapp/webhook/{token}/inbound")
async def inbound(token: str, request: Request, background: BackgroundTasks):
    if not _token_ok(token, "inbound"):
        raise ApiError(404, "not_found", "Not found.")
    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse({"ok": True})
    msgs = parse_inbound(payload)
    background.add_task(_process, msgs)
    return {"ok": True, "received": len(msgs)}


@router.post("/v1/whatsapp/webhook/{token}/status")
async def status_callback(token: str, request: Request):
    if not _token_ok(token, "status"):
        raise ApiError(404, "not_found", "Not found.")
    try:
        payload = await request.json()
    except ValueError:
        return {"ok": True}
    n = 0
    for m in payload if isinstance(payload, list) else [payload]:
        s = (m or {}).get("messageStatus") if isinstance(m, dict) and m.get("event") == "MESSAGE_STATUS" else None
        if s and s.get("messageId") and str(s.get("status", "")).upper() in ("SENT", "DELIVERED", "READ", "FAILED"):
            _exec("""INSERT INTO whatsapp_status (message_id, status, at) VALUES (?,?,?)
                     ON CONFLICT(message_id) DO UPDATE SET status=excluded.status, at=excluded.at""",
                  (str(s["messageId"])[:80], str(s["status"]).lower(), now()))
            n += 1
    return {"ok": True, "updated": n}


@router.get("/v1/admin/whatsapp/callbacks")
async def callbacks(staff: str = Depends(staff_with("READ_CLIENT"))):
    """The two paths to paste into the LipaChat dashboard (they are secrets: they authenticate LipaChat)."""
    c = cfg()
    if not c.configured:
        raise ApiError(503, "not_configured", "Set WA_WEBHOOK_SECRET (16+ characters), LIPACHAT_API_KEY and LIPACHAT_FROM.")
    store().audit(staff, "whatsapp_callbacks_viewed", None, None)
    return {"inbound": f"/v1/whatsapp/webhook/{webhook_token(c.secret, 'inbound')}/inbound",
            "status": f"/v1/whatsapp/webhook/{webhook_token(c.secret, 'status')}/status",
            "note": "Prefix with the public address of the gateway, e.g. https://<host>/mobile/api"}
