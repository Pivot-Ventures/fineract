"""Statements, receipts and exports (scope 3.3, 3.4, 3.6, 3.7 reporting, 4.1, 4.2).

PDFs (reportlab) carry the scheme brand, page numbers, the generation time, a document reference and a
verification hash. Every generated document is registered in `statements_documents` (reference, kind,
member, SHA-256 of the canonical statement data, who generated it), so staff can confirm that a printed
statement or receipt is genuine with GET /v1/admin/documents/{ref}.

Members only ever get their own accounts (ownership checked against Fineract) and their own posted
payment receipts. Staff equivalents live under /v1/admin/... and are audited.

Also: POST /v1/admin/exports/xlsx turns a Desk table into an Excel file.
"""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import re
import secrets
import sqlite3
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import scheme
from ..deps import (ApiError, MemberContext, client_ip, core, map_txn, member_ctx, now, owned_savings,
                    staff_identity, staff_with, store)
from ..fineract import FineractError

SCHEMA = """
CREATE TABLE IF NOT EXISTS statements_documents (
    ref           TEXT PRIMARY KEY,           -- printed on the document, e.g. ZCS-STM-20261208-7Q2K9D
    kind          TEXT NOT NULL,              -- savings_statement | share_statement | loan_statement | receipt | institution_statement
    client_id     INTEGER,
    subject       TEXT,                       -- account id / intent id / institution id
    sha256        TEXT NOT NULL,              -- of the canonical statement data
    generated_by  TEXT NOT NULL,              -- member:<id> | staff:<username>
    generated_at  INTEGER NOT NULL
);
"""

router = APIRouter()
TZ = ZoneInfo("Africa/Kampala")
READ = staff_with("READ_CLIENT", message="Your role cannot view member statements.")
MAX_RANGE_DAYS = 3 * 366

PURPOSES = {
    "joining_fee": "Joining fee", "annual_subscription": "Annual subscription", "share_purchase": "Share purchase",
    "savings_deposit": "Savings deposit", "child_savings_deposit": "Child savings deposit",
    "institution_savings_deposit": "Institution savings deposit",
}
CHANNELS = {"mtn": "MTN Mobile Money", "airtel": "Airtel Money", "card": "Card", "bank": "Bank transfer"}


# ---------------------------------------------------------------- helpers

def _dates(from_: str | None, to: str | None) -> tuple[date, date]:
    try:
        end = date.fromisoformat(to) if to else datetime.now(TZ).date()
        start = date.fromisoformat(from_) if from_ else date(end.year, 1, 1)
    except ValueError:
        raise ApiError(422, "bad_date", "Dates must be YYYY-MM-DD.")
    if start > end:
        raise ApiError(422, "bad_range", "The start date is after the end date.")
    if (end - start).days > MAX_RANGE_DAYS:
        raise ApiError(422, "range_too_long", "Choose a period of at most three years.")
    return start, end


def _d(arr) -> str | None:
    if isinstance(arr, list) and len(arr) >= 3:
        return f"{arr[0]:04d}-{arr[1]:02d}-{arr[2]:02d}"
    return str(arr)[:10] if arr else None


def _money(v) -> str:
    try:
        return f"{float(v):,.0f}"
    except (TypeError, ValueError):
        return ""


def mask(value: str | None) -> str:
    v = str(value or "")
    if "@" in v:
        user, _, dom = v.partition("@")
        return (user[:2] + "•••@" + dom) if user else v
    return (v[:4] + "•••" + v[-3:]) if len(v) > 7 else v


def _ref(kind: str) -> str:
    code = {"savings_statement": "STM", "share_statement": "SHR", "loan_statement": "LNS", "receipt": "RCT",
            "institution_statement": "INS"}[kind]
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    return f"ZCS-{code}-{datetime.now(TZ):%Y%m%d}-" + "".join(secrets.choice(alphabet) for _ in range(6))


def _register(kind: str, client_id, subject, data: dict, actor: str) -> tuple[str, str]:
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()
    ref = _ref(kind)
    with store().conn() as c:
        c.execute("INSERT INTO statements_documents (ref, kind, client_id, subject, sha256, generated_by, generated_at) "
                  "VALUES (?,?,?,?,?,?,?)", (ref, kind, client_id, str(subject), digest, actor, now()))
    return ref, digest


def _pdf_response(pdf: bytes, filename: str) -> Response:
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- PDF rendering

def render_pdf(title: str, ref: str, digest: str, header_rows: list[tuple[str, str]], summary_rows: list[tuple[str, str]],
               columns: list[str], rows: list[list[str]], note: str = "", col_widths: list[float] | None = None,
               numeric_cols: tuple[int, ...] = ()) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    brand = scheme.get()["brand"]
    generated = datetime.now(TZ).strftime("%d %b %Y %H:%M") + " EAT"
    styles = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10)
    cell = ParagraphStyle("cell", parent=styles["Normal"], fontSize=8, leading=10)

    class NumberedCanvas(rl_canvas.Canvas):
        """Two-pass canvas so every page can say "Page x of y"."""

        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total):
            w, h = A4
            self.setFillColor(colors.HexColor("#0F3D3E"))
            self.rect(0, h - 22 * mm, w, 22 * mm, stroke=0, fill=1)
            self.setFillColor(colors.white)
            self.setFont("Helvetica-Bold", 14)
            self.drawString(15 * mm, h - 13 * mm, brand.get("name", "Zera Covenant Scheme"))
            self.setFont("Helvetica", 9)
            self.drawRightString(w - 15 * mm, h - 13 * mm, title)
            self.setFillColor(colors.HexColor("#555555"))
            self.setFont("Helvetica", 7)
            self.drawString(15 * mm, 12 * mm, f"Document {ref}   Generated {generated}")
            self.drawString(15 * mm, 8 * mm, f"Verification hash {digest[:32]}  (staff: Desk / GET /v1/admin/documents/{ref})")
            self.drawRightString(w - 15 * mm, 12 * mm, f"Page {self._pageNumber} of {total}")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=30 * mm,
                            bottomMargin=20 * mm, title=f"{title} {ref}", author=brand.get("name", ""),
                            subject=title, creator=brand.get("name", ""))
    story = [Paragraph(escape(title), styles["Heading2"])]
    if header_rows:
        t = Table([[Paragraph(f"<b>{escape(k)}</b>", small), Paragraph(escape(str(v)), small)] for k, v in header_rows],
                  colWidths=[45 * mm, 130 * mm])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        story += [t, Spacer(1, 4 * mm)]
    if summary_rows:
        t = Table([[k for k, _ in summary_rows], [v for _, v in summary_rows]])
        t.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica", 7), ("FONT", (0, 1), (-1, 1), "Helvetica-Bold", 10),
                               ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#555555")),
                               ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CCCCCC")),
                               ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F4F7F6"))]))
        story += [t, Spacer(1, 5 * mm)]
    data = [[Paragraph(f"<b>{escape(c)}</b>", cell) for c in columns]]
    data += [[Paragraph(escape(str(v)), cell) for v in r] for r in rows] or [[Paragraph("No transactions in this period.", cell)] + [""] * (len(columns) - 1)]
    t = Table(data, colWidths=col_widths, repeatRows=1)
    style = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E6EEEC")),
             ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#DDDDDD")),
             ("VALIGN", (0, 0), (-1, -1), "TOP")]
    for i in numeric_cols:
        style.append(("ALIGN", (i, 1), (i, -1), "RIGHT"))
    t.setStyle(TableStyle(style))
    story.append(t)
    if note:
        story += [Spacer(1, 5 * mm), Paragraph(escape(note), small)]
    doc.build(story, canvasmaker=NumberedCanvas)
    return buf.getvalue()


# ---------------------------------------------------------------- statement builders

async def _client(client_id: int) -> dict:
    return await core().get(f"/clients/{int(client_id)}")


def _member_rows(client: dict) -> list[tuple[str, str]]:
    return [("Member", client.get("displayName") or ""), ("Member number", client.get("accountNo") or "")]


async def savings_statement(client_id: int, savings_id: int, start: date, end: date, actor: str) -> tuple[bytes, str]:
    detail = await owned_savings(client_id, savings_id, with_txns=True)
    client = await _client(client_id)
    acct_no = detail.get("accountNo") or ""
    txns = [map_txn(t, acct_no) for t in detail.get("transactions") or [] if not t.get("reversed")]
    txns.sort(key=lambda t: (t["date"] or "", t["id"] or 0))
    before = [t for t in txns if (t["date"] or "") < start.isoformat()]
    inside = [t for t in txns if start.isoformat() <= (t["date"] or "") <= end.isoformat()]
    opening = float(before[-1]["runningBalance"] or 0) if before and before[-1]["runningBalance"] is not None else 0.0
    credits = sum(t["amount"] for t in inside if t["credit"])
    debits = sum(t["amount"] for t in inside if not t["credit"])
    closing = float(inside[-1]["runningBalance"]) if inside and inside[-1]["runningBalance"] is not None else opening + credits - debits
    data = {"kind": "savings", "clientId": client_id, "account": acct_no, "from": start.isoformat(), "to": end.isoformat(),
            "opening": opening, "closing": closing,
            "txns": [[t["id"], t["date"], t["type"], t["credit"], t["amount"], t["runningBalance"]] for t in inside]}
    ref, digest = _register("savings_statement", client_id, savings_id, data, actor)
    ccy = (detail.get("currency") or {}).get("code", "UGX")
    pdf = render_pdf(
        "Savings account statement", ref, digest,
        _member_rows(client) + [("Account", f"{acct_no} · {detail.get('savingsProductName') or 'Savings'}"),
                                ("Period", f"{start:%d %b %Y} to {end:%d %b %Y}"), ("Currency", ccy)],
        [("Opening balance", _money(opening)), ("Money in", _money(credits)), ("Money out", _money(debits)),
         ("Closing balance", _money(closing))],
        ["Date", "Description", "Money in", "Money out", "Balance"],
        [[t["date"], (t["type"] + (f" — {t['note']}" if t["note"] else ""))[:90],
          _money(t["amount"]) if t["credit"] else "", "" if t["credit"] else _money(t["amount"]),
          _money(t["runningBalance"])] for t in inside],
        note="Savings, share capital, joining fees and subscriptions are held separately; this statement covers "
             "this savings account only.", numeric_cols=(2, 3, 4))
    return pdf, f"savings-{acct_no}-{start:%Y%m%d}-{end:%Y%m%d}.pdf"


async def share_statement(client_id: int, share_id: int, start: date, end: date, actor: str) -> tuple[bytes, str]:
    try:
        acct = await core().get(f"/accounts/share/{int(share_id)}")
    except FineractError as exc:
        if exc.status == 422:
            raise ApiError(404, "not_found", "Account not found.")
        raise
    if acct.get("clientId") != client_id:
        raise ApiError(404, "not_found", "Account not found.")
    client = await _client(client_id)
    acct_no = acct.get("accountNo") or ""
    rows = []
    for p in acct.get("purchasedShares") or []:
        d = _d(p.get("purchasedDate"))
        if not d or not (start.isoformat() <= d <= end.isoformat()):
            continue
        rows.append({"id": p.get("id"), "date": d, "type": (p.get("type") or {}).get("value", "Purchase"),
                     "status": (p.get("status") or {}).get("value", ""), "shares": p.get("numberOfShares"),
                     "price": p.get("purchasedPrice"), "amount": p.get("amount"), "charges": p.get("chargeAmount")})
    rows.sort(key=lambda r: (r["date"], r["id"] or 0))
    summary = acct.get("summary") or {}
    approved = summary.get("totalApprovedShares", acct.get("totalApprovedShares"))
    pending = summary.get("totalPendingForApprovalShares", 0)
    unit = scheme.get()["shares"]["unitPrice"]
    data = {"kind": "share", "clientId": client_id, "account": acct_no, "from": start.isoformat(), "to": end.isoformat(),
            "approved": approved, "pending": pending, "rows": rows}
    ref, digest = _register("share_statement", client_id, share_id, data, actor)
    pdf = render_pdf(
        "Share capital statement", ref, digest,
        _member_rows(client) + [("Share account", f"{acct_no} · {acct.get('productName') or 'Shares'}"),
                                ("Period", f"{start:%d %b %Y} to {end:%d %b %Y}"),
                                ("Status", (acct.get("status") or {}).get("value", ""))],
        [("Shares held (approved)", str(approved or 0)), ("Pending approval", str(pending or 0)),
         ("Value at current price", _money((approved or 0) * unit))],
        ["Date", "Transaction", "Status", "Shares", "Unit price", "Amount"],
        [[r["date"], r["type"], r["status"], str(r["shares"] or ""), _money(r["price"]), _money(r["amount"])] for r in rows],
        note="Share capital is separate from savings and cannot be withdrawn as savings.", numeric_cols=(3, 4, 5))
    return pdf, f"shares-{acct_no}-{start:%Y%m%d}-{end:%Y%m%d}.pdf"


async def loan_statement(client_id: int, loan_id: int, start: date, end: date, actor: str) -> tuple[bytes, str]:
    try:
        loan = await core().get(f"/loans/{int(loan_id)}", associations="repaymentSchedule,transactions")
    except FineractError as exc:
        if exc.status == 422:
            raise ApiError(404, "not_found", "Loan not found.")
        raise
    if loan.get("clientId") != client_id:
        raise ApiError(404, "not_found", "Loan not found.")
    client = await _client(client_id)
    acct_no = loan.get("accountNo") or ""
    rows = []
    for t in loan.get("transactions") or []:
        d = _d(t.get("date"))
        if t.get("manuallyReversed") or not d or not (start.isoformat() <= d <= end.isoformat()):
            continue
        rows.append({"id": t.get("id"), "date": d, "type": (t.get("type") or {}).get("value", "Transaction"),
                     "amount": t.get("amount"), "principal": t.get("principalPortion"),
                     "interest": t.get("interestPortion"), "outstanding": t.get("outstandingLoanBalance")})
    rows.sort(key=lambda r: (r["date"], r["id"] or 0))
    summary = loan.get("summary") or {}
    data = {"kind": "loan", "clientId": client_id, "account": acct_no, "from": start.isoformat(), "to": end.isoformat(),
            "rows": rows, "outstanding": summary.get("totalOutstanding")}
    ref, digest = _register("loan_statement", client_id, loan_id, data, actor)
    pdf = render_pdf(
        "Loan statement", ref, digest,
        _member_rows(client) + [("Loan", f"{acct_no} · {loan.get('loanProductName') or 'Loan'}"),
                                ("Period", f"{start:%d %b %Y} to {end:%d %b %Y}"),
                                ("Status", (loan.get("status") or {}).get("value", ""))],
        [("Principal", _money(loan.get("principal"))), ("Outstanding", _money(summary.get("totalOutstanding"))),
         ("Overdue", _money(summary.get("totalOverdue")))],
        ["Date", "Transaction", "Amount", "Principal", "Interest", "Outstanding"],
        [[r["date"], r["type"], _money(r["amount"]), _money(r["principal"]), _money(r["interest"]), _money(r["outstanding"])]
         for r in rows], numeric_cols=(2, 3, 4, 5))
    return pdf, f"loan-{acct_no}-{start:%Y%m%d}-{end:%Y%m%d}.pdf"


BUILDERS = {"savings": savings_statement, "share": share_statement, "loan": loan_statement}


def posted_intent(intent_id: str):
    """A payments_intents row (owned by the payments module), or None if it doesn't exist (yet)."""
    try:
        with store().conn() as c:
            return c.execute("SELECT * FROM payments_intents WHERE id=?", (intent_id,)).fetchone()
    except sqlite3.OperationalError:  # payments module not deployed
        return None


async def receipt_pdf(row, actor: str) -> tuple[bytes, str]:
    if not row or row["status"] != "posted":
        raise ApiError(404, "not_found", "There is no receipt for this payment. Receipts exist only once the payment is posted.")
    keys = row.keys()
    val = lambda k: row[k] if k in keys else None  # noqa: E731 - tolerate an older payments schema
    client = await _client(row["client_id"])
    posted = val("posted_at") or val("updated_at")
    when = datetime.fromtimestamp(posted, TZ).strftime("%d %b %Y %H:%M") if posted else ""
    receipt_no = val("receipt_no") or row["id"]
    data = {"kind": "receipt", "intent": row["id"], "receiptNo": receipt_no, "clientId": row["client_id"],
            "amount": row["amount"], "currency": val("currency"), "purpose": val("purpose"), "reference": val("reference"),
            "providerRef": val("provider_ref"), "fineractTxnId": val("fineract_txn_id"), "postedAt": posted}
    ref, digest = _register("receipt", row["client_id"], row["id"], data, actor)
    pdf = render_pdf(
        f"Payment receipt {receipt_no}", ref, digest,
        _member_rows(client) + [("Receipt number", receipt_no), ("Date", when),
                                ("Payment reference", val("reference") or ""),
                                ("Paid for", PURPOSES.get(val("purpose"), val("purpose") or "")),
                                ("Channel", CHANNELS.get(val("channel"), val("channel") or "")),
                                ("Paid from", mask(val("payer_ref"))),
                                ("Provider transaction", val("provider_ref") or ""),
                                ("Core banking transaction", str(val("fineract_txn_id") or ""))],
        [("Amount", f"{val('currency') or 'UGX'} {_money(row['amount'])}"), ("Status", "Received and posted")],
        ["Item", "Amount"], [[PURPOSES.get(val("purpose"), val("purpose") or "Payment"), _money(row["amount"])]],
        note="This receipt confirms that the payment was verified with the payment provider and posted to your "
             "account in the Scheme's books.", numeric_cols=(1,))
    return pdf, f"receipt-{receipt_no}.pdf"


async def institution_pdf(institution_id: int, start: date, end: date, actor: str) -> tuple[bytes, str]:
    """Render app.routers.institutions.institution_statement(id, from, to):
    {institution{id, name, clientId, ...}, from, to, accounts[{accountNo, product, currency, openingBalance,
    closingBalance, credits, debits, transactions[{date, type, note, credit, amount, runningBalance}]}],
    signatories[names], shares{...}|None}."""
    try:
        from . import institutions  # type: ignore
        fn = institutions.institution_statement
    except (ImportError, AttributeError):
        raise ApiError(404, "not_available", "Institution statements are not available yet.")
    data = fn(institution_id, start.isoformat(), end.isoformat())
    if inspect.isawaitable(data):
        data = await data
    if not data:
        raise ApiError(404, "not_found", "Institution not found.")
    inst = data.get("institution") or {}
    accounts = data.get("accounts") or []
    if not accounts:
        raise ApiError(404, "no_account", "This institution has no savings account yet.")
    acct = accounts[0]
    txns = acct.get("transactions") or []
    opening, closing = acct.get("openingBalance"), acct.get("closingBalance")
    ref, digest = _register("institution_statement", inst.get("clientId"), institution_id,
                            {"institution": institution_id, "account": acct.get("accountNo"), "from": start.isoformat(),
                             "to": end.isoformat(), "opening": opening, "closing": closing,
                             "txns": [[t.get("id"), t.get("date"), t.get("type"), t.get("credit"), t.get("amount"),
                                       t.get("runningBalance")] for t in txns]}, actor)
    rows = []
    for t in txns:
        amt = _money(t.get("amount"))
        desc = str(t.get("type") or "") + (f" — {t['note']}" if t.get("note") else "")
        rows.append([_d(t.get("date")) or "", desc[:90], amt if t.get("credit") else "",
                     "" if t.get("credit") else amt, _money(t.get("runningBalance"))])
    shares = data.get("shares") or {}
    header = [("Institution", inst.get("name") or ""),
              ("Account", f"{acct.get('accountNo') or ''} · {acct.get('product') or 'Savings'}"),
              ("Period", f"{start:%d %b %Y} to {end:%d %b %Y}"), ("Currency", acct.get("currency") or "UGX"),
              ("Signatories", ", ".join(data.get("signatories") or []) or "—")]
    if shares:
        header.append(("Shares held", f"{shares.get('shares') or 0} ({shares.get('accountNo') or ''})"))
    pdf = render_pdf(
        "Institution account statement", ref, digest, header,
        [("Opening balance", _money(opening)), ("Money in", _money(acct.get("credits"))),
         ("Money out", _money(acct.get("debits"))), ("Closing balance", _money(closing))],
        ["Date", "Description", "Money in", "Money out", "Balance"], rows, numeric_cols=(2, 3, 4),
        note="Withdrawals and transfers from this account need the approval of the institution's signatories "
             "under its mandate.")
    return pdf, f"institution-{institution_id}-{start:%Y%m%d}-{end:%Y%m%d}.pdf"


# ---------------------------------------------------------------- member routes

@router.get("/v1/statements.pdf")
async def member_statement(accountType: str, accountId: int, from_: str | None = Query(None, alias="from"),
                           to: str | None = None, childId: int | None = None,
                           ctx: MemberContext = Depends(member_ctx)):
    """The member's own account, or (with childId) an account of a child the member is an active guardian of."""
    if accountType not in BUILDERS:
        raise ApiError(422, "bad_account_type", "accountType must be savings, share or loan.")
    owner = ctx.client_id
    if childId is not None:
        if accountType == "loan":
            raise ApiError(422, "bad_account_type", "Children's statements cover savings and shares.")
        try:
            from . import children  # type: ignore
            my_child = children._my_child
        except (ImportError, AttributeError):
            raise ApiError(404, "not_found", "Account not found.")
        my_child(childId, ctx.client_id, require_active=True)
        owner = int(childId)
    start, end = _dates(from_, to)
    pdf, name = await BUILDERS[accountType](owner, accountId, start, end, f"member:{ctx.client_id}")
    store().audit("member", f"statement_{accountType}", ctx.client_id,
                  {"account": accountId, **({"child": owner} if childId is not None else {})}, ctx.ip)
    return _pdf_response(pdf, name)


@router.get("/v1/receipts/{intent_id}.pdf")
async def member_receipt(intent_id: str, ctx: MemberContext = Depends(member_ctx)):
    row = posted_intent(intent_id)
    if not row or row["client_id"] != ctx.client_id:
        raise ApiError(404, "not_found", "There is no receipt for this payment.")
    pdf, name = await receipt_pdf(row, f"member:{ctx.client_id}")
    return _pdf_response(pdf, name)


@router.get("/v1/statements/institution/{institution_id}.pdf")
async def member_institution_statement(institution_id: int, from_: str | None = Query(None, alias="from"),
                                       to: str | None = None, ctx: MemberContext = Depends(member_ctx)):
    """Signatories of an institution may download its statement (needs institutions.is_signatory_of)."""
    try:
        from . import institutions  # type: ignore
        check = institutions.is_signatory_of
    except (ImportError, AttributeError):
        raise ApiError(404, "not_found", "Not found.")
    ok = check(institution_id, ctx.client_id)
    if inspect.isawaitable(ok):
        ok = await ok
    if not ok:
        raise ApiError(404, "not_found", "Not found.")
    start, end = _dates(from_, to)
    pdf, name = await institution_pdf(institution_id, start, end, f"member:{ctx.client_id}")
    store().audit("member", "statement_institution", ctx.client_id, {"institution": institution_id}, ctx.ip)
    return _pdf_response(pdf, name)


# ---------------------------------------------------------------- staff routes

@router.get("/v1/admin/statements.pdf")
async def admin_statement(request: Request, clientId: int, accountType: str, accountId: int,
                          from_: str | None = Query(None, alias="from"), to: str | None = None,
                          staff: str = Depends(READ)):
    if accountType not in BUILDERS:
        raise ApiError(422, "bad_account_type", "accountType must be savings, share or loan.")
    start, end = _dates(from_, to)
    pdf, name = await BUILDERS[accountType](clientId, accountId, start, end, f"staff:{staff}")
    store().audit(f"staff:{staff}", f"statement_{accountType}", clientId, {"account": accountId}, client_ip(request))
    return _pdf_response(pdf, name)


@router.get("/v1/admin/receipts/{intent_id}.pdf")
async def admin_receipt(intent_id: str, request: Request, staff: str = Depends(READ)):
    row = posted_intent(intent_id)
    pdf, name = await receipt_pdf(row, f"staff:{staff}")
    store().audit(f"staff:{staff}", "receipt_printed", row["client_id"], {"intent": intent_id}, client_ip(request))
    return _pdf_response(pdf, name)


@router.get("/v1/admin/statements/institution/{institution_id}.pdf")
async def admin_institution_statement(institution_id: int, request: Request,
                                      from_: str | None = Query(None, alias="from"), to: str | None = None,
                                      staff: str = Depends(READ)):
    start, end = _dates(from_, to)
    pdf, name = await institution_pdf(institution_id, start, end, f"staff:{staff}")
    store().audit(f"staff:{staff}", "statement_institution", None, {"institution": institution_id}, client_ip(request))
    return _pdf_response(pdf, name)


@router.get("/v1/admin/documents/{ref}")
async def admin_document(ref: str, request: Request, staff: str = Depends(READ)):
    with store().conn() as c:
        row = c.execute("SELECT * FROM statements_documents WHERE ref=?", (ref.strip().upper(),)).fetchone()
    if not row:
        raise ApiError(404, "not_found", "No document with this reference was issued by the platform.")
    store().audit(f"staff:{staff}", "document_verified", row["client_id"], {"ref": row["ref"]}, client_ip(request))
    return {"ref": row["ref"], "kind": row["kind"], "clientId": row["client_id"], "subject": row["subject"],
            "sha256": row["sha256"], "generatedBy": row["generated_by"].split(":")[0],
            "generatedAt": datetime.fromtimestamp(row["generated_at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


# ---------------------------------------------------------------- Excel export for Desk tables

MAX_ROWS, MAX_COLS, MAX_BYTES = 20000, 60, 8 * 1024 * 1024


class XlsxBody(BaseModel):
    title: str = Field(default="Export", max_length=120)
    columns: list[str] = Field(max_length=MAX_COLS)
    rows: list[list[str | int | float | bool | None]] = Field(max_length=MAX_ROWS)


async def any_staff(x_staff_authorization: str = Header(default="")) -> str:
    username, _ = await staff_identity(x_staff_authorization)
    return username


def build_xlsx(title: str, columns: list[str], rows: list[list]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(re.sub(r"[\[\]:*?/\\]", " ", title)[:31] or "Export")

    def cell(value, bold=False):
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32000]
        c = WriteOnlyCell(ws, value=value)
        if isinstance(value, str):
            c.data_type = "s"  # never a formula, whatever the text starts with
        if bold:
            c.font = Font(bold=True)
        return c

    ws.append([cell(c, bold=True) for c in columns])
    for r in rows:
        ws.append([cell(v) for v in r[:len(columns)]])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@router.post("/v1/admin/exports/xlsx")
async def export_xlsx(request: Request, staff: str = Depends(any_staff)):
    if int(request.headers.get("content-length") or 0) > MAX_BYTES:
        raise ApiError(413, "too_large", "That export is too large. Narrow the filter and try again.")
    raw = await request.body()
    if len(raw) > MAX_BYTES:
        raise ApiError(413, "too_large", "That export is too large. Narrow the filter and try again.")
    try:
        body = XlsxBody.model_validate_json(raw)
    except ValueError:
        raise ApiError(422, "bad_export", f"Send {{title, columns, rows}} with at most {MAX_ROWS} rows and {MAX_COLS} columns.")
    data = build_xlsx(body.title, body.columns, body.rows)
    slug = re.sub(r"[^a-z0-9]+", "-", body.title.lower()).strip("-")[:60] or "export"
    store().audit(f"staff:{staff}", "export_xlsx", None, {"title": body.title[:80], "rows": len(body.rows)},
                  client_ip(request))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{slug}-{datetime.now(TZ):%Y%m%d}.xlsx"'})
