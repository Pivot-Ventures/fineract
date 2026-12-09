"""Member engagement (scope 5.4, 6 prioritisation): notification preferences and push devices, savings
goals, in-app support enquiries, referral-source analytics and the digital membership card.

Other modules notify members through `notify_member` (re-exported here from app.notify; see its
docstring): it applies the preferences stored by this module and fans out to SMS / WhatsApp (alerts
service), push (FCM) and e-mail.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import scheme
from ..deps import (ApiError, MemberContext, client_ip, core, member_ctx, now, owned_savings, staff_with, store)
from ..fineract import FineractError
from ..jobs import Job
from ..notify import CATEGORIES, CHANNELS, LOCKED, notifier, notify_member  # noqa: F401  (notify_member re-exported)

SCHEMA = """
CREATE TABLE IF NOT EXISTS engagement_prefs (
    client_id   INTEGER NOT NULL,
    category    TEXT NOT NULL,
    sms         INTEGER NOT NULL,
    whatsapp    INTEGER NOT NULL,
    push        INTEGER NOT NULL,
    email       INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (client_id, category)
);
CREATE TABLE IF NOT EXISTS engagement_push_tokens (
    token         TEXT PRIMARY KEY,
    client_id     INTEGER NOT NULL,
    platform      TEXT NOT NULL,
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL,
    last_seen_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS engagement_push_tokens_client ON engagement_push_tokens (client_id);
CREATE TABLE IF NOT EXISTS engagement_notify_log (
    idem_key    TEXT NOT NULL,
    channel     TEXT NOT NULL,
    client_id   INTEGER NOT NULL,
    alert_type  TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (idem_key, channel)
);
CREATE TABLE IF NOT EXISTS engagement_goals (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id      INTEGER NOT NULL,
    name           TEXT NOT NULL,
    target_amount  INTEGER NOT NULL,
    target_date    TEXT,
    savings_id     INTEGER,               -- progress = balance of this savings account, else tagged deposits
    created_at     INTEGER NOT NULL,
    updated_at     INTEGER NOT NULL,
    reached_at     INTEGER,
    archived       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS engagement_goals_client ON engagement_goals (client_id);
CREATE TABLE IF NOT EXISTS engagement_goal_deposits (
    intent_id  TEXT PRIMARY KEY,           -- a posted payments_intents row, counted towards one goal only
    goal_id    INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    tagged_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS engagement_enquiries (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id          INTEGER NOT NULL,
    member_no          TEXT,
    member_name        TEXT,
    subject            TEXT NOT NULL,
    category           TEXT NOT NULL,
    status             TEXT NOT NULL,     -- open | in_progress | pending_member | resolved | closed
    priority           TEXT NOT NULL DEFAULT 'normal',
    assignee           TEXT,
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL,
    first_response_at  INTEGER,
    sla_due_at         INTEGER NOT NULL,
    last_message_at    INTEGER NOT NULL,
    last_author        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS engagement_enquiries_client ON engagement_enquiries (client_id);
CREATE TABLE IF NOT EXISTS engagement_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    enquiry_id  INTEGER NOT NULL,
    author      TEXT NOT NULL,            -- member | staff
    staff       TEXT,
    body        TEXT NOT NULL,
    internal    INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS engagement_attachments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    enquiry_id    INTEGER NOT NULL,
    message_id    INTEGER,
    name          TEXT NOT NULL,
    content_type  TEXT NOT NULL,
    size          INTEGER NOT NULL,
    data          BLOB NOT NULL,
    uploaded_by   TEXT NOT NULL,
    created_at    INTEGER NOT NULL
);
"""

router = APIRouter()
TZ = ZoneInfo("Africa/Kampala")
STAFF_READ = staff_with("READ_CLIENT", message="Your role cannot view member enquiries.")


@dataclass(frozen=True)
class EngagementSettings:
    sla_hours: int = field(default_factory=lambda: int(os.environ.get("SUPPORT_SLA_HOURS", "24") or 24))
    member_card_key: str = field(default_factory=lambda: os.environ.get("MEMBER_CARD_KEY", ""))
    referral_column: str = field(default_factory=lambda: os.environ.get("REFERRAL_COLUMN", "referral_source"))
    profile_datatable: str = field(default_factory=lambda: os.environ.get("PROFILE_DATATABLE", "m_member_profile"))


def settings() -> EngagementSettings:
    return EngagementSettings()


def iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


# ================================================================ notification preferences + devices

class PushTokenBody(BaseModel):
    platform: str = Field(pattern="^(android|ios|web)$")
    token: str = Field(min_length=20, max_length=4096)


@router.post("/v1/devices/push-token")
async def register_push_token(body: PushTokenBody, ctx: MemberContext = Depends(member_ctx)):
    t = now()
    with store().conn() as c:
        # A token belongs to one phone: if another member registered it before, it moves to this member.
        c.execute("""INSERT INTO engagement_push_tokens (token, client_id, platform, disabled, created_at, last_seen_at)
                     VALUES (?,?,?,0,?,?) ON CONFLICT(token) DO UPDATE SET client_id=excluded.client_id,
                     platform=excluded.platform, disabled=0, last_seen_at=excluded.last_seen_at""",
                  (body.token, ctx.client_id, body.platform, t, t))
        # keep the five most recent devices per member
        c.execute("""DELETE FROM engagement_push_tokens WHERE client_id=? AND token NOT IN (
                     SELECT token FROM engagement_push_tokens WHERE client_id=? ORDER BY last_seen_at DESC LIMIT 5)""",
                  (ctx.client_id, ctx.client_id))
    return {"ok": True, "pushMode": notifier().fcm.mode}


class PushTokenDelete(BaseModel):
    token: str = Field(min_length=20, max_length=4096)


@router.delete("/v1/devices/push-token")
async def delete_push_token(body: PushTokenDelete, ctx: MemberContext = Depends(member_ctx)):
    with store().conn() as c:
        c.execute("DELETE FROM engagement_push_tokens WHERE token=? AND client_id=?", (body.token, ctx.client_id))
    return {"ok": True}


def _prefs_view(client_id: int) -> dict:
    prefs = notifier().preferences(client_id)
    return {"preferences": prefs, "categories": list(CATEGORIES), "channels": list(CHANNELS),
            "locked": [f"{c}.{ch}" for c, ch in sorted(LOCKED)]}


@router.get("/v1/notifications/preferences")
async def get_preferences(ctx: MemberContext = Depends(member_ctx)):
    return _prefs_view(ctx.client_id)


class PrefsBody(BaseModel):
    preferences: dict[str, dict[str, bool]]


@router.put("/v1/notifications/preferences")
async def put_preferences(body: PrefsBody, ctx: MemberContext = Depends(member_ctx)):
    current = notifier().preferences(ctx.client_id)
    for cat, switches in body.preferences.items():
        if cat not in CATEGORIES:
            raise ApiError(422, "bad_category", f"Unknown notification category {cat[:30]}.")
        for ch, on in switches.items():
            if ch not in CHANNELS:
                raise ApiError(422, "bad_channel", f"Unknown channel {ch[:20]}.")
            if (cat, ch) in LOCKED and not on:
                raise ApiError(422, "locked", "Security SMS alerts cannot be turned off.")
            current[cat][ch] = bool(on)
    t = now()
    with store().conn() as c:
        for cat in body.preferences:
            p = current[cat]
            c.execute("""INSERT INTO engagement_prefs (client_id, category, sms, whatsapp, push, email, updated_at)
                         VALUES (?,?,?,?,?,?,?) ON CONFLICT(client_id, category) DO UPDATE SET sms=excluded.sms,
                         whatsapp=excluded.whatsapp, push=excluded.push, email=excluded.email, updated_at=excluded.updated_at""",
                      (ctx.client_id, cat, int(p["sms"]), int(p["whatsapp"]), int(p["push"]), int(p["email"]), t))
    store().audit("member", "notification_preferences_changed", ctx.client_id, {"categories": sorted(body.preferences)}, ctx.ip)
    return _prefs_view(ctx.client_id)


# ================================================================ savings goals

def _intent(intent_id: str):
    import sqlite3
    try:
        with store().conn() as c:
            return c.execute("SELECT * FROM payments_intents WHERE id=?", (intent_id,)).fetchone()
    except sqlite3.OperationalError:
        return None


async def _progress(goal) -> float:
    if goal["savings_id"]:
        try:
            detail = await owned_savings(goal["client_id"], goal["savings_id"])
        except ApiError:
            return 0.0
        s = detail.get("summary") or {}
        return float(s.get("accountBalance") or detail.get("accountBalance") or 0)
    with store().conn() as c:
        return float(c.execute("SELECT COALESCE(SUM(amount),0) FROM engagement_goal_deposits WHERE goal_id=?",
                               (goal["id"],)).fetchone()[0])


async def _goal_view(goal) -> dict:
    saved = await _progress(goal)
    target = goal["target_amount"]
    if saved >= target and not goal["reached_at"] and not goal["archived"]:
        with store().conn() as c:
            cur = c.execute("UPDATE engagement_goals SET reached_at=? WHERE id=? AND reached_at IS NULL", (now(), goal["id"]))
        if cur.rowcount == 1:
            notify_member(goal["client_id"], "goals", "goal_reached",
                          {"goalName": goal["name"][:40], "target": target}, idempotency_key=f"goal_reached:{goal['id']}")
        with store().conn() as c:
            goal = c.execute("SELECT * FROM engagement_goals WHERE id=?", (goal["id"],)).fetchone()
    months_left = None
    monthly_needed = None
    if goal["target_date"]:
        td = date.fromisoformat(goal["target_date"])
        today = datetime.now(TZ).date()
        months_left = max(0, (td.year - today.year) * 12 + td.month - today.month)
        monthly_needed = round(max(0.0, target - saved) / max(1, months_left))
    return {"id": goal["id"], "name": goal["name"], "targetAmount": target, "targetDate": goal["target_date"],
            "savingsAccountId": goal["savings_id"], "saved": saved,
            "progress": round(min(1.0, saved / target), 4) if target else 0.0,
            "reached": bool(goal["reached_at"]), "reachedAt": iso(goal["reached_at"]),
            "monthsLeft": months_left, "monthlyNeeded": monthly_needed,
            "createdAt": iso(goal["created_at"]), "archived": bool(goal["archived"])}


def _own_goal(goal_id: int, client_id: int):
    with store().conn() as c:
        g = c.execute("SELECT * FROM engagement_goals WHERE id=? AND client_id=?", (goal_id, client_id)).fetchone()
    if not g:
        raise ApiError(404, "not_found", "Goal not found.")
    return g


class GoalBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    targetAmount: int | None = Field(default=None, ge=1000, le=10_000_000_000)
    targetDate: str | None = None
    savingsAccountId: int | None = None
    archived: bool | None = None


async def _check_goal_fields(f: dict, client_id: int):
    if f.get("targetDate"):
        try:
            if date.fromisoformat(f["targetDate"]) <= datetime.now(TZ).date():
                raise ApiError(422, "bad_date", "The target date must be in the future.")
        except ValueError:
            raise ApiError(422, "bad_date", "Dates must be YYYY-MM-DD.")
    if f.get("savingsAccountId"):
        await owned_savings(client_id, f["savingsAccountId"])  # 404 unless it is the member's own


@router.get("/v1/goals")
async def list_goals(ctx: MemberContext = Depends(member_ctx)):
    with store().conn() as c:
        goals = c.execute("SELECT * FROM engagement_goals WHERE client_id=? ORDER BY archived, id DESC", (ctx.client_id,)).fetchall()
    return {"items": [await _goal_view(g) for g in goals]}


@router.post("/v1/goals")
async def create_goal(body: GoalBody, ctx: MemberContext = Depends(member_ctx)):
    f = body.model_dump()
    if not f.get("name") or not f.get("targetAmount"):
        raise ApiError(422, "goal_fields", "Give the goal a name and a target amount.")
    await _check_goal_fields(f, ctx.client_id)
    with store().conn() as c:
        if c.execute("SELECT COUNT(*) FROM engagement_goals WHERE client_id=? AND archived=0", (ctx.client_id,)).fetchone()[0] >= 10:
            raise ApiError(422, "too_many_goals", "You can have up to 10 active goals.")
        t = now()
        gid = c.execute("INSERT INTO engagement_goals (client_id, name, target_amount, target_date, savings_id, created_at, "
                        "updated_at) VALUES (?,?,?,?,?,?,?)", (ctx.client_id, f["name"].strip(), f["targetAmount"],
                                                              f.get("targetDate"), f.get("savingsAccountId"), t, t)).lastrowid
    return await _goal_view(_own_goal(gid, ctx.client_id))


@router.put("/v1/goals/{goal_id}")
async def update_goal(goal_id: int, body: GoalBody, ctx: MemberContext = Depends(member_ctx)):
    g = _own_goal(goal_id, ctx.client_id)
    f = body.model_dump(exclude_unset=True)
    await _check_goal_fields(f, ctx.client_id)
    cols = {}
    for k, col in (("name", "name"), ("targetAmount", "target_amount"), ("targetDate", "target_date"),
                   ("savingsAccountId", "savings_id")):
        if k in f:
            cols[col] = f[k].strip() if k == "name" and f[k] else f[k]
    if "archived" in f:
        cols["archived"] = int(bool(f["archived"]))
    if "target_amount" in cols and cols["target_amount"] != g["target_amount"]:
        cols["reached_at"] = None  # a new target can be reached (and celebrated) again
    cols["updated_at"] = now()
    with store().conn() as c:
        c.execute(f"UPDATE engagement_goals SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), goal_id))
    return await _goal_view(_own_goal(goal_id, ctx.client_id))


@router.delete("/v1/goals/{goal_id}")
async def delete_goal(goal_id: int, ctx: MemberContext = Depends(member_ctx)):
    _own_goal(goal_id, ctx.client_id)
    with store().conn() as c:
        c.execute("DELETE FROM engagement_goal_deposits WHERE goal_id=?", (goal_id,))
        c.execute("DELETE FROM engagement_goals WHERE id=?", (goal_id,))
    return {"ok": True}


class TagBody(BaseModel):
    intentId: str = Field(max_length=64)


@router.post("/v1/goals/{goal_id}/deposits")
async def tag_deposit(goal_id: int, body: TagBody, ctx: MemberContext = Depends(member_ctx)):
    """Count one of the member's posted savings deposits towards a goal (goals without a linked account)."""
    g = _own_goal(goal_id, ctx.client_id)
    if g["savings_id"]:
        raise ApiError(422, "linked_goal", "This goal follows a savings account balance; deposits are counted automatically.")
    intent = _intent(body.intentId)
    if not intent or intent["client_id"] != ctx.client_id or intent["status"] != "posted" \
            or intent["purpose"] not in ("savings_deposit", "child_savings_deposit"):
        raise ApiError(404, "not_found", "No posted savings deposit with this id.")
    with store().conn() as c:
        cur = c.execute("INSERT OR IGNORE INTO engagement_goal_deposits (intent_id, goal_id, amount, tagged_at) VALUES (?,?,?,?)",
                        (body.intentId, goal_id, int(intent["amount"]), now()))
    if cur.rowcount != 1:
        raise ApiError(409, "already_tagged", "This deposit already counts towards a goal.")
    return await _goal_view(_own_goal(goal_id, ctx.client_id))


async def _check_goals():
    with store().conn() as c:
        goals = c.execute("SELECT * FROM engagement_goals WHERE reached_at IS NULL AND archived=0").fetchall()
    for g in goals:
        await _goal_view(g)


# ================================================================ support enquiries

ENQ_STATUSES = ("open", "in_progress", "pending_member", "resolved", "closed")
ENQ_CATEGORIES = ("payments", "membership", "shares", "savings", "statements", "app", "other")
MAX_ATTACHMENT = 5 * 1024 * 1024
SNIFF = ((b"%PDF-", "application/pdf"), (b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"))


def _enq_ref(i: int) -> str:
    return f"ENQ-{i:06d}"


def _enquiry_view(e, messages: bool = False, include_internal: bool = False, staff: bool | None = None) -> dict:
    """staff defaults to include_internal. Members never see queue fields (assignee, priority, SLA, member ids)."""
    staff = include_internal if staff is None else staff
    out = {"id": e["id"], "ref": _enq_ref(e["id"]), "subject": e["subject"], "category": e["category"],
           "status": e["status"], "createdAt": iso(e["created_at"]), "updatedAt": iso(e["updated_at"]),
           "firstResponseAt": iso(e["first_response_at"]), "lastMessageAt": iso(e["last_message_at"]),
           "lastAuthor": e["last_author"]}
    if staff:
        t = now()
        overdue = (e["first_response_at"] is None and e["status"] in ("open", "in_progress") and t > e["sla_due_at"])
        out.update({"clientId": e["client_id"], "memberNo": e["member_no"], "memberName": e["member_name"],
                    "priority": e["priority"], "assignee": e["assignee"], "slaDueAt": iso(e["sla_due_at"]),
                    "overdue": overdue})
    if messages:
        with store().conn() as c:
            msgs = c.execute("SELECT * FROM engagement_messages WHERE enquiry_id=? ORDER BY id", (e["id"],)).fetchall()
            atts = c.execute("SELECT id, message_id, name, content_type, size FROM engagement_attachments WHERE enquiry_id=?",
                             (e["id"],)).fetchall()
        by_msg: dict = {}
        for a in atts:
            by_msg.setdefault(a["message_id"], []).append({"id": a["id"], "name": a["name"], "contentType": a["content_type"],
                                                           "size": a["size"]})
        out["messages"] = [{"id": m["id"], "author": m["author"], "staff": m["staff"] if include_internal else None,
                            "body": m["body"], "internal": bool(m["internal"]), "createdAt": iso(m["created_at"]),
                            "attachments": by_msg.get(m["id"], [])}
                           for m in msgs if include_internal or not m["internal"]]
    return out


def _own_enquiry(enquiry_id: int, client_id: int):
    with store().conn() as c:
        e = c.execute("SELECT * FROM engagement_enquiries WHERE id=? AND client_id=?", (enquiry_id, client_id)).fetchone()
    if not e:
        raise ApiError(404, "not_found", "Enquiry not found.")
    return e


def _enquiry(enquiry_id: int):
    with store().conn() as c:
        e = c.execute("SELECT * FROM engagement_enquiries WHERE id=?", (enquiry_id,)).fetchone()
    if not e:
        raise ApiError(404, "not_found", "Enquiry not found.")
    return e


class EnquiryBody(BaseModel):
    subject: str = Field(min_length=3, max_length=120)
    category: str = "other"
    message: str = Field(min_length=1, max_length=4000)


class MessageBody(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@router.get("/v1/support/enquiries")
async def member_enquiries(ctx: MemberContext = Depends(member_ctx)):
    with store().conn() as c:
        rows = c.execute("SELECT * FROM engagement_enquiries WHERE client_id=? ORDER BY last_message_at DESC LIMIT 100",
                         (ctx.client_id,)).fetchall()
    return {"items": [_enquiry_view(e) for e in rows], "slaHours": settings().sla_hours}


@router.post("/v1/support/enquiries")
async def create_enquiry(body: EnquiryBody, ctx: MemberContext = Depends(member_ctx)):
    if body.category not in ENQ_CATEGORIES:
        raise ApiError(422, "bad_category", f"Category must be one of {', '.join(ENQ_CATEGORIES)}.")
    t = now()
    with store().conn() as c:
        open_count = c.execute("SELECT COUNT(*) FROM engagement_enquiries WHERE client_id=? AND status IN "
                               "('open','in_progress','pending_member')", (ctx.client_id,)).fetchone()[0]
        today = c.execute("SELECT COUNT(*) FROM engagement_enquiries WHERE client_id=? AND created_at>?",
                          (ctx.client_id, t - 86400)).fetchone()[0]
    if open_count >= 5 or today >= 10:
        raise ApiError(429, "too_many_enquiries", "You have several open enquiries. We will reply to those first.")
    try:
        client = await core().get(f"/clients/{ctx.client_id}")
    except FineractError:
        client = {}
    with store().conn() as c:
        eid = c.execute("""INSERT INTO engagement_enquiries (client_id, member_no, member_name, subject, category, status,
                           created_at, updated_at, sla_due_at, last_message_at, last_author)
                           VALUES (?,?,?,?,?, 'open', ?,?,?,?, 'member')""",
                        (ctx.client_id, client.get("accountNo"), client.get("displayName"), body.subject.strip(),
                         body.category, t, t, t + settings().sla_hours * 3600, t)).lastrowid
        c.execute("INSERT INTO engagement_messages (enquiry_id, author, body, created_at) VALUES (?, 'member', ?, ?)",
                  (eid, body.message.strip(), t))
    return _enquiry_view(_own_enquiry(eid, ctx.client_id), messages=True)


@router.get("/v1/support/enquiries/{enquiry_id}")
async def member_enquiry(enquiry_id: int, ctx: MemberContext = Depends(member_ctx)):
    return _enquiry_view(_own_enquiry(enquiry_id, ctx.client_id), messages=True)


@router.post("/v1/support/enquiries/{enquiry_id}/messages")
async def member_reply(enquiry_id: int, body: MessageBody, ctx: MemberContext = Depends(member_ctx)):
    e = _own_enquiry(enquiry_id, ctx.client_id)
    if e["status"] == "closed":
        raise ApiError(422, "closed", "This enquiry is closed. Start a new one.")
    t = now()
    with store().conn() as c:
        c.execute("INSERT INTO engagement_messages (enquiry_id, author, body, created_at) VALUES (?, 'member', ?, ?)",
                  (enquiry_id, body.message.strip(), t))
        # A member reply re-opens a resolved enquiry and puts it back in the staff queue.
        c.execute("UPDATE engagement_enquiries SET status=CASE WHEN status IN ('pending_member','resolved') THEN 'open' "
                  "ELSE status END, last_message_at=?, last_author='member', updated_at=? WHERE id=?", (t, t, enquiry_id))
    return _enquiry_view(_own_enquiry(enquiry_id, ctx.client_id), messages=True)


async def _read_upload(request: Request) -> tuple[bytes, str, str]:
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_ATTACHMENT:
            raise ApiError(413, "too_large", "Files can be at most 5 MB.")
    ctype = next((t for magic, t in SNIFF if data.startswith(magic)), None)
    if not ctype:
        raise ApiError(415, "file_type", "Attach a PDF, JPEG or PNG file.")
    ext = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}[ctype]
    name = re.sub(r"[^A-Za-z0-9._ -]", "", (request.headers.get("x-filename") or "").split("/")[-1]).strip()[:100] or "file"
    if not name.lower().endswith(ext):
        name = name.rsplit(".", 1)[0] + ext
    return data, ctype, name


@router.post("/v1/support/enquiries/{enquiry_id}/attachments")
async def member_attach(enquiry_id: int, request: Request, ctx: MemberContext = Depends(member_ctx)):
    """Raw file body (PDF / JPEG / PNG, <= 5 MB) with optional header X-Filename. Attached to the member's
    latest message; at most 10 files per enquiry."""
    e = _own_enquiry(enquiry_id, ctx.client_id)
    if e["status"] == "closed":
        raise ApiError(422, "closed", "This enquiry is closed. Start a new one.")
    with store().conn() as c:
        if c.execute("SELECT COUNT(*) FROM engagement_attachments WHERE enquiry_id=?", (enquiry_id,)).fetchone()[0] >= 10:
            raise ApiError(422, "too_many_files", "This enquiry already has 10 files.")
    data, ctype, name = await _read_upload(request)
    with store().conn() as c:
        msg = c.execute("SELECT id FROM engagement_messages WHERE enquiry_id=? AND author='member' ORDER BY id DESC LIMIT 1",
                        (enquiry_id,)).fetchone()
        c.execute("INSERT INTO engagement_attachments (enquiry_id, message_id, name, content_type, size, data, uploaded_by, "
                  "created_at) VALUES (?,?,?,?,?,?,?,?)", (enquiry_id, msg["id"] if msg else None, name, ctype, len(data),
                                                           data, f"member:{ctx.client_id}", now()))
    return _enquiry_view(_own_enquiry(enquiry_id, ctx.client_id), messages=True)


def _attachment_response(row) -> Response:
    disp = "inline" if row["content_type"].startswith("image/") else "attachment"
    return Response(row["data"], media_type=row["content_type"], headers={
        "Content-Disposition": f'{disp}; filename="{row["name"]}"', "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox"})


@router.get("/v1/support/attachments/{att_id}")
async def member_attachment(att_id: int, ctx: MemberContext = Depends(member_ctx)):
    with store().conn() as c:
        row = c.execute("SELECT a.* FROM engagement_attachments a JOIN engagement_enquiries e ON e.id=a.enquiry_id "
                        "WHERE a.id=? AND e.client_id=?", (att_id, ctx.client_id)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "File not found.")
    return _attachment_response(row)


# ---- staff inbox

@router.get("/v1/admin/support/enquiries")
async def staff_enquiries(status: str = "", assignee: str = "", q: str = "", overdue: bool = False,
                          limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                          staff: str = Depends(STAFF_READ)):
    with store().conn() as c:
        rows = c.execute("SELECT * FROM engagement_enquiries ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 "
                         "ELSE 2 END, last_message_at DESC").fetchall()
    views = [_enquiry_view(e, staff=True) for e in rows]
    counts = {s: sum(1 for v in views if v["status"] == s) for s in ENQ_STATUSES}
    counts["overdue"] = sum(1 for v in views if v["overdue"])
    q = q.strip().lower()

    def keep(v):
        if status and v["status"] != status:
            return False
        if assignee == "-" and v["assignee"]:
            return False
        if assignee and assignee != "-" and (v["assignee"] or "") != assignee:
            return False
        if overdue and not v["overdue"]:
            return False
        hay = f"{v['ref']} {v['subject']} {v['memberName'] or ''} {v['memberNo'] or ''}".lower()
        return not q or q in hay

    views = [v for v in views if keep(v)]
    return {"items": views[offset:offset + limit], "total": len(views), "counts": counts}


@router.get("/v1/admin/support/enquiries/{enquiry_id}")
async def staff_enquiry(enquiry_id: int, request: Request, staff: str = Depends(STAFF_READ)):
    e = _enquiry(enquiry_id)
    store().audit(f"staff:{staff}", "support_enquiry_viewed", e["client_id"], {"id": enquiry_id}, client_ip(request))
    return _enquiry_view(e, messages=True, include_internal=True)


class StaffMessageBody(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    internal: bool = False


@router.post("/v1/admin/support/enquiries/{enquiry_id}/messages")
async def staff_reply(enquiry_id: int, body: StaffMessageBody, request: Request, staff: str = Depends(STAFF_READ)):
    e = _enquiry(enquiry_id)
    t = now()
    with store().conn() as c:
        c.execute("INSERT INTO engagement_messages (enquiry_id, author, staff, body, internal, created_at) "
                  "VALUES (?, 'staff', ?, ?, ?, ?)", (enquiry_id, staff, body.body.strip(), int(body.internal), t))
        if not body.internal:
            c.execute("UPDATE engagement_enquiries SET first_response_at=COALESCE(first_response_at, ?), "
                      "status=CASE WHEN status IN ('open','in_progress') THEN 'pending_member' ELSE status END, "
                      "assignee=COALESCE(assignee, ?), last_message_at=?, last_author='staff', updated_at=? WHERE id=?",
                      (t, staff, t, t, enquiry_id))
        else:
            c.execute("UPDATE engagement_enquiries SET updated_at=? WHERE id=?", (t, enquiry_id))
    store().audit(f"staff:{staff}", "support_note" if body.internal else "support_reply", e["client_id"],
                  {"id": enquiry_id}, client_ip(request))
    if not body.internal:
        notify_member(e["client_id"], "support", "support_reply", {"enquiryRef": _enq_ref(enquiry_id)},
                      idempotency_key=f"support_reply:{enquiry_id}:{t}")
    return _enquiry_view(_enquiry(enquiry_id), messages=True, include_internal=True)


class EnquiryUpdate(BaseModel):
    status: str | None = None
    assignee: str | None = Field(default=None, max_length=100)
    priority: str | None = None


@router.put("/v1/admin/support/enquiries/{enquiry_id}")
async def staff_update(enquiry_id: int, body: EnquiryUpdate, request: Request, staff: str = Depends(STAFF_READ)):
    e = _enquiry(enquiry_id)
    cols = {}
    if body.status is not None:
        if body.status not in ENQ_STATUSES:
            raise ApiError(422, "bad_status", f"Status must be one of {', '.join(ENQ_STATUSES)}.")
        cols["status"] = body.status
    if body.priority is not None:
        if body.priority not in ("low", "normal", "high"):
            raise ApiError(422, "bad_priority", "Priority must be low, normal or high.")
        cols["priority"] = body.priority
    if body.assignee is not None:
        cols["assignee"] = body.assignee.strip() or None
    if not cols:
        return _enquiry_view(e, messages=True, include_internal=True)
    cols["updated_at"] = now()
    with store().conn() as c:
        c.execute(f"UPDATE engagement_enquiries SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), enquiry_id))
    store().audit(f"staff:{staff}", "support_enquiry_updated", e["client_id"],
                  {"id": enquiry_id, **{k: v for k, v in cols.items() if k != "updated_at"}}, client_ip(request))
    return _enquiry_view(_enquiry(enquiry_id), messages=True, include_internal=True)


@router.get("/v1/admin/support/attachments/{att_id}")
async def staff_attachment(att_id: int, request: Request, staff: str = Depends(STAFF_READ)):
    with store().conn() as c:
        row = c.execute("SELECT a.*, e.client_id FROM engagement_attachments a JOIN engagement_enquiries e "
                        "ON e.id=a.enquiry_id WHERE a.id=?", (att_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "File not found.")
    store().audit(f"staff:{staff}", "support_attachment_viewed", row["client_id"], {"id": att_id}, client_ip(request))
    return _attachment_response(row)


# ================================================================ referral-source analytics

@router.get("/v1/admin/analytics/referrals")
async def referral_sources(request: Request, staff: str = Depends(STAFF_READ)):
    """Counts of m_member_profile.<REFERRAL_COLUMN> (Fineract datatable, advanced query API), read with the
    gateway service user (needs READ_m_member_profile)."""
    s = settings()
    counts: dict[str, int] = {}
    total, page, size = 0, 0, 500
    while page < 200:  # hard stop at 100k members
        try:
            res = await core().post(f"/datatables/{s.profile_datatable}/query", {
                "request": {"resultColumns": ["client_id", s.referral_column]}, "page": page, "size": size})
        except FineractError as exc:
            if exc.status == 422:
                raise ApiError(404, "not_configured", "The member profile datatable is not set up yet.")
            raise
        items = (res or {}).get("content") or (res or {}).get("pageItems") or []
        for it in items:
            it = it.get("members", it) if isinstance(it, dict) else {}
            src = str(it.get(s.referral_column) or "").strip() or "Not stated"
            counts[src] = counts.get(src, 0) + 1
            total += 1
        if len(items) < size:
            break
        page += 1
    store().audit(f"staff:{staff}", "referral_report", None, None, client_ip(request))
    return {"total": total, "sources": [{"source": k, "count": v}
                                        for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]}


# ================================================================ digital membership card

CARD_PREFIX = "ZCS1"


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign_card(payload: dict) -> str:
    key = settings().member_card_key
    if not key:
        raise ApiError(503, "card_unavailable", "Membership cards are not set up yet.")
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    mac = hmac.new(key.encode(), f"{CARD_PREFIX}.{body}".encode(), hashlib.sha256).digest()[:16]
    return f"{CARD_PREFIX}.{body}.{_b64(mac)}"


def verify_card(token: str) -> dict:
    key = settings().member_card_key
    if not key:
        raise ApiError(503, "card_unavailable", "Membership cards are not set up yet.")
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != CARD_PREFIX:
        return {"valid": False, "reason": "not_a_card"}
    try:
        mac = _unb64(parts[2])
        expected = hmac.new(key.encode(), f"{CARD_PREFIX}.{parts[1]}".encode(), hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(mac, expected):
            return {"valid": False, "reason": "bad_signature"}
        return {"valid": True, "payload": json.loads(_unb64(parts[1]))}
    except (ValueError, TypeError):
        return {"valid": False, "reason": "bad_signature"}


async def _valid_until(client_id: int, client: dict) -> str | None:
    """End of the current subscription period. Asks the obligations module (WS-D) when it exposes
    subscription_period_end(client_id) -> 'YYYY-MM-DD'; else activation date + whole renewal periods."""
    try:
        from . import obligations  # type: ignore
        fn = getattr(obligations, "subscription_period_end", None)
        if fn is not None:
            res = fn(client_id)
            if inspect.isawaitable(res):
                res = await res
            if res:
                return str(res)[:10]
    except ImportError:
        pass
    act = client.get("activationDate")
    if not (isinstance(act, list) and len(act) >= 3):
        return None
    months = int(scheme.get()["fees"].get("renewalMonths") or 12)
    start = date(act[0], act[1], min(act[2], 28))
    today = datetime.now(TZ).date()
    n = 1
    while True:
        m = start.month - 1 + months * n
        end = date(start.year + m // 12, m % 12 + 1, start.day)
        if end >= today or n > 200:
            return end.isoformat()
        n += 1


async def member_status(client_id: int, client: dict) -> str:
    """Membership status: the registration module's (WS-A) when it exposes member_status(client_id),
    else from Fineract and the gateway's own record."""
    try:
        from . import registration  # type: ignore
        fn = getattr(registration, "member_status", None)
        if fn is not None:
            res = fn(client_id)
            if inspect.isawaitable(res):
                res = await res
            if isinstance(res, dict):
                res = res.get("status")
            if res:
                return str(res)
    except ImportError:
        pass
    active = client.get("active") or (client.get("status") or {}).get("value") == "Active"
    return "active" if active else "inactive"


@router.get("/v1/member-card")
async def member_card(ctx: MemberContext = Depends(member_ctx)):
    client = await core().get(f"/clients/{ctx.client_id}")
    status = await member_status(ctx.client_id, client)
    valid_until = await _valid_until(ctx.client_id, client)
    issued = now()
    payload = {"c": ctx.client_id, "m": client.get("accountNo"), "v": valid_until, "i": issued}
    brand = scheme.get()["brand"]
    return {"name": client.get("displayName"), "memberNo": client.get("accountNo"), "status": status,
            "validUntil": valid_until, "memberSince": "-".join(f"{x:02d}" for x in client["activationDate"][:3])
            if isinstance(client.get("activationDate"), list) else None,
            "photoUrl": "/mobile/api/v1/member-card/photo" if client.get("imagePresent") else None,
            "scheme": {"name": brand.get("name"), "short": brand.get("short")},
            "qr": sign_card(payload), "issuedAt": iso(issued)}


@router.get("/v1/member-card/photo")
async def member_card_photo(ctx: MemberContext = Depends(member_ctx)):
    """The member's own Fineract photo (data URL from /clients/{id}/images) as an image response."""
    # Fineract answers this one as text/plain (a data URL), so it bypasses the JSON helper.
    try:
        got = await core().get_bytes(f"/clients/{int(ctx.client_id)}/images?maxWidth=360&maxHeight=420",
                                     accept="text/plain")
    except FineractError as exc:
        if exc.status == 503:
            raise ApiError(503, "core_unavailable", "The SACCO system is temporarily unavailable. Try again shortly.")
        got = None
    text = got[0].decode("ascii", "replace") if got else ""
    m = re.match(r"^data:(image/(?:jpeg|png|gif));base64,(.+)$", text.strip(), re.S)
    if not m:
        raise ApiError(404, "not_found", "No photo on file.")
    return Response(base64.b64decode(m.group(2)), media_type=m.group(1),
                    headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


class VerifyBody(BaseModel):
    payload: str = Field(max_length=1024)


@router.post("/v1/admin/member-card/verify")
async def verify_member_card(body: VerifyBody, request: Request, staff: str = Depends(STAFF_READ)):
    res = verify_card(body.payload)
    if not res["valid"]:
        store().audit(f"staff:{staff}", "member_card_rejected", None, {"reason": res["reason"]}, client_ip(request))
        return {"valid": False, "reason": res["reason"]}
    p = res["payload"]
    client_id = int(p.get("c") or 0)
    try:
        client = await core().get(f"/clients/{client_id}")
    except FineractError:
        return {"valid": False, "reason": "unknown_member"}
    if client.get("accountNo") != p.get("m"):
        return {"valid": False, "reason": "unknown_member"}
    status = await member_status(client_id, client)
    valid_until = await _valid_until(client_id, client)
    expired = bool(valid_until and valid_until < datetime.now(TZ).date().isoformat())
    store().audit(f"staff:{staff}", "member_card_verified", client_id, {"status": status}, client_ip(request))
    return {"valid": True, "clientId": client_id, "memberNo": client.get("accountNo"), "name": client.get("displayName"),
            "status": status, "validUntil": valid_until, "expired": expired, "issuedAt": iso(p.get("i")),
            "current": status == "active" and not expired}


JOBS = [Job("goals_reached", 6 * 3600, _check_goals)]
