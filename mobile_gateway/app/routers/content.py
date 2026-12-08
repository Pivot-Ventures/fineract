"""Announcements, opportunities, AGM notices and financial-education content (scope 3.6, 4.3, 5.4, 6.4, 6.5).

Staff (Desk -> Announcements & content) write posts in a small markdown subset, choose an audience and a
category, and publish now, schedule, expire or archive them. Members read them in the app. Bodies are
never HTML: the API returns `blocks` (headings, paragraphs, list items, quotes with bold / italic / link
spans) that clients render as plain text nodes.

A post published with `notify` fans out an `announcement` notification once, through
app.notify.notify_member, which respects each member's preferences (category announcements /
opportunities / education).

Also here: GET /v1/scheme/public (no auth): the public facts about the scheme from app.scheme.get().
"""

from __future__ import annotations

import collections
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import scheme
from ..deps import ApiError, MemberContext, client_ip, member_ctx, now, staff_with, store, throttle
from ..jobs import Job
from ..notify import notify_member

SCHEMA = """
CREATE TABLE IF NOT EXISTS content_posts (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    title            TEXT NOT NULL,
    summary          TEXT NOT NULL DEFAULT '',
    body             TEXT NOT NULL DEFAULT '',
    category         TEXT NOT NULL,            -- announcement | opportunity | education | agm_notice
    audience         TEXT NOT NULL,            -- all | members | applicants | institutions | guardians
    state            TEXT NOT NULL DEFAULT 'draft',   -- draft | published | archived (scheduled / expired are derived)
    publish_at       INTEGER,
    expires_at       INTEGER,
    published_at     INTEGER,
    notify           INTEGER NOT NULL DEFAULT 0,
    notified_at      INTEGER,
    pinned           INTEGER NOT NULL DEFAULT 0,
    attachment       BLOB,
    attachment_name  TEXT,
    attachment_size  INTEGER,
    created_by       TEXT NOT NULL,
    created_at       INTEGER NOT NULL,
    updated_by       TEXT NOT NULL,
    updated_at       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS content_posts_live ON content_posts (state, publish_at);
CREATE TABLE IF NOT EXISTS content_reads (
    post_id    INTEGER NOT NULL,
    client_id  INTEGER NOT NULL,
    read_at    INTEGER NOT NULL,
    PRIMARY KEY (post_id, client_id)
);
"""

router = APIRouter()

CATEGORIES = ("announcement", "opportunity", "education", "agm_notice")
AUDIENCES = ("all", "members", "applicants", "institutions", "guardians")
# notification category (app.notify.CATEGORIES) for each content category
NOTIFY_CATEGORY = {"announcement": "announcements", "agm_notice": "announcements",
                   "opportunity": "opportunities", "education": "education"}
MAX_ATTACHMENT = 5 * 1024 * 1024
TZ = ZoneInfo("Africa/Kampala")

WRITE = staff_with("CREATE_SMSCAMPAIGN", message="Your role cannot publish member communications.")
READ = staff_with("READ_CLIENT", "CREATE_SMSCAMPAIGN", message="Your role cannot view member communications.")

_public_hits: dict = collections.defaultdict(collections.deque)


# ---------------------------------------------------------------- markdown-lite (no HTML, ever)

_INLINE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__|\*(.+?)\*|_(.+?)_|\[([^\]]{1,200})\]\(([^)\s]{1,500})\)")
_SAFE_HREF = re.compile(r"^(https://|http://|mailto:|tel:)[^\s<>\"']+$", re.I)


def _spans(text: str, bold=False, italic=False) -> list[dict]:
    out, pos = [], 0
    for m in _INLINE.finditer(text):
        if m.start() > pos:
            out.append({"text": text[pos:m.start()]})
        if m.group(1) or m.group(2):
            out += [dict(s, bold=True) for s in _spans(m.group(1) or m.group(2), True, italic)]
        elif m.group(3) or m.group(4):
            out += [dict(s, italic=True) for s in _spans(m.group(3) or m.group(4), bold, True)]
        else:
            label, href = m.group(5), m.group(6)
            span = {"text": label}
            if _SAFE_HREF.match(href):
                span["href"] = href
            else:
                span["text"] = f"{label} ({href})"
            out.append(span)
        pos = m.end()
    if pos < len(text):
        out.append({"text": text[pos:]})
    for s in out:  # tidy: only true flags
        for k in ("bold", "italic"):
            if not s.get(k):
                s.pop(k, None)
    return [s for s in out if s["text"]]


def render_blocks(body: str) -> list[dict]:
    """Markdown subset -> blocks. Supports '# '/'## ' headings, '- '/'* '/'1. ' list items, '> ' quotes,
    paragraphs separated by blank lines, **bold**, *italic*, [label](https://link). Anything else,
    including HTML tags, is plain text."""
    blocks: list[dict] = []
    para: list[str] = []

    def flush():
        if para:
            blocks.append({"type": "p", "spans": _spans(" ".join(para))})
            para.clear()

    for raw in (body or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            flush()
            continue
        m = re.match(r"^(#{1,3})\s+(.*)$", line)
        if m:
            flush()
            blocks.append({"type": "h", "level": len(m.group(1)), "spans": _spans(m.group(2))})
            continue
        m = re.match(r"^(?:[-*•]|\d{1,3}[.)])\s+(.*)$", line)
        if m:
            flush()
            blocks.append({"type": "li", "spans": _spans(m.group(1))})
            continue
        if line.startswith(">"):
            flush()
            blocks.append({"type": "quote", "spans": _spans(line.lstrip("> ").strip())})
            continue
        para.append(line)
    flush()
    return [b for b in blocks if b["spans"]]


def plain_text(body: str) -> str:
    return " ".join("".join(s["text"] for s in b["spans"]) for b in render_blocks(body))


# ---------------------------------------------------------------- time helpers

def parse_time(value: str | None) -> int | None:
    """ISO 8601 -> epoch seconds. A value without a timezone is Kampala local time."""
    if value in (None, ""):
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(422, "bad_time", f"Not a valid date and time: {str(value)[:40]}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return int(dt.timestamp())


def iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


# ---------------------------------------------------------------- views

def status_of(row, t: int | None = None) -> str:
    t = t or now()
    if row["state"] != "published":
        return row["state"]
    if row["publish_at"] and row["publish_at"] > t:
        return "scheduled"
    if row["expires_at"] and row["expires_at"] <= t:
        return "expired"
    return "published"


def staff_view(row, read_count: int | None = None) -> dict:
    return {
        "id": row["id"], "title": row["title"], "summary": row["summary"], "body": row["body"],
        "blocks": render_blocks(row["body"]), "category": row["category"], "audience": row["audience"],
        "status": status_of(row), "publishAt": iso(row["publish_at"]), "expiresAt": iso(row["expires_at"]),
        "publishedAt": iso(row["published_at"]), "notify": bool(row["notify"]), "notifiedAt": iso(row["notified_at"]),
        "pinned": bool(row["pinned"]),
        "attachment": {"name": row["attachment_name"], "size": row["attachment_size"]} if row["attachment_name"] else None,
        "createdBy": row["created_by"], "createdAt": iso(row["created_at"]), "updatedBy": row["updated_by"],
        "updatedAt": iso(row["updated_at"]), "readCount": read_count if read_count is not None else _read_count(row["id"]),
    }


def member_view(row, read: bool) -> dict:
    return {
        "id": row["id"], "title": row["title"], "summary": row["summary"] or plain_text(row["body"])[:200],
        "blocks": render_blocks(row["body"]), "category": row["category"],
        "publishedAt": iso(row["publish_at"] or row["published_at"]), "expiresAt": iso(row["expires_at"]),
        "pinned": bool(row["pinned"]), "hasAttachment": bool(row["attachment_name"]),
        "attachmentName": row["attachment_name"], "read": read,
    }


def _read_count(post_id: int) -> int:
    with store().conn() as c:
        return c.execute("SELECT COUNT(*) FROM content_reads WHERE post_id=?", (post_id,)).fetchone()[0]


def _post(post_id: int):
    with store().conn() as c:
        row = c.execute("SELECT * FROM content_posts WHERE id=?", (post_id,)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "Post not found.")
    return row


# ---------------------------------------------------------------- audiences

async def member_audiences(client_id: int) -> set[str]:
    """Audiences a signed-in member belongs to. Guardian / institution membership comes from the
    children / institutions modules when they expose is_guardian(client_id) / is_signatory(client_id)."""
    found = {"all", "members"}
    for module, fn, audience in (("children", "is_guardian", "guardians"),
                                 ("institutions", "is_signatory", "institutions")):
        try:
            mod = __import__(f"app.routers.{module}", fromlist=[fn])
            check = getattr(mod, fn, None)
            if check is not None:
                res = check(client_id)
                if hasattr(res, "__await__"):
                    res = await res
                if res:
                    found.add(audience)
        except Exception:  # a missing or failing module never hides general content
            continue
    return found


def _live_clause(audiences) -> tuple[str, list]:
    marks = ",".join("?" * len(audiences))
    t = now()
    return (f"state='published' AND (publish_at IS NULL OR publish_at<=?) AND (expires_at IS NULL OR expires_at>?) "
            f"AND audience IN ({marks})", [t, t, *sorted(audiences)])


# ---------------------------------------------------------------- staff API

class PostBody(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    summary: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=20000)
    category: str | None = None
    audience: str | None = None
    publishAt: str | None = None
    expiresAt: str | None = None
    notify: bool | None = None
    pinned: bool | None = None


def _validate(fields: dict, creating: bool):
    if creating or "title" in fields:
        if not (fields.get("title") or "").strip():
            raise ApiError(422, "title_required", "Give the post a title.")
    if fields.get("category") is not None and fields["category"] not in CATEGORIES:
        raise ApiError(422, "bad_category", f"Category must be one of {', '.join(CATEGORIES)}.")
    if fields.get("audience") is not None and fields["audience"] not in AUDIENCES:
        raise ApiError(422, "bad_audience", f"Audience must be one of {', '.join(AUDIENCES)}.")


@router.get("/v1/admin/content")
async def admin_list(status: str = "", category: str = "", q: str = "", limit: int = Query(50, ge=1, le=100),
                     offset: int = Query(0, ge=0), staff: str = Depends(READ)):
    with store().conn() as c:
        rows = c.execute("SELECT * FROM content_posts ORDER BY pinned DESC, COALESCE(publish_at, created_at) DESC, id DESC").fetchall()
        counts = dict(c.execute("SELECT post_id, COUNT(*) FROM content_reads GROUP BY post_id").fetchall())
    t = now()
    q = q.strip().lower()
    rows = [r for r in rows
            if (not status or status_of(r, t) == status) and (not category or r["category"] == category)
            and (not q or q in r["title"].lower() or q in r["body"].lower())]
    return {"items": [staff_view(r, counts.get(r["id"], 0)) for r in rows[offset:offset + limit]], "total": len(rows)}


@router.post("/v1/admin/content")
async def admin_create(body: PostBody, request: Request, staff: str = Depends(WRITE)):
    f = body.model_dump()
    f["category"] = f.get("category") or "announcement"
    f["audience"] = f.get("audience") or "members"
    _validate(f, creating=True)
    t = now()
    publish_at, expires_at = parse_time(f.get("publishAt")), parse_time(f.get("expiresAt"))
    if publish_at and expires_at and expires_at <= publish_at:
        raise ApiError(422, "bad_expiry", "The expiry must be after the publish time.")
    with store().conn() as c:
        cur = c.execute(
            """INSERT INTO content_posts (title, summary, body, category, audience, publish_at, expires_at, notify, pinned,
               created_by, created_at, updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (f["title"].strip(), (f.get("summary") or "").strip(), f.get("body") or "", f["category"], f["audience"],
             publish_at, expires_at, int(bool(f.get("notify"))), int(bool(f.get("pinned"))), staff, t, staff, t))
        post_id = cur.lastrowid
    store().audit(f"staff:{staff}", "content_created", None, {"id": post_id, "title": f["title"][:80]}, client_ip(request))
    return staff_view(_post(post_id), 0)


@router.get("/v1/admin/content/{post_id}")
async def admin_get(post_id: int, staff: str = Depends(READ)):
    return staff_view(_post(post_id))


@router.put("/v1/admin/content/{post_id}")
async def admin_update(post_id: int, body: PostBody, request: Request, staff: str = Depends(WRITE)):
    row = _post(post_id)
    f = body.model_dump(exclude_unset=True)
    _validate(f, creating=False)
    cols: dict = {}
    for key, col in (("title", "title"), ("summary", "summary"), ("body", "body"), ("category", "category"),
                     ("audience", "audience")):
        if f.get(key) is not None:
            cols[col] = f[key].strip() if key in ("title", "summary") else f[key]
    if "publishAt" in f:
        cols["publish_at"] = parse_time(f["publishAt"])
    if "expiresAt" in f:
        cols["expires_at"] = parse_time(f["expiresAt"])
    if f.get("notify") is not None:
        if row["notified_at"] and f["notify"] and not row["notify"]:
            raise ApiError(422, "already_notified", "Members were already notified about this post.")
        cols["notify"] = int(f["notify"])
    if f.get("pinned") is not None:
        cols["pinned"] = int(f["pinned"])
    pa = cols.get("publish_at", row["publish_at"])
    ea = cols.get("expires_at", row["expires_at"])
    if pa and ea and ea <= pa:
        raise ApiError(422, "bad_expiry", "The expiry must be after the publish time.")
    cols.update(updated_by=staff, updated_at=now())
    with store().conn() as c:
        c.execute(f"UPDATE content_posts SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), post_id))
    store().audit(f"staff:{staff}", "content_updated", None, {"id": post_id, "fields": sorted(f)}, client_ip(request))
    return staff_view(_post(post_id))


class PublishBody(BaseModel):
    publishAt: str | None = None


@router.post("/v1/admin/content/{post_id}/publish")
async def admin_publish(post_id: int, request: Request, body: PublishBody | None = None, staff: str = Depends(WRITE)):
    row = _post(post_id)
    if row["state"] == "archived":
        raise ApiError(422, "archived", "Archived posts cannot be published. Create a new post instead.")
    t = now()
    publish_at = parse_time(body.publishAt if body else None) or t
    if row["expires_at"] and row["expires_at"] <= publish_at:
        raise ApiError(422, "bad_expiry", "This post would already be expired. Change the expiry first.")
    with store().conn() as c:
        c.execute("UPDATE content_posts SET state='published', publish_at=?, published_at=COALESCE(published_at, ?), "
                  "updated_by=?, updated_at=? WHERE id=?", (publish_at, publish_at, staff, t, post_id))
    store().audit(f"staff:{staff}", "content_published" if publish_at <= t else "content_scheduled", None,
                  {"id": post_id, "publishAt": iso(publish_at)}, client_ip(request))
    if publish_at <= t:
        await fan_out(post_id)
    return staff_view(_post(post_id))


@router.post("/v1/admin/content/{post_id}/unpublish")
async def admin_unpublish(post_id: int, request: Request, staff: str = Depends(WRITE)):
    _post(post_id)
    with store().conn() as c:
        c.execute("UPDATE content_posts SET state='draft', updated_by=?, updated_at=? WHERE id=?", (staff, now(), post_id))
    store().audit(f"staff:{staff}", "content_unpublished", None, {"id": post_id}, client_ip(request))
    return staff_view(_post(post_id))


@router.post("/v1/admin/content/{post_id}/archive")
async def admin_archive(post_id: int, request: Request, staff: str = Depends(WRITE)):
    _post(post_id)
    with store().conn() as c:
        c.execute("UPDATE content_posts SET state='archived', pinned=0, updated_by=?, updated_at=? WHERE id=?",
                  (staff, now(), post_id))
    store().audit(f"staff:{staff}", "content_archived", None, {"id": post_id}, client_ip(request))
    return staff_view(_post(post_id))


def _safe_filename(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._ -]", "", (name or "").split("/")[-1].split("\\")[-1]).strip() or "attachment.pdf"
    return (name if name.lower().endswith(".pdf") else name + ".pdf")[:120]


@router.put("/v1/admin/content/{post_id}/attachment")
async def admin_attach(post_id: int, request: Request, staff: str = Depends(WRITE)):
    _post(post_id)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/pdf":
        raise ApiError(415, "pdf_only", "Attachments must be PDF files.")
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_ATTACHMENT:
            raise ApiError(413, "too_large", "Attachments can be at most 5 MB.")
    if not data.startswith(b"%PDF-"):
        raise ApiError(415, "pdf_only", "That file is not a PDF.")
    name = _safe_filename(request.headers.get("x-filename", ""))
    with store().conn() as c:
        c.execute("UPDATE content_posts SET attachment=?, attachment_name=?, attachment_size=?, updated_by=?, updated_at=? "
                  "WHERE id=?", (data, name, len(data), staff, now(), post_id))
    store().audit(f"staff:{staff}", "content_attachment_added", None, {"id": post_id, "size": len(data)},
                  client_ip(request))
    return staff_view(_post(post_id))


@router.delete("/v1/admin/content/{post_id}/attachment")
async def admin_detach(post_id: int, request: Request, staff: str = Depends(WRITE)):
    _post(post_id)
    with store().conn() as c:
        c.execute("UPDATE content_posts SET attachment=NULL, attachment_name=NULL, attachment_size=NULL, updated_by=?, "
                  "updated_at=? WHERE id=?", (staff, now(), post_id))
    store().audit(f"staff:{staff}", "content_attachment_removed", None, {"id": post_id}, client_ip(request))
    return staff_view(_post(post_id))


def _pdf_response(row) -> Response:
    if not row["attachment_name"]:
        raise ApiError(404, "not_found", "This post has no attachment.")
    return Response(row["attachment"], media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{row["attachment_name"]}"',
        "X-Content-Type-Options": "nosniff"})


@router.get("/v1/admin/content/{post_id}/attachment.pdf")
async def admin_attachment(post_id: int, staff: str = Depends(READ)):
    return _pdf_response(_post(post_id))


class PreviewBody(BaseModel):
    body: str = Field(default="", max_length=20000)


@router.post("/v1/admin/content/preview")
async def admin_preview(body: PreviewBody, staff: str = Depends(READ)):
    return {"blocks": render_blocks(body.body)}


# ---------------------------------------------------------------- fan-out (publish now, and the scheduler job)

def _active_members() -> list[int]:
    with store().conn() as c:
        return [r[0] for r in c.execute("SELECT client_id FROM members WHERE status='active'")]


async def fan_out(post_id: int) -> int:
    """Notify the post's audience once (claimed atomically through notified_at). Returns members queued."""
    t = now()
    with store().conn() as c:
        cur = c.execute("UPDATE content_posts SET notified_at=? WHERE id=? AND notify=1 AND notified_at IS NULL "
                        "AND state='published' AND (publish_at IS NULL OR publish_at<=?) "
                        "AND (expires_at IS NULL OR expires_at>?)", (t, post_id, t, t))
        if cur.rowcount != 1:
            return 0
    row = _post(post_id)
    if row["audience"] == "applicants":
        return 0  # applicants have no app session or device yet; registration (WS-A) owns their messages
    queued = 0
    for client_id in _active_members():
        if row["audience"] not in ("all", "members") and row["audience"] not in await member_audiences(client_id):
            continue
        notify_member(client_id, NOTIFY_CATEGORY[row["category"]], "announcement", {"title": row["title"][:60]},
                      idempotency_key=f"announcement:{post_id}:{client_id}")
        queued += 1
    return queued


async def _due_fan_outs():
    t = now()
    with store().conn() as c:
        ids = [r[0] for r in c.execute(
            "SELECT id FROM content_posts WHERE state='published' AND notify=1 AND notified_at IS NULL "
            "AND publish_at<=? AND (expires_at IS NULL OR expires_at>?)", (t, t))]
    for post_id in ids:
        await fan_out(post_id)


JOBS = [Job("content_fan_out", 60, _due_fan_outs)]


# ---------------------------------------------------------------- member API

async def _member_list(ctx: MemberContext, categories: tuple[str, ...], limit: int, offset: int) -> dict:
    audiences = await member_audiences(ctx.client_id)
    clause, args = _live_clause(audiences)
    marks = ",".join("?" * len(categories))
    with store().conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM content_posts WHERE {clause} AND category IN ({marks})",
                          (*args, *categories)).fetchone()[0]
        rows = c.execute(f"SELECT * FROM content_posts WHERE {clause} AND category IN ({marks}) "
                         "ORDER BY pinned DESC, COALESCE(publish_at, published_at) DESC, id DESC LIMIT ? OFFSET ?",
                         (*args, *categories, limit, offset)).fetchall()
        read = {r[0] for r in c.execute("SELECT post_id FROM content_reads WHERE client_id=?", (ctx.client_id,))}
        unread = c.execute(f"SELECT COUNT(*) FROM content_posts WHERE {clause} AND category IN ({marks}) AND id NOT IN "
                           "(SELECT post_id FROM content_reads WHERE client_id=?)",
                           (*args, *categories, ctx.client_id)).fetchone()[0]
    return {"items": [member_view(r, r["id"] in read) for r in rows], "total": total, "unread": unread}


@router.get("/v1/announcements")
async def announcements(category: str = "", limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0),
                        ctx: MemberContext = Depends(member_ctx)):
    cats = ("announcement", "opportunity", "agm_notice")
    if category:
        if category not in cats:
            raise ApiError(422, "bad_category", "Unknown category.")
        cats = (category,)
    return await _member_list(ctx, cats, limit, offset)


@router.get("/v1/education")
async def education(limit: int = Query(20, ge=1, le=50), offset: int = Query(0, ge=0),
                    ctx: MemberContext = Depends(member_ctx)):
    return await _member_list(ctx, ("education",), limit, offset)


async def _visible_post(post_id: int, ctx: MemberContext):
    clause, args = _live_clause(await member_audiences(ctx.client_id))
    with store().conn() as c:
        row = c.execute(f"SELECT * FROM content_posts WHERE id=? AND {clause}", (post_id, *args)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "Not found.")
    return row


@router.get("/v1/announcements/{post_id}")
async def announcement(post_id: int, ctx: MemberContext = Depends(member_ctx)):
    row = await _visible_post(post_id, ctx)
    with store().conn() as c:
        read = c.execute("SELECT 1 FROM content_reads WHERE post_id=? AND client_id=?", (post_id, ctx.client_id)).fetchone()
    return member_view(row, bool(read))


@router.post("/v1/announcements/{post_id}/read")
async def mark_read(post_id: int, ctx: MemberContext = Depends(member_ctx)):
    await _visible_post(post_id, ctx)
    with store().conn() as c:
        c.execute("INSERT OR IGNORE INTO content_reads (post_id, client_id, read_at) VALUES (?,?,?)",
                  (post_id, ctx.client_id, now()))
    return {"ok": True}


@router.get("/v1/content/{post_id}/attachment.pdf")
async def member_attachment(post_id: int, ctx: MemberContext = Depends(member_ctx)):
    return _pdf_response(await _visible_post(post_id, ctx))


# ---------------------------------------------------------------- public (no sign-in)

def _public_guard(request: Request):
    throttle(_public_hits, client_ip(request), 60, 60, "Too many requests. Wait a minute.")


@router.get("/v1/public/announcements")
async def public_announcements(request: Request, limit: int = Query(10, ge=1, le=20)):
    """Posts for everyone (audience all or applicants), e.g. on the registration screens."""
    _public_guard(request)
    clause, args = _live_clause({"all", "applicants"})
    with store().conn() as c:
        rows = c.execute(f"SELECT * FROM content_posts WHERE {clause} AND category != 'education' "
                         "ORDER BY pinned DESC, publish_at DESC LIMIT ?", (*args, limit)).fetchall()
    return {"items": [dict(member_view(r, False), hasAttachment=False) for r in rows]}


@router.get("/v1/scheme/public")
async def scheme_public(request: Request):
    """What a prospective member may see before signing up. No Fineract ids, no internal settings."""
    _public_guard(request)
    s = scheme.get()
    fees, shares, savings, elig, terms = s["fees"], s["shares"], s["savings"], s["eligibility"], s["terms"]
    nat = elig.get("nationalities", "any")
    return {
        "brand": s["brand"],
        "fees": {"joiningFee": fees["joiningFee"], "annualSubscription": fees["annualSubscription"],
                 "renewalMonths": fees["renewalMonths"], "graceDays": fees["graceDays"]},
        "shares": {"unitPrice": shares["unitPrice"], "minSharesForMembership": shares["minSharesForMembership"],
                   "maxShares": shares["maxShares"]},
        "savings": {"monthlyMinimum": savings["monthlyMinimum"], "eligibilityMonths": savings["eligibilityMonths"]},
        "terms": {"version": terms["version"], "rulesUrl": terms.get("rulesUrl", ""),
                  "privacyUrl": terms.get("privacyUrl", ""), "membershipTermsUrl": terms.get("membershipTermsUrl", "")},
        "eligibility": {
            "minAgeYears": elig["minAgeYears"],
            "nationalities": nat,
            "requirePhanerooMembership": elig["requirePhanerooMembership"],
            "idTypesUganda": elig["idTypesUganda"], "idTypesForeign": elig["idTypesForeign"],
            "requiresApproval": elig["requireAdminApproval"],
            "summary": _eligibility_summary(s),
        },
    }


def _eligibility_summary(s: dict) -> str:
    e, f, sh = s["eligibility"], s["fees"], s["shares"]
    parts = [f"Open to adults aged {e['minAgeYears']} and over"]
    if e.get("nationalities") not in ("any", None, []):
        parts[0] += f" from {', '.join(e['nationalities'])}"
    if e.get("requirePhanerooMembership"):
        parts.append("you must be a registered Phaneroo member")
    parts.append(f"a one-time joining fee of UGX {f['joiningFee']:,}")
    parts.append(f"an annual subscription of UGX {f['annualSubscription']:,}")
    parts.append(f"at least {sh['minSharesForMembership']} share(s) at UGX {sh['unitPrice']:,} each")
    if e.get("requireAdminApproval"):
        parts.append("applications are approved by the Scheme office")
    return "; ".join(parts) + "."
