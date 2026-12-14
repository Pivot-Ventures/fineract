# app.main must be imported before any app.routers module (see tests/_wsg_fakes.py)
from tests._wsg_fakes import STAFF, enrol, wsg  # noqa: F401
import io
import sys
import types

from openpyxl import load_workbook
from pypdf import PdfReader

from app.deps import store

PAYMENTS_DDL = """
CREATE TABLE IF NOT EXISTS payments_intents (
  id TEXT PRIMARY KEY, client_id INTEGER, purpose TEXT, target_type TEXT, target_id INTEGER, amount INTEGER,
  currency TEXT, channel TEXT, payer_ref TEXT, provider TEXT, provider_ref TEXT UNIQUE, reference TEXT UNIQUE,
  status TEXT, fineract_txn_id INTEGER UNIQUE, receipt_no TEXT, idempotency_key TEXT,
  created_at INTEGER, updated_at INTEGER, posted_at INTEGER);
"""


def pdf_text(resp) -> str:
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/pdf" and resp.content.startswith(b"%PDF-")
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(resp.content)).pages)


def add_intents():
    with store().conn() as c:
        c.executescript(PAYMENTS_DDL)
        rows = [
            ("pi_posted", 1, "share_purchase", "posted", "RCP-2026-000017", "ZCS-7Q2K9D", "+256772441203"),
            ("pi_pending", 1, "savings_deposit", "succeeded", None, "ZCS-AAAAAA", "+256772441203"),
            ("pi_failed", 1, "savings_deposit", "failed", None, "ZCS-BBBBBB", "+256772441203"),
            ("pi_other", 2, "joining_fee", "posted", "RCP-2026-000018", "ZCS-CCCCCC", "+256700111222"),
        ]
        for i, (pid, cid, purpose, status, rcp, ref, payer) in enumerate(rows):
            c.execute("INSERT INTO payments_intents (id, client_id, purpose, target_type, target_id, amount, currency, "
                      "channel, payer_ref, provider, provider_ref, reference, status, fineract_txn_id, receipt_no, "
                      "idempotency_key, expires_at, created_at, updated_at, posted_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (pid, cid, purpose, "share", 11, 50000, "UGX", "mtn", payer, "mtn", f"MP{i}", ref, status,
                       900 + i if status == "posted" else None, rcp, f"k-{pid}", 1765003600, 1765000000, 1765000000,
                       1765000500 if status == "posted" else None))


def test_savings_statement_own_account_only(wsg):
    c, _, _ = wsg
    h = enrol(c)
    r = c.get("/v1/statements.pdf?accountType=savings&accountId=1&from=2026-07-01&to=2026-12-31", headers=h)
    text = pdf_text(r)
    assert "Zera Covenant Scheme" in text and "Savings account statement" in text
    assert "Grace Nakato" in text and "000000001" in text
    assert "Page 1 of 1" in text and "ZCS-STM-" in text and "Verification hash" in text
    assert "Opening deposit" not in text          # June transaction is before the period
    assert "20,000" in text and "5,000" in text
    assert "James" not in text
    # another member's account: 404, no PDF
    assert c.get("/v1/statements.pdf?accountType=savings&accountId=2", headers=h).status_code == 404
    assert c.get("/v1/statements.pdf?accountType=savings&accountId=1&from=2026-12-01&to=2026-01-01",
                 headers=h).json()["code"] == "bad_range"
    assert c.get("/v1/statements.pdf?accountType=cheque&accountId=1", headers=h).status_code == 422
    assert c.get("/v1/statements.pdf?accountType=savings&accountId=1").status_code == 401


def test_document_register_and_verification(wsg):
    c, _, _ = wsg
    h = enrol(c)
    text = pdf_text(c.get("/v1/statements.pdf?accountType=savings&accountId=1&from=2026-01-01&to=2026-12-31", headers=h))
    ref = next(w for w in text.split() if w.startswith("ZCS-STM-"))
    r = c.get(f"/v1/admin/documents/{ref}", headers=STAFF["officer"])
    assert r.status_code == 200 and r.json()["kind"] == "savings_statement" and r.json()["clientId"] == 1
    assert r.json()["sha256"][:32] in text.replace("\n", " ")
    assert c.get("/v1/admin/documents/ZCS-STM-20260101-XXXXXX", headers=STAFF["officer"]).status_code == 404
    assert c.get(f"/v1/admin/documents/{ref}", headers=STAFF["auditor"]).status_code == 403


def test_share_statement_and_ownership(wsg):
    c, _, _ = wsg
    h = enrol(c)
    text = pdf_text(c.get("/v1/statements.pdf?accountType=share&accountId=11&from=2026-01-01&to=2026-12-31", headers=h))
    assert "Share capital statement" in text and "000000011" in text
    assert "Pending" in text and "150,000" in text          # 3 approved shares x 50,000
    assert c.get("/v1/statements.pdf?accountType=share&accountId=12", headers=h).status_code == 404
    assert c.get("/v1/statements.pdf?accountType=share&accountId=99", headers=h).status_code == 404


def test_loan_statement(wsg):
    c, _, _ = wsg
    h = enrol(c)
    text = pdf_text(c.get("/v1/statements.pdf?accountType=loan&accountId=7&from=2026-01-01&to=2026-12-31", headers=h))
    assert "Loan statement" in text and "Repayment" in text and "Disbursement" in text
    h2 = enrol(c, client_id=2, member_no="000000002", device="f" * 43)
    assert c.get("/v1/statements.pdf?accountType=loan&accountId=7", headers=h2).status_code == 404


def test_receipts_only_for_own_posted_intents(wsg):
    c, _, _ = wsg
    h = enrol(c)
    assert c.get("/v1/receipts/pi_posted.pdf", headers=h).status_code == 404     # no payments table yet: tolerated
    add_intents()
    text = pdf_text(c.get("/v1/receipts/pi_posted.pdf", headers=h))
    assert "RCP-2026-000017" in text and "ZCS-7Q2K9D" in text and "Share purchase" in text and "50,000" in text
    assert "772441" not in text and "+256" in text and "203" in text            # payer masked
    assert "ZCS-RCT-" in text
    for other in ("pi_pending", "pi_failed", "pi_other", "pi_missing"):
        assert c.get(f"/v1/receipts/{other}.pdf", headers=h).status_code == 404, other
    # staff can print any posted receipt, still not an unposted one
    assert c.get("/v1/admin/receipts/pi_other.pdf", headers=STAFF["officer"]).status_code == 200
    assert c.get("/v1/admin/receipts/pi_pending.pdf", headers=STAFF["officer"]).status_code == 404
    assert c.get("/v1/admin/receipts/pi_other.pdf", headers=STAFF["teller"]).status_code == 403


def test_staff_statement_is_audited(wsg):
    c, _, _ = wsg
    r = c.get("/v1/admin/statements.pdf?clientId=2&accountType=savings&accountId=2", headers=STAFF["officer"])
    assert "James Okello" in pdf_text(r)
    assert c.get("/v1/admin/statements.pdf?clientId=1&accountType=savings&accountId=2",
                 headers=STAFF["officer"]).status_code == 404   # account must belong to that client
    with store().conn() as conn:
        row = conn.execute("SELECT * FROM audit WHERE action='statement_savings' ORDER BY id DESC").fetchone()
    assert row["actor"] == "staff:officer" and row["client_id"] == 2


def test_institution_statement_contract(wsg, monkeypatch):
    c, _, _ = wsg
    h = enrol(c)
    assert c.get("/v1/admin/statements/institution/5.pdf", headers=STAFF["officer"]).status_code == 404
    fake = types.ModuleType("app.routers.institutions")

    async def institution_statement(inst_id, start, end):
        return {"institution": {"id": 5, "name": "Kampala Youth Fellowship", "clientId": 40},
                "signatories": ["Grace Nakato", "Peter Ssali"], "shares": None,
                "accounts": [{"accountNo": "INS-0005", "product": "Institution savings", "currency": "UGX",
                              "openingBalance": 100000, "closingBalance": 160000, "credits": 60000, "debits": 0,
                              "transactions": [{"id": 1, "date": "2026-11-02", "type": "Deposit",
                                                "note": "Group deposit", "credit": True, "amount": 60000,
                                                "runningBalance": 160000}]}]}
    fake.institution_statement = institution_statement
    fake.is_signatory_of = lambda inst_id, client_id: client_id == 1 and inst_id == 5
    monkeypatch.setitem(sys.modules, "app.routers.institutions", fake)
    import app.routers as routers_pkg
    monkeypatch.setattr(routers_pkg, "institutions", fake, raising=False)
    text = " ".join(pdf_text(c.get("/v1/admin/statements/institution/5.pdf?from=2026-01-01&to=2026-12-31",
                                   headers=STAFF["officer"])).split())
    assert "Kampala Youth Fellowship" in text and "Group deposit" in text and "160,000" in text
    assert "Grace Nakato" in text
    assert c.get("/v1/statements/institution/5.pdf", headers=h).status_code == 200
    assert c.get("/v1/statements/institution/6.pdf", headers=h).status_code == 404


def test_xlsx_export(wsg):
    c, _, _ = wsg
    body = {"title": "Collections: November", "columns": ["Member", "Amount", "Note"],
            "rows": [["Grace", 50000, "=HYPERLINK(\"http://evil\")"], ["James", 1250.5, None]]}
    assert c.post("/v1/admin/exports/xlsx", json=body).status_code == 401
    r = c.post("/v1/admin/exports/xlsx", json=body, headers=STAFF["teller"])
    assert r.status_code == 200
    assert "collections-november-" in r.headers["content-disposition"]
    ws = load_workbook(io.BytesIO(r.content)).active
    rows = list(ws.values)
    assert rows[0] == ("Member", "Amount", "Note")
    assert rows[1][1] == 50000 and rows[2][1] == 1250.5
    cell = ws["C2"]
    assert cell.data_type == "s" and cell.value.startswith("=HYPERLINK")       # text, not a formula
    too_many = {"title": "x", "columns": ["a"], "rows": [[i] for i in range(20001)]}
    assert c.post("/v1/admin/exports/xlsx", json=too_many, headers=STAFF["teller"]).status_code == 422
