"""Group and institutional membership (scope 4.1) and the multiple-authorisation engine.

Two kinds of institution (scope 4.1 "additional consideration"):
  legal    -- ministry departments, businesses, registered organisations: a Fineract client with
              legalForm ENTITY + clientNonPersonDetails, profile in datatable m_institution_profile,
              signatories in m_signatory, beneficial owners in m_beneficial_owner.
  informal -- savings groups and fellowships: a Fineract GROUP whose members are individual member
              clients, profile in m_group_profile and signatories in m_group_signatory (proposed).

The gateway tables below are the workflow record (status, signatories, approvals); the Fineract
datatables are mirrored best effort and a failed mirror is flagged to staff (core_sync_failed).

Every money-moving or mandate-changing request on an institution needs N distinct signatory
approvals (N = the institution's mandate, default scheme institutions.defaultApprovalsRequired).
The initiator counts as one. Each approval re-enters the member's PIN. When N is reached the
request's executor runs exactly once (status claimed atomically in SQLite before it runs).

Deposits into an institution's savings are low-risk and need no approval: any active signatory
(and, for informal groups where the scheme allows, any group member) may pay in through the
payments module, which asks `authorise_payment` below.

Helpers in the "shared with children.py" section are also used by app/routers/children.py (same
workstream). Nothing else outside this file should import them.
"""

import asyncio
import base64
import binascii
import collections
import copy
import json
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Awaitable, Callable

import httpx
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from .. import scheme
from ..deps import (ApiError, MemberContext, alert, awaiting_approval, check_pin, client_ip, core, member_ctx,
                    now, staff_with, store, today_local)
from ..fineract import FineractError
from ..jobs import Job

log = logging.getLogger("gateway.institutions")

SCHEMA = """
CREATE TABLE IF NOT EXISTS institutions_orgs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    kind                TEXT NOT NULL,             -- legal | informal
    category            TEXT NOT NULL,
    name                TEXT NOT NULL,
    status              TEXT NOT NULL,             -- submitted | active | rejected | suspended
    office_id           INTEGER NOT NULL,
    fineract_client_id  INTEGER,                   -- legal
    fineract_group_id   INTEGER,                   -- informal
    registration_no     TEXT,
    incorporation_date  TEXT,
    constitution        TEXT,
    main_business       TEXT,
    address             TEXT,
    email               TEXT,
    phone               TEXT,
    approvals_required  INTEGER NOT NULL,
    savings_id          INTEGER,
    share_id            INTEGER,
    applicant_client_id INTEGER,
    created_by          TEXT NOT NULL,
    reason              TEXT,
    core_sync           TEXT NOT NULL DEFAULT 'ok', -- ok | failed (a datatable mirror write failed)
    last_txn_date       TEXT,                       -- refreshed daily, for the dormant flag
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL,
    decided_at          INTEGER,
    decided_by          TEXT
);
CREATE TABLE IF NOT EXISTS institutions_people (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id         INTEGER NOT NULL REFERENCES institutions_orgs(id),
    client_id      INTEGER NOT NULL,
    representative INTEGER NOT NULL DEFAULT 0,
    signatory      INTEGER NOT NULL DEFAULT 0,
    member         INTEGER NOT NULL DEFAULT 0,  -- informal group member (may contribute)
    title          TEXT,                        -- chair, treasurer, director...
    mandate_limit  INTEGER,                     -- max UGX this signatory may initiate/approve; NULL = no limit
    status         TEXT NOT NULL,               -- active | removed
    added_by       TEXT NOT NULL,
    added_at       INTEGER NOT NULL,
    removed_at     INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS institutions_people_active ON institutions_people (org_id, client_id)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS institutions_people_client ON institutions_people (client_id, status);
CREATE TABLE IF NOT EXISTS institutions_owners (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id         INTEGER NOT NULL REFERENCES institutions_orgs(id),
    name           TEXT NOT NULL,
    id_number      TEXT,
    nationality    TEXT,
    ownership_pct  REAL,
    pep            INTEGER NOT NULL DEFAULT 0,
    created_at     INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS institutions_documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id           INTEGER NOT NULL REFERENCES institutions_orgs(id),
    kind             TEXT NOT NULL,
    file_name        TEXT NOT NULL,
    content_type     TEXT NOT NULL,
    size             INTEGER NOT NULL,
    fineract_doc_id  INTEGER,
    uploaded_by      TEXT NOT NULL,
    uploaded_at      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS institutions_approvals (
    id                  TEXT PRIMARY KEY,         -- apr_<hex>
    org_id              INTEGER NOT NULL REFERENCES institutions_orgs(id),
    action              TEXT NOT NULL,
    payload             TEXT NOT NULL,            -- JSON, validated by the action's executor
    amount              INTEGER,
    required            INTEGER NOT NULL,
    status              TEXT NOT NULL,            -- pending | executing | executed | pending_core_approval
                                                  -- | failed | rejected | expired | cancelled
    initiator_client_id INTEGER NOT NULL,
    result              TEXT,
    error               TEXT,
    expires_at          INTEGER NOT NULL,
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL,
    executed_at         INTEGER
);
CREATE INDEX IF NOT EXISTS institutions_approvals_org ON institutions_approvals (org_id, status);
CREATE TABLE IF NOT EXISTS institutions_approval_votes (
    approval_id  TEXT NOT NULL REFERENCES institutions_approvals(id),
    client_id    INTEGER NOT NULL,
    decision     TEXT NOT NULL,                   -- approve | reject
    reason       TEXT,
    at           INTEGER NOT NULL,
    PRIMARY KEY (approval_id, client_id)          -- one vote per signatory, enforced by the database
);
"""

router = APIRouter()

# ================================================================== shared with children.py

DATE_FMT = {"dateFormat": "yyyy-MM-dd", "locale": "en"}
ALLOWED_TYPES = {"application/pdf": b"%PDF", "image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG"}

INSTITUTION_DEFAULTS: dict = {
    # Proposed scheme keys (scheme "institutions"); scheme.py DEFAULTS only has defaultApprovalsRequired.
    "defaultApprovalsRequired": 2,
    "requestTtlHours": 72,
    "dormantAfterDays": 90,
    "maxDocumentBytes": 5_000_000,
    "sharePaymentValidDays": 7,
    "kinds": {
        "legal": {
            "allowShares": True,
            "requireBeneficialOwners": True,
            "requiredDocuments": ["certificate", "constitution", "resolution"],
            "minSignatories": 2,
            "actions": ["internal_transfer", "share_purchase_from_savings", "signatory_change"],
        },
        "informal": {
            "allowShares": False,       # Fineract share accounts belong to clients, not groups
            "requireBeneficialOwners": False,
            "requiredDocuments": ["constitution", "resolution"],
            "minSignatories": 2,
            "membersMayContribute": True,
            "actions": ["signatory_change"],
        },
    },
}

CATEGORIES = {
    "legal": ("ministry_department", "business", "registered_organisation", "ngo", "church", "other"),
    "informal": ("savings_group", "fellowship", "ministry_group", "other"),
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def inst_cfg() -> dict:
    return _merge(INSTITUTION_DEFAULTS, scheme.get().get("institutions") or {})


def fin_cfg() -> dict:
    return scheme.get().get("fineract") or {}


def mask_phone(value: str | None) -> str | None:
    digits = re.sub(r"[^\d+]", "", value or "")
    if len(digits) < 7:
        return None if not digits else "•••"
    return f"{digits[:4]}•••{digits[-3:]}"


def mask_id(value: str | None) -> str | None:
    v = (value or "").strip()
    if not v:
        return None
    return f"{v[:2]}•••{v[-3:]}" if len(v) > 5 else "•••"


def short_name(client: dict) -> str:
    """'Grace N.' -- what other members may see of a person."""
    first = (client.get("firstname") or "").strip()
    last = (client.get("lastname") or "").strip()
    if not first and not last:
        parts = (client.get("displayName") or client.get("fullname") or "").split()
        first, last = (parts[0] if parts else "Member"), (parts[-1] if len(parts) > 1 else "")
    return f"{first.title()} {last[:1].upper()}." if last else first.title()


def first_name_of(client: dict) -> str:
    return (client.get("firstname") or client.get("displayName") or "").split(" ")[0].title()


def fdate(value) -> str | None:
    """Fineract [y, m, d] or 'yyyy-mm-dd' -> 'yyyy-mm-dd'."""
    if isinstance(value, list) and len(value) >= 3:
        return f"{value[0]:04d}-{value[1]:02d}-{value[2]:02d}"
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value[:10]):
        return value[:10]
    return None


def parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ApiError(422, "bad_date", f"{field} must be a date like 2026-01-31.")


def age_years(dob: date, on: date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def client_is_active(client: dict) -> bool:
    return bool(client.get("active") or (client.get("status") or {}).get("value") == "Active")


def client_is_person(client: dict) -> bool:
    legal = client.get("legalForm") or {}
    return legal.get("id") in (None, fin_cfg().get("legalFormPerson", 1))


async def suspended(client_id: int) -> bool:
    """WS-A registration contract. Fails closed: if the check itself breaks, treat as suspended."""
    try:
        from .registration import is_suspended
    except ImportError:
        return False
    try:
        res = is_suspended(int(client_id))
        if asyncio.iscoroutine(res):
            res = await res
        return bool(res)
    except Exception as exc:
        log.warning("suspension check failed for member %s: %s", client_id, exc.__class__.__name__)
        return True


def notify(kind: str, client_id: int, key: str, context: dict | None = None):
    """Best-effort alert. Types not yet known to this gateway build are logged and dropped."""
    try:
        alert(kind, int(client_id), key[:100], context or {})
    except ValueError:
        log.info("alert type %s not enabled in this gateway build", kind)


async def core_put(path: str, body: dict):
    return await core().put(path, body)


async def core_upload(entity: str, entity_id: int, name: str, description: str, file_name: str,
                      content_type: str, data: bytes) -> int | None:
    """POST /{entity}/{id}/documents (multipart, Fineract DocumentApiResource)."""
    body = await core().upload(f"/{entity}/{int(entity_id)}/documents", {"name": name, "description": description},
                               file_name, data, content_type)
    return (body or {}).get("resourceId")


async def dt_add(table: str, apptable_id: int, values: dict):
    return await core().post(f"/datatables/{table}/{int(apptable_id)}", {**values, **DATE_FMT})


async def dt_update(table: str, apptable_id: int, values: dict, row_id: int | None = None):
    path = f"/datatables/{table}/{int(apptable_id)}" + (f"/{int(row_id)}" if row_id else "")
    return await core_put(path, {**values, **DATE_FMT})


async def dt_rows(table: str, apptable_id: int) -> list[dict]:
    rows = await core().get(f"/datatables/{table}/{int(apptable_id)}", genericResultSet="false")
    return rows if isinstance(rows, list) else []


class DocIn(BaseModel):
    kind: str = Field(max_length=40)
    fileName: str = Field(max_length=120)
    contentType: str = Field(max_length=40)
    dataBase64: str = Field(max_length=7_000_000)


def decode_doc(doc: DocIn, kinds: tuple[str, ...]) -> bytes:
    if doc.kind not in kinds:
        raise ApiError(422, "bad_document", f"Document type must be one of: {', '.join(kinds)}.")
    if doc.contentType not in ALLOWED_TYPES:
        raise ApiError(422, "bad_document", "Upload a PDF, JPEG or PNG file.")
    try:
        data = base64.b64decode(doc.dataBase64, validate=True)
    except (binascii.Error, ValueError):
        raise ApiError(422, "bad_document", "The file could not be read. Upload it again.")
    if not data or len(data) > int(inst_cfg()["maxDocumentBytes"]):
        raise ApiError(422, "bad_document", "The file is empty or too large (5 MB maximum).")
    if not data.startswith(ALLOWED_TYPES[doc.contentType]):
        raise ApiError(422, "bad_document", "The file content does not match its type.")
    return data


def safe_file_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:100].strip("._") or "document"
    return cleaned


async def find_client(ref) -> dict:
    """A member by Fineract client id (int) or member number (account no, str)."""
    try:
        if isinstance(ref, int):
            return await core().get(f"/clients/{int(ref)}")
        account_no = re.sub(r"\D", "", str(ref or ""))
        if account_no:
            hits = await core().get("/search", query=account_no, resource="clients", exactMatch="true")
            for hit in hits or []:
                if (hit.get("entityAccountNo") == account_no or str(hit.get("entityAccountNo", "")).lstrip("0")
                        == account_no.lstrip("0")) and hit.get("entityId"):
                    return await core().get(f"/clients/{int(hit['entityId'])}")
    except FineractError as exc:
        if exc.status != 422:
            raise
    raise ApiError(422, "member_not_found", "No member has that member number.")


async def require_adult_member(client: dict, what: str = "This person") -> dict:
    """Active, individual (not an institution), adult, not suspended."""
    if not client_is_person(client):
        raise ApiError(422, "not_individual", f"{what} must be an individual member.")
    if not client_is_active(client):
        raise ApiError(422, "not_active", f"{what} must be an active, verified member.")
    dob = fdate(client.get("dateOfBirth"))
    adult = int((scheme.get().get("children") or {}).get("adultAgeYears", 18))
    if dob and age_years(date.fromisoformat(dob), date.fromisoformat(today_local())) < adult:
        raise ApiError(422, "minor", f"{what} must be an adult member.")
    if await suspended(client["id"]):
        raise ApiError(422, "suspended", f"{what} is suspended.")
    return client


async def open_savings(owner: dict, product_id: int, on: str) -> int:
    """Create, approve and activate a savings account for {"clientId": x} or {"groupId": y}."""
    res = await core().post("/savingsaccounts", {**owner, "productId": int(product_id), "submittedOnDate": on,
                                                  **DATE_FMT})
    if awaiting_approval(res) and not (res or {}).get("savingsId"):
        raise ApiError(409, "core_approval_pending",
                       "Fineract is holding the new savings account for checker approval. Approve it in Fineract, then retry.")
    sid = int(res.get("savingsId") or res.get("resourceId"))
    await core().post(f"/savingsaccounts/{sid}?command=approve", {"approvedOnDate": on, **DATE_FMT})
    await core().post(f"/savingsaccounts/{sid}?command=activate", {"activatedOnDate": on, **DATE_FMT})
    return sid


async def open_share(client_id: int, product_id: int, savings_id: int, shares: int, on: str) -> int:
    """Share account (Fineract requires a client and a linked savings account of that client)."""
    res = await core().post("/accounts/share", {
        "clientId": int(client_id), "productId": int(product_id), "requestedShares": int(shares),
        "savingsAccountId": int(savings_id), "submittedDate": on, "applicationDate": on, **DATE_FMT})
    if awaiting_approval(res):
        raise ApiError(409, "core_approval_pending",
                       "Fineract is holding the new share account for checker approval. Approve it in Fineract, then retry.")
    sid = int(res["resourceId"])
    await core().post(f"/accounts/share/{sid}?command=approve", {"approvedDate": on, **DATE_FMT})
    await core().post(f"/accounts/share/{sid}?command=activate", {"activatedDate": on, **DATE_FMT})
    return sid


def map_txn_row(t: dict) -> dict:
    ttype = t.get("transactionType") or {}
    credit = any(ttype.get(f) for f in ("deposit", "interestPosting", "dividendPayout"))
    if t.get("transfer"):
        label = "Transfer in" if credit else "Transfer out"
    elif ttype.get("interestPosting"):
        label = "Interest"
    else:
        label = ttype.get("value") or "Transaction"
    return {"id": t.get("id"), "date": fdate(t.get("date")), "type": label, "credit": credit,
            "amount": float(t.get("amount") or 0), "runningBalance": t.get("runningBalance"),
            "note": (t.get("note") or (t.get("transfer") or {}).get("transferDescription") or "")[:120]}


async def savings_summary(savings_id: int | None, with_txns: bool = False) -> dict | None:
    if not savings_id:
        return None
    params = {"associations": "transactions"} if with_txns else {}
    d = await core().get(f"/savingsaccounts/{int(savings_id)}", **params)
    summary = d.get("summary") or {}
    balance = float(summary.get("accountBalance") or 0)
    available = summary.get("availableBalance")
    out = {"id": d.get("id"), "accountNo": d.get("accountNo"),
           "product": d.get("savingsProductName") or "Savings", "balance": balance,
           "available": float(available) if available is not None else balance,
           "currency": (d.get("currency") or {}).get("code", "UGX"),
           "status": (d.get("status") or {}).get("value", ""), "active": bool((d.get("status") or {}).get("active"))}
    if with_txns:
        out["transactions"] = [map_txn_row(t) for t in d.get("transactions") or [] if not t.get("reversed")]
    return out


async def share_summary(share_id: int | None) -> dict | None:
    if not share_id:
        return None
    d = await core().get(f"/accounts/share/{int(share_id)}")
    summary = d.get("summary") or {}
    return {"id": d.get("id"), "accountNo": d.get("accountNo"), "product": d.get("productName") or "Shares",
            "shares": int(summary.get("totalApprovedShares") or 0),
            "pendingShares": int(summary.get("totalPendingForApprovalShares") or 0),
            "status": (d.get("status") or {}).get("value", ""),
            "purchases": [{"date": fdate(p.get("purchasedDate")), "shares": p.get("numberOfShares"),
                           "unitPrice": p.get("purchasedPrice"), "status": (p.get("status") or {}).get("value")}
                          for p in d.get("purchasedShares") or []]}


async def account_statement(savings_id: int, start: str, end: str) -> dict:
    """Transactions in [start, end] with opening/closing balances from Fineract running balances."""
    acc = await savings_summary(savings_id, with_txns=True)
    txns = sorted(acc.pop("transactions"), key=lambda t: ((t["date"] or ""), t["id"] or 0))
    opening, closing = 0.0, 0.0
    rows = []
    for t in txns:
        signed = t["amount"] if t["credit"] else -t["amount"]
        running = float(t["runningBalance"]) if t["runningBalance"] is not None else closing + signed
        if (t["date"] or "") < start:
            opening = running
            closing = running
        elif (t["date"] or "") <= end:
            rows.append(t)
            closing = running
    return {**acc, "openingBalance": opening, "closingBalance": closing,
            "credits": sum(t["amount"] for t in rows if t["credit"]),
            "debits": sum(t["amount"] for t in rows if not t["credit"]), "transactions": rows}


def period(start: str | None, end: str | None) -> tuple[str, str]:
    today = today_local()
    end = end or today
    start = start or (date.fromisoformat(end) - timedelta(days=90)).isoformat()
    s, e = parse_date(start, "from"), parse_date(end, "to")
    if s > e or (e - s).days > 3 * 366:
        raise ApiError(422, "bad_period", "Choose a period of up to 3 years, with 'from' before 'to'.")
    return s.isoformat(), e.isoformat()


# ================================================================== store helpers

def _rows(sql: str, args=()) -> list:
    with store().conn() as c:
        return c.execute(sql, args).fetchall()


def _row(sql: str, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchone()


def _exec(sql: str, args=()) -> int:
    with store().conn() as c:
        return c.execute(sql, args).rowcount


def org_row(org_id: int):
    org = _row("SELECT * FROM institutions_orgs WHERE id=?", (int(org_id),))
    if not org:
        raise ApiError(404, "not_found", "Institution not found.")
    return org


def people(org_id: int, active_only: bool = True) -> list:
    sql = "SELECT * FROM institutions_people WHERE org_id=?" + (" AND status='active'" if active_only else "")
    return _rows(sql + " ORDER BY id", (org_id,))


def person(org_id: int, client_id: int):
    return _row("SELECT * FROM institutions_people WHERE org_id=? AND client_id=? AND status='active'",
                (org_id, client_id))


def _set_org(org_id: int, **fields):
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    _exec(f"UPDATE institutions_orgs SET {cols} WHERE id=?", (*fields.values(), org_id))


def _add_person(org_id: int, client_id: int, by: str, representative=False, signatory=False, member=False,
                title: str | None = None, mandate_limit: int | None = None):
    existing = person(org_id, client_id)
    if existing:
        _exec("""UPDATE institutions_people SET representative=MAX(representative,?), signatory=MAX(signatory,?),
                 member=MAX(member,?), title=COALESCE(?, title), mandate_limit=? WHERE id=?""",
              (int(representative), int(signatory), int(member), title,
               mandate_limit if signatory else existing["mandate_limit"], existing["id"]))
        return
    _exec("""INSERT INTO institutions_people (org_id, client_id, representative, signatory, member, title,
             mandate_limit, status, added_by, added_at) VALUES (?,?,?,?,?,?,?, 'active', ?, ?)""",
          (org_id, client_id, int(representative), int(signatory), int(member), title, mandate_limit, by, now()))


def _remove_signatory(org_id: int, client_id: int):
    p = person(org_id, client_id)
    if not p:
        return
    if p["representative"] or p["member"]:
        _exec("UPDATE institutions_people SET signatory=0, mandate_limit=NULL WHERE id=?", (p["id"],))
    else:
        _exec("UPDATE institutions_people SET status='removed', removed_at=? WHERE id=?", (now(), p["id"]))


async def _mirror(org_id: int, what: str, coro: Awaitable):
    """Write to a Fineract datatable; a failure is flagged to staff, never fatal to the workflow."""
    try:
        await coro
    except FineractError as exc:
        log.warning("institution %s: %s mirror to Fineract failed (%s)", org_id, what, exc.status)
        _set_org(org_id, core_sync="failed")
        store().audit("system", "institution_core_sync_failed", None, {"org": org_id, "what": what})


def _profile_table(org) -> tuple[str, int]:
    return (("m_institution_profile", org["fineract_client_id"]) if org["kind"] == "legal"
            else ("m_group_profile", org["fineract_group_id"]))


def _signatory_table(org) -> tuple[str, int]:
    return (("m_signatory", org["fineract_client_id"]) if org["kind"] == "legal"
            else ("m_group_signatory", org["fineract_group_id"]))


async def _mirror_signatories(org):
    """Rewrite the signatory datatable rows to match the gateway's active list."""
    table, app_id = _signatory_table(org)
    if not app_id:
        return

    async def run():
        existing = {int(r.get("signatory_client_id") or 0): r for r in await dt_rows(table, app_id)}
        current = {p["client_id"]: p for p in people(org["id"]) if p["signatory"]}
        today = today_local()
        for cid, p in current.items():
            # Column names: deploy/finance/zera/datatables.json (m_signatory / m_group_signatory).
            values = {"role": (p["title"] or "other")[:40], "mandate_limit": p["mandate_limit"],
                      "can_approve": True, "active": True}
            if cid in existing and existing[cid].get("active") in (True, 1, "true"):
                await dt_update(table, app_id, values, existing[cid].get("id"))
            else:
                try:
                    name = (await core().get(f"/clients/{int(cid)}")).get("displayName") or f"Member {cid}"
                except FineractError:
                    name = f"Member {cid}"
                await dt_add(table, app_id, {"full_name": name[:150], "signatory_client_id": cid,
                                             "appointed_on": today, **values})
        for cid, r in existing.items():
            if cid not in current and r.get("active") in (True, 1, "true"):
                await dt_update(table, app_id, {"active": False, "ended_on": today}, r.get("id"))

    await _mirror(org["id"], "signatories", run())


# ================================================================== views

def _flags(org, docs: list, owners: list, ppl: list) -> list[str]:
    cfg = inst_cfg()["kinds"][org["kind"]]
    flags = []
    have = {d["kind"] for d in docs}
    if any(k not in have for k in cfg["requiredDocuments"]):
        flags.append("missing_documents")
    if cfg["requireBeneficialOwners"]:
        incomplete = (not owners or any(not (o["name"] and o["id_number"] and o["nationality"]
                                             and o["ownership_pct"] is not None) for o in owners)
                      or sum(o["ownership_pct"] or 0 for o in owners) > 100.0001)
        if incomplete:
            flags.append("beneficial_owners_incomplete")
        if any(o["pep"] for o in owners):
            flags.append("pep")
    signatories = [p for p in ppl if p["signatory"]]
    if len(signatories) < max(int(cfg["minSignatories"]), org["approvals_required"]):
        flags.append("signatories_below_mandate")
    if org["status"] == "active" and org["savings_id"]:
        cutoff = (date.fromisoformat(today_local()) - timedelta(days=int(inst_cfg()["dormantAfterDays"]))).isoformat()
        if not org["last_txn_date"] or org["last_txn_date"] < cutoff:
            flags.append("dormant")
    if org["core_sync"] == "failed":
        flags.append("core_sync_failed")
    return flags


def _docs(org_id: int) -> list:
    return _rows("SELECT * FROM institutions_documents WHERE org_id=? ORDER BY id", (org_id,))


def _owners(org_id: int) -> list:
    return _rows("SELECT * FROM institutions_owners WHERE org_id=? ORDER BY id", (org_id,))


def _doc_view(d) -> dict:
    return {"id": d["id"], "kind": d["kind"], "fileName": d["file_name"], "contentType": d["content_type"],
            "size": d["size"], "fineractDocumentId": d["fineract_doc_id"], "uploadedAt": d["uploaded_at"]}


def _owner_view(o, staff: bool) -> dict:
    return {"id": o["id"], "name": o["name"] if staff else o["name"].split(" ")[0],
            "idNumber": o["id_number"] if staff else mask_id(o["id_number"]),
            "nationality": o["nationality"], "ownershipPct": o["ownership_pct"], "pep": bool(o["pep"])}


async def _people_view(ppl: list, staff: bool) -> list[dict]:
    out = []
    for p in ppl:
        try:
            c = await core().get(f"/clients/{p['client_id']}")
        except FineractError:
            c = {}
        out.append({"clientId": p["client_id"], "name": (c.get("displayName") if staff else short_name(c)) or "Member",
                    "accountNo": c.get("accountNo") if staff else None,
                    "representative": bool(p["representative"]), "signatory": bool(p["signatory"]),
                    "member": bool(p["member"]), "title": p["title"], "mandateLimit": p["mandate_limit"],
                    "status": p["status"]})
    return out


def _org_core(org) -> dict:
    return {"id": org["id"], "kind": org["kind"], "category": org["category"], "name": org["name"],
            "status": org["status"], "approvalsRequired": org["approvals_required"],
            "fineractClientId": org["fineract_client_id"], "fineractGroupId": org["fineract_group_id"],
            "savingsId": org["savings_id"], "shareId": org["share_id"], "createdAt": org["created_at"]}


async def org_detail(org, staff: bool, me: int | None = None) -> dict:
    docs, owners, ppl = _docs(org["id"]), _owners(org["id"]), people(org["id"])
    out = _org_core(org)
    out.update({
        "registrationNo": org["registration_no"], "incorporationDate": org["incorporation_date"],
        "constitution": org["constitution"], "mainBusiness": org["main_business"],
        "address": org["address"] if staff else None, "email": org["email"],
        "phone": org["phone"] if staff else mask_phone(org["phone"]),
        "people": await _people_view(ppl, staff),
        "beneficialOwners": [_owner_view(o, staff) for o in owners],
        "documents": [_doc_view(d) for d in docs],
        "flags": _flags(org, docs, owners, ppl),
        "pendingApprovals": _row("SELECT COUNT(*) AS n FROM institutions_approvals WHERE org_id=? AND status='pending'",
                                 (org["id"],))["n"],
    })
    if staff:
        out.update({"reason": org["reason"], "createdBy": org["created_by"], "decidedBy": org["decided_by"],
                    "decidedAt": org["decided_at"], "applicantClientId": org["applicant_client_id"],
                    "officeId": org["office_id"], "lastTxnDate": org["last_txn_date"]})
    if me is not None:
        p = person(org["id"], me)
        out["myRole"] = {"representative": bool(p and p["representative"]), "signatory": bool(p and p["signatory"]),
                         "member": bool(p and p["member"]), "mandateLimit": p["mandate_limit"] if p else None}
    if org["status"] in ("active", "suspended"):
        try:
            out["savings"] = await savings_summary(org["savings_id"])
            out["shares"] = await share_summary(org["share_id"])
        except FineractError as exc:
            if exc.status != 422:
                raise
            out["savings"] = out["shares"] = None
    return out


# ================================================================== registration

class SignatoryIn(BaseModel):
    clientId: int | None = None
    memberNo: str | None = Field(default=None, max_length=32)
    title: str = Field(default="signatory", max_length=40)
    mandateLimit: int | None = Field(default=None, ge=0)
    representative: bool = False


class OwnerIn(BaseModel):
    name: str = Field(min_length=2, max_length=150)
    idNumber: str = Field(min_length=3, max_length=50)
    nationality: str = Field(min_length=2, max_length=2)
    ownershipPct: float = Field(ge=0, le=100)
    pep: bool = False


class InstitutionIn(BaseModel):
    kind: str = Field(pattern="^(legal|informal)$")
    category: str = Field(max_length=40)
    name: str = Field(min_length=3, max_length=150)
    registrationNo: str | None = Field(default=None, max_length=50)
    incorporationDate: str | None = Field(default=None, max_length=10)
    constitution: str | None = Field(default=None, max_length=200)
    mainBusiness: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=200)
    email: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    approvalsRequired: int | None = Field(default=None, ge=1, le=10)
    signatories: list[SignatoryIn] = Field(default_factory=list, max_length=20)
    members: list[SignatoryIn] = Field(default_factory=list, max_length=200)   # informal group members
    beneficialOwners: list[OwnerIn] = Field(default_factory=list, max_length=30)
    documents: list[DocIn] = Field(default_factory=list, max_length=10)
    applicantIsSignatory: bool = True


DOC_KINDS = ("certificate", "constitution", "resolution", "tax_registration", "minutes", "other")


async def _upload_org_doc(org, doc: DocIn, by: str):
    data = decode_doc(doc, DOC_KINDS)
    entity, entity_id = (("clients", org["fineract_client_id"]) if org["kind"] == "legal"
                         else ("groups", org["fineract_group_id"]))
    doc_id = await core_upload(entity, entity_id, doc.kind.replace("_", " ").title(), f"institution:{doc.kind}",
                               safe_file_name(doc.fileName), doc.contentType, data)
    _exec("""INSERT INTO institutions_documents (org_id, kind, file_name, content_type, size, fineract_doc_id,
             uploaded_by, uploaded_at) VALUES (?,?,?,?,?,?,?,?)""",
          (org["id"], doc.kind, safe_file_name(doc.fileName), doc.contentType, len(data), doc_id, by, now()))


async def register_institution(body: InstitutionIn, by: str, applicant: dict | None) -> dict:
    cfg = inst_cfg()
    if body.category not in CATEGORIES[body.kind]:
        raise ApiError(422, "bad_category", f"Category must be one of: {', '.join(CATEGORIES[body.kind])}.")
    if body.kind == "legal" and not body.registrationNo:
        raise ApiError(422, "registration_no_required", "Enter the institution's registration number.")
    if body.incorporationDate:
        parse_date(body.incorporationDate, "incorporationDate")
    for d in body.documents:            # validate every file before anything is created
        decode_doc(d, DOC_KINDS)
    if sum(o.ownershipPct for o in body.beneficialOwners) > 100.0001:
        raise ApiError(422, "bad_ownership", "Beneficial ownership adds up to more than 100%.")

    # Resolve and check every person before creating anything in Fineract.
    resolved: dict[int, dict] = {}
    roles: dict[int, dict] = {}
    if applicant:
        resolved[applicant["id"]] = applicant
        roles[applicant["id"]] = {"representative": True, "signatory": body.applicantIsSignatory,
                                  "member": body.kind == "informal", "title": "representative", "mandate_limit": None}
    for s in body.signatories:
        c = await find_client(s.clientId if s.clientId is not None else s.memberNo)
        await require_adult_member(c, "Every signatory")
        resolved[c["id"]] = c
        r = roles.setdefault(c["id"], {"representative": False, "signatory": False, "member": body.kind == "informal",
                                       "title": None, "mandate_limit": None})
        r.update(signatory=True, title=s.title or "signatory", mandate_limit=s.mandateLimit)
        r["representative"] = r["representative"] or s.representative
    if body.kind == "informal":
        for m in body.members:
            c = await find_client(m.clientId if m.clientId is not None else m.memberNo)
            await require_adult_member(c, "Every group member")
            resolved[c["id"]] = c
            roles.setdefault(c["id"], {"representative": False, "signatory": False, "member": True,
                                       "title": "member", "mandate_limit": None})
    n_signatories = sum(1 for r in roles.values() if r["signatory"])
    required = body.approvalsRequired or int(cfg["defaultApprovalsRequired"])
    if n_signatories < required:
        raise ApiError(422, "not_enough_signatories",
                       f"Name at least {required} signatories: {required} of them must approve each transaction.")
    if not resolved:
        raise ApiError(422, "no_people", "Name the institution's signatories.")

    office_id = int(applicant["officeId"]) if applicant else int(fin_cfg().get("officeId") or 1)
    today = today_local()
    if body.kind == "legal":
        res = await core().post("/clients", {
            "officeId": office_id, "legalFormId": int(fin_cfg().get("legalFormEntity", 2)),
            "fullname": body.name, "active": False, "submittedOnDate": today,
            "clientNonPersonDetails": {
                "incorpNumber": body.registrationNo,
                **({"remarks": (body.mainBusiness or "")[:150]} if body.mainBusiness else {}),
            },
            **DATE_FMT,
        })
        client_id, group_id = int(res.get("clientId") or res["resourceId"]), None
    else:
        res = await core().post("/groups", {
            "officeId": office_id, "name": body.name, "active": False, "submittedOnDate": today,
            "clientMembers": sorted(resolved), **DATE_FMT,
        })
        client_id, group_id = None, int(res.get("groupId") or res["resourceId"])

    t = now()
    with store().conn() as c:
        org_id = c.execute(
            """INSERT INTO institutions_orgs (kind, category, name, status, office_id, fineract_client_id,
               fineract_group_id, registration_no, incorporation_date, constitution, main_business, address, email,
               phone, approvals_required, applicant_client_id, created_by, created_at, updated_at)
               VALUES (?,?,?, 'submitted', ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (body.kind, body.category, body.name, office_id, client_id, group_id, body.registrationNo,
             body.incorporationDate, body.constitution, body.mainBusiness, body.address, body.email, body.phone,
             required, applicant["id"] if applicant else None, by, t, t)).lastrowid
        for o in body.beneficialOwners:
            c.execute("""INSERT INTO institutions_owners (org_id, name, id_number, nationality, ownership_pct, pep,
                         created_at) VALUES (?,?,?,?,?,?,?)""",
                      (org_id, o.name, o.idNumber, o.nationality.upper(), o.ownershipPct, int(o.pep), t))
    for cid, r in roles.items():
        _add_person(org_id, cid, by, r["representative"], r["signatory"], r["member"], r["title"],
                    r["mandate_limit"] if r["signatory"] else None)
    org = org_row(org_id)
    for d in body.documents:
        await _upload_org_doc(org, d, by)

    table, app_id = _profile_table(org)
    await _mirror(org_id, "profile", dt_add(table, app_id, {k: v for k, v in {
        "institution_kind": body.kind, "institution_type": body.category, "registration_no": body.registrationNo,
        "registration_date": body.incorporationDate, "mandate_rules": body.constitution,
        "main_business": body.mainBusiness, "approvals_required": required, "profile_status": "submitted",
        "application_ref": f"INST-{org_id}"}.items() if v is not None}))
    await _mirror_signatories(org)
    if body.kind == "legal":
        async def owners_rows():
            for o in body.beneficialOwners:
                await dt_add("m_beneficial_owner", client_id, {
                    "full_name": o.name, "id_number": o.idNumber, "nationality": o.nationality.upper(),
                    "ownership_percent": o.ownershipPct, "is_pep": o.pep, "active": True})
        await _mirror(org_id, "beneficial owners", owners_rows())
    log.info("institution %s registered (%s) by %s", org_id, body.kind, by.split(":")[0])
    return org_row(org_id)


@router.post("/v1/institutions")
async def member_register(body: InstitutionIn, ctx: MemberContext = Depends(member_ctx)):
    applicant = await core().get(f"/clients/{ctx.client_id}")
    await require_adult_member(applicant, "You")
    org = await register_institution(body, f"member:{ctx.client_id}", applicant)
    store().audit("member", "institution_registered", ctx.client_id, {"org": org["id"], "kind": org["kind"]}, ctx.ip)
    return await org_detail(org, staff=False, me=ctx.client_id)


# ================================================================== member views

def _my_orgs(client_id: int) -> list:
    return _rows("""SELECT o.* FROM institutions_orgs o JOIN institutions_people p ON p.org_id=o.id
                    WHERE p.client_id=? AND p.status='active' ORDER BY o.name""", (client_id,))


def _member_org(org_id: int, client_id: int):
    org = org_row(org_id)
    if not person(org["id"], client_id) or org["status"] == "rejected":
        raise ApiError(404, "not_found", "Institution not found.")
    return org


@router.get("/v1/institutions")
async def member_list(ctx: MemberContext = Depends(member_ctx)):
    out = []
    for org in _my_orgs(ctx.client_id):
        p = person(org["id"], ctx.client_id)
        out.append({**_org_core(org), "myRole": {"representative": bool(p["representative"]),
                                                 "signatory": bool(p["signatory"]), "member": bool(p["member"])}})
    return {"institutions": out}


@router.get("/v1/institutions/{org_id}")
async def member_detail(org_id: int, ctx: MemberContext = Depends(member_ctx)):
    org = _member_org(org_id, ctx.client_id)
    detail = await org_detail(org, staff=False, me=ctx.client_id)
    if detail.get("savings"):
        acc = await savings_summary(org["savings_id"], with_txns=True)
        detail["savings"]["transactions"] = acc["transactions"][:30]
    return detail


def is_signatory_of(org_id: int, client_id: int) -> bool:
    """True when the member is an active signatory or representative of a live (not rejected) institution.
    Used by the Statements module before it renders an institution statement PDF for a member."""
    org = _row("SELECT status FROM institutions_orgs WHERE id=?", (int(org_id),))
    if not org or org["status"] == "rejected":
        return False
    p = person(int(org_id), int(client_id))
    return bool(p and (p["signatory"] or p["representative"]))


async def institution_statement(org_id: int, start: str | None = None, end: str | None = None) -> dict:
    """Statement data for an institution (also used by the Statements module's PDF renderer)."""
    org = org_row(org_id)
    start, end = period(start, end)
    accounts = []
    if org["savings_id"]:
        accounts.append(await account_statement(org["savings_id"], start, end))
    signatories = [p["name"] for p in await _people_view(people(org["id"]), staff=True) if p["signatory"]]
    return {"institution": {"id": org["id"], "name": org["name"], "kind": org["kind"], "category": org["category"],
                            "registrationNo": org["registration_no"], "status": org["status"],
                            "clientId": org["fineract_client_id"]},
            "from": start, "to": end, "generatedOn": today_local(), "accounts": accounts,
            "signatories": signatories, "shares": await share_summary(org["share_id"])}


@router.post("/v1/institutions/{org_id}/documents")
async def member_add_document(org_id: int, doc: DocIn, ctx: MemberContext = Depends(member_ctx)):
    org = _member_org(org_id, ctx.client_id)
    p = person(org["id"], ctx.client_id)
    if not (p["representative"] or p["signatory"]) or org["status"] not in ("submitted", "active"):
        raise ApiError(403, "forbidden", "Only the institution's representatives can add documents.")
    await _upload_org_doc(org, doc, f"member:{ctx.client_id}")
    store().audit("member", "institution_document_added", ctx.client_id, {"org": org["id"], "kind": doc.kind}, ctx.ip)
    return {"documents": [_doc_view(d) for d in _docs(org["id"])]}


@router.get("/v1/institutions/{org_id}/statement")
async def member_statement(org_id: int, from_: str | None = Query(default=None, alias="from"),
                           to: str | None = None, ctx: MemberContext = Depends(member_ctx)):
    _member_org(org_id, ctx.client_id)
    return await institution_statement(org_id, from_, to)


# ================================================================== approvals engine

@dataclass(frozen=True)
class Action:
    name: str
    kinds: tuple[str, ...]
    # validate(org, payload, initiator_client_id) -> (normalised payload, amount or None)
    validate: Callable[..., Awaitable[tuple[dict, int | None]]]
    # run(org, payload, approval) -> result dict; result["_status"] may be "pending_core_approval"
    run: Callable[..., Awaitable[dict]]


ACTIONS: dict[str, Action] = {}


def register_action(action: Action):
    ACTIONS[action.name] = action


_approval_locks: dict[str, asyncio.Lock] = collections.defaultdict(asyncio.Lock)


async def eligible_signatories(org) -> list:
    out = []
    for p in people(org["id"]):
        if p["signatory"] and not await suspended(p["client_id"]):
            out.append(p)
    return out


def approval_row(approval_id: str):
    a = _row("SELECT * FROM institutions_approvals WHERE id=?", (approval_id,))
    if not a:
        raise ApiError(404, "not_found", "Request not found.")
    return a


def _votes(approval_id: str) -> list:
    return _rows("SELECT * FROM institutions_approval_votes WHERE approval_id=? ORDER BY at", (approval_id,))


def _expire_if_due(a) -> bool:
    if a["status"] == "pending" and a["expires_at"] <= now():
        if _exec("UPDATE institutions_approvals SET status='expired', updated_at=? WHERE id=? AND status='pending'",
                 (now(), a["id"])):
            store().audit("system", "institution_request_expired", a["initiator_client_id"],
                          {"approval": a["id"], "org": a["org_id"]})
        return True
    return False


async def approval_view(a, me: int | None = None) -> dict:
    votes = _votes(a["id"])
    approvals = [v for v in votes if v["decision"] == "approve"]
    org = org_row(a["org_id"])
    return {"id": a["id"], "institution": {"id": org["id"], "name": org["name"]}, "action": a["action"],
            "payload": json.loads(a["payload"]), "amount": a["amount"], "required": a["required"],
            "approvals": len(approvals), "status": a["status"], "initiatorClientId": a["initiator_client_id"],
            "votes": [{"clientId": v["client_id"], "decision": v["decision"], "at": v["at"]} for v in votes],
            "myVote": next((v["decision"] for v in votes if v["client_id"] == me), None) if me else None,
            "result": json.loads(a["result"]) if a["result"] else None, "error": a["error"],
            "expiresAt": a["expires_at"], "createdAt": a["created_at"], "executedAt": a["executed_at"]}


def _check_mandate(p, amount: int | None):
    if amount is not None and p["mandate_limit"] is not None and amount > p["mandate_limit"]:
        raise ApiError(403, "over_mandate",
                       f"This is above your signing limit of UGX {p['mandate_limit']:,}.")


async def _signatory_for(org, client_id: int):
    p = person(org["id"], client_id)
    if not p or not p["signatory"]:
        raise ApiError(403, "not_signatory", "Only the institution's signatories can do this.")
    if await suspended(client_id):
        raise ApiError(403, "not_signatory", "Your membership is suspended, so you cannot sign for this institution.")
    if org["status"] != "active":
        raise ApiError(423, "institution_inactive", "This institution's account is not active.")
    return p


async def _tally(a, org) -> tuple[int, int, int]:
    """(approvals, rejections, eligible) counting only signatories who are still eligible."""
    eligible = {p["client_id"] for p in await eligible_signatories(org)}
    votes = _votes(a["id"])
    yes = sum(1 for v in votes if v["decision"] == "approve" and v["client_id"] in eligible)
    no = sum(1 for v in votes if v["decision"] == "reject" and v["client_id"] in eligible)
    return yes, no, len(eligible)


async def _execute(approval_id: str):
    """Run the executor once: the pending -> executing transition is the claim."""
    if _exec("UPDATE institutions_approvals SET status='executing', updated_at=? WHERE id=? AND status='pending'",
             (now(), approval_id)) != 1:
        return
    a = approval_row(approval_id)
    org = org_row(a["org_id"])
    action = ACTIONS[a["action"]]
    try:
        result = await action.run(org, json.loads(a["payload"]), a)
    except (ApiError, FineractError) as exc:
        message = exc.message
        _exec("UPDATE institutions_approvals SET status='failed', error=?, updated_at=? WHERE id=?",
              (message[:300], now(), approval_id))
        store().audit("system", "institution_request_failed", a["initiator_client_id"],
                      {"approval": approval_id, "org": org["id"], "action": a["action"]})
        log.warning("institution request %s (%s) failed", approval_id, a["action"])
        return
    status = result.pop("_status", "executed")
    _exec("UPDATE institutions_approvals SET status=?, result=?, executed_at=?, updated_at=? WHERE id=?",
          (status, json.dumps(result), now(), now(), approval_id))
    store().audit("system", "institution_request_executed", a["initiator_client_id"],
                  {"approval": approval_id, "org": org["id"], "action": a["action"], "status": status})


class RequestIn(BaseModel):
    action: str = Field(max_length=40)
    payload: dict = Field(default_factory=dict)
    pin: str = Field(max_length=8)
    idempotencyKey: str | None = Field(default=None, min_length=8, max_length=64)


@router.post("/v1/institutions/{org_id}/requests")
async def create_request(org_id: int, body: RequestIn, ctx: MemberContext = Depends(member_ctx)):
    st = store()
    org = _member_org(org_id, ctx.client_id)
    key = f"inst:{body.idempotencyKey}" if body.idempotencyKey else None
    if key and (prior := st.idempotent_response(ctx.client_id, key)) is not None:
        return prior
    action = ACTIONS.get(body.action)
    allowed = inst_cfg()["kinds"][org["kind"]].get("actions") or []
    if not action or org["kind"] not in action.kinds or body.action not in allowed:
        raise ApiError(422, "unsupported_action", "That request is not available for this institution.")
    p = await _signatory_for(org, ctx.client_id)
    check_pin(ctx.member, body.pin, ctx.ip)
    payload, amount = await action.validate(org, body.payload, ctx.client_id)
    _check_mandate(p, amount)
    eligible = await eligible_signatories(org)
    required = int(org["approvals_required"])
    if len(eligible) < required:
        raise ApiError(422, "not_enough_signatories",
                       f"This needs {required} signatories but only {len(eligible)} can sign now. Ask the SACCO to update your signatories.")
    approval_id = "apr_" + secrets.token_hex(10)
    t = now()
    ttl = int(inst_cfg()["requestTtlHours"]) * 3600
    with st.conn() as c:
        c.execute("""INSERT INTO institutions_approvals (id, org_id, action, payload, amount, required, status,
                     initiator_client_id, expires_at, created_at, updated_at) VALUES (?,?,?,?,?,?, 'pending', ?,?,?,?)""",
                  (approval_id, org["id"], body.action, json.dumps(payload), amount, required, ctx.client_id,
                   t + ttl, t, t))
        c.execute("INSERT INTO institutions_approval_votes (approval_id, client_id, decision, at) VALUES (?,?, 'approve', ?)",
                  (approval_id, ctx.client_id, t))
    st.audit("member", "institution_request_created", ctx.client_id,
             {"approval": approval_id, "org": org["id"], "action": body.action, "amount": amount}, ctx.ip)
    if required <= 1:
        async with _approval_locks[approval_id]:
            await _execute(approval_id)
    else:
        for s in eligible:
            if s["client_id"] != ctx.client_id:
                notify("signatory_approval_needed", s["client_id"], f"signatory_approval_needed:{approval_id}:{s['client_id']}",
                       {"reference": approval_id, **({"amount": amount} if amount else {})})
    result = await approval_view(approval_row(approval_id), ctx.client_id)
    if key:
        st.save_idempotent_response(ctx.client_id, key, result)
    return result


@router.get("/v1/approvals")
async def inbox(all: bool = False, ctx: MemberContext = Depends(member_ctx)):
    """Pending requests waiting for my signature (all=true: every request on my institutions)."""
    out = []
    for org in _my_orgs(ctx.client_id):
        p = person(org["id"], ctx.client_id)
        if not p["signatory"]:
            continue
        for a in _rows("SELECT * FROM institutions_approvals WHERE org_id=? ORDER BY created_at DESC LIMIT 100",
                       (org["id"],)):
            if _expire_if_due(a):
                a = approval_row(a["id"])
            view = await approval_view(a, ctx.client_id)
            if all or (a["status"] == "pending" and view["myVote"] is None):
                out.append(view)
    return {"approvals": out}


async def _member_approval(approval_id: str, client_id: int):
    a = approval_row(approval_id)
    org = org_row(a["org_id"])
    p = person(org["id"], client_id)
    if not p or not p["signatory"]:
        raise ApiError(404, "not_found", "Request not found.")
    return a, org


@router.get("/v1/approvals/{approval_id}")
async def approval_detail(approval_id: str, ctx: MemberContext = Depends(member_ctx)):
    a, _ = await _member_approval(approval_id, ctx.client_id)
    _expire_if_due(a)
    return await approval_view(approval_row(approval_id), ctx.client_id)


class VoteIn(BaseModel):
    pin: str = Field(max_length=8)
    reason: str = Field(default="", max_length=200)


async def _vote(approval_id: str, decision: str, body: VoteIn, ctx: MemberContext) -> dict:
    a, org = await _member_approval(approval_id, ctx.client_id)
    async with _approval_locks[approval_id]:
        a = approval_row(approval_id)
        if _expire_if_due(a):
            raise ApiError(410, "expired", "This request has expired. Start a new one if it is still needed.")
        if a["status"] != "pending":
            raise ApiError(409, "not_pending", "This request has already been decided.")
        p = await _signatory_for(org, ctx.client_id)
        if any(v["client_id"] == ctx.client_id for v in _votes(approval_id)):
            raise ApiError(409, "already_voted", "You have already responded to this request.")
        check_pin(ctx.member, body.pin, ctx.ip)
        if decision == "approve":
            _check_mandate(p, a["amount"])
        try:
            _exec("INSERT INTO institutions_approval_votes (approval_id, client_id, decision, reason, at) VALUES (?,?,?,?,?)",
                  (approval_id, ctx.client_id, decision, body.reason[:200] or None, now()))
        except Exception as exc:  # sqlite3.IntegrityError: the primary key is the real guard
            if "UNIQUE" in str(exc) or "PRIMARY" in str(exc):
                raise ApiError(409, "already_voted", "You have already responded to this request.")
            raise
        store().audit("member", "institution_request_approved" if decision == "approve" else "institution_request_rejected",
                      ctx.client_id, {"approval": approval_id, "org": org["id"]}, ctx.ip)
        yes, no, eligible = await _tally(a, org)
        if yes >= a["required"]:
            await _execute(approval_id)
        elif eligible - no < a["required"]:
            _exec("UPDATE institutions_approvals SET status='rejected', updated_at=? WHERE id=? AND status='pending'",
                  (now(), approval_id))
    return await approval_view(approval_row(approval_id), ctx.client_id)


@router.post("/v1/approvals/{approval_id}/approve")
async def approve(approval_id: str, body: VoteIn, ctx: MemberContext = Depends(member_ctx)):
    return await _vote(approval_id, "approve", body, ctx)


@router.post("/v1/approvals/{approval_id}/reject")
async def reject(approval_id: str, body: VoteIn, ctx: MemberContext = Depends(member_ctx)):
    return await _vote(approval_id, "reject", body, ctx)


@router.post("/v1/approvals/{approval_id}/cancel")
async def cancel(approval_id: str, ctx: MemberContext = Depends(member_ctx)):
    a, _ = await _member_approval(approval_id, ctx.client_id)
    if a["initiator_client_id"] != ctx.client_id:
        raise ApiError(403, "forbidden", "Only the person who started this request can cancel it.")
    if not _exec("UPDATE institutions_approvals SET status='cancelled', updated_at=? WHERE id=? AND status='pending'",
                 (now(), approval_id)):
        raise ApiError(409, "not_pending", "This request has already been decided.")
    store().audit("member", "institution_request_cancelled", ctx.client_id, {"approval": approval_id}, ctx.ip)
    return await approval_view(approval_row(approval_id), ctx.client_id)


# ---------------------------------------------------------------- executors

def _whole_amount(value) -> int:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ApiError(422, "bad_amount", "Enter an amount in whole shillings.")
    if not (amount > 0) or amount != round(amount):
        raise ApiError(422, "bad_amount", "Enter an amount in whole shillings.")
    return int(amount)


async def _org_savings_ids(org) -> set[int]:
    if org["kind"] != "legal" or not org["fineract_client_id"]:
        return {org["savings_id"]} if org["savings_id"] else set()
    accounts = await core().get(f"/clients/{org['fineract_client_id']}/accounts")
    return {int(s["id"]) for s in (accounts or {}).get("savingsAccounts") or []
            if (s.get("status") or {}).get("active")}


async def _validate_transfer(org, payload: dict, initiator: int):
    amount = _whole_amount(payload.get("amount"))
    try:
        src, dst = int(payload.get("fromAccountId")), int(payload.get("toAccountId"))
    except (TypeError, ValueError):
        raise ApiError(422, "bad_account", "Choose the accounts to move money between.")
    own = await _org_savings_ids(org)
    if src not in own or dst not in own:
        raise ApiError(422, "bad_account", "Both accounts must belong to this institution.")
    if src == dst:
        raise ApiError(422, "same_account", "Choose a different account to move money to.")
    note = re.sub(r"[\x00-\x1f]", " ", str(payload.get("note") or ""))[:100].strip()
    return {"fromAccountId": src, "toAccountId": dst, "amount": amount, "note": note}, amount


async def _run_transfer(org, payload: dict, approval) -> dict:
    src = await savings_summary(payload["fromAccountId"])
    if not src["active"] or payload["amount"] > src["available"]:
        raise ApiError(422, "insufficient_funds", "Not enough money in the account to move.")
    client = await core().get(f"/clients/{org['fineract_client_id']}")
    res = await core().post("/accounttransfers", {
        "fromOfficeId": client["officeId"], "fromClientId": org["fineract_client_id"], "fromAccountType": 2,
        "fromAccountId": payload["fromAccountId"], "toOfficeId": client["officeId"],
        "toClientId": org["fineract_client_id"], "toAccountType": 2, "toAccountId": payload["toAccountId"],
        "transferDate": today_local(), "transferAmount": payload["amount"],
        "transferDescription": (f"Institution transfer {approval['id']}" + (f": {payload['note']}" if payload["note"] else ""))[:200],
        **DATE_FMT})
    if awaiting_approval(res):
        return {"_status": "pending_core_approval", "commandId": (res or {}).get("commandId")}
    return {"reference": f"TRF-{res['resourceId']}", "transferId": res["resourceId"]}


async def _validate_share_purchase(org, payload: dict, initiator: int):
    if not org["share_id"]:
        raise ApiError(422, "no_share_account", "This institution has no share account.")
    try:
        shares = int(payload.get("shares"))
    except (TypeError, ValueError):
        shares = 0
    if shares < 1:
        raise ApiError(422, "bad_shares", "Enter the number of shares to buy.")
    unit = int((scheme.get().get("shares") or {}).get("unitPrice") or 0)
    if unit <= 0:
        raise ApiError(422, "not_configured", "The share price is not set up yet.")
    return {"shares": shares, "unitPrice": unit, "shareAccountId": org["share_id"]}, shares * unit


async def _run_share_purchase(org, payload: dict, approval) -> dict:
    # Fineract has no savings -> share account transfer (accounttransfers supports savings and loans only),
    # so an approved purchase authorises the signatories to pay for it through the payments module
    # (purpose share_purchase, target the institution's share account); see authorise_payment.
    valid = int(inst_cfg()["sharePaymentValidDays"]) * 86400
    return {"next": "payment", "purpose": "share_purchase", "targetId": payload["shareAccountId"],
            "amount": payload["shares"] * payload["unitPrice"], "shares": payload["shares"],
            "payBy": now() + valid}


async def _validate_signatory_change(org, payload: dict, initiator: int):
    add = payload.get("add") or []
    remove = [int(x) for x in payload.get("remove") or []]
    if not isinstance(add, list) or len(add) > 10 or len(remove) > 10:
        raise ApiError(422, "bad_change", "Change at most 10 signatories at a time.")
    normalised_add = []
    for raw in add:
        s = SignatoryIn(**raw) if isinstance(raw, dict) else None
        if s is None:
            raise ApiError(422, "bad_change", "Each new signatory needs a member number.")
        c = await find_client(s.clientId if s.clientId is not None else s.memberNo)
        await require_adult_member(c, "Every signatory")
        normalised_add.append({"clientId": c["id"], "title": s.title, "mandateLimit": s.mandateLimit})
    current = {p["client_id"] for p in people(org["id"]) if p["signatory"]}
    if any(r not in current for r in remove):
        raise ApiError(422, "bad_change", "You can only remove current signatories.")
    required = int(payload.get("approvalsRequired") or org["approvals_required"])
    after = (current - set(remove)) | {a["clientId"] for a in normalised_add}
    minimum = int(inst_cfg()["kinds"][org["kind"]]["minSignatories"])
    if required < 1 or len(after) < max(required, minimum):
        raise ApiError(422, "not_enough_signatories",
                       f"After this change the institution would have {len(after)} signatories; it needs at least {max(required, minimum)}.")
    if not normalised_add and not remove and required == org["approvals_required"]:
        raise ApiError(422, "bad_change", "Nothing to change.")
    return {"add": normalised_add, "remove": remove, "approvalsRequired": required}, None


async def apply_signatory_change(org, payload: dict, by: str) -> dict:
    for a in payload["add"]:
        _add_person(org["id"], a["clientId"], by, signatory=True, member=org["kind"] == "informal",
                    title=a.get("title") or "signatory", mandate_limit=a.get("mandateLimit"))
    for cid in payload["remove"]:
        _remove_signatory(org["id"], cid)
    _set_org(org["id"], approvals_required=int(payload["approvalsRequired"]))
    org = org_row(org["id"])
    await _mirror_signatories(org)
    table, app_id = _profile_table(org)
    await _mirror(org["id"], "profile", dt_update(table, app_id, {"approvals_required": org["approvals_required"]}))
    return {"signatories": [p["client_id"] for p in people(org["id"]) if p["signatory"]],
            "approvalsRequired": org["approvals_required"]}


async def _run_signatory_change(org, payload: dict, approval) -> dict:
    return await apply_signatory_change(org, payload, f"approval:{approval['id']}")


register_action(Action("internal_transfer", ("legal",), _validate_transfer, _run_transfer))
register_action(Action("share_purchase_from_savings", ("legal",), _validate_share_purchase, _run_share_purchase))
register_action(Action("signatory_change", ("legal", "informal"), _validate_signatory_change, _run_signatory_change))


# ================================================================== payments authoriser (WS-B contract)

def authorise_payment(client_id: int, purpose: str, target_id: int) -> bool | None:
    """Payments asks whether `client_id` may pay into `target_id`. None = not an institution account."""
    if purpose == "institution_savings_deposit":
        org = _row("SELECT * FROM institutions_orgs WHERE savings_id=?", (int(target_id),))
        if not org:
            return None
        p = person(org["id"], int(client_id))
        if org["status"] != "active" or not p:
            return False
        if p["signatory"] or p["representative"]:
            return True
        return bool(p["member"] and org["kind"] == "informal"
                    and inst_cfg()["kinds"]["informal"].get("membersMayContribute"))
    if purpose == "share_purchase":
        org = _row("SELECT * FROM institutions_orgs WHERE share_id=?", (int(target_id),))
        if not org:
            return None
        p = person(org["id"], int(client_id))
        if org["status"] != "active" or not p or not p["signatory"]:
            return False
        for a in _rows("""SELECT result FROM institutions_approvals WHERE org_id=? AND action='share_purchase_from_savings'
                          AND status='executed'""", (org["id"],)):
            if json.loads(a["result"] or "{}").get("payBy", 0) > now():
                return True
        return False
    return None


def _register_authoriser():
    try:
        from .payments import register_target_authoriser
    except ImportError:
        return False
    register_target_authoriser(authorise_payment)
    return True


_register_authoriser()


# ================================================================== staff (Desk)

def _staff_ip(request: Request) -> str:
    return client_ip(request)


@router.get("/v1/admin/institutions")
async def admin_list(status: str | None = None, kind: str | None = None, flag: str | None = None,
                     q: str | None = Query(default=None, max_length=80), limit: int = Query(default=100, le=500),
                     offset: int = Query(default=0, ge=0), staff: str = Depends(staff_with("READ_CLIENT"))):
    sql, args = "SELECT * FROM institutions_orgs WHERE 1=1", []
    if status:
        sql += " AND status=?"
        args.append(status)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if q:
        sql += " AND (name LIKE ? OR registration_no LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    out = []
    for org in _rows(sql + " ORDER BY created_at DESC", args):
        flags = _flags(org, _docs(org["id"]), _owners(org["id"]), people(org["id"]))
        if flag and flag not in flags:
            continue
        out.append({**_org_core(org), "registrationNo": org["registration_no"], "flags": flags,
                    "signatories": sum(1 for p in people(org["id"]) if p["signatory"]),
                    "pendingApprovals": _row("SELECT COUNT(*) AS n FROM institutions_approvals WHERE org_id=? AND status='pending'",
                                             (org["id"],))["n"]})
    return {"total": len(out), "institutions": out[offset:offset + limit]}


@router.get("/v1/admin/institutions/{org_id}")
async def admin_detail(org_id: int, request: Request, staff: str = Depends(staff_with("READ_CLIENT"))):
    org = org_row(org_id)
    store().audit(f"staff:{staff}", "institution_viewed", org["fineract_client_id"], {"org": org_id}, _staff_ip(request))
    detail = await org_detail(org, staff=True)
    detail["approvals"] = [await approval_view(a) for a in _rows(
        "SELECT * FROM institutions_approvals WHERE org_id=? ORDER BY created_at DESC LIMIT 50", (org_id,))]
    return detail


class StaffInstitutionIn(InstitutionIn):
    applicantClientId: int | None = None


@router.post("/v1/admin/institutions")
async def admin_register(body: StaffInstitutionIn, request: Request,
                         staff: str = Depends(staff_with("CREATE_CLIENT", "CREATE_GROUP"))):
    applicant = None
    if body.applicantClientId:
        applicant = await require_adult_member(await core().get(f"/clients/{body.applicantClientId}"), "The applicant")
    org = await register_institution(body, f"staff:{staff}", applicant)
    store().audit(f"staff:{staff}", "institution_registered", org["fineract_client_id"],
                  {"org": org["id"], "kind": org["kind"]}, _staff_ip(request))
    return await org_detail(org, staff=True)


class ApproveIn(BaseModel):
    shares: int | None = Field(default=None, ge=1, le=100000)
    override: list[str] = Field(default_factory=list)   # flags staff consciously accept, e.g. ["missing_documents"]


@router.post("/v1/admin/institutions/{org_id}/approve")
async def admin_approve(org_id: int, body: ApproveIn, request: Request,
                        staff: str = Depends(staff_with("ACTIVATE_CLIENT", "ACTIVATE_GROUP"))):
    """Resumable: each completed step is saved, so a retry after a Fineract error continues."""
    org = org_row(org_id)
    if org["status"] not in ("submitted",):
        raise ApiError(409, "not_submitted", "Only a submitted institution can be approved.")
    flags = _flags(org, _docs(org_id), _owners(org_id), people(org_id))
    # Missing documents / owners may be consciously overridden by staff (audited); too few signatories never.
    blocking = [f for f in ("missing_documents", "beneficial_owners_incomplete", "signatories_below_mandate")
                if f in flags and (f not in body.override or f == "signatories_below_mandate")]
    if blocking:
        raise ApiError(422, "incomplete", "Resolve before approving: " + ", ".join(blocking).replace("_", " ") + ".")
    cfg, fin = inst_cfg()["kinds"][org["kind"]], fin_cfg()
    today = today_local()
    if org["kind"] == "legal":
        client = await core().get(f"/clients/{org['fineract_client_id']}")
        if not client_is_active(client):
            await core().post(f"/clients/{org['fineract_client_id']}?command=activate",
                              {"activationDate": today, **DATE_FMT})
    else:
        group = await core().get(f"/groups/{org['fineract_group_id']}")
        if not group.get("active"):
            await core().post(f"/groups/{org['fineract_group_id']}?command=activate",
                              {"activationDate": today, **DATE_FMT})
    product = fin.get("institutionSavingsProductId")
    if not org["savings_id"]:
        if not product:
            raise ApiError(422, "not_configured", "The institutional savings product is not set up (scheme fineract.institutionSavingsProductId).")
        owner = {"clientId": org["fineract_client_id"]} if org["kind"] == "legal" else {"groupId": org["fineract_group_id"]}
        _set_org(org_id, savings_id=await open_savings(owner, product, today))
        org = org_row(org_id)
    share_product = fin.get("shareProductIdInstitution") or fin.get("shareProductIdOrdinary")
    if org["kind"] == "legal" and cfg.get("allowShares") and share_product and not org["share_id"]:
        shares = body.shares or int((scheme.get().get("shares") or {}).get("minSharesForMembership") or 1)
        _set_org(org_id, share_id=await open_share(org["fineract_client_id"], share_product, org["savings_id"], shares, today))
    _set_org(org_id, status="active", decided_at=now(), decided_by=staff, reason=None, last_txn_date=today)
    org = org_row(org_id)
    table, app_id = _profile_table(org)
    await _mirror(org_id, "profile", dt_update(table, app_id, {"profile_status": "active"}))
    store().audit(f"staff:{staff}", "institution_approved", org["fineract_client_id"],
                  {"org": org_id, "override": body.override}, _staff_ip(request))
    for p in people(org_id):
        if p["representative"]:
            notify("registration_approved", p["client_id"], f"institution_approved:{org_id}:{p['client_id']}",
                   {"reference": f"INST-{org_id}"})
    return await org_detail(org, staff=True)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/v1/admin/institutions/{org_id}/reject")
async def admin_reject(org_id: int, body: ReasonIn, request: Request,
                       staff: str = Depends(staff_with("ACTIVATE_CLIENT", "ACTIVATE_GROUP"))):
    org = org_row(org_id)
    if org["status"] != "submitted":
        raise ApiError(409, "not_submitted", "Only a submitted institution can be rejected.")
    _set_org(org_id, status="rejected", reason=body.reason, decided_at=now(), decided_by=staff)
    table, app_id = _profile_table(org)
    await _mirror(org_id, "profile", dt_update(table, app_id, {"profile_status": "rejected"}))
    store().audit(f"staff:{staff}", "institution_rejected", org["fineract_client_id"], {"org": org_id}, _staff_ip(request))
    for p in people(org_id):
        if p["representative"]:
            notify("registration_rejected", p["client_id"], f"institution_rejected:{org_id}:{p['client_id']}",
                   {"reference": f"INST-{org_id}"})
    return await org_detail(org_row(org_id), staff=True)


async def _set_suspension(org_id: int, suspend: bool, reason: str, staff: str, ip: str):
    org = org_row(org_id)
    if org["status"] != ("active" if suspend else "suspended"):
        raise ApiError(409, "bad_status", "The institution is not " + ("active." if suspend else "suspended."))
    _set_org(org_id, status="suspended" if suspend else "active", reason=reason if suspend else None)
    if suspend:   # nothing waiting for signatures may run while suspended
        _exec("UPDATE institutions_approvals SET status='cancelled', error='institution suspended', updated_at=? "
              "WHERE org_id=? AND status='pending'", (now(), org_id))
    table, app_id = _profile_table(org)
    await _mirror(org_id, "profile", dt_update(table, app_id, {"profile_status": "suspended" if suspend else "active"}))
    store().audit(f"staff:{staff}", "institution_suspended" if suspend else "institution_reinstated",
                  org["fineract_client_id"], {"org": org_id, "reason": reason}, ip)
    return await org_detail(org_row(org_id), staff=True)


@router.post("/v1/admin/institutions/{org_id}/suspend")
async def admin_suspend(org_id: int, body: ReasonIn, request: Request,
                        staff: str = Depends(staff_with("ACTIVATE_CLIENT", "ACTIVATE_GROUP"))):
    return await _set_suspension(org_id, True, body.reason, staff, _staff_ip(request))


@router.post("/v1/admin/institutions/{org_id}/reinstate")
async def admin_reinstate(org_id: int, body: ReasonIn, request: Request,
                          staff: str = Depends(staff_with("ACTIVATE_CLIENT", "ACTIVATE_GROUP"))):
    return await _set_suspension(org_id, False, body.reason, staff, _staff_ip(request))


class StaffSignatoryChangeIn(BaseModel):
    add: list[SignatoryIn] = Field(default_factory=list, max_length=10)
    remove: list[int] = Field(default_factory=list, max_length=10)
    approvalsRequired: int | None = Field(default=None, ge=1, le=10)
    reason: str = Field(min_length=3, max_length=300)   # e.g. "board resolution of 2026-12-01, document 14"


@router.post("/v1/admin/institutions/{org_id}/signatories")
async def admin_signatories(org_id: int, body: StaffSignatoryChangeIn, request: Request,
                            staff: str = Depends(staff_with("UPDATE_CLIENT", "UPDATE_GROUP"))):
    """Staff signatory changes (on a resolution received at the branch) bypass the N-of-M flow; audited."""
    org = org_row(org_id)
    if org["status"] == "rejected":
        raise ApiError(409, "bad_status", "This institution was rejected.")
    payload, _ = await _validate_signatory_change(org, {
        "add": [s.model_dump() for s in body.add], "remove": body.remove,
        "approvalsRequired": body.approvalsRequired}, 0)
    result = await apply_signatory_change(org, payload, f"staff:{staff}")
    _exec("UPDATE institutions_approvals SET status='cancelled', error='signatories changed', updated_at=? "
          "WHERE org_id=? AND status='pending'", (now(), org_id))
    store().audit(f"staff:{staff}", "institution_signatories_changed", org["fineract_client_id"],
                  {"org": org_id, **payload, "reason": body.reason}, _staff_ip(request))
    return {**result, "institution": await org_detail(org_row(org_id), staff=True)}


@router.post("/v1/admin/institutions/{org_id}/documents")
async def admin_add_document(org_id: int, doc: DocIn, request: Request,
                             staff: str = Depends(staff_with("CREATE_DOCUMENT", "UPDATE_CLIENT"))):
    org = org_row(org_id)
    await _upload_org_doc(org, doc, f"staff:{staff}")
    store().audit(f"staff:{staff}", "institution_document_added", org["fineract_client_id"],
                  {"org": org_id, "kind": doc.kind}, _staff_ip(request))
    return {"documents": [_doc_view(d) for d in _docs(org_id)]}


class OwnersIn(BaseModel):
    beneficialOwners: list[OwnerIn] = Field(max_length=30)


@router.put("/v1/admin/institutions/{org_id}/beneficial-owners")
async def admin_owners(org_id: int, body: OwnersIn, request: Request,
                       staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    """Replace the beneficial-owner list (Fineract rows are appended; the gateway list is authoritative)."""
    org = org_row(org_id)
    if org["kind"] != "legal":
        raise ApiError(422, "not_applicable", "Beneficial owners apply to legal institutions only.")
    if sum(o.ownershipPct for o in body.beneficialOwners) > 100.0001:
        raise ApiError(422, "bad_ownership", "Beneficial ownership adds up to more than 100%.")
    t = now()
    with store().conn() as c:
        c.execute("DELETE FROM institutions_owners WHERE org_id=?", (org_id,))
        for o in body.beneficialOwners:
            c.execute("""INSERT INTO institutions_owners (org_id, name, id_number, nationality, ownership_pct, pep,
                         created_at) VALUES (?,?,?,?,?,?,?)""",
                      (org_id, o.name, o.idNumber, o.nationality.upper(), o.ownershipPct, int(o.pep), t))

    async def rows():
        for o in body.beneficialOwners:
            await dt_add("m_beneficial_owner", org["fineract_client_id"], {
                "full_name": o.name, "id_number": o.idNumber, "nationality": o.nationality.upper(),
                "ownership_percent": o.ownershipPct, "is_pep": o.pep, "active": True})
    await _mirror(org_id, "beneficial owners", rows())
    store().audit(f"staff:{staff}", "institution_owners_updated", org["fineract_client_id"],
                  {"org": org_id, "count": len(body.beneficialOwners)}, _staff_ip(request))
    return {"beneficialOwners": [_owner_view(o, True) for o in _owners(org_id)]}


@router.get("/v1/admin/institutions/{org_id}/statement")
async def admin_statement(org_id: int, request: Request, from_: str | None = Query(default=None, alias="from"),
                          to: str | None = None, staff: str = Depends(staff_with("READ_SAVINGSACCOUNT"))):
    org = org_row(org_id)
    store().audit(f"staff:{staff}", "institution_statement_viewed", org["fineract_client_id"], {"org": org_id},
                  _staff_ip(request))
    return await institution_statement(org_id, from_, to)


# ================================================================== jobs

async def refresh_activity():
    """Daily: last transaction date per active institution (dormant flag) and stale request expiry."""
    for a in _rows("SELECT * FROM institutions_approvals WHERE status='pending' AND expires_at<=?", (now(),)):
        _expire_if_due(a)
    for org in _rows("SELECT * FROM institutions_orgs WHERE status IN ('active','suspended') AND savings_id IS NOT NULL"):
        try:
            acc = await savings_summary(org["savings_id"], with_txns=True)
        except FineractError:
            continue
        dates = [t["date"] for t in acc["transactions"] if t["date"]]
        if dates:
            _set_org(org["id"], last_txn_date=max(dates))


JOBS = [Job("institutions_activity", 24 * 3600, refresh_activity)]
