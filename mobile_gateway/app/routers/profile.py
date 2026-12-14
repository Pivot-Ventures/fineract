"""Member profile view and updates (scope 3.1 "Update Profile").

Low-risk fields (email, residential address) are applied to Fineract at once. Changes that touch identity or
account recovery (name, date of birth, phone, next of kin, identification and new ID documents) become a change
request that staff approve or reject from Desk. Applicants (pending approval) and active members can both use it.
"""

import collections
import json
import re
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..deps import ApiError, MemberContext, client_ip, core, now, sha256, staff_with, store, throttle
from ..fineract import FineractError
from .registration import (
    CALLING_CODES,
    DOC_LABELS,
    NAME,
    _match_option,
    account_status,
    applicant_ctx,
    cfg,
    fx_put,
    fx_upload,
    mask_id,
    mask_phone,
    normalize_email,
    normalize_phone,
    read_uploads,
)

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id   INTEGER NOT NULL,
    member_name TEXT,
    kind        TEXT NOT NULL,               -- identity|phone|next_of_kin|identification|id_document
    changes     TEXT NOT NULL,               -- JSON, validated
    current     TEXT,                        -- JSON snapshot of the values being replaced
    status      TEXT NOT NULL,               -- pending|approved|rejected
    created_at  INTEGER NOT NULL,
    decided_by  TEXT,
    decided_at  INTEGER,
    reason      TEXT,
    warnings    TEXT
);
CREATE INDEX IF NOT EXISTS profile_requests_status ON profile_requests (status, created_at);
CREATE INDEX IF NOT EXISTS profile_requests_client ON profile_requests (client_id, status);
CREATE TABLE IF NOT EXISTS profile_documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id       INTEGER NOT NULL,
    kind             TEXT NOT NULL,
    filename         TEXT NOT NULL,
    content_type     TEXT NOT NULL,
    size             INTEGER NOT NULL,
    sha256           TEXT NOT NULL,
    content          BLOB NOT NULL,
    fineract_doc_id  INTEGER,
    created_at       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS profile_documents_request ON profile_documents (request_id);
"""

_hits: dict = collections.defaultdict(collections.deque)
DATE_FMT = {"locale": "en", "dateFormat": "yyyy-MM-dd"}
PROFILE_DOC_KINDS = ("id_front", "id_back", "passport", "other")


def reset_limits():
    _hits.clear()


def _one(sql, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchone()


def _all(sql, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchall()


def _exec(sql, args=()):
    with store().conn() as c:
        return c.execute(sql, args)


def _iso(d) -> str | None:
    if isinstance(d, list) and len(d) >= 3:
        return f"{d[0]:04d}-{d[1]:02d}-{d[2]:02d}"
    return d if isinstance(d, str) else None


async def _safe_get(path: str, **params):
    try:
        return await core().get(path, **params)
    except FineractError as exc:
        if exc.status == 503:
            raise
        return None


async def _profile_row(cid: int) -> dict:
    rows = await _safe_get(f"/datatables/m_member_profile/{cid}")
    if isinstance(rows, list) and rows:
        return rows[0]
    return rows if isinstance(rows, dict) else {}


def _pending(cid: int) -> list[dict]:
    return [{"id": r["id"], "kind": r["kind"], "status": r["status"], "createdAt": r["created_at"],
             "reason": r["reason"]}
            for r in _all("SELECT * FROM profile_requests WHERE client_id=? ORDER BY id DESC LIMIT 20", (cid,))]


# ---------------------------------------------------------------- member: view

@router.get("/v1/profile")
async def get_profile(ctx: MemberContext = Depends(applicant_ctx)):
    cid = ctx.client_id
    client = await core().get(f"/clients/{cid}")
    row = await _profile_row(cid)
    kin = await _safe_get(f"/clients/{cid}/familymembers") or []
    idents = await _safe_get(f"/clients/{cid}/identifiers") or []
    status = account_status(cid) or ("active" if client.get("active") else "pending")
    gender = (client.get("gender") or {}).get("name")
    return {
        "clientId": cid,
        "membershipNumber": client.get("accountNo") if client.get("active") else None,
        "accountStatus": status,
        "firstName": client.get("firstname"), "middleName": client.get("middlename"),
        "lastName": client.get("lastname"), "displayName": client.get("displayName"),
        "dateOfBirth": _iso(client.get("dateOfBirth")), "gender": gender.lower() if gender else None,
        "phone": mask_phone(client.get("mobileNo")), "email": client.get("emailAddress"),
        "nationality": row.get("nationality"),
        "address": {"street": row.get("residential_address"), "district": row.get("residential_district"),
                    "country": row.get("residential_country")},
        "memberCategory": row.get("member_category"),
        "nextOfKin": [{"name": " ".join(p for p in (k.get("firstName"), k.get("lastName")) if p),
                       "relationship": k.get("relationship"), "phone": mask_phone(k.get("mobileNumber"))}
                      for k in kin if isinstance(k, dict)],
        "identification": [{"type": (i.get("documentType") or {}).get("name"), "number": mask_id(i.get("documentKey")),
                            "expiry": _iso(i.get("expiryDate")), "status": i.get("status")}
                           for i in idents if isinstance(i, dict)],
        "requests": _pending(cid),
    }


# ---------------------------------------------------------------- member: changes

class ChangeBody(BaseModel):
    kind: Literal["contact", "address", "next_of_kin", "identity", "identification"]
    changes: dict


class _Contact(BaseModel):
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=24)


class _Address(BaseModel):
    street: str = Field(min_length=2, max_length=150)
    district: str = Field(min_length=2, max_length=80)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")


class _Kin(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    relationship: str = Field(min_length=2, max_length=40)
    phone: str = Field(max_length=24)


class _Identity(BaseModel):
    firstName: str | None = Field(default=None, pattern=NAME)
    middleName: str | None = Field(default=None, pattern=NAME)
    lastName: str | None = Field(default=None, pattern=NAME)
    dateOfBirth: date | None = None


class _Ident(BaseModel):
    type: str = Field(pattern=r"^[A-Z_]{2,30}$")
    number: str = Field(min_length=4, max_length=40)
    country: str = Field(pattern=r"^[A-Za-z]{2}$")
    expiry: date | None = None


def _parse(model, data: dict):
    try:
        return model.model_validate(data)
    except Exception:
        raise ApiError(422, "bad_changes", "Check the details you entered and try again.")


def _create_request(cid: int, name: str | None, kind: str, changes: dict, current: dict | None = None) -> int:
    cur = _exec("INSERT INTO profile_requests (client_id, member_name, kind, changes, current, status, created_at) "
                "VALUES (?,?,?,?,?, 'pending', ?)",
                (cid, name, kind, json.dumps(changes), json.dumps(current) if current else None, now()))
    return cur.lastrowid


@router.post("/v1/profile/change-requests")
async def change_request(body: ChangeBody, ctx: MemberContext = Depends(applicant_ctx)):
    throttle(_hits, ctx.client_id, 10, 3600, "Too many profile changes. Try again later.")
    cid, st = ctx.client_id, store()
    client = await core().get(f"/clients/{cid}")
    name = client.get("displayName")
    applied, requests = [], []
    if body.kind == "contact":
        c = _parse(_Contact, body.changes)
        if not (c.email or c.phone):
            raise ApiError(422, "bad_changes", "Enter a new email address or phone number.")
        if c.email:
            email = normalize_email(c.email)
            if not email:
                raise ApiError(422, "bad_email", "Enter a valid email address.")
            await fx_put(f"/clients/{cid}", {"emailAddress": email})
            applied.append("email")
        if c.phone:
            phone = normalize_phone(c.phone, cfg().phone_countries)
            if not phone:
                raise ApiError(422, "bad_phone", "Enter a valid mobile number.")
            requests.append(_create_request(cid, name, "phone", {"phone": phone},
                                            {"phone": client.get("mobileNo")}))
    elif body.kind == "address":
        a = _parse(_Address, body.changes)
        row = {"residential_address": a.street.strip(), "residential_district": a.district.strip(),
               "residential_country": a.country.upper(), "locale": "en"}
        try:
            await fx_put(f"/datatables/m_member_profile/{cid}", row)
        except FineractError as exc:
            if exc.status == 503:
                raise
            await core().post(f"/datatables/m_member_profile/{cid}", row)
        applied.append("address")
    elif body.kind == "next_of_kin":
        k = _parse(_Kin, body.changes)
        phone = normalize_phone(k.phone, tuple(CALLING_CODES))
        if not phone:
            raise ApiError(422, "bad_phone", "Enter a valid phone number for your next of kin.")
        requests.append(_create_request(cid, name, "next_of_kin", {"name": k.name.strip(),
                                        "relationship": k.relationship.strip().lower(), "phone": phone}))
    elif body.kind == "identity":
        i = _parse(_Identity, body.changes)
        changes = {k: (v.isoformat() if isinstance(v, date) else v.strip().title())
                   for k, v in i.model_dump().items() if v}
        if not changes:
            raise ApiError(422, "bad_changes", "Enter the details you want to change.")
        current = {"firstName": client.get("firstname"), "middleName": client.get("middlename"),
                   "lastName": client.get("lastname"), "dateOfBirth": _iso(client.get("dateOfBirth"))}
        requests.append(_create_request(cid, name, "identity", changes, current))
    else:
        i = _parse(_Ident, body.changes)
        number = re.sub(r"\s", "", i.number).upper()
        if not re.fullmatch(r"[A-Z0-9/-]{4,30}", number):
            raise ApiError(422, "bad_id_number", "Enter the identification number exactly as printed.")
        requests.append(_create_request(cid, name, "identification", {
            "type": i.type, "number": number, "country": i.country.upper(),
            "expiry": i.expiry.isoformat() if i.expiry else None}))
    st.audit("member", "profile_change", cid, {"kind": body.kind, "applied": applied, "requests": requests}, ctx.ip)
    return {"applied": applied, "requests": requests, "pending": _pending(cid)}


@router.post("/v1/profile/documents")
async def profile_documents(request: Request, ctx: MemberContext = Depends(applicant_ctx)):
    """Upload a new ID document (multipart, keys id_front / id_back / passport / other). Staff approve it."""
    throttle(_hits, ctx.client_id, 10, 3600, "Too many profile changes. Try again later.")
    files = await read_uploads(request, cfg().max_upload, PROFILE_DOC_KINDS)
    client = await core().get(f"/clients/{ctx.client_id}")
    rid = _create_request(ctx.client_id, client.get("displayName"), "id_document", {"documents": [f[0] for f in files]})
    for kind, filename, ctype, data in files:
        _exec("INSERT INTO profile_documents (request_id, kind, filename, content_type, size, sha256, content, created_at) "
              "VALUES (?,?,?,?,?,?,?,?)", (rid, kind, filename, ctype, len(data), sha256(data.hex()), data, now()))
    store().audit("member", "profile_document_uploaded", ctx.client_id, {"request": rid}, ctx.ip)
    return {"applied": [], "requests": [rid], "pending": _pending(ctx.client_id)}


# ---------------------------------------------------------------- staff

class ReasonBody(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


def _request_view(r) -> dict:
    docs = _all("SELECT id, kind, content_type, size FROM profile_documents WHERE request_id=?", (r["id"],))
    return {"id": r["id"], "clientId": r["client_id"], "memberName": r["member_name"], "kind": r["kind"],
            "changes": json.loads(r["changes"]), "current": json.loads(r["current"] or "null"),
            "status": r["status"], "createdAt": r["created_at"], "decidedBy": r["decided_by"],
            "decidedAt": r["decided_at"], "reason": r["reason"], "warnings": json.loads(r["warnings"] or "[]"),
            "documents": [{"id": d["id"], "kind": d["kind"], "label": DOC_LABELS.get(d["kind"], d["kind"]),
                           "contentType": d["content_type"], "size": d["size"],
                           "url": f"/v1/admin/profile-requests/{r['id']}/documents/{d['id']}"} for d in docs]}


def _get_request(rid: int):
    r = _one("SELECT * FROM profile_requests WHERE id=?", (rid,))
    if not r:
        raise ApiError(404, "not_found", "Request not found.")
    return r


@router.get("/v1/admin/profile-requests")
async def admin_requests(request: Request, status: str = "pending", clientId: int | None = None, limit: int = 100,
                         staff: str = Depends(staff_with("READ_CLIENT"))):
    sql, args = "SELECT * FROM profile_requests WHERE 1=1", []
    if status != "all":
        sql += " AND status=?"
        args.append(status[:20])
    if clientId:
        sql += " AND client_id=?"
        args.append(clientId)
    rows = _all(sql + " ORDER BY id DESC LIMIT ?", (*args, max(1, min(limit, 500))))
    store().audit(f"staff:{staff}", "profile_requests_listed", clientId, {"status": status[:20]}, client_ip(request))
    return {"items": [_request_view(r) for r in rows]}


@router.get("/v1/admin/profile-requests/{rid}/documents/{doc_id}")
async def admin_request_document(rid: int, doc_id: int, request: Request,
                                 staff: str = Depends(staff_with("READ_CLIENT"))):
    d = _one("SELECT * FROM profile_documents WHERE id=? AND request_id=?", (doc_id, rid))
    if not d:
        raise ApiError(404, "not_found", "Document not found.")
    r = _get_request(rid)
    store().audit(f"staff:{staff}", "profile_document_viewed", r["client_id"], {"request": rid, "document": doc_id},
                  client_ip(request))
    return Response(d["content"], media_type=d["content_type"], headers={
        "Content-Disposition": f'inline; filename="{d["filename"]}"', "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Cache-Control": "no-store"})


async def _apply(r, warnings: list):
    cid, changes = r["client_id"], json.loads(r["changes"])
    kind = r["kind"]
    if kind == "identity":
        body = {}
        for src, dst in (("firstName", "firstname"), ("middleName", "middlename"), ("lastName", "lastname")):
            if changes.get(src):
                body[dst] = changes[src]
        if changes.get("dateOfBirth"):
            body.update(dateOfBirth=changes["dateOfBirth"], **DATE_FMT)
        await fx_put(f"/clients/{cid}", body)
    elif kind == "phone":
        await fx_put(f"/clients/{cid}", {"mobileNo": changes["phone"]})
    elif kind == "next_of_kin":
        parts = changes["name"].split()
        body = {"firstName": parts[0][:100], "lastName": (" ".join(parts[1:]) or parts[0])[:100],
                "mobileNumber": changes["phone"], "isDependent": False}
        tmpl = await _safe_get(f"/clients/{cid}/familymembers/template") or {}
        rel = _match_option(tmpl.get("relationshipIdOptions"), changes["relationship"])
        if rel:
            body["relationshipId"] = rel
        existing = await _safe_get(f"/clients/{cid}/familymembers") or []
        if existing and isinstance(existing[0], dict) and existing[0].get("id"):
            await fx_put(f"/clients/{cid}/familymembers/{existing[0]['id']}", body)
        else:
            await core().post(f"/clients/{cid}/familymembers", body)
    elif kind == "identification":
        tmpl = await core().get(f"/clients/{cid}/identifiers/template") or {}
        options = tmpl.get("allowedDocumentTypes")
        type_id = _match_option(options, changes["type"].lower().replace("_", " ")) or (
            _match_option(options, "national") if changes["type"] == "NATIONAL_ID" else None)
        if not type_id:
            raise ApiError(422, "no_identifier_type", f"No Customer Identifier type in Fineract matches {changes['type']}.")
        body = {"documentTypeId": type_id, "documentKey": changes["number"], "status": "Active",
                "description": f"Issued by {changes['country']}", **DATE_FMT}
        if changes.get("expiry"):
            body["expiryDate"] = changes["expiry"]
        await core().post(f"/clients/{cid}/identifiers", body)
        try:
            await fx_put(f"/datatables/m_member_profile/{cid}", {
                "id_type": changes["type"], "id_country": changes["country"], "id_expiry": changes.get("expiry"),
                **DATE_FMT})
        except FineractError as exc:
            warnings.append(f"m_member_profile: {exc.message}")
    elif kind == "id_document":
        for d in _all("SELECT * FROM profile_documents WHERE request_id=? AND fineract_doc_id IS NULL", (r["id"],)):
            res = await fx_upload(f"/clients/{cid}/documents", DOC_LABELS.get(d["kind"], d["kind"]),
                                  f"Profile update {r['id']}", d["filename"], d["content"], d["content_type"])
            _exec("UPDATE profile_documents SET fineract_doc_id=? WHERE id=?", (res.get("resourceId"), d["id"]))


@router.post("/v1/admin/profile-requests/{rid}/approve")
async def admin_approve_request(rid: int, request: Request, staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    r = _get_request(rid)
    if r["status"] != "pending":
        raise ApiError(409, "bad_status", "This request has already been decided.")
    warnings: list = []
    await _apply(r, warnings)
    _exec("UPDATE profile_requests SET status='approved', decided_by=?, decided_at=?, warnings=? WHERE id=?",
          (staff, now(), json.dumps(warnings), rid))
    store().audit(f"staff:{staff}", "profile_request_approved", r["client_id"], {"request": rid, "kind": r["kind"]},
                  client_ip(request))
    return _request_view(_get_request(rid))


@router.post("/v1/admin/profile-requests/{rid}/reject")
async def admin_reject_request(rid: int, body: ReasonBody, request: Request,
                               staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    r = _get_request(rid)
    if r["status"] != "pending":
        raise ApiError(409, "bad_status", "This request has already been decided.")
    _exec("UPDATE profile_requests SET status='rejected', decided_by=?, decided_at=?, reason=? WHERE id=?",
          (staff, now(), body.reason, rid))
    store().audit(f"staff:{staff}", "profile_request_rejected", r["client_id"], {"request": rid, "kind": r["kind"]},
                  client_ip(request))
    return _request_view(_get_request(rid))
