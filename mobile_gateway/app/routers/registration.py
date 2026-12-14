"""Member self-registration, applicant sessions, staff review and membership status (workstream A).

Lifecycle (docs/zera/PLATFORM.md): applied -> otp_verified -> submitted -> (verified) -> active <-> suspended,
with rejected from submitted / verified, and info_requested when staff ask the applicant for more.

Public routes are throttled per IP and per OTP destination. OTP codes, PINs and registration tokens are
stored only as hashes and never logged. ID numbers and phone numbers are masked in logs and never put
in URLs. Every staff view or change is written to the gateway audit trail.

Public helpers for other modules (import from here, nothing else):
  applicant_ctx  -- FastAPI dependency: a session of an applicant (pending approval) or an active member
  is_suspended(client_id) -> bool
  account_status(client_id) -> "pending" | "verified" | "active" | "suspended" | "rejected" | None
"""

import asyncio
import collections
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, datetime
from email.message import EmailMessage
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from .. import scheme
from ..config import get_settings
from ..deps import (
    ApiError,
    MemberContext,
    awaiting_approval,
    check_new_pin,
    check_pin,
    client_ip,
    core,
    hash_pin,
    now,
    sha256,
    staff_with,
    store,
    throttle,
    today_local,
    verify_pin,
)
from ..fineract import FineractError

log = logging.getLogger("gateway.registration")
router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS registration_applications (
    id                TEXT PRIMARY KEY,           -- app_<hex>, unguessable, shown to the applicant
    kind              TEXT NOT NULL,              -- individual
    status            TEXT NOT NULL,              -- applied|otp_verified|submitted|verified|info_requested|active|rejected
    channel           TEXT NOT NULL,              -- sms|email (OTP channel)
    phone             TEXT,                       -- E.164
    email             TEXT,
    otp_hash          TEXT,
    otp_expires_at    INTEGER,
    otp_attempts      INTEGER NOT NULL DEFAULT 0,
    otp_sent_at       INTEGER,
    token_hash        TEXT,
    token_expires_at  INTEGER,
    details           TEXT,                       -- JSON personal details (normalised)
    id_key            TEXT,                       -- sha256 of country:type:number, for duplicate checks
    client_id         INTEGER UNIQUE,
    account_no        TEXT,
    category          TEXT,                       -- ordinary|founder
    founder_confirmed INTEGER NOT NULL DEFAULT 0,
    terms_version     TEXT,
    terms_accepted_at INTEGER,
    terms_ip          TEXT,
    privacy_accepted  INTEGER,
    rules_accepted    INTEGER,
    eligibility       TEXT,                       -- JSON checks at last submit
    warnings          TEXT,                       -- JSON list of setup warnings
    progress          TEXT,                       -- JSON of completed Fineract steps (resumable)
    info_request      TEXT,                       -- JSON {message, documents, by, at}
    verified_by       TEXT,
    verified_at       INTEGER,
    verified_note     TEXT,
    decided_by        TEXT,
    decided_at        INTEGER,
    decision_reason   TEXT,
    savings_id        INTEGER,
    share_account_id  INTEGER,
    created_ip        TEXT,
    created_at        INTEGER NOT NULL,
    submitted_at      INTEGER,
    updated_at        INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS registration_applications_status ON registration_applications (status, created_at);
CREATE INDEX IF NOT EXISTS registration_applications_phone ON registration_applications (phone);
CREATE INDEX IF NOT EXISTS registration_applications_idkey ON registration_applications (id_key);
CREATE TABLE IF NOT EXISTS registration_documents (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id  TEXT NOT NULL,
    kind            TEXT NOT NULL,                -- id_front|id_back|passport|selfie|other
    filename        TEXT NOT NULL,
    content_type    TEXT NOT NULL,
    size            INTEGER NOT NULL,
    sha256          TEXT NOT NULL,
    content         BLOB NOT NULL,
    fineract_doc_id INTEGER,
    replaced        INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS registration_documents_app ON registration_documents (application_id);
CREATE TABLE IF NOT EXISTS registration_member_status (
    client_id          INTEGER PRIMARY KEY,
    status             TEXT NOT NULL,             -- active|suspended
    reason             TEXT,
    changed_by         TEXT,
    changed_at         INTEGER NOT NULL,
    prev_member_status TEXT                       -- members.status before suspension, restored on reactivation
);
CREATE TABLE IF NOT EXISTS registration_status_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id      INTEGER,
    application_id TEXT,
    status         TEXT NOT NULL,
    reason         TEXT,
    actor          TEXT NOT NULL,
    at             INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS registration_status_log_client ON registration_status_log (client_id, at);
"""

# ---------------------------------------------------------------- settings

DEFAULT_COUNTRIES = "UG,KE,TZ,RW,GB,US,AE,ZA"

# ISO 3166 alpha-2 -> E.164 calling code, for the phone allowlist. +1 (US) also covers Canada and the Caribbean.
CALLING_CODES = {
    "UG": "256", "KE": "254", "TZ": "255", "RW": "250", "BI": "257", "SS": "211", "CD": "243", "ET": "251",
    "SO": "252", "NG": "234", "GH": "233", "ZA": "27", "ZM": "260", "ZW": "263", "MW": "265", "GB": "44",
    "IE": "353", "US": "1", "CA": "1", "AE": "971", "SA": "966", "QA": "974", "IN": "91", "CN": "86",
    "DE": "49", "FR": "33", "NL": "31", "SE": "46", "NO": "47", "DK": "45", "AU": "61", "NZ": "64",
    "BE": "32", "CH": "41", "IT": "39", "ES": "34",
}


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class RegSettings:
    otp_ttl: int
    otp_attempts: int
    otp_resend_seconds: int
    otp_per_destination_hour: int
    token_ttl: int
    max_upload: int
    phone_countries: tuple
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    brand: str

    @classmethod
    def from_env(cls) -> "RegSettings":
        env = os.environ.get
        countries = tuple(c.strip().upper() for c in env("REGISTRATION_PHONE_COUNTRIES", DEFAULT_COUNTRIES).split(",")
                          if c.strip().upper() in CALLING_CODES)
        return cls(
            otp_ttl=_int_env("REGISTRATION_OTP_TTL_SECONDS", 600),
            otp_attempts=_int_env("REGISTRATION_OTP_ATTEMPTS", 5),
            otp_resend_seconds=_int_env("REGISTRATION_OTP_RESEND_SECONDS", 60),
            otp_per_destination_hour=_int_env("REGISTRATION_OTP_PER_DESTINATION_HOUR", 5),
            token_ttl=_int_env("REGISTRATION_TOKEN_TTL_SECONDS", 7200),
            max_upload=_int_env("REGISTRATION_MAX_UPLOAD_BYTES", 5 * 1024 * 1024),
            phone_countries=countries or ("UG",),
            smtp_host=env("SMTP_HOST", ""),
            smtp_port=_int_env("SMTP_PORT", 587),
            smtp_user=env("SMTP_USER", ""),
            smtp_password=env("SMTP_PASSWORD", ""),
            smtp_from=env("SMTP_FROM", ""),
            brand=env("REGISTRATION_BRAND", "") or scheme.get()["brand"]["name"],
        )


def cfg() -> RegSettings:
    return RegSettings.from_env()


# In-memory throttles (one gateway process; see Dockerfile).
_ip_hits: dict = collections.defaultdict(collections.deque)
_dest_hits: dict = collections.defaultdict(collections.deque)
_verify_hits: dict = collections.defaultdict(collections.deque)
_login_hits: dict = collections.defaultdict(collections.deque)
_token_hits: dict = collections.defaultdict(collections.deque)
_locks: dict = collections.defaultdict(asyncio.Lock)
# Tests inject an httpx.MockTransport for the alerts service here.
alerts_transport: httpx.AsyncBaseTransport | None = None


def reset_limits() -> None:
    for bucket in (_ip_hits, _dest_hits, _verify_hits, _login_hits, _token_hits, _locks):
        bucket.clear()


# ---------------------------------------------------------------- small helpers

DOC_KINDS = ("id_front", "id_back", "passport", "selfie", "other")
DOC_ALIASES = {"photo": "selfie"}
DOC_LABELS = {"id_front": "ID (front)", "id_back": "ID (back)", "passport": "Passport", "selfie": "Photo / selfie",
              "other": "Other document"}
EDITABLE = ("otp_verified", "info_requested")
QUEUE = ("submitted", "verified", "info_requested")
DATE_FMT = {"locale": "en", "dateFormat": "yyyy-MM-dd"}
DECIDE = ("ACTIVATE_CLIENT", "ACTIVATE_CLIENT_CHECKER")


def normalize_phone(raw: str | None, countries=("UG",)) -> str | None:
    """E.164 (+...) for a Ugandan mobile in any common form, or an international number of an allowed country."""
    compact = re.sub(r"[\s().-]", "", raw or "")
    intl = False
    if compact.startswith("+"):
        intl, compact = True, compact[1:]
    elif compact.startswith("00"):
        intl, compact = True, compact[2:]
    if not re.fullmatch(r"\d{7,15}", compact):
        return None
    if not intl:
        if len(compact) == 10 and compact.startswith("0"):
            compact = "256" + compact[1:]
        elif len(compact) == 9:
            compact = "256" + compact
        elif not compact.startswith("256"):
            return None
    if compact.startswith("2560") and len(compact) == 13:
        compact = "256" + compact[4:]
    if compact.startswith("256"):
        return "+" + compact if "UG" in countries and re.fullmatch(r"256[37]\d{8}", compact) else None
    for iso in countries:
        code = CALLING_CODES.get(iso)
        if iso != "UG" and code and compact.startswith(code) and 8 <= len(compact) <= 15 \
                and len(compact) - len(code) >= 6:
            return "+" + compact
    return None


def normalize_email(raw: str | None) -> str | None:
    value = (raw or "").strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^@\s]{1,64}@[^@\s]+\.[a-z]{2,24}", value):
        return None
    return value


def mask_phone(phone: str | None) -> str:
    phone = phone or ""
    return (phone[:4] + "•••" + phone[-3:]) if len(phone) > 7 else "•••"


def mask_email(email: str | None) -> str:
    local, _, domain = (email or "").partition("@")
    return f"{local[:1]}•••@{domain}" if domain else "•••"


def mask_id(number: str | None) -> str:
    number = number or ""
    return "•••" + number[-4:] if len(number) > 4 else "•••"


def _kampala_now() -> str:
    return datetime.now(ZoneInfo(get_settings().tenant_tz)).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> date:
    return date.fromisoformat(today_local())


def _age(dob: date, today: date) -> int:
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _norm_member_no(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    return digits.lstrip("0") or ("0" if digits else "")


def _sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:5] == b"%PDF-":
        return "application/pdf"
    return None


EXT = {"image/jpeg": "jpg", "image/png": "png", "application/pdf": "pdf"}


# ---------------------------------------------------------------- persistence

def _one(sql: str, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchone()


def _all(sql: str, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchall()


def _exec(sql: str, args=()):
    with store().conn() as c:
        return c.execute(sql, args)


def _app(app_id: str):
    if not re.fullmatch(r"app_[0-9a-f]{20}", app_id or ""):
        return None
    return _one("SELECT * FROM registration_applications WHERE id=?", (app_id,))


def _update(app_id: str, **fields):
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    _exec(f"UPDATE registration_applications SET {cols} WHERE id=?", (*fields.values(), app_id))


def _app_for_client(client_id: int):
    return _one("SELECT * FROM registration_applications WHERE client_id=?", (client_id,))


def _docs(app_id: str, include_replaced: bool = False):
    sql = ("SELECT id, application_id, kind, filename, content_type, size, sha256, fineract_doc_id, replaced, created_at "
           "FROM registration_documents WHERE application_id=?")
    if not include_replaced:
        sql += " AND replaced=0"
    return _all(sql + " ORDER BY id", (app_id,))


def _log_status(client_id, app_id, status: str, reason: str | None, actor: str):
    _exec("INSERT INTO registration_status_log (client_id, application_id, status, reason, actor, at) VALUES (?,?,?,?,?,?)",
          (client_id, app_id, status, (reason or "")[:500] or None, actor, now()))


def is_suspended(client_id: int) -> bool:
    """True while staff have suspended this member. Suspended members cannot log in or pay."""
    try:
        row = _one("SELECT status FROM registration_member_status WHERE client_id=?", (int(client_id),))
    except KeyError:  # store not configured
        return False
    return bool(row and row["status"] == "suspended")


def _account_status_of(app) -> str:
    if app["client_id"] and is_suspended(app["client_id"]):
        return "suspended"
    return {"verified": "verified", "active": "active", "rejected": "rejected"}.get(app["status"], "pending")


def account_status(client_id: int) -> str | None:
    """Member-facing account status for a client created by registration, or None if unknown here."""
    if is_suspended(client_id):
        return "suspended"
    app = _app_for_client(int(client_id))
    return _account_status_of(app) if app else None


# ---------------------------------------------------------------- outbound: alerts service and SMTP

async def _alerts_post(path: str, payload: dict) -> httpx.Response | None:
    s = get_settings()
    if not (s.alerts_url and s.alerts_service_key):
        return None
    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0), transport=alerts_transport,
                                 headers={"X-Alerts-Service-Key": s.alerts_service_key}) as c:
        return await c.post(s.alerts_url + path, json=payload)


async def notify(kind: str, client_id: int, key: str, phone: str | None, context: dict | None = None):
    """Best-effort lifecycle alert (types in alerts/src/templates.js). Never pass codes, PINs or ID numbers."""
    if not phone:
        return
    ctx = {k: v for k, v in (context or {}).items()
           if k in ("memberName", "reference", "amount", "account", "date") and v not in (None, "")}
    try:
        res = await _alerts_post("/v1/events", {"type": kind, "idempotencyKey": key[:100], "memberId": str(client_id),
                                                "phone": phone, "context": ctx})
        if res is not None and res.status_code >= 300:
            log.warning("alert %s for member %s rejected: HTTP %s", kind, client_id, res.status_code)
    except Exception as exc:  # never let an alert affect the workflow
        log.warning("alert %s for member %s not sent: %s", kind, client_id, exc.__class__.__name__)


async def _send_sms_otp(app_id: str, phone: str, code: str, purpose: str) -> str:
    try:
        res = await _alerts_post("/v1/otp", {"phone": phone, "purpose": purpose, "code": code})
    except httpx.HTTPError as exc:
        log.warning("otp sms for %s not sent: %s", app_id, exc.__class__.__name__)
        raise ApiError(502, "otp_not_sent", "We could not send the code just now. Try again shortly.")
    if res is None:
        log.warning("otp sms for %s not sent: sms not configured (ALERTS_URL / ALERTS_SERVICE_KEY)", app_id)
        return "not_configured"
    if res.status_code == 429:
        raise ApiError(429, "too_many_requests", "Too many codes were sent to this number. Try again in an hour.")
    if res.status_code >= 300:
        log.warning("otp sms for %s rejected: HTTP %s", app_id, res.status_code)
        raise ApiError(502, "otp_not_sent", "We could not send the code to this number. Check it and try again.")
    body = res.json() if res.content else {}
    return "sent" if body.get("status") == "sent" else str(body.get("status") or "sent")


def _smtp_send(c: RegSettings, msg: EmailMessage):
    context = ssl.create_default_context()
    if c.smtp_port == 465:
        with smtplib.SMTP_SSL(c.smtp_host, c.smtp_port, context=context, timeout=15) as smtp:
            if c.smtp_user:
                smtp.login(c.smtp_user, c.smtp_password)
            smtp.send_message(msg)
        return
    with smtplib.SMTP(c.smtp_host, c.smtp_port, timeout=15) as smtp:
        smtp.starttls(context=context)
        if c.smtp_user:
            smtp.login(c.smtp_user, c.smtp_password)
        smtp.send_message(msg)


async def _send_email_otp(app_id: str, email: str, code: str, purpose: str) -> str:
    c = cfg()
    if not (c.smtp_host and c.smtp_from):
        log.warning("otp email for %s not sent: email not configured (SMTP_HOST / SMTP_FROM)", app_id)
        return "not_configured"
    msg = EmailMessage()
    msg["Subject"] = f"{c.brand} verification code"
    msg["From"] = c.smtp_from
    msg["To"] = email
    minutes = max(1, c.otp_ttl // 60)
    msg.set_content(f"Your {c.brand} verification code is {code}.\n\nIt expires in {minutes} minutes. "
                    "Never share this code with anyone, including Scheme staff.\n\n"
                    "If you did not ask for this code, ignore this email.")
    try:
        await asyncio.to_thread(_smtp_send, c, msg)
    except Exception as exc:
        log.warning("otp email for %s not sent: %s", app_id, exc.__class__.__name__)
        raise ApiError(502, "otp_not_sent", "We could not send the code by email. Try again shortly.")
    return "sent"


async def deliver_otp(app_id: str, channel: str, destination: str, code: str, purpose: str = "registration") -> str:
    """Send a one-time code. Returns "sent" or "not_configured" (dev). Tests replace this function."""
    if channel == "email":
        return await _send_email_otp(app_id, destination, code, purpose)
    return await _send_sms_otp(app_id, destination, code, purpose)


# ---------------------------------------------------------------- Fineract helpers

async def fx_put(path: str, body: dict):
    return await core().put(path, body)


async def fx_upload(path: str, name: str, description: str, filename: str, content: bytes, content_type: str):
    """Multipart upload (Fineract documents API)."""
    return await core().upload(path, {"name": name, "description": description}, filename, content, content_type)


async def fx_client_search(text: str) -> list[dict]:
    """Fineract POST /v2/clients/search (account no, name, external id, mobile, ID number; substring match).
    The search text travels in the body, so phone and ID numbers never appear in a URL or an access log."""
    data = await core().post_v2("/clients/search", {"request": {"text": text}, "page": 0, "size": 50})
    return [h for h in (data.get("content") if isinstance(data, dict) else data) or [] if isinstance(h, dict)]


def _closed(hit: dict) -> bool:
    status = json.dumps(hit.get("status") or "").lower()
    return any(w in status for w in ("reject", "withdraw", "closed"))


def _match_option(options, *needles) -> int | None:
    for opt in options or []:
        name = str(opt.get("name") or "").lower().replace("_", " ")
        if any(n in name for n in needles):
            return opt.get("id")
    return None


async def _dt_add(table: str, client_id: int, row: dict, warnings: list):
    body = {k: v for k, v in row.items() if v not in (None, "")}
    body.update(locale="en", dateFormat="yyyy-MM-dd", dateTimeFormat="yyyy-MM-dd HH:mm:ss")
    try:
        await core().post(f"/datatables/{table}/{int(client_id)}", body)
        return True
    except FineractError as exc:
        warnings.append(f"{table}: {exc.message}")
        log.warning("datatable %s row for client %s not written: %s", table, client_id, exc.status)
        return False


async def status_row(client_id: int, status: str, reason: str | None, actor: str, app_id: str | None,
                     warnings: list | None = None):
    """Append an m_member_status datatable row (best effort) and the gateway status log."""
    _log_status(client_id, app_id, status, reason, actor)
    if client_id:
        await _dt_add("m_member_status", client_id, {
            "status": status, "reason": (reason or "")[:500], "changed_by": actor[:100],
            "changed_at": _kampala_now(), "application_ref": app_id}, warnings if warnings is not None else [])


async def _client_note(client_id: int, text: str, warnings: list):
    try:
        await core().post(f"/clients/{int(client_id)}/notes", {"note": text[:1000]})
    except FineractError as exc:
        warnings.append(f"note: {exc.message}")


# ---------------------------------------------------------------- applicant session dependency

def _session_or_401(token: str, x_device_key: str):
    s, st = get_settings(), store()
    sess = st.session(token) if token else None
    t = now()
    if (not sess or sess["last_seen_at"] < t - s.session_idle_seconds
            or sess["created_at"] < t - s.session_max_seconds
            or not secrets.compare_digest(sess["device_hash"], sha256(x_device_key or ""))):
        if sess:
            st.delete_session(token)
        raise ApiError(401, "session_expired", "Your session has ended. Enter your PIN to continue.")
    return sess


async def applicant_ctx(request: Request, authorization: str = Header(default=""),
                        x_device_key: str = Header(default="")) -> MemberContext:
    """Like member_ctx, but also admits applicants whose membership is pending approval.
    Use it only on routes an applicant may reach (status, profile, joining-fee payment)."""
    st = store()
    token = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    sess = _session_or_401(token, x_device_key)
    member = st.member(sess["client_id"])
    if member and is_suspended(member["client_id"]):
        st.delete_session(token)
        raise ApiError(423, "suspended", "Your membership is suspended. Contact the Scheme office.")
    if not member or member["status"] not in ("applicant", "active"):
        st.delete_session(token)
        raise ApiError(423, "locked", "This account cannot sign in. Contact the Scheme office.")
    st.touch_session(token)
    return MemberContext(member, token, client_ip(request))


async def _authorise(app_id: str, request: Request, token: str, authorization: str, device_key: str):
    """Registration token (before submit) or the applicant's own session (after)."""
    ip = client_ip(request)
    throttle(_token_hits, ip, 120, 600, "Too many requests from this network. Wait a few minutes.")
    app = _app(app_id)
    if not app:
        raise ApiError(404, "not_found", "Application not found.")
    if token:
        if (app["token_hash"] and hmac.compare_digest(app["token_hash"], sha256(token))
                and (app["token_expires_at"] or 0) > now()):
            return app
        raise ApiError(401, "registration_expired",
                       "Your registration session has ended. Request a new code to continue.")
    if authorization:
        ctx = await applicant_ctx(request, authorization, device_key)
        if app["client_id"] == ctx.client_id:
            return app
        raise ApiError(404, "not_found", "Application not found.")
    raise ApiError(401, "registration_expired", "Verify your phone or email to continue.")


# ---------------------------------------------------------------- request bodies

class StartBody(BaseModel):
    kind: Literal["individual"] = "individual"
    phone: str = Field(max_length=24)
    email: str | None = Field(default=None, max_length=254)
    channel: Literal["sms", "email"] = "sms"


class ResendBody(BaseModel):
    channel: Literal["sms", "email"] | None = None


class VerifyBody(BaseModel):
    code: str = Field(max_length=12)


NAME = r"^[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ' .-]{0,59}$"


class Address(BaseModel):
    street: str = Field(min_length=2, max_length=150)
    district: str = Field(min_length=2, max_length=80)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")


class NextOfKin(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    relationship: str = Field(min_length=2, max_length=40)
    phone: str = Field(max_length=24)


class Phaneroo(BaseModel):
    memberNo: str | None = Field(default=None, max_length=40)
    branch: str | None = Field(default=None, max_length=100)


class Identification(BaseModel):
    type: str = Field(pattern=r"^[A-Z_]{2,30}$")
    number: str = Field(min_length=4, max_length=40)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")
    expiry: date | None = None


class Details(BaseModel):
    firstName: str = Field(pattern=NAME)
    middleName: str | None = Field(default=None, pattern=NAME)
    lastName: str = Field(pattern=NAME)
    dateOfBirth: date
    gender: Literal["male", "female"]
    nationality: str = Field(pattern=r"^[A-Za-z]{2}$")
    phone: str = Field(max_length=24)
    email: str | None = Field(default=None, max_length=254)
    residentialAddress: Address
    nextOfKin: NextOfKin
    phaneroo: Phaneroo = Phaneroo()
    referralSource: str | None = Field(default=None, max_length=100)
    memberCategory: Literal["ordinary", "founder"] = "ordinary"
    identification: Identification


class SubmitBody(BaseModel):
    acceptTerms: str = Field(max_length=40)
    acceptPrivacy: bool
    acceptRules: bool
    pin: str | None = Field(default=None, max_length=8)
    deviceKey: str | None = Field(default=None, min_length=32, max_length=128)
    deviceName: str = Field(default="", max_length=80)


class LoginBody(BaseModel):
    applicationId: str | None = Field(default=None, max_length=40)
    phone: str | None = Field(default=None, max_length=24)
    pin: str = Field(max_length=8)
    deviceKey: str = Field(min_length=32, max_length=128)


# ---------------------------------------------------------------- eligibility

def required_documents(details: dict) -> list[str]:
    id_type = (details.get("identification") or {}).get("type")
    if id_type == "PASSPORT":
        need = ["passport"]
    elif id_type == "NATIONAL_ID":
        need = ["id_front", "id_back"]
    else:
        need = ["id_front"]
    return need + ["selfie"]


def missing_documents(details: dict | None, docs) -> list[str]:
    have = {d["kind"] for d in docs}
    if "passport" in have:
        have.add("id_front")
    if not details:
        return ["selfie"]
    return [k for k in required_documents(details) if k not in have and not (k == "passport" and "id_front" in have)]


def eligibility(details: dict, docs, sch: dict | None = None) -> list[dict]:
    sch = sch or scheme.get()
    rules = sch["eligibility"]
    today = _today()
    checks = []

    def add(key, ok, ok_msg, fail_msg):
        checks.append({"check": key, "ok": bool(ok), "message": ok_msg if ok else fail_msg})

    dob = date.fromisoformat(details["dateOfBirth"])
    age = _age(dob, today)
    add("age", age >= int(rules["minAgeYears"]), f"Age {age}.",
        f"Applicants must be at least {rules['minAgeYears']} years old (age {age}).")
    nat = details["nationality"]
    allowed = rules["nationalities"]
    add("nationality", allowed == "any" or nat in (allowed or []), f"Nationality {nat} is accepted.",
        f"Nationality {nat} is not accepted by the Scheme.")
    ugandan = nat == "UG"
    ident = details["identification"]
    types = rules["idTypesUganda"] if ugandan else rules["idTypesForeign"]
    add("id_type", ident["type"] in types, f"{ident['type'].replace('_', ' ').title()} accepted.",
        f"{'Ugandan' if ugandan else 'Foreign'} applicants must use: "
        f"{', '.join(t.replace('_', ' ').title() for t in types)}.")
    expiry = ident.get("expiry")
    add("id_valid", not expiry or date.fromisoformat(expiry) >= today, "Identification is in date.",
        "The identification document has expired.")
    if rules.get("requirePhanerooMembership"):
        add("phaneroo_membership", bool((details.get("phaneroo") or {}).get("memberNo")),
            "Phaneroo membership number given.", "A Phaneroo membership number is required.")
    missing = missing_documents(details, docs)
    add("documents", not missing, "Required documents uploaded.",
        "Upload: " + ", ".join(DOC_LABELS[m] for m in missing) + ".")
    return checks


async def duplicates(app) -> list[dict]:
    """Other applications or Fineract clients with the same ID number or phone."""
    out = []
    details = json.loads(app["details"] or "null") or {}
    if app["id_key"]:
        for row in _all("SELECT id FROM registration_applications WHERE id_key=? AND id<>? AND status IN "
                        "('submitted','verified','info_requested','active')", (app["id_key"], app["id"])):
            out.append({"kind": "id", "source": "application", "applicationId": row["id"]})
    if app["phone"]:
        for row in _all("SELECT id FROM registration_applications WHERE phone=? AND id<>? AND status IN "
                        "('submitted','verified','info_requested','active')", (app["phone"], app["id"])):
            out.append({"kind": "phone", "source": "application", "applicationId": row["id"]})
    number = (details.get("identification") or {}).get("number")
    if number:
        for hit in await fx_client_search(number):
            cid = hit.get("id")
            if not cid or cid == app["client_id"] or _closed(hit):
                continue
            keys = {str(i.get("documentKey") or "").replace(" ", "").upper()
                    for i in await core().get(f"/clients/{int(cid)}/identifiers") or [] if isinstance(i, dict)}
            if number in keys:
                out.append({"kind": "id", "source": "core", "clientId": cid, "name": hit.get("displayName")})
    if app["phone"]:
        queries = [app["phone"]] + (["0" + app["phone"][4:]] if app["phone"].startswith("+256") else [])
        seen = set()
        for q in queries:
            for hit in await fx_client_search(q):
                cid = hit.get("id")
                if not cid or cid == app["client_id"] or cid in seen or _closed(hit):
                    continue
                if normalize_phone(hit.get("mobileNo"), tuple(CALLING_CODES)) != app["phone"]:
                    continue
                seen.add(cid)
                out.append({"kind": "phone", "source": "core", "clientId": cid, "name": hit.get("displayName")})
    return out


# ---------------------------------------------------------------- views

def _doc_view(d, staff_app_id: str | None = None) -> dict:
    v = {"id": d["id"], "kind": d["kind"], "label": DOC_LABELS.get(d["kind"], d["kind"]),
         "contentType": d["content_type"], "size": d["size"], "uploadedAt": d["created_at"],
         "sentToCore": bool(d["fineract_doc_id"])}
    if staff_app_id:
        v["url"] = f"/v1/admin/applications/{staff_app_id}/documents/{d['id']}"
        v["replaced"] = bool(d["replaced"])
    return v


def status_view(app) -> dict:
    details = json.loads(app["details"] or "null")
    docs = _docs(app["id"])
    info = json.loads(app["info_request"] or "null")
    return {
        "applicationId": app["id"],
        "kind": app["kind"],
        "status": app["status"],
        "accountStatus": _account_status_of(app),
        "detailsComplete": details is not None,
        "missingDocuments": missing_documents(details, docs),
        "documents": [_doc_view(d) for d in docs],
        "submittedAt": app["submitted_at"],
        "membershipNumber": app["account_no"] if app["status"] == "active" else None,
        "infoRequest": {"message": info.get("message"), "documents": info.get("documents", [])}
        if info and app["status"] == "info_requested" else None,
        "rejectionReason": app["decision_reason"] if app["status"] == "rejected" else None,
    }


# ---------------------------------------------------------------- public: start / resend / verify

@router.post("/v1/register/start")
async def register_start(body: StartBody, request: Request):
    ip = client_ip(request)
    c = cfg()
    throttle(_ip_hits, ip, 10, 600, "Too many registration attempts from this network. Wait a few minutes.")
    phone = normalize_phone(body.phone, c.phone_countries)
    if not phone:
        raise ApiError(422, "bad_phone", "Enter a valid mobile number, e.g. 0772 123456 or +44 7700 900123.")
    email = None
    if body.email:
        email = normalize_email(body.email)
        if not email:
            raise ApiError(422, "bad_email", "Enter a valid email address.")
    if body.channel == "email" and not email:
        raise ApiError(422, "bad_email", "Enter the email address to send the code to.")
    destination = email if body.channel == "email" else phone
    throttle(_dest_hits, sha256("otp:" + destination), c.otp_per_destination_hour, 3600,
             "Too many codes were sent to this number or address. Try again in an hour.")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    t = now()
    # Starting again with the same phone resumes the unfinished application instead of leaving an
    # orphan. Only applications not yet submitted are resumed, and only when the new code goes to a
    # destination already on that application (the phone itself, or the same email), so a stranger
    # who knows the number cannot steer the code elsewhere. The earlier session token stays valid
    # until the new code is verified; the response does not reveal whether the number had started.
    prior = _all("""SELECT * FROM registration_applications WHERE phone=? AND kind=? AND client_id IS NULL
                    AND status IN ('applied','otp_verified') ORDER BY updated_at DESC""", (phone, body.kind))
    prior = [a for a in prior if body.channel == "sms" or (email and a["email"] == email)]
    if prior:
        app_id = prior[0]["id"]
        _update(app_id, channel=body.channel, otp_hash=hash_pin(code), otp_expires_at=t + c.otp_ttl,
                otp_attempts=0, otp_sent_at=t)
        for stale in prior[1:]:
            if not stale["details"]:
                _exec("DELETE FROM registration_applications WHERE id=?", (stale["id"],))
        delivery = await deliver_otp(app_id, body.channel, destination, code)
        store().audit("applicant", "registration_resumed", None, {"application": app_id, "channel": body.channel}, ip)
    else:
        app_id = "app_" + secrets.token_hex(10)
        _exec("""INSERT INTO registration_applications (id, kind, status, channel, phone, email, otp_hash, otp_expires_at,
                 otp_attempts, otp_sent_at, created_ip, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?)""",
              (app_id, body.kind, "applied", body.channel, phone, email, hash_pin(code), t + c.otp_ttl, t, ip, t, t))
        try:
            delivery = await deliver_otp(app_id, body.channel, destination, code)
        except ApiError:
            _exec("DELETE FROM registration_applications WHERE id=?", (app_id,))
            raise
        store().audit("applicant", "registration_started", None, {"application": app_id, "channel": body.channel}, ip)
    return {"applicationId": app_id, "status": "applied", "channel": body.channel,
            "destination": mask_email(email) if body.channel == "email" else mask_phone(phone),
            "expiresIn": c.otp_ttl, "resendAfter": c.otp_resend_seconds, "delivery": delivery}


@router.post("/v1/register/{app_id}/resend")
async def register_resend(app_id: str, body: ResendBody, request: Request):
    ip = client_ip(request)
    c = cfg()
    throttle(_ip_hits, ip, 10, 600, "Too many registration attempts from this network. Wait a few minutes.")
    app = _app(app_id)
    if not app:
        raise ApiError(404, "not_found", "Application not found.")
    if app["status"] not in ("applied", "otp_verified"):
        raise ApiError(409, "already_verified", "This application is already submitted. Sign in with your PIN.")
    channel = body.channel or app["channel"]
    if channel == "email" and not app["email"]:
        raise ApiError(422, "bad_email", "No email address was given for this application.")
    wait = (app["otp_sent_at"] or 0) + c.otp_resend_seconds - now()
    if wait > 0:
        raise ApiError(429, "resend_too_soon", f"Wait {wait} seconds before asking for another code.")
    destination = app["email"] if channel == "email" else app["phone"]
    throttle(_dest_hits, sha256("otp:" + destination), c.otp_per_destination_hour, 3600,
             "Too many codes were sent to this number or address. Try again in an hour.")
    code = f"{secrets.randbelow(10 ** 6):06d}"
    _update(app_id, otp_hash=hash_pin(code), otp_expires_at=now() + c.otp_ttl, otp_attempts=0, otp_sent_at=now(),
            channel=channel)
    delivery = await deliver_otp(app_id, channel, destination, code)
    store().audit("applicant", "registration_otp_resent", None, {"application": app_id, "channel": channel}, ip)
    return {"applicationId": app_id, "channel": channel,
            "destination": mask_email(destination) if channel == "email" else mask_phone(destination),
            "expiresIn": c.otp_ttl, "resendAfter": c.otp_resend_seconds, "delivery": delivery}


@router.post("/v1/register/{app_id}/verify")
async def register_verify(app_id: str, body: VerifyBody, request: Request):
    ip = client_ip(request)
    c = cfg()
    throttle(_verify_hits, ip, 30, 600, "Too many attempts from this network. Wait a few minutes.")
    app = _app(app_id)
    if not app:
        raise ApiError(404, "not_found", "Application not found.")
    if app["status"] not in ("applied", "otp_verified"):
        raise ApiError(409, "already_verified", "This application is already submitted. Sign in with your PIN.")
    if not app["otp_hash"] or (app["otp_expires_at"] or 0) < now() or app["otp_attempts"] >= c.otp_attempts:
        _update(app_id, otp_hash=None)
        raise ApiError(401, "code_expired", "This code has expired. Request a new one.")
    code = re.sub(r"\D", "", body.code)
    if not verify_pin(code, app["otp_hash"]):
        attempts = app["otp_attempts"] + 1
        _update(app_id, otp_attempts=attempts, **({"otp_hash": None} if attempts >= c.otp_attempts else {}))
        store().audit("applicant", "registration_otp_failed", None, {"application": app_id, "attempts": attempts}, ip)
        left = c.otp_attempts - attempts
        if left <= 0:
            raise ApiError(401, "code_expired", "Too many wrong codes. Request a new one.")
        raise ApiError(401, "bad_code", f"That code is not correct. {left} attempt{'s' if left != 1 else ''} left.")
    token = secrets.token_urlsafe(32)
    expires = now() + c.token_ttl
    _update(app_id, status="otp_verified", otp_hash=None, otp_attempts=0, token_hash=sha256(token),
            token_expires_at=expires)
    store().audit("applicant", "registration_otp_verified", None, {"application": app_id}, ip)
    return {"applicationId": app_id, "status": "otp_verified", "registrationToken": token, "expiresAt": expires}


# ---------------------------------------------------------------- applicant: details, documents, submit, status

def _normalise_details(body: Details, app) -> dict:
    c = cfg()
    phone = normalize_phone(body.phone, c.phone_countries)
    if not phone:
        raise ApiError(422, "bad_phone", "Enter a valid mobile number.")
    if app["channel"] == "sms" and phone != app["phone"]:
        raise ApiError(422, "phone_mismatch", "Use the phone number you verified, or start again with the new number.")
    email = None
    if body.email:
        email = normalize_email(body.email)
        if not email:
            raise ApiError(422, "bad_email", "Enter a valid email address.")
    if app["channel"] == "email" and email != app["email"]:
        raise ApiError(422, "email_mismatch", "Use the email address you verified.")
    kin_phone = normalize_phone(body.nextOfKin.phone, tuple(CALLING_CODES))
    if not kin_phone:
        raise ApiError(422, "bad_phone", "Enter a valid phone number for your next of kin.")
    number = re.sub(r"\s", "", body.identification.number).upper()
    if not re.fullmatch(r"[A-Z0-9/-]{4,30}", number):
        raise ApiError(422, "bad_id_number", "Enter the identification number exactly as printed.")
    if body.dateOfBirth >= _today():
        raise ApiError(422, "bad_date", "Enter a valid date of birth.")
    clean = lambda s: re.sub(r"[\x00-\x1f\x7f]", " ", s or "").strip() or None  # noqa: E731
    return {
        "firstName": clean(body.firstName).title(),
        "middleName": clean(body.middleName).title() if body.middleName else None,
        "lastName": clean(body.lastName).title(),
        "dateOfBirth": body.dateOfBirth.isoformat(),
        "gender": body.gender,
        "nationality": body.nationality.upper(),
        "phone": phone,
        "email": email,
        "residentialAddress": {"street": clean(body.residentialAddress.street),
                               "district": clean(body.residentialAddress.district),
                               "country": body.residentialAddress.country.upper()},
        "nextOfKin": {"name": clean(body.nextOfKin.name), "relationship": clean(body.nextOfKin.relationship).lower(),
                      "phone": kin_phone},
        "phaneroo": {"memberNo": clean(body.phaneroo.memberNo), "branch": clean(body.phaneroo.branch)},
        "referralSource": clean(body.referralSource),
        "memberCategory": body.memberCategory,
        "identification": {"type": body.identification.type, "number": number,
                           "country": body.identification.country.upper(),
                           "expiry": body.identification.expiry.isoformat() if body.identification.expiry else None},
    }


@router.put("/v1/register/{app_id}")
async def register_details(app_id: str, body: Details, request: Request,
                           x_registration_token: str = Header(default=""), authorization: str = Header(default=""),
                           x_device_key: str = Header(default="")):
    app = await _authorise(app_id, request, x_registration_token, authorization, x_device_key)
    if app["status"] not in EDITABLE:
        raise ApiError(409, "not_editable", "This application can no longer be changed.")
    details = _normalise_details(body, app)
    ident = details["identification"]
    id_key = sha256(f"{ident['country']}:{ident['type']}:{ident['number']}")
    _update(app_id, details=json.dumps(details), id_key=id_key, category=details["memberCategory"],
            email=details["email"] or app["email"])
    store().audit("applicant", "registration_details_saved", app["client_id"], {"application": app_id},
                  client_ip(request))
    app = _app(app_id)
    return {**status_view(app), "checks": eligibility(details, _docs(app_id))}


@router.post("/v1/register/{app_id}/documents")
async def register_documents(app_id: str, request: Request, x_registration_token: str = Header(default=""),
                             authorization: str = Header(default=""), x_device_key: str = Header(default="")):
    app = await _authorise(app_id, request, x_registration_token, authorization, x_device_key)
    if app["status"] not in EDITABLE:
        raise ApiError(409, "not_editable", "This application can no longer be changed.")
    files = await read_uploads(request, cfg().max_upload)
    for kind, filename, ctype, data in files:
        pushed = app["client_id"] is not None
        if kind != "other":
            if pushed:
                _exec("UPDATE registration_documents SET replaced=1 WHERE application_id=? AND kind=? AND replaced=0",
                      (app_id, kind))
            else:
                _exec("DELETE FROM registration_documents WHERE application_id=? AND kind=?", (app_id, kind))
        elif _one("SELECT COUNT(*) AS n FROM registration_documents WHERE application_id=? AND kind='other' "
                  "AND replaced=0", (app_id,))["n"] >= 3:
            raise ApiError(422, "too_many_documents", "You can add at most 3 other documents.")
        _exec("""INSERT INTO registration_documents (application_id, kind, filename, content_type, size, sha256,
                 content, created_at) VALUES (?,?,?,?,?,?,?,?)""",
              (app_id, kind, filename, ctype, len(data), sha256(data.hex()), data, now()))
    store().audit("applicant", "registration_documents_uploaded", app["client_id"],
                  {"application": app_id, "kinds": [f[0] for f in files]}, client_ip(request))
    return status_view(_app(app_id))


async def read_uploads(request: Request, max_bytes: int, kinds=DOC_KINDS) -> list[tuple]:
    """Parse a multipart body of documents keyed by kind. JPEG / PNG / PDF only, each at most max_bytes."""
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        length = 0
    if length > max_bytes * 6 + 65536:
        raise ApiError(413, "too_large", "Upload at most 5 MB per file.")
    try:
        form = await request.form(max_files=6, max_fields=12)
    except Exception:
        raise ApiError(422, "bad_upload", "Send the documents as a multipart form.")
    out = []
    for key, value in form.multi_items():
        kind = DOC_ALIASES.get(key, key)
        if kind not in kinds:
            raise ApiError(422, "bad_document_kind", f"Unknown document '{key[:20]}'. Use one of: {', '.join(kinds)}.")
        if isinstance(value, str):
            raise ApiError(422, "bad_upload", "Attach a file for each document.")
        data = await value.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ApiError(413, "too_large", f"Each file must be at most {max_bytes // (1024 * 1024)} MB.")
        if not data:
            raise ApiError(422, "empty_file", "One of the files is empty.")
        ctype = _sniff(data)
        if not ctype:
            raise ApiError(415, "bad_file_type", "Upload a JPEG, PNG or PDF file.")
        out.append((kind, f"{kind}.{EXT[ctype]}", ctype, data))
    if not out:
        raise ApiError(422, "no_files", "Attach at least one document.")
    return out


def _blob(doc_id: int):
    return _one("SELECT content FROM registration_documents WHERE id=?", (doc_id,))["content"]


async def _ensure_client(app, details: dict, sch: dict, warnings: list) -> int:
    if app["client_id"]:
        return app["client_id"]
    existing = None
    try:
        existing = await core().get(f"/clients/external-id/{app['id']}")
    except FineractError as exc:
        if exc.status != 422:
            raise
    if existing and existing.get("id"):
        cid = int(existing["id"])
    else:
        fx = sch["fineract"]
        body = {"officeId": fx["officeId"], "legalFormId": fx["legalFormPerson"], "externalId": app["id"],
                "firstname": details["firstName"], "lastname": details["lastName"],
                "mobileNo": details["phone"], "dateOfBirth": details["dateOfBirth"],
                "active": False, "submittedOnDate": today_local(), **DATE_FMT}
        if details.get("middleName"):
            body["middlename"] = details["middleName"]
        if details.get("email"):
            body["emailAddress"] = details["email"]
        try:
            template = await core().get("/clients/template")
            gender_id = next((o.get("id") for o in (template or {}).get("genderOptions") or []
                              if str(o.get("name", "")).strip().lower() == details["gender"]), None)
            if gender_id:
                body["genderId"] = gender_id
            else:
                warnings.append("gender: no matching Gender code value in Fineract")
        except FineractError as exc:
            if exc.status == 503:
                raise
            warnings.append(f"gender: {exc.message}")
        res = await core().post("/clients", body)
        if awaiting_approval(res) and not (res or {}).get("clientId"):
            log.warning("client create for %s held by maker-checker", app["id"])
            raise ApiError(503, "core_pending", "Your application could not be filed right now. Try again later.")
        cid = int(res.get("clientId") or res["resourceId"])
    client = await core().get(f"/clients/{cid}")
    _update(app["id"], client_id=cid, account_no=client.get("accountNo"))
    return cid


async def _push_documents(app_id: str, cid: int, warnings: list):
    for d in _docs(app_id):
        if d["fineract_doc_id"]:
            continue
        try:
            res = await fx_upload(f"/clients/{cid}/documents", DOC_LABELS.get(d["kind"], d["kind"]),
                                  f"Registration {app_id}", d["filename"], _blob(d["id"]), d["content_type"])
            _exec("UPDATE registration_documents SET fineract_doc_id=? WHERE id=?",
                  (int(res.get("resourceId") or 0) or None, d["id"]))
        except FineractError as exc:
            if exc.status == 503:
                raise
            warnings.append(f"document {d['kind']}: {exc.message}")


def _profile_row(app, details: dict) -> dict:
    ident = details["identification"]
    addr = details["residentialAddress"]
    accepted = datetime.fromtimestamp(app["terms_accepted_at"], ZoneInfo(get_settings().tenant_tz)) \
        .strftime("%Y-%m-%d %H:%M:%S") if app["terms_accepted_at"] else None
    return {
        "nationality": details["nationality"], "residential_address": addr["street"],
        "residential_district": addr["district"], "residential_country": addr["country"],
        "phaneroo_member_no": (details.get("phaneroo") or {}).get("memberNo"),
        "phaneroo_branch": (details.get("phaneroo") or {}).get("branch"),
        "referral_source": details.get("referralSource"), "member_category": details["memberCategory"],
        "founder_confirmed": bool(app["founder_confirmed"]), "id_type": ident["type"], "id_country": ident["country"],
        "id_expiry": ident.get("expiry"), "terms_version": app["terms_version"], "terms_accepted_at": accepted,
        "privacy_accepted": bool(app["privacy_accepted"]), "rules_accepted": bool(app["rules_accepted"]),
        "terms_accepted_ip": app["terms_ip"], "application_ref": app["id"],
    }


async def _file_in_core(app_id: str, details: dict, sch: dict, warnings: list) -> int:
    """Create (or resume creating) the pending Fineract client and everything attached to it."""
    app = _app(app_id)
    progress = json.loads(app["progress"] or "{}")
    cid = await _ensure_client(app, details, sch, warnings)

    def done(step):
        progress[step] = True
        _update(app_id, progress=json.dumps(progress))

    if not progress.get("identifier"):
        ident = details["identification"]
        try:
            tmpl = await core().get(f"/clients/{cid}/identifiers/template")
            options = (tmpl or {}).get("allowedDocumentTypes")
            wanted = ident["type"].lower().replace("_", " ")
            type_id = _match_option(options, wanted) or (
                _match_option(options, "national") if ident["type"] == "NATIONAL_ID" else None)
            if not type_id:
                warnings.append(f"identifier: no Customer Identifier code value matching {ident['type']}")
            else:
                body = {"documentTypeId": type_id, "documentKey": ident["number"], "status": "Active",
                        "description": f"Issued by {ident['country']}", **DATE_FMT}
                if ident.get("expiry"):
                    body["expiryDate"] = ident["expiry"]
                await core().post(f"/clients/{cid}/identifiers", body)
            done("identifier")
        except FineractError as exc:
            if exc.status == 503:
                raise
            warnings.append(f"identifier: {exc.message}")
    if not progress.get("next_of_kin"):
        kin = details["nextOfKin"]
        parts = kin["name"].split()
        body = {"firstName": parts[0][:100], "lastName": (" ".join(parts[1:]) or parts[0])[:100],
                "mobileNumber": kin["phone"], "isDependent": False}
        try:
            tmpl = await core().get(f"/clients/{cid}/familymembers/template")
            rel = _match_option((tmpl or {}).get("relationshipIdOptions"), kin["relationship"])
            if rel:
                body["relationshipId"] = rel
            await core().post(f"/clients/{cid}/familymembers", body)
            done("next_of_kin")
        except FineractError as exc:
            if exc.status == 503:
                raise
            warnings.append(f"next of kin: {exc.message}")
    await _push_documents(app_id, cid, warnings)
    app = _app(app_id)
    if not progress.get("profile_row"):
        if await _dt_add("m_member_profile", cid, _profile_row(app, details), warnings):
            done("profile_row")
    else:
        try:
            row = _profile_row(app, details)
            await fx_put(f"/datatables/m_member_profile/{cid}",
                         {**{k: v for k, v in row.items() if v not in (None, "")}, "locale": "en",
                          "dateFormat": "yyyy-MM-dd", "dateTimeFormat": "yyyy-MM-dd HH:mm:ss"})
        except FineractError as exc:
            warnings.append(f"m_member_profile: {exc.message}")
    return cid


@router.post("/v1/register/{app_id}/submit")
async def register_submit(app_id: str, body: SubmitBody, request: Request,
                          x_registration_token: str = Header(default=""), authorization: str = Header(default=""),
                          x_device_key: str = Header(default="")):
    await _authorise(app_id, request, x_registration_token, authorization, x_device_key)
    ip = client_ip(request)
    st = store()
    async with _locks[app_id]:
        app = _app(app_id)
        if app["status"] not in EDITABLE:
            raise ApiError(409, "not_editable", "This application has already been submitted.")
        sch = scheme.get()
        version = sch["terms"]["version"]
        if body.acceptTerms != version:
            raise ApiError(422, "terms_outdated", f"Read and accept the current membership terms (version {version}).")
        if not (body.acceptPrivacy and body.acceptRules):
            raise ApiError(422, "terms_required", "You must accept the Scheme rules and the privacy policy.")
        if not app["details"]:
            raise ApiError(422, "details_missing", "Complete your personal details first.")
        first = app["status"] == "otp_verified"
        member = st.member(app["client_id"]) if app["client_id"] else None
        needs_pin = first and not (member and member["pin_hash"])
        if needs_pin:
            if not body.pin or not body.deviceKey:
                raise ApiError(422, "pin_required", "Choose a 4-digit PIN for this phone.")
            check_new_pin(body.pin)
        details = json.loads(app["details"])
        checks = eligibility(details, _docs(app_id), sch)
        dups = await duplicates(app)
        _update(app_id, eligibility=json.dumps({"checks": checks, "duplicates": dups, "at": now()}))
        failed = [c for c in checks if not c["ok"]]
        if failed:
            st.audit("applicant", "registration_not_eligible", app["client_id"],
                     {"application": app_id, "failed": [c["check"] for c in failed]}, ip)
            return JSONResponse({"code": "not_eligible", "message": " ".join(c["message"] for c in failed),
                                 "checks": checks}, status_code=422)
        if dups:
            st.audit("applicant", "registration_duplicate", app["client_id"],
                     {"application": app_id, "kinds": sorted({d["kind"] for d in dups})}, ip)
            kinds = {d["kind"] for d in dups}
            what = "identification number" if "id" in kinds else "phone number"
            return JSONResponse({"code": "duplicate", "message": f"An account with this {what} already exists. "
                                 "Contact the Scheme office if you think this is a mistake.",
                                 "kinds": sorted(kinds)}, status_code=409)
        _update(app_id, terms_version=version, terms_accepted_at=now(), terms_ip=ip,
                privacy_accepted=1, rules_accepted=1)
        warnings: list = []
        cid = await _file_in_core(app_id, details, sch, warnings)
        app = _app(app_id)
        token = None
        if needs_pin:
            st.upsert_pending_member(cid, _norm_member_no(app["account_no"] or str(cid)))
            st.update_member(cid, status="applicant", pin_hash=hash_pin(body.pin), failed_attempts=0, locked_until=0,
                             device_hash=sha256(body.deviceKey), device_name=body.deviceName[:80])
            token = st.create_session(cid, sha256(body.deviceKey))
        _update(app_id, status="submitted", submitted_at=now(), warnings=json.dumps(warnings), info_request=None,
                token_hash=None, token_expires_at=None)
        await status_row(cid, "pending", "application resubmitted" if not first else "application submitted",
                         "self", app_id, warnings)
        st.audit("applicant", "registration_submitted" if first else "registration_resubmitted", cid,
                 {"application": app_id, "terms": version, "warnings": len(warnings)}, ip)
        if first:
            await notify("registration_received", cid, f"registration_received:{app_id}", details["phone"],
                         {"memberName": details["firstName"], "reference": app_id[-8:].upper()})
        out = status_view(_app(app_id))
        if token:
            out.update(token=token, idleSeconds=get_settings().session_idle_seconds)
        return out


@router.get("/v1/register/{app_id}/status")
async def register_status(app_id: str, request: Request, x_registration_token: str = Header(default=""),
                          authorization: str = Header(default=""), x_device_key: str = Header(default="")):
    app = await _authorise(app_id, request, x_registration_token, authorization, x_device_key)
    return status_view(app)


@router.get("/v1/register/me")
async def register_me(ctx: MemberContext = Depends(applicant_ctx)):
    app = _app_for_client(ctx.client_id)
    if not app:
        return {"applicationId": None, "status": "active", "accountStatus": account_status(ctx.client_id) or "active"}
    return status_view(app)


@router.post("/v1/register/login")
async def register_login(body: LoginBody, request: Request):
    """PIN sign-in for an applicant (pending approval). Active members can also use it."""
    ip = client_ip(request)
    throttle(_login_hits, ip, 30, 600, "Too many attempts from this network. Wait a few minutes.")
    st, s = store(), get_settings()
    app = None
    if body.applicationId:
        app = _app(body.applicationId)
    elif body.phone:
        phone = normalize_phone(body.phone, cfg().phone_countries)
        if phone:
            app = _one("SELECT * FROM registration_applications WHERE phone=? AND client_id IS NOT NULL "
                       "ORDER BY created_at DESC LIMIT 1", (phone,))
    generic = ApiError(401, "not_registered", "We could not find a submitted application for these details.")
    if not app or not app["client_id"]:
        raise generic
    member = st.member(app["client_id"])
    if not member or not member["pin_hash"]:
        raise generic
    if is_suspended(member["client_id"]):
        raise ApiError(423, "suspended", "Your membership is suspended. Contact the Scheme office.")
    if app["status"] == "rejected" or member["status"] == "rejected":
        raise ApiError(423, "rejected", "Your application was not approved. Contact the Scheme office.")
    if not secrets.compare_digest(member["device_hash"] or "", sha256(body.deviceKey)):
        st.audit("member", "login_unknown_device", member["client_id"], None, ip)
        raise ApiError(401, "device_not_registered",
                       "This phone is not the one registered for your application. Contact the Scheme office.")
    check_pin(member, body.pin, ip)
    st.purge_sessions(s.session_idle_seconds, s.session_max_seconds)
    st.update_member(member["client_id"], last_login_at=now())
    st.audit("member", "applicant_login", member["client_id"], None, ip)
    return {"token": st.create_session(member["client_id"], member["device_hash"]),
            "idleSeconds": s.session_idle_seconds, "status": app["status"], "accountStatus": _account_status_of(app),
            "membershipNumber": app["account_no"] if app["status"] == "active" else None}


# ---------------------------------------------------------------- staff: queue and decisions

class NoteBody(BaseModel):
    note: str = Field(default="", max_length=500)
    confirmFounder: bool = False


class ApproveBody(BaseModel):
    note: str = Field(default="", max_length=500)
    confirmFounder: bool = False
    acknowledgeDuplicates: bool = False


class ReasonBody(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class InfoBody(BaseModel):
    message: str = Field(min_length=3, max_length=500)
    documents: list[str] = Field(default_factory=list, max_length=5)


def _summary(app) -> dict:
    details = json.loads(app["details"] or "null") or {}
    elig = json.loads(app["eligibility"] or "null") or {}
    name = " ".join(p for p in (details.get("firstName"), details.get("middleName"), details.get("lastName")) if p)
    return {
        "id": app["id"], "status": app["status"], "accountStatus": _account_status_of(app), "name": name or None,
        "phone": mask_phone(app["phone"]), "nationality": details.get("nationality"),
        "category": app["category"], "founderConfirmed": bool(app["founder_confirmed"]),
        "createdAt": app["created_at"], "submittedAt": app["submitted_at"], "clientId": app["client_id"],
        "accountNo": app["account_no"], "duplicates": len(elig.get("duplicates") or []),
        "failedChecks": len([c for c in elig.get("checks") or [] if not c.get("ok")]),
    }


def _staff_app(app_id: str):
    app = _app(app_id)
    if not app:
        raise ApiError(404, "not_found", "Application not found.")
    return app


@router.get("/v1/admin/applications")
async def admin_list(request: Request, status: str = "queue", q: str = "", limit: int = 50, offset: int = 0,
                     staff: str = Depends(staff_with("READ_CLIENT"))):
    limit, offset = max(1, min(limit, 200)), max(0, offset)
    if status == "queue":
        rows = _all(f"SELECT * FROM registration_applications WHERE status IN ({','.join('?' * len(QUEUE))}) "
                    "ORDER BY COALESCE(submitted_at, created_at)", QUEUE)
    elif status == "all":
        rows = _all("SELECT * FROM registration_applications ORDER BY created_at DESC")
    else:
        rows = _all("SELECT * FROM registration_applications WHERE status=? ORDER BY created_at DESC", (status[:20],))
    items = [_summary(r) for r in rows]
    needle = q.strip().lower()[:60]
    if needle:
        digits = re.sub(r"\D", "", needle)
        items = [i for i, r in zip(items, rows)
                 if needle in (i["name"] or "").lower() or needle in i["id"]
                 or (digits and len(digits) >= 4 and (digits in (r["phone"] or "") or digits in (r["account_no"] or "")))]
    counts = {r["status"]: r["n"]
              for r in _all("SELECT status, COUNT(*) AS n FROM registration_applications GROUP BY status")}
    store().audit(f"staff:{staff}", "applications_listed", None, {"status": status[:20], "count": len(items)},
                  client_ip(request))
    return {"items": items[offset:offset + limit], "total": len(items), "counts": counts}


@router.get("/v1/admin/applications/{app_id}")
async def admin_detail(app_id: str, request: Request, staff: str = Depends(staff_with("READ_CLIENT"))):
    app = _staff_app(app_id)
    details = json.loads(app["details"] or "null")
    docs = _docs(app_id, include_replaced=True)
    checks = eligibility(details, [d for d in docs if not d["replaced"]]) if details else []
    try:
        dups = await duplicates(app) if details else []
        dup_error = None
    except FineractError as exc:
        dups, dup_error = [], exc.message
    history = [dict(r) for r in _all("SELECT status, reason, actor, at FROM registration_status_log "
                                     "WHERE application_id=? ORDER BY id", (app_id,))]
    store().audit(f"staff:{staff}", "application_viewed", app["client_id"], {"application": app_id}, client_ip(request))
    return {
        **_summary(app),
        "channel": app["channel"], "phoneFull": app["phone"], "email": app["email"], "details": details,
        "documents": [_doc_view(d, app_id) for d in docs],
        "requiredDocuments": required_documents(details) if details else [],
        "checks": checks, "duplicates": dups, "duplicateCheckError": dup_error,
        "terms": {"version": app["terms_version"], "acceptedAt": app["terms_accepted_at"], "ip": app["terms_ip"],
                  "privacy": bool(app["privacy_accepted"]), "rules": bool(app["rules_accepted"])},
        "verified": {"by": app["verified_by"], "at": app["verified_at"], "note": app["verified_note"]},
        "decision": {"by": app["decided_by"], "at": app["decided_at"], "reason": app["decision_reason"]},
        "infoRequest": json.loads(app["info_request"] or "null"),
        "warnings": json.loads(app["warnings"] or "[]"),
        "savingsAccountId": app["savings_id"], "shareAccountId": app["share_account_id"],
        "history": history,
    }


@router.get("/v1/admin/applications/{app_id}/documents/{doc_id}")
async def admin_document(app_id: str, doc_id: int, request: Request,
                         staff: str = Depends(staff_with("READ_CLIENT"))):
    row = _one("SELECT * FROM registration_documents WHERE id=? AND application_id=?", (doc_id, app_id))
    if not row:
        raise ApiError(404, "not_found", "Document not found.")
    app = _app(app_id)
    store().audit(f"staff:{staff}", "application_document_viewed", app["client_id"] if app else None,
                  {"application": app_id, "document": doc_id, "kind": row["kind"]}, client_ip(request))
    return Response(row["content"], media_type=row["content_type"], headers={
        "Content-Disposition": f'inline; filename="{row["filename"]}"', "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "no-store"})


@router.post("/v1/admin/applications/{app_id}/verify")
async def admin_verify(app_id: str, body: NoteBody, request: Request, staff: str = Depends(staff_with(*DECIDE))):
    async with _locks[app_id]:
        app = _staff_app(app_id)
        if app["status"] != "submitted":
            raise ApiError(409, "bad_status", "Only a submitted application can be marked verified.")
        fields = {"status": "verified", "verified_by": staff, "verified_at": now(), "verified_note": body.note or None}
        if body.confirmFounder and app["category"] == "founder":
            fields["founder_confirmed"] = 1
        _update(app_id, **fields)
        warnings: list = []
        await status_row(app["client_id"], "verified", body.note or "identity verified", f"staff:{staff}", app_id,
                         warnings)
        store().audit(f"staff:{staff}", "application_verified", app["client_id"],
                      {"application": app_id, "founderConfirmed": bool(fields.get("founder_confirmed"))},
                      client_ip(request))
        return {**_summary(_app(app_id)), "warnings": warnings}


async def _approve_steps(app_id: str, sch: dict, warnings: list) -> JSONResponse | None:
    app = _app(app_id)
    cid = app["client_id"]
    progress = json.loads(app["progress"] or "{}")
    fx = sch["fineract"]

    def done(step, value=True):
        progress[step] = value
        _update(app_id, progress=json.dumps(progress))

    if not progress.get("activate"):
        client = await core().get(f"/clients/{cid}")
        if not client.get("active"):
            res = await core().post(f"/clients/{cid}?command=activate", {"activationDate": today_local(), **DATE_FMT})
            if awaiting_approval(res):
                return JSONResponse({"status": "pending_approval", "commandId": (res or {}).get("commandId"),
                                     "message": "Activation is waiting for a checker in Fineract. Approve it there, "
                                                "then press Approve again to finish."}, status_code=202)
        done("activate")

    async def optional(step, fn):
        if progress.get(step):
            return progress[step]
        try:
            value = await fn()
        except FineractError as exc:
            if exc.status == 503:
                raise
            warnings.append(f"{step}: {exc.message}")
            return None
        if value is not None:
            done(step, value)
        return value

    charge_id = fx.get("joiningFeeChargeId")
    if charge_id:
        async def add_fee():
            res = await core().post(f"/clients/{cid}/charges", {
                "chargeId": charge_id, "amount": sch["fees"]["joiningFee"], "dueDate": today_local(), **DATE_FMT})
            return (res or {}).get("resourceId") or True
        await optional("joining_fee", add_fee)
    else:
        warnings.append("joining fee: fineract.joiningFeeChargeId is not configured; no charge added")

    savings_id = progress.get("savings_create")
    product = fx.get("savingsProductId")
    if product:
        async def open_savings():
            res = await core().post("/savingsaccounts", {"clientId": cid, "productId": product,
                                                         "submittedOnDate": today_local(), **DATE_FMT})
            return (res or {}).get("savingsId") or (res or {}).get("resourceId")
        savings_id = await optional("savings_create", open_savings)
        if savings_id:
            _update(app_id, savings_id=savings_id)

            async def command(cmd, field):
                res = await core().post(f"/savingsaccounts/{savings_id}?command={cmd}", {field: today_local(), **DATE_FMT})
                if awaiting_approval(res):
                    warnings.append(f"savings {cmd}: waiting for a checker in Fineract")
                    return None
                return True
            await optional("savings_approve", lambda: command("approve", "approvedOnDate"))
            if progress.get("savings_approve"):
                await optional("savings_activate", lambda: command("activate", "activatedOnDate"))
    else:
        warnings.append("savings: fineract.savingsProductId is not configured; no savings account opened")

    share_product = fx.get("shareProductIdFounder") if app["category"] == "founder" else fx.get("shareProductIdOrdinary")
    if not share_product:
        warnings.append(f"shares: no {app['category'] or 'ordinary'} share product configured; no share account opened")
    elif not savings_id:
        warnings.append("shares: a share account needs a savings account; not opened")
    else:
        async def open_shares():
            res = await core().post("/accounts/share", {
                "clientId": cid, "productId": share_product, "savingsAccountId": savings_id,
                "requestedShares": int(sch["shares"]["minSharesForMembership"]),
                "submittedDate": today_local(), "applicationDate": today_local(), **DATE_FMT})
            return (res or {}).get("resourceId")
        share_id = await optional("share_account", open_shares)
        if share_id:
            _update(app_id, share_account_id=share_id)
    return None


@router.post("/v1/admin/applications/{app_id}/approve")
async def admin_approve(app_id: str, body: ApproveBody, request: Request, staff: str = Depends(staff_with(*DECIDE))):
    ip = client_ip(request)
    async with _locks[app_id]:
        app = _staff_app(app_id)
        if app["status"] not in ("submitted", "verified", "active") or not app["client_id"]:
            raise ApiError(409, "bad_status", "Only a submitted or verified application can be approved.")
        finishing = app["status"] == "active"
        if not finishing:
            if app["category"] == "founder" and not (app["founder_confirmed"] or body.confirmFounder):
                raise ApiError(422, "founder_unconfirmed",
                               "Confirm the founder membership category before approving.")
            if body.confirmFounder and app["category"] == "founder":
                _update(app_id, founder_confirmed=1)
            dups = await duplicates(app)
            if dups and not body.acknowledgeDuplicates:
                return JSONResponse({"code": "duplicate", "message": "Possible duplicate member. Review the "
                                     "duplicates and confirm to approve anyway.", "duplicates": dups}, status_code=409)
        sch = scheme.get()
        warnings: list = []
        held = await _approve_steps(app_id, sch, warnings)
        if held is not None:
            store().audit(f"staff:{staff}", "application_approval_pending_checker", app["client_id"],
                          {"application": app_id}, ip)
            return held
        app = _app(app_id)
        cid = app["client_id"]
        if not finishing:
            st = store()
            member = st.member(cid)
            if member and member["status"] in ("applicant", "pending"):
                st.update_member(cid, status="active", activated_at=now())
            _update(app_id, status="active", decided_by=staff, decided_at=now(), decision_reason=body.note or None)
            await status_row(cid, "active", body.note or "application approved", f"staff:{staff}", app_id, warnings)
            if app["category"] == "founder":
                try:
                    await fx_put(f"/datatables/m_member_profile/{cid}", {"founder_confirmed": True, "locale": "en"})
                except FineractError as exc:
                    warnings.append(f"m_member_profile: {exc.message}")
            details = json.loads(app["details"] or "{}")
            await notify("registration_approved", cid, f"registration_approved:{app_id}", app["phone"],
                         {"memberName": details.get("firstName"), "reference": app["account_no"]})
        old = json.loads(app["warnings"] or "[]")
        _update(app_id, warnings=json.dumps(old + warnings))
        store().audit(f"staff:{staff}", "application_finished" if finishing else "application_approved", cid,
                      {"application": app_id, "warnings": len(warnings)}, ip)
        return {"status": "active", "applicationId": app_id, "clientId": cid, "membershipNumber": app["account_no"],
                "savingsAccountId": app["savings_id"], "shareAccountId": app["share_account_id"],
                "warnings": warnings}


@router.post("/v1/admin/applications/{app_id}/reject")
async def admin_reject(app_id: str, body: ReasonBody, request: Request,
                       staff: str = Depends(staff_with(*DECIDE, "REJECT_CLIENT"))):
    async with _locks[app_id]:
        app = _staff_app(app_id)
        if app["status"] in ("active", "rejected"):
            raise ApiError(409, "bad_status", "This application has already been decided.")
        warnings: list = []
        cid = app["client_id"]
        if cid:
            try:
                narrations = (await core().get("/clients/template", commandParam="reject") or {}).get("narrations")
                reason_id = _match_option(narrations, "other") or (narrations[0]["id"] if narrations else None)
                if reason_id:
                    res = await core().post(f"/clients/{cid}?command=reject",
                                            {"rejectionDate": today_local(), "rejectionReasonId": reason_id, **DATE_FMT})
                    if awaiting_approval(res):
                        warnings.append("fineract reject: waiting for a checker in Fineract")
                else:
                    warnings.append("fineract reject: no ClientRejectReason code values; client left pending")
            except FineractError as exc:
                if exc.status == 503:
                    raise
                warnings.append(f"fineract reject: {exc.message}")
            st = store()
            if st.member(cid):
                st.update_member(cid, status="rejected")
                st.delete_sessions_for(cid)
            await _client_note(cid, f"Membership application rejected: {body.reason}", warnings)
        _update(app_id, status="rejected", decided_by=staff, decided_at=now(), decision_reason=body.reason,
                token_hash=None, otp_hash=None)
        await status_row(cid, "rejected", body.reason, f"staff:{staff}", app_id, warnings)
        store().audit(f"staff:{staff}", "application_rejected", cid, {"application": app_id}, client_ip(request))
        details = json.loads(app["details"] or "{}")
        if cid:
            await notify("registration_rejected", cid, f"registration_rejected:{app_id}", app["phone"],
                         {"memberName": details.get("firstName")})
        return {**_summary(_app(app_id)), "warnings": warnings}


@router.post("/v1/admin/applications/{app_id}/request-info")
async def admin_request_info(app_id: str, body: InfoBody, request: Request,
                             staff: str = Depends(staff_with(*DECIDE, "UPDATE_CLIENT"))):
    async with _locks[app_id]:
        app = _staff_app(app_id)
        if app["status"] not in ("submitted", "verified"):
            raise ApiError(409, "bad_status", "You can ask for more information only on a submitted application.")
        kinds = [k for k in body.documents if k in DOC_KINDS]
        _update(app_id, status="info_requested",
                info_request=json.dumps({"message": body.message, "documents": kinds, "by": staff, "at": now()}))
        await status_row(app["client_id"], "info_requested", body.message, f"staff:{staff}", app_id)
        store().audit(f"staff:{staff}", "application_info_requested", app["client_id"],
                      {"application": app_id, "documents": kinds}, client_ip(request))
        return _summary(_app(app_id))


# ---------------------------------------------------------------- staff: membership status (suspend / reactivate)

def _membership_view(client_id: int, client: dict | None = None) -> dict:
    row = _one("SELECT * FROM registration_member_status WHERE client_id=?", (client_id,))
    app = _app_for_client(client_id)
    if row and row["status"] == "suspended":
        status = "suspended"
    elif app:
        status = _account_status_of(app)
    elif client is not None:
        value = str((client.get("status") or {}).get("value") or "").lower()
        status = "active" if client.get("active") else ("rejected" if "reject" in value else "pending")
    else:
        status = "active"
    history = [dict(r) for r in _all("SELECT status, reason, actor, at FROM registration_status_log WHERE client_id=? "
                                     "ORDER BY id DESC LIMIT 20", (client_id,))]
    return {"clientId": client_id, "status": status,
            "reason": row["reason"] if row else None, "changedBy": row["changed_by"] if row else None,
            "changedAt": row["changed_at"] if row else None,
            "applicationId": app["id"] if app else None, "applicationStatus": app["status"] if app else None,
            "history": history}


@router.get("/v1/admin/members/{client_id}/membership")
async def admin_membership(client_id: int, request: Request, staff: str = Depends(staff_with("READ_CLIENT"))):
    client = await core().get(f"/clients/{int(client_id)}")
    store().audit(f"staff:{staff}", "membership_viewed", client_id, None, client_ip(request))
    return _membership_view(client_id, client)


@router.post("/v1/admin/members/{client_id}/suspend")
async def admin_suspend(client_id: int, body: ReasonBody, request: Request, staff: str = Depends(staff_with(*DECIDE))):
    client = await core().get(f"/clients/{int(client_id)}")
    if is_suspended(client_id):
        raise ApiError(409, "already_suspended", "This member is already suspended.")
    st = store()
    member = st.member(client_id)
    prev = member["status"] if member else None
    _exec("""INSERT INTO registration_member_status (client_id, status, reason, changed_by, changed_at, prev_member_status)
             VALUES (?, 'suspended', ?, ?, ?, ?) ON CONFLICT(client_id) DO UPDATE SET status='suspended',
             reason=excluded.reason, changed_by=excluded.changed_by, changed_at=excluded.changed_at,
             prev_member_status=excluded.prev_member_status""", (client_id, body.reason, staff, now(), prev))
    if member:
        st.update_member(client_id, status="suspended")
    st.delete_sessions_for(client_id)
    warnings: list = []
    app = _app_for_client(client_id)
    await status_row(client_id, "suspended", body.reason, f"staff:{staff}", app["id"] if app else None, warnings)
    await _client_note(client_id, f"Membership suspended by {staff}: {body.reason}", warnings)
    st.audit(f"staff:{staff}", "member_suspended", client_id, {"reason": body.reason[:200]}, client_ip(request))
    await notify("member_suspended", client_id, f"member_suspended:{client_id}:{now()}",
                 normalize_phone(client.get("mobileNo"), tuple(CALLING_CODES)),
                 {"memberName": (client.get("firstname") or client.get("displayName") or "").split(" ")[0].title()})
    return {**_membership_view(client_id, client), "warnings": warnings}


@router.post("/v1/admin/members/{client_id}/reactivate")
async def admin_reactivate(client_id: int, body: ReasonBody, request: Request,
                           staff: str = Depends(staff_with(*DECIDE))):
    client = await core().get(f"/clients/{int(client_id)}")
    row = _one("SELECT * FROM registration_member_status WHERE client_id=?", (client_id,))
    if not row or row["status"] != "suspended":
        raise ApiError(409, "not_suspended", "This member is not suspended.")
    st = store()
    member = st.member(client_id)
    if member and member["status"] == "suspended":
        prev = row["prev_member_status"]
        st.update_member(client_id, status=prev if prev in ("active", "pending", "blocked", "applicant") else "pending")
    _exec("UPDATE registration_member_status SET status='active', reason=?, changed_by=?, changed_at=? "
          "WHERE client_id=?", (body.reason, staff, now(), client_id))
    warnings: list = []
    app = _app_for_client(client_id)
    await status_row(client_id, "active", body.reason, f"staff:{staff}", app["id"] if app else None, warnings)
    await _client_note(client_id, f"Membership reactivated by {staff}: {body.reason}", warnings)
    st.audit(f"staff:{staff}", "member_reactivated", client_id, {"reason": body.reason[:200]}, client_ip(request))
    return {**_membership_view(client_id, client), "warnings": warnings}
