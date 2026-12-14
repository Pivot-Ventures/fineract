"""Children's and minors' accounts (scope 4.2).

A child is a Fineract client of its own (person, with dateOfBirth), created pending by a verified
active parent/guardian (member API) or by staff, and linked to the guardian through:
  - gateway table children_guardians (workflow record; one row per guardian, kept after it ends),
  - Fineract datatable m_guardian_link on the CHILD's client (mirrored best effort),
  - a Fineract family-member record on the GUARDIAN's client.
Staff verify the guardianship (documents) before the child client is activated and the child's own
savings account (scheme fineract.childSavingsProductId) and, if configured, share account open.

Money rules:
  - Contributions: the payments module asks `authorise_payment`; only active guardians may pay into a
    child's savings or share account unless scheme children.allowThirdPartyContributions is true.
  - Withdrawals/transfers out: blocked unless scheme children.withdrawalsAllowed. The child's savings
    account is also debit-blocked in Fineract (savingsaccounts?command=blockDebit) so a teller cannot
    pay out by mistake. When allowed, a guardian request needs staff approval and moves the money to
    the guardian's own savings account.
Age: a daily job alerts guardians (child_adult_notice) children.noticeDaysBeforeAdult before the 18th
birthday and flags the child transition_due on it. Staff complete the handover after the young adult's
own KYC: guardian links end (kept for history), the debit block is lifted, and the same Fineract client
continues as a full member.
"""

import json
import logging
import secrets
from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from .. import scheme
from ..deps import (ApiError, MemberContext, awaiting_approval, check_pin, client_ip, core, member_ctx, now,
                    staff_with, store, today_local)
from ..fineract import FineractError
from ..jobs import Job
# Shared WS-E helpers (same workstream; see the note at the top of institutions.py).
from .institutions import (DATE_FMT, DocIn, _merge, account_statement, age_years, client_is_active, core_upload,
                           decode_doc, dt_add, dt_rows, dt_update, fin_cfg, first_name_of, notify,
                           open_savings, open_share, parse_date, period, require_adult_member, safe_file_name,
                           savings_summary, share_summary, suspended)

log = logging.getLogger("gateway.children")

SCHEMA = """
CREATE TABLE IF NOT EXISTS children_children (
    child_client_id     INTEGER PRIMARY KEY,
    first_name          TEXT NOT NULL,
    last_name           TEXT NOT NULL,
    dob                 TEXT NOT NULL,              -- yyyy-mm-dd
    status              TEXT NOT NULL,              -- submitted | active | rejected | transition_due | transitioned
    office_id           INTEGER NOT NULL,
    savings_id          INTEGER,
    share_id            INTEGER,
    created_by          TEXT NOT NULL,
    reason              TEXT,
    core_sync           TEXT NOT NULL DEFAULT 'ok',
    notice_sent_at      INTEGER,
    transition_due_at   INTEGER,
    handover_started_at INTEGER,
    handover_started_by TEXT,
    transitioned_at     INTEGER,
    verified_at         INTEGER,
    verified_by         TEXT,
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS children_guardians (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    child_client_id    INTEGER NOT NULL REFERENCES children_children(child_client_id),
    guardian_client_id INTEGER NOT NULL,
    relationship       TEXT NOT NULL,              -- parent | guardian
    status             TEXT NOT NULL,              -- pending | active | ended
    family_member_id   INTEGER,
    added_by           TEXT NOT NULL,
    started_at         INTEGER NOT NULL,
    ended_at           INTEGER,
    end_reason         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS children_guardians_live ON children_guardians (child_client_id, guardian_client_id)
    WHERE status != 'ended';
CREATE INDEX IF NOT EXISTS children_guardians_guardian ON children_guardians (guardian_client_id, status);
CREATE TABLE IF NOT EXISTS children_documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    child_client_id  INTEGER NOT NULL REFERENCES children_children(child_client_id),
    kind             TEXT NOT NULL,
    file_name        TEXT NOT NULL,
    content_type     TEXT NOT NULL,
    size             INTEGER NOT NULL,
    fineract_doc_id  INTEGER,
    uploaded_by      TEXT NOT NULL,
    uploaded_at      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS children_requests (
    id                 TEXT PRIMARY KEY,           -- cwr_<hex>
    child_client_id    INTEGER NOT NULL REFERENCES children_children(child_client_id),
    guardian_client_id INTEGER NOT NULL,
    kind               TEXT NOT NULL,              -- withdrawal
    amount             INTEGER NOT NULL,
    to_savings_id      INTEGER NOT NULL,           -- the guardian's own savings account
    status             TEXT NOT NULL,              -- pending_staff | executing | executed | pending_core_approval
                                                   -- | rejected | failed
    reason             TEXT,
    result             TEXT,
    decided_by         TEXT,
    created_at         INTEGER NOT NULL,
    decided_at         INTEGER
);
"""

router = APIRouter()

CHILDREN_DEFAULTS = {
    # Proposed scheme keys (scheme "children"); scheme.py DEFAULTS has the first three.
    "adultAgeYears": 18,
    "noticeDaysBeforeAdult": 60,
    "withdrawalsAllowed": False,
    "allowThirdPartyContributions": False,
    "maxChildrenPerGuardian": 10,
    "identityDocuments": ["birth_certificate", "national_id", "passport"],
    "openShareAccount": True,
}
DOC_KINDS = ("birth_certificate", "national_id", "passport", "guardianship_proof", "other")
LIVE = ("active", "transition_due")


def ch_cfg() -> dict:
    return _merge(CHILDREN_DEFAULTS, scheme.get().get("children") or {})


def _rows(sql: str, args=()) -> list:
    with store().conn() as c:
        return c.execute(sql, args).fetchall()


def _row(sql: str, args=()):
    with store().conn() as c:
        return c.execute(sql, args).fetchone()


def _exec(sql: str, args=()) -> int:
    with store().conn() as c:
        return c.execute(sql, args).rowcount


def child_row(child_id: int):
    ch = _row("SELECT * FROM children_children WHERE child_client_id=?", (int(child_id),))
    if not ch:
        raise ApiError(404, "not_found", "Child not found.")
    return ch


def _set_child(child_id: int, **fields):
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    _exec(f"UPDATE children_children SET {cols} WHERE child_client_id=?", (*fields.values(), child_id))


def guardians(child_id: int, live_only: bool = True) -> list:
    sql = "SELECT * FROM children_guardians WHERE child_client_id=?" + (" AND status!='ended'" if live_only else "")
    return _rows(sql + " ORDER BY id", (child_id,))


def guardian_link(child_id: int, guardian_id: int):
    return _row("SELECT * FROM children_guardians WHERE child_client_id=? AND guardian_client_id=? AND status!='ended'",
                (child_id, guardian_id))


def _docs(child_id: int) -> list:
    return _rows("SELECT * FROM children_documents WHERE child_client_id=? ORDER BY id", (child_id,))


def adult_date(dob: date, years: int) -> date:
    try:
        return dob.replace(year=dob.year + years)
    except ValueError:              # 29 February -> 1 March
        return date(dob.year + years, 3, 1)


async def _mirror(child_id: int, what: str, coro):
    try:
        await coro
    except FineractError as exc:
        log.warning("child %s: %s mirror to Fineract failed (%s)", child_id, what, exc.status)
        _set_child(child_id, core_sync="failed")
        store().audit("system", "child_core_sync_failed", child_id, {"what": what})


async def _mirror_link(child_id: int, guardian_id: int, values: dict):
    """Update the m_guardian_link row for this guardian (rows are per guardian, multi-row datatable)."""
    async def run():
        for r in await dt_rows("m_guardian_link", child_id):
            if int(r.get("guardian_client_id") or 0) == guardian_id and r.get("link_status") != "ended":
                await dt_update("m_guardian_link", child_id, values, r.get("id"))
                return
        await dt_add("m_guardian_link", child_id, {"guardian_client_id": guardian_id, "start_date": today_local(), **values})
    await _mirror(child_id, "guardian link", run())


# ================================================================== views

def _doc_view(d) -> dict:
    return {"id": d["id"], "kind": d["kind"], "fileName": d["file_name"], "contentType": d["content_type"],
            "size": d["size"], "fineractDocumentId": d["fineract_doc_id"], "uploadedAt": d["uploaded_at"]}


def _age(ch) -> int:
    return age_years(date.fromisoformat(ch["dob"]), date.fromisoformat(today_local()))


def _transition(ch) -> dict:
    cfg = ch_cfg()
    due = adult_date(date.fromisoformat(ch["dob"]), int(cfg["adultAgeYears"]))
    return {"adultOn": due.isoformat(), "daysLeft": (due - date.fromisoformat(today_local())).days,
            "noticeSentAt": ch["notice_sent_at"], "dueAt": ch["transition_due_at"],
            "handoverStartedAt": ch["handover_started_at"], "transitionedAt": ch["transitioned_at"]}


def _flags(ch, docs: list, links: list) -> list[str]:
    cfg, kinds = ch_cfg(), {d["kind"] for d in docs}
    flags = []
    if not kinds.intersection(cfg["identityDocuments"]):
        flags.append("missing_identity_document")
    if any(g["relationship"] == "guardian" for g in links) and "guardianship_proof" not in kinds:
        flags.append("missing_guardianship_proof")
    if ch["status"] in LIVE and not any(g["status"] == "active" for g in links):
        flags.append("no_active_guardian")
    if ch["status"] == "transition_due":
        flags.append("transition_due")
    if ch["core_sync"] == "failed":
        flags.append("core_sync_failed")
    return flags


def _child_core(ch) -> dict:
    return {"clientId": ch["child_client_id"], "firstName": ch["first_name"],
            "displayName": f"{ch['first_name']} {ch['last_name']}", "dateOfBirth": ch["dob"], "ageYears": _age(ch),
            "status": ch["status"], "savingsId": ch["savings_id"], "shareId": ch["share_id"]}


async def _guardians_view(links: list, staff: bool) -> list[dict]:
    out = []
    for g in links:
        try:
            c = await core().get(f"/clients/{g['guardian_client_id']}")
        except FineractError:
            c = {}
        out.append({"clientId": g["guardian_client_id"],
                    "name": c.get("displayName") if staff else first_name_of(c),
                    "accountNo": c.get("accountNo") if staff else None,
                    "relationship": g["relationship"], "status": g["status"], "startedAt": g["started_at"],
                    "endedAt": g["ended_at"], "endReason": g["end_reason"] if staff else None})
    return out


async def child_detail(ch, staff: bool, with_txns: bool = True) -> dict:
    cfg = ch_cfg()
    links = guardians(ch["child_client_id"], live_only=not staff)
    docs = _docs(ch["child_client_id"])
    out = _child_core(ch)
    out.update({"guardians": await _guardians_view(links, staff), "documents": [_doc_view(d) for d in docs],
                "flags": _flags(ch, docs, links), "transition": _transition(ch),
                "restrictions": {"withdrawalsAllowed": bool(cfg["withdrawalsAllowed"]),
                                 "withdrawalNeedsStaffApproval": True,
                                 "contributionsFrom": "anyone" if cfg["allowThirdPartyContributions"] else "guardians"}})
    if ch["status"] in LIVE or ch["status"] == "transitioned":
        try:
            out["savings"] = await savings_summary(ch["savings_id"], with_txns=with_txns)
            if out["savings"] and with_txns:
                out["savings"]["transactions"] = out["savings"]["transactions"][:50]
            out["shares"] = await share_summary(ch["share_id"])
        except FineractError as exc:
            if exc.status != 422:
                raise
            out["savings"] = out["shares"] = None
    if staff:
        out.update({"createdBy": ch["created_by"], "verifiedBy": ch["verified_by"], "verifiedAt": ch["verified_at"],
                    "reason": ch["reason"], "officeId": ch["office_id"],
                    "requests": [_request_view(r) for r in _rows(
                        "SELECT * FROM children_requests WHERE child_client_id=? ORDER BY created_at DESC",
                        (ch["child_client_id"],))]})
    return out


def _request_view(r) -> dict:
    return {"id": r["id"], "childClientId": r["child_client_id"], "guardianClientId": r["guardian_client_id"],
            "kind": r["kind"], "amount": r["amount"], "toSavingsId": r["to_savings_id"], "status": r["status"],
            "reason": r["reason"], "result": json.loads(r["result"]) if r["result"] else None,
            "createdAt": r["created_at"], "decidedAt": r["decided_at"], "decidedBy": r["decided_by"]}


# ================================================================== registration

class ChildIn(BaseModel):
    firstName: str = Field(min_length=1, max_length=60)
    middleName: str | None = Field(default=None, max_length=60)
    lastName: str = Field(min_length=1, max_length=60)
    dateOfBirth: str = Field(max_length=10)
    relationship: str = Field(pattern="^(parent|guardian)$")
    documents: list[DocIn] = Field(default_factory=list, max_length=6)


async def _upload_child_doc(child_id: int, doc: DocIn, by: str):
    data = decode_doc(doc, DOC_KINDS)
    doc_id = await core_upload("clients", child_id, doc.kind.replace("_", " ").title(), f"child:{doc.kind}",
                               safe_file_name(doc.fileName), doc.contentType, data)
    _exec("""INSERT INTO children_documents (child_client_id, kind, file_name, content_type, size, fineract_doc_id,
             uploaded_by, uploaded_at) VALUES (?,?,?,?,?,?,?,?)""",
          (child_id, doc.kind, safe_file_name(doc.fileName), doc.contentType, len(data), doc_id, by, now()))


async def register_child(body: ChildIn, guardian: dict, by: str) -> dict:
    cfg = ch_cfg()
    await require_adult_member(guardian, "The parent or guardian")
    dob = parse_date(body.dateOfBirth, "dateOfBirth")
    today = date.fromisoformat(today_local())
    if dob >= today or age_years(dob, today) >= int(cfg["adultAgeYears"]):
        raise ApiError(422, "not_a_minor", "A child's account is for children under "
                       f"{cfg['adultAgeYears']}. Older members register themselves.")
    kinds = set()
    for d in body.documents:
        decode_doc(d, DOC_KINDS)
        kinds.add(d.kind)
    if not kinds.intersection(cfg["identityDocuments"]):
        raise ApiError(422, "identity_document_required",
                       "Attach the child's birth certificate (or national ID / passport).")
    if body.relationship == "guardian" and "guardianship_proof" not in kinds:
        raise ApiError(422, "guardianship_proof_required",
                       "Attach proof of legal guardianship (court order or letter of administration).")
    live = _row("""SELECT COUNT(*) AS n FROM children_guardians g JOIN children_children c
                   ON c.child_client_id=g.child_client_id WHERE g.guardian_client_id=? AND g.status!='ended'
                   AND c.status NOT IN ('rejected','transitioned')""", (guardian["id"],))["n"]
    if live >= int(cfg["maxChildrenPerGuardian"]):
        raise ApiError(422, "too_many_children", "You have reached the number of children's accounts allowed.")

    fin = fin_cfg()
    res = await core().post("/clients", {
        "officeId": int(guardian["officeId"]), "legalFormId": int(fin.get("legalFormPerson", 1)),
        "firstname": body.firstName.strip(), "lastname": body.lastName.strip(),
        **({"middlename": body.middleName.strip()} if body.middleName else {}),
        "dateOfBirth": dob.isoformat(), "active": False, "submittedOnDate": today.isoformat(), **DATE_FMT})
    child_id = int(res.get("clientId") or res["resourceId"])
    t = now()
    with store().conn() as c:
        c.execute("""INSERT INTO children_children (child_client_id, first_name, last_name, dob, status, office_id,
                     created_by, created_at, updated_at) VALUES (?,?,?,?, 'submitted', ?,?,?,?)""",
                  (child_id, body.firstName.strip(), body.lastName.strip(), dob.isoformat(), int(guardian["officeId"]),
                   by, t, t))
        c.execute("""INSERT INTO children_guardians (child_client_id, guardian_client_id, relationship, status, added_by,
                     started_at) VALUES (?,?,?, 'pending', ?, ?)""",
                  (child_id, guardian["id"], body.relationship, by, t))
    for d in body.documents:
        await _upload_child_doc(child_id, d, by)
    await _add_family_member(child_id, guardian["id"], body.relationship)
    await _mirror_link(child_id, guardian["id"], {"relationship": body.relationship, "link_status": "pending"})
    log.info("child %s registered by %s", child_id, by.split(":")[0])
    return child_row(child_id)


async def _add_family_member(child_id: int, guardian_id: int, relationship: str):
    ch = child_row(child_id)
    rel = ((fin_cfg().get("relationshipCodeValueIds") or {}).get(relationship))
    body = {"firstName": ch["first_name"], "lastName": ch["last_name"], "dateOfBirth": ch["dob"], **DATE_FMT,
            **({"relationshipId": int(rel)} if rel else {})}

    async def run():
        res = await core().post(f"/clients/{guardian_id}/familymembers", body)
        _exec("UPDATE children_guardians SET family_member_id=? WHERE child_client_id=? AND guardian_client_id=? "
              "AND status!='ended'", ((res or {}).get("resourceId"), child_id, guardian_id))
    await _mirror(child_id, "family member", run())


@router.post("/v1/children")
async def member_register(body: ChildIn, ctx: MemberContext = Depends(member_ctx)):
    guardian = await core().get(f"/clients/{ctx.client_id}")
    ch = await register_child(body, guardian, f"member:{ctx.client_id}")
    store().audit("member", "child_registered", ctx.client_id, {"child": ch["child_client_id"]}, ctx.ip)
    return await child_detail(ch, staff=False)


# ================================================================== member views

def _my_child(child_id: int, guardian_id: int, require_active: bool = False):
    ch = child_row(child_id)
    link = guardian_link(child_id, guardian_id)
    if not link or ch["status"] in ("rejected", "transitioned"):
        raise ApiError(404, "not_found", "Child not found.")
    if require_active and (link["status"] != "active" or ch["status"] not in LIVE):
        raise ApiError(423, "not_active", "This child's account is not active yet.")
    return ch, link


@router.get("/v1/children")
async def member_list(ctx: MemberContext = Depends(member_ctx)):
    out = []
    for ch in _rows("""SELECT c.* FROM children_children c JOIN children_guardians g ON g.child_client_id=c.child_client_id
                       WHERE g.guardian_client_id=? AND g.status!='ended' AND c.status NOT IN ('rejected','transitioned')
                       ORDER BY c.dob""", (ctx.client_id,)):
        item = {**_child_core(ch), "transition": _transition(ch)}
        if ch["status"] in LIVE:
            try:
                sav = await savings_summary(ch["savings_id"])
                shares = await share_summary(ch["share_id"])
            except FineractError as exc:
                if exc.status != 422:
                    raise
                sav = shares = None
            item["balance"] = sav["balance"] if sav else None
            item["shares"] = shares["shares"] if shares else None
        out.append(item)
    return {"children": out}


@router.get("/v1/children/{child_id}")
async def member_detail(child_id: int, ctx: MemberContext = Depends(member_ctx)):
    ch, link = _my_child(child_id, ctx.client_id)
    detail = await child_detail(ch, staff=False)
    cfg = ch_cfg()
    initials = (ch["first_name"][:1] + ch["last_name"][:1]).upper()
    # What the app needs to switch the profile to this child (no session change: the guardian stays signed in).
    detail["profile"] = {"type": "child", "clientId": ch["child_client_id"], "displayName": detail["displayName"],
                         "firstName": ch["first_name"], "initials": initials, "guardianRelationship": link["relationship"],
                         "actions": {"deposit": ch["status"] in LIVE and link["status"] == "active",
                                     "buyShares": bool(ch["share_id"]) and ch["status"] in LIVE and link["status"] == "active",
                                     "withdraw": bool(cfg["withdrawalsAllowed"]) and ch["status"] in LIVE
                                     and link["status"] == "active",
                                     "startHandover": ch["status"] == "transition_due" and not ch["handover_started_at"]},
                         "payment": {"savingsPurpose": "child_savings_deposit", "savingsTargetId": ch["savings_id"],
                                     "sharePurpose": "share_purchase", "shareTargetId": ch["share_id"]}}
    return detail


async def child_statement(child_id: int, start: str | None = None, end: str | None = None) -> dict:
    """Statement data for a child's savings (for the Statements module's PDF renderer too)."""
    ch = child_row(child_id)
    start, end = period(start, end)
    return {"child": {"clientId": ch["child_client_id"], "displayName": f"{ch['first_name']} {ch['last_name']}"},
            "from": start, "to": end, "generatedOn": today_local(),
            "accounts": [await account_statement(ch["savings_id"], start, end)] if ch["savings_id"] else [],
            "shares": await share_summary(ch["share_id"])}


@router.get("/v1/children/{child_id}/statement")
async def member_statement(child_id: int, from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                           ctx: MemberContext = Depends(member_ctx)):
    _my_child(child_id, ctx.client_id, require_active=True)
    return await child_statement(child_id, from_, to)


@router.post("/v1/children/{child_id}/documents")
async def member_add_document(child_id: int, doc: DocIn, ctx: MemberContext = Depends(member_ctx)):
    ch, _ = _my_child(child_id, ctx.client_id)
    await _upload_child_doc(child_id, doc, f"member:{ctx.client_id}")
    store().audit("member", "child_document_added", ctx.client_id, {"child": child_id, "kind": doc.kind}, ctx.ip)
    return {"documents": [_doc_view(d) for d in _docs(child_id)]}


class WithdrawalIn(BaseModel):
    amount: float
    toAccountId: int
    pin: str = Field(max_length=8)
    reason: str = Field(default="", max_length=200)
    idempotencyKey: str = Field(min_length=8, max_length=64)


@router.post("/v1/children/{child_id}/withdrawals")
async def member_withdrawal(child_id: int, body: WithdrawalIn, ctx: MemberContext = Depends(member_ctx)):
    st = store()
    ch, link = _my_child(child_id, ctx.client_id, require_active=True)
    if not ch_cfg()["withdrawalsAllowed"]:
        raise ApiError(403, "restricted", "Withdrawals from children's accounts are not allowed by the scheme rules.")
    key = f"childwd:{body.idempotencyKey}"
    if (prior := st.idempotent_response(ctx.client_id, key)) is not None:
        return prior
    if await suspended(ctx.client_id):
        raise ApiError(423, "suspended", "Your membership is suspended.")
    check_pin(ctx.member, body.pin, ctx.ip)
    if not (body.amount > 0) or body.amount != round(body.amount):
        raise ApiError(422, "bad_amount", "Enter an amount in whole shillings.")
    target = await core().get(f"/savingsaccounts/{int(body.toAccountId)}")
    if target.get("clientId") != ctx.client_id or not (target.get("status") or {}).get("active"):
        raise ApiError(422, "bad_account", "Choose one of your own active savings accounts to receive the money.")
    sav = await savings_summary(ch["savings_id"])
    if body.amount > sav["available"]:
        raise ApiError(422, "insufficient_funds", f"Not enough money. Available balance is UGX {sav['available']:,.0f}.")
    rid = "cwr_" + secrets.token_hex(8)
    _exec("""INSERT INTO children_requests (id, child_client_id, guardian_client_id, kind, amount, to_savings_id, status,
             reason, created_at) VALUES (?,?,?, 'withdrawal', ?,?, 'pending_staff', ?, ?)""",
          (rid, child_id, ctx.client_id, int(body.amount), int(body.toAccountId), body.reason[:200] or None, now()))
    st.audit("member", "child_withdrawal_requested", ctx.client_id,
             {"child": child_id, "request": rid, "amount": int(body.amount)}, ctx.ip)
    result = _request_view(_row("SELECT * FROM children_requests WHERE id=?", (rid,)))
    st.save_idempotent_response(ctx.client_id, key, result)
    return result


@router.post("/v1/children/{child_id}/handover")
async def member_handover(child_id: int, ctx: MemberContext = Depends(member_ctx)):
    ch, link = _my_child(child_id, ctx.client_id, require_active=True)
    return await _start_handover(ch, f"member:{ctx.client_id}", ctx.ip)


async def _start_handover(ch, by: str, ip: str) -> dict:
    if ch["status"] != "transition_due":
        raise ApiError(409, "not_due", "The handover can start once the child reaches adulthood.")
    if not ch["handover_started_at"]:
        _set_child(ch["child_client_id"], handover_started_at=now(), handover_started_by=by)
        store().audit("member" if by.startswith("member:") else by, "child_handover_started",
                      ch["child_client_id"], {"by": by}, ip)
    return {"status": "handover_started",
            "nextSteps": "The young adult visits the branch (or registers in the app) with their national ID and own phone "
                         "to complete adult KYC. Staff then complete the transition and issue mobile banking.",
            "transition": _transition(child_row(ch["child_client_id"]))}


# ================================================================== payments authoriser (WS-B contract)

def authorise_payment(client_id: int, purpose: str, target_id: int) -> bool | None:
    """May `client_id` pay into `target_id`? None = not a child's account (other rules apply)."""
    if purpose == "child_savings_deposit":
        ch = _row("SELECT * FROM children_children WHERE savings_id=?", (int(target_id),))
    elif purpose == "share_purchase":
        ch = _row("SELECT * FROM children_children WHERE share_id=?", (int(target_id),))
    else:
        return None
    if not ch:
        return None
    if ch["status"] not in LIVE:
        return False
    link = guardian_link(ch["child_client_id"], int(client_id))
    if link and link["status"] == "active":
        return True
    return bool(ch_cfg()["allowThirdPartyContributions"])


def _register_authoriser():
    try:
        from .payments import register_target_authoriser
    except ImportError:
        return False
    register_target_authoriser(authorise_payment)
    return True


_register_authoriser()


# ================================================================== staff (Desk)

@router.get("/v1/admin/children")
async def admin_list(status: str | None = None, q: str | None = Query(default=None, max_length=80),
                     transitionsWithinDays: int | None = Query(default=None, ge=0, le=3650),
                     guardianClientId: int | None = None, limit: int = Query(default=100, le=500),
                     offset: int = Query(default=0, ge=0), staff: str = Depends(staff_with("READ_CLIENT"))):
    sql, args = "SELECT * FROM children_children WHERE 1=1", []
    if status:
        sql += " AND status=?"
        args.append(status)
    if q:
        sql += " AND (first_name LIKE ? OR last_name LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    if guardianClientId:
        sql += " AND child_client_id IN (SELECT child_client_id FROM children_guardians WHERE guardian_client_id=?)"
        args.append(guardianClientId)
    out = []
    for ch in _rows(sql + " ORDER BY created_at DESC", args):
        tr = _transition(ch)
        if transitionsWithinDays is not None and (ch["status"] not in LIVE or tr["daysLeft"] > transitionsWithinDays):
            continue
        links = guardians(ch["child_client_id"])
        out.append({**_child_core(ch), "transition": tr, "flags": _flags(ch, _docs(ch["child_client_id"]), links),
                    "guardians": [{"clientId": g["guardian_client_id"], "relationship": g["relationship"],
                                   "status": g["status"]} for g in links]})
    return {"total": len(out), "children": out[offset:offset + limit]}


@router.get("/v1/admin/children/requests")
async def admin_requests(status: str = "pending_staff", staff: str = Depends(staff_with("READ_SAVINGSACCOUNT"))):
    return {"requests": [_request_view(r) for r in _rows(
        "SELECT * FROM children_requests WHERE status=? ORDER BY created_at", (status,))]}


@router.get("/v1/admin/children/{child_id}")
async def admin_detail(child_id: int, request: Request, staff: str = Depends(staff_with("READ_CLIENT"))):
    ch = child_row(child_id)
    store().audit(f"staff:{staff}", "child_viewed", child_id, None, client_ip(request))
    return await child_detail(ch, staff=True)


class StaffChildIn(ChildIn):
    guardianClientId: int


@router.post("/v1/admin/children")
async def admin_register(body: StaffChildIn, request: Request, staff: str = Depends(staff_with("CREATE_CLIENT"))):
    guardian = await core().get(f"/clients/{body.guardianClientId}")
    ch = await register_child(body, guardian, f"staff:{staff}")
    store().audit(f"staff:{staff}", "child_registered", ch["child_client_id"],
                  {"guardian": body.guardianClientId}, client_ip(request))
    return await child_detail(ch, staff=True)


@router.post("/v1/admin/children/{child_id}/documents")
async def admin_add_document(child_id: int, doc: DocIn, request: Request,
                             staff: str = Depends(staff_with("CREATE_DOCUMENT", "UPDATE_CLIENT"))):
    child_row(child_id)
    await _upload_child_doc(child_id, doc, f"staff:{staff}")
    store().audit(f"staff:{staff}", "child_document_added", child_id, {"kind": doc.kind}, client_ip(request))
    return {"documents": [_doc_view(d) for d in _docs(child_id)]}


class VerifyIn(BaseModel):
    shares: int | None = Field(default=None, ge=1, le=100000)


async def _block_debits(savings_id: int, block: bool):
    await core().post(f"/savingsaccounts/{int(savings_id)}?command={'blockDebit' if block else 'unblockDebit'}", {})


@router.post("/v1/admin/children/{child_id}/verify")
async def admin_verify(child_id: int, body: VerifyIn, request: Request, staff: str = Depends(staff_with("ACTIVATE_CLIENT"))):
    """Staff checked the documents and the guardianship: activate the child and open the accounts. Resumable."""
    ch = child_row(child_id)
    if ch["status"] != "submitted":
        raise ApiError(409, "not_submitted", "Only a child waiting for verification can be verified.")
    links = guardians(child_id)
    missing = [f for f in _flags(ch, _docs(child_id), links) if f.startswith("missing_")]
    if missing:
        raise ApiError(422, "incomplete", "Resolve before verifying: " + ", ".join(missing).replace("_", " ") + ".")
    for g in links:   # the guardian must still be an eligible member at verification time
        await require_adult_member(await core().get(f"/clients/{g['guardian_client_id']}"), "The parent or guardian")
    fin, cfg, today = fin_cfg(), ch_cfg(), today_local()
    product = fin.get("childSavingsProductId")
    if not product:
        raise ApiError(422, "not_configured", "The children's savings product is not set up (scheme fineract.childSavingsProductId).")
    client = await core().get(f"/clients/{child_id}")
    if not client_is_active(client):
        await core().post(f"/clients/{child_id}?command=activate", {"activationDate": today, **DATE_FMT})
    if not ch["savings_id"]:
        sid = await open_savings({"clientId": child_id}, product, today)
        _set_child(child_id, savings_id=sid)
        if not cfg["withdrawalsAllowed"]:
            await _block_debits(sid, True)
        ch = child_row(child_id)
    share_product = fin.get("shareProductIdChild") or fin.get("shareProductIdOrdinary")
    if cfg["openShareAccount"] and share_product and not ch["share_id"]:
        shares = body.shares or int((scheme.get().get("shares") or {}).get("minSharesForMembership") or 1)
        _set_child(child_id, share_id=await open_share(child_id, share_product, ch["savings_id"], shares, today))
    _exec("UPDATE children_guardians SET status='active' WHERE child_client_id=? AND status='pending'", (child_id,))
    _set_child(child_id, status="active", verified_at=now(), verified_by=staff, reason=None)
    for g in guardians(child_id):
        await _mirror_link(child_id, g["guardian_client_id"], {"link_status": "active", "verified_by": staff[:100],
                                                                "verified_on": today})
        notify("registration_approved", g["guardian_client_id"], f"child_verified:{child_id}:{g['guardian_client_id']}",
               {"reference": f"CHILD-{child_id}"})
    store().audit(f"staff:{staff}", "child_verified", child_id, None, client_ip(request))
    return await child_detail(child_row(child_id), staff=True)


class ReasonIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/v1/admin/children/{child_id}/reject")
async def admin_reject(child_id: int, body: ReasonIn, request: Request, staff: str = Depends(staff_with("ACTIVATE_CLIENT"))):
    ch = child_row(child_id)
    if ch["status"] != "submitted":
        raise ApiError(409, "not_submitted", "Only a child waiting for verification can be rejected.")
    _set_child(child_id, status="rejected", reason=body.reason)
    for g in guardians(child_id):
        _exec("UPDATE children_guardians SET status='ended', ended_at=?, end_reason=? WHERE id=?",
              (now(), "registration rejected", g["id"]))
        await _mirror_link(child_id, g["guardian_client_id"], {"link_status": "ended", "end_date": today_local(),
                                                                "end_reason": "registration rejected"})
        notify("registration_rejected", g["guardian_client_id"], f"child_rejected:{child_id}:{g['guardian_client_id']}",
               {"reference": f"CHILD-{child_id}"})
    store().audit(f"staff:{staff}", "child_rejected", child_id, {"reason": body.reason}, client_ip(request))
    return await child_detail(child_row(child_id), staff=True)


class GuardianIn(BaseModel):
    guardianClientId: int
    relationship: str = Field(pattern="^(parent|guardian)$")
    reason: str = Field(min_length=3, max_length=300)


@router.post("/v1/admin/children/{child_id}/guardians")
async def admin_add_guardian(child_id: int, body: GuardianIn, request: Request,
                             staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    """A second parent/guardian, linked by staff after checking documents (active at once if the child is)."""
    ch = child_row(child_id)
    if ch["status"] in ("rejected", "transitioned"):
        raise ApiError(409, "bad_status", "This child's record is closed.")
    if guardian_link(child_id, body.guardianClientId):
        raise ApiError(409, "already_linked", "This member is already linked to the child.")
    if body.relationship == "guardian" and "guardianship_proof" not in {d["kind"] for d in _docs(child_id)}:
        raise ApiError(422, "guardianship_proof_required", "Upload proof of guardianship first.")
    guardian = await require_adult_member(await core().get(f"/clients/{body.guardianClientId}"), "The parent or guardian")
    status = "active" if ch["status"] in LIVE else "pending"
    _exec("""INSERT INTO children_guardians (child_client_id, guardian_client_id, relationship, status, added_by,
             started_at) VALUES (?,?,?,?,?,?)""",
          (child_id, guardian["id"], body.relationship, status, f"staff:{staff}", now()))
    await _add_family_member(child_id, guardian["id"], body.relationship)
    await _mirror_link(child_id, guardian["id"], {"relationship": body.relationship, "link_status": status,
                                                  **({"verified_by": staff[:100], "verified_on": today_local()}
                                                     if status == "active" else {})})
    store().audit(f"staff:{staff}", "child_guardian_added", child_id,
                  {"guardian": guardian["id"], "reason": body.reason}, client_ip(request))
    return await child_detail(child_row(child_id), staff=True)


@router.post("/v1/admin/children/{child_id}/guardians/{guardian_id}/end")
async def admin_end_guardian(child_id: int, guardian_id: int, body: ReasonIn, request: Request,
                             staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    ch = child_row(child_id)
    link = guardian_link(child_id, guardian_id)
    if not link:
        raise ApiError(404, "not_found", "This member is not linked to the child.")
    others = [g for g in guardians(child_id) if g["id"] != link["id"] and g["status"] == "active"]
    if ch["status"] in LIVE and not others:
        raise ApiError(422, "last_guardian", "Link another parent or guardian first: a child's account needs one.")
    _exec("UPDATE children_guardians SET status='ended', ended_at=?, end_reason=? WHERE id=?",
          (now(), body.reason, link["id"]))
    await _mirror_link(child_id, guardian_id, {"link_status": "ended", "end_date": today_local(),
                                               "end_reason": body.reason[:200]})
    store().audit(f"staff:{staff}", "child_guardian_ended", child_id, {"guardian": guardian_id, "reason": body.reason},
                  client_ip(request))
    return await child_detail(child_row(child_id), staff=True)


@router.post("/v1/admin/children/{child_id}/transition/start")
async def admin_start_transition(child_id: int, request: Request, staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    return await _start_handover(child_row(child_id), f"staff:{staff}", client_ip(request))


class CompleteIn(BaseModel):
    kycConfirmed: bool
    note: str = Field(default="", max_length=300)


@router.post("/v1/admin/children/{child_id}/transition/complete")
async def admin_complete_transition(child_id: int, body: CompleteIn, request: Request,
                                    staff: str = Depends(staff_with("UPDATE_CLIENT"))):
    """The young adult completed KYC (national ID document on file, own phone recorded by staff): guardian
    links end (kept), the debit block is lifted, and the same Fineract client is now a full member."""
    ch = child_row(child_id)
    if ch["status"] != "transition_due":
        raise ApiError(409, "not_due", "This child has not reached adulthood yet.")
    if not body.kycConfirmed or not {"national_id", "passport"}.intersection(d["kind"] for d in _docs(child_id)):
        raise ApiError(422, "kyc_required", "Upload the young adult's national ID or passport and confirm KYC first.")
    if ch["savings_id"]:
        try:
            await _block_debits(ch["savings_id"], False)
        except FineractError as exc:   # not blocked (withdrawals allowed) is fine
            if exc.status != 422:
                raise
    for g in guardians(child_id):
        _exec("UPDATE children_guardians SET status='ended', ended_at=?, end_reason='reached adulthood' WHERE id=?",
              (now(), g["id"]))
        await _mirror_link(child_id, g["guardian_client_id"], {"link_status": "ended", "end_date": today_local(),
                                                                "end_reason": "reached adulthood"})
    _set_child(child_id, status="transitioned", transitioned_at=now())
    store().audit(f"staff:{staff}", "child_transitioned", child_id, {"note": body.note[:300]}, client_ip(request))
    return {**await child_detail(child_row(child_id), staff=True),
            "nextSteps": "Issue a mobile banking activation code from the member's page (Clients → member)."}


async def _execute_withdrawal(r) -> dict:
    ch = child_row(r["child_client_id"])
    detail = await core().get(f"/savingsaccounts/{ch['savings_id']}")
    blocked = bool((detail.get("subStatus") or {}).get("blockDebit"))
    child = await core().get(f"/clients/{ch['child_client_id']}")
    guardian = await core().get(f"/clients/{r['guardian_client_id']}")
    if blocked:
        await _block_debits(ch["savings_id"], False)
    try:
        res = await core().post("/accounttransfers", {
            "fromOfficeId": child["officeId"], "fromClientId": ch["child_client_id"], "fromAccountType": 2,
            "fromAccountId": ch["savings_id"], "toOfficeId": guardian["officeId"],
            "toClientId": r["guardian_client_id"], "toAccountType": 2, "toAccountId": r["to_savings_id"],
            "transferDate": today_local(), "transferAmount": r["amount"],
            "transferDescription": f"Child account withdrawal {r['id']}", **DATE_FMT})
    finally:
        if blocked:
            await _block_debits(ch["savings_id"], True)
    if awaiting_approval(res):
        return {"_status": "pending_core_approval", "commandId": (res or {}).get("commandId")}
    return {"reference": f"TRF-{res['resourceId']}"}


@router.post("/v1/admin/children/requests/{request_id}/{decision}")
async def admin_decide_request(request_id: str, decision: str, body: ReasonIn, request: Request,
                               staff: str = Depends(staff_with("CREATE_ACCOUNTTRANSFER"))):
    if decision not in ("approve", "reject"):
        raise ApiError(404, "not_found", "Unknown decision.")
    r = _row("SELECT * FROM children_requests WHERE id=?", (request_id,))
    if not r:
        raise ApiError(404, "not_found", "Request not found.")
    if decision == "reject":
        if not _exec("UPDATE children_requests SET status='rejected', reason=?, decided_by=?, decided_at=? "
                     "WHERE id=? AND status='pending_staff'", (body.reason, staff, now(), request_id)):
            raise ApiError(409, "not_pending", "This request has already been decided.")
    else:
        if not ch_cfg()["withdrawalsAllowed"]:
            raise ApiError(403, "restricted", "Withdrawals from children's accounts are not allowed by the scheme rules.")
        if not _exec("UPDATE children_requests SET status='executing', decided_by=?, decided_at=? "
                     "WHERE id=? AND status='pending_staff'", (staff, now(), request_id)):
            raise ApiError(409, "not_pending", "This request has already been decided.")
        try:
            result = await _execute_withdrawal(r)
        except (ApiError, FineractError) as exc:
            _exec("UPDATE children_requests SET status='failed', result=? WHERE id=?",
                  (json.dumps({"error": exc.message[:300]}), request_id))
        else:
            status = result.pop("_status", "executed")
            _exec("UPDATE children_requests SET status=?, result=? WHERE id=?", (status, json.dumps(result), request_id))
    store().audit(f"staff:{staff}", f"child_withdrawal_{decision}", r["child_client_id"],
                  {"request": request_id, "amount": r["amount"], "reason": body.reason}, client_ip(request))
    return _request_view(_row("SELECT * FROM children_requests WHERE id=?", (request_id,)))


@router.get("/v1/admin/children/{child_id}/statement")
async def admin_statement(child_id: int, request: Request, from_: str | None = Query(default=None, alias="from"),
                          to: str | None = None, staff: str = Depends(staff_with("READ_SAVINGSACCOUNT"))):
    child_row(child_id)
    store().audit(f"staff:{staff}", "child_statement_viewed", child_id, None, client_ip(request))
    return await child_statement(child_id, from_, to)


# ================================================================== jobs

async def age_check():
    """Daily, idempotent: notice to guardians before the 18th birthday; transition_due on it."""
    cfg = ch_cfg()
    today = date.fromisoformat(today_local())
    years, notice_days = int(cfg["adultAgeYears"]), int(cfg["noticeDaysBeforeAdult"])
    for ch in _rows("SELECT * FROM children_children WHERE status IN ('active','transition_due')"):
        child_id = ch["child_client_id"]
        due = adult_date(date.fromisoformat(ch["dob"]), years)
        days_left = (due - today).days
        if days_left <= notice_days and not ch["notice_sent_at"]:
            if _exec("UPDATE children_children SET notice_sent_at=? WHERE child_client_id=? AND notice_sent_at IS NULL",
                     (now(), child_id)):
                for g in guardians(child_id):
                    if g["status"] == "active":
                        notify("child_adult_notice", g["guardian_client_id"],
                               f"child_adult_notice:{child_id}:{g['guardian_client_id']}",
                               {"reference": f"CHILD-{child_id}", "memberName": ch["first_name"]})
                store().audit("system", "child_adult_notice_sent", child_id, {"adultOn": due.isoformat()})
        if days_left <= 0 and ch["status"] == "active":
            if _exec("UPDATE children_children SET status='transition_due', transition_due_at=?, updated_at=? "
                     "WHERE child_client_id=? AND status='active'", (now(), now(), child_id)):
                store().audit("system", "child_transition_due", child_id, {"adultOn": due.isoformat()})
                await _mirror(child_id, "transition flag", _flag_links(child_id))


async def _flag_links(child_id: int):
    for r in await dt_rows("m_guardian_link", child_id):
        if r.get("link_status") == "active":
            await dt_update("m_guardian_link", child_id, {"link_status": "transition_due"}, r.get("id"))


JOBS = [Job("children_age_check", 24 * 3600, age_check)]
