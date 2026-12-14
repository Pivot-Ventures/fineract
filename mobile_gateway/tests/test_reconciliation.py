"""Reconciliation: parsers, matcher, maker-checker, period lock, reports. Synthetic data only.

Payments (workstream B) is not in this tree: the tests create payments_intents from the
PLATFORM.md columns and install a fake app.routers.payments with post_intent/mark_bank_confirmed.
"""

import asyncio
import base64
import csv
import io
import json
import logging
import os
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

os.environ.update(FINERACT_URL="http://core", FINERACT_USER="svc", FINERACT_PASSWORD="x")

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.fineract import Fineract  # noqa: E402
from app.recon import parsers  # noqa: E402
from app.routers import reconciliation as recon  # noqa: E402
from app.store import Store  # noqa: E402

TZ = ZoneInfo("Africa/Kampala")
FIX = Path(__file__).parent / "fixtures" / "recon"
D = (datetime.now(TZ).date() - timedelta(days=3)).isoformat()   # statement day (in the past)
PHONE_DIGITS = ("772441203", "772555123", "752123456", "772000111", "772555999")

USERS = {
    "maker": ["READ_JOURNALENTRY", "CREATE_JOURNALENTRY"],
    "maker2": ["READ_JOURNALENTRY", "CREATE_JOURNALENTRY", "CREATE_JOURNALENTRY_CHECKER"],
    "checker": ["READ_JOURNALENTRY", "CREATE_JOURNALENTRY_CHECKER", "REVERSE_JOURNALENTRY"],
    "viewer": ["READ_JOURNALENTRY"],
    "admin": ["ALL_FUNCTIONS"],
}


def hdr(user):
    return {"X-Staff-Authorization": "Basic " + base64.b64encode(f"{user}:pw".encode()).decode()}


def fixture(name: str) -> str:
    d = datetime.strptime(D, "%Y-%m-%d")
    return (FIX / name).read_text().replace("{D6}", d.strftime("%y%m%d")).replace("{D4}", d.strftime("%m%d")).replace("{D}", D)


def ts(day=D, hh=10, mm=0):
    return int(datetime.strptime(f"{day} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp())


INTENTS_DDL = """
CREATE TABLE IF NOT EXISTS payments_intents (
    id TEXT PRIMARY KEY, client_id INTEGER, purpose TEXT, target_type TEXT, target_id INTEGER,
    amount INTEGER, currency TEXT, channel TEXT, payer_ref TEXT, provider TEXT,
    provider_ref TEXT UNIQUE, reference TEXT UNIQUE, status TEXT, fineract_txn_id INTEGER UNIQUE,
    receipt_no TEXT, idempotency_key TEXT, created_at INTEGER, updated_at INTEGER, posted_at INTEGER,
    UNIQUE (client_id, idempotency_key));
"""


class FakeCore:
    def __init__(self):
        self.savings = {11: {"clientId": 1}, 12: {"clientId": 2}}
        self.savings_txns = {(11, 901): {"id": 901, "reversed": False}}
        self.client_txns = {(1, 801): {"id": 801, "reversed": False}}
        self.undo_calls = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, request.url.params
        parts = path.strip("/").split("/")
        if path == "/authentication":
            body = json.loads(request.content)
            if body["username"] in USERS and body["password"] == "pw":
                return httpx.Response(200, json={"authenticated": True, "username": body["username"],
                                                 "permissions": USERS[body["username"]]})
            return httpx.Response(401, json={})
        if parts[0] == "savingsaccounts" and len(parts) == 2:
            sid = int(parts[1])
            if sid not in self.savings:
                return httpx.Response(404, json={"errors": [{"defaultUserMessage": "not found"}]})
            return httpx.Response(200, json={"id": sid, **self.savings[sid]})
        if parts[0] == "savingsaccounts" and len(parts) == 4 and parts[2] == "transactions":
            key = (int(parts[1]), int(parts[3]))
            if request.method == "POST":
                assert q["command"] == "undo"
                self.undo_calls.append(("savings", key))
                self.savings_txns[key]["reversed"] = True
                return httpx.Response(200, json={"resourceId": key[1]})
            if key not in self.savings_txns:
                return httpx.Response(404, json={"errors": [{"defaultUserMessage": "not found"}]})
            return httpx.Response(200, json=self.savings_txns[key])
        if parts[0] == "clients" and len(parts) == 4 and parts[2] == "transactions":
            key = (int(parts[1]), int(parts[3]))
            if request.method == "POST":
                self.undo_calls.append(("client", key))
                self.client_txns[key]["reversed"] = True
                return httpx.Response(200, json={"resourceId": key[1]})
            if key not in self.client_txns:
                return httpx.Response(404, json={})
            return httpx.Response(200, json=self.client_txns[key])
        if parts[0] == "clients" and len(parts) == 4 and parts[2] == "charges":
            return httpx.Response(200, json={"id": int(parts[3]), "clientId": int(parts[1])})
        if parts[:2] == ["accounts", "share"]:
            return httpx.Response(200, json={"id": int(parts[2]), "clientId": 1, "purchasedShares": []})
        return httpx.Response(404, json={})


class FakePayments(types.ModuleType):
    """Stand-in for app.routers.payments (workstream B)."""

    def __init__(self, st):
        super().__init__("app.routers.payments")
        self.st = st
        self.posted, self.confirmed = [], []
        self.next_txn = 5000

    def post_intent(self, intent_id):
        self.posted.append(intent_id)
        with self.st.conn() as c:
            it = c.execute("SELECT status FROM payments_intents WHERE id=?", (intent_id,)).fetchone()
            if it["status"] in ("succeeded", "post_failed"):
                self.next_txn += 1
                c.execute("UPDATE payments_intents SET status='posted', fineract_txn_id=?, posted_at=? WHERE id=?",
                          (self.next_txn, int(datetime.now().timestamp()), intent_id))

    async def mark_bank_confirmed(self, intent_id, line_ref, staff):
        self.confirmed.append((intent_id, line_ref, staff))
        with self.st.conn() as c:
            c.execute("UPDATE payments_intents SET status='succeeded' WHERE id=?", (intent_id,))
        self.post_intent(intent_id)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("RECON_MISSING_AFTER_DAYS", "2")
    core = FakeCore()
    st = Store(str(tmp_path / "g.sqlite3"))
    st.ensure(INTENTS_DDL)
    main.configure(st, Fineract("http://core", "default", "svc", "x", transport=httpx.MockTransport(core.handler)))
    pay = FakePayments(st)
    monkeypatch.setitem(sys.modules, "app.routers.payments", pay)
    return TestClient(main.app), core, st, pay


def add_intent(st, id, *, amount, channel, status="posted", reference=None, provider_ref=None, payer=None,
               client_id=1, target_type="savings", target_id=11, txn=None, created=None, posted=None,
               purpose="savings_deposit"):
    created = created or ts()
    with st.conn() as c:
        c.execute("""INSERT INTO payments_intents (id, client_id, purpose, target_type, target_id, amount, currency, channel,
                     payer_ref, provider, provider_ref, reference, status, fineract_txn_id, idempotency_key, expires_at,
                     created_at, updated_at, posted_at) VALUES (?,?,?,?,?,?, 'UGX', ?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (id, client_id, purpose, target_type, target_id, amount, channel, payer, channel, provider_ref,
                   reference or f"ZCS-{id[-6:].upper()}", status, txn, f"k-{id}", created + 3600, created, created,
                   (posted or created) if status == "posted" else None))


def imp(c, fmt, name, user="maker", **kw):
    return c.post("/v1/admin/recon/imports", headers=hdr(user),
                  json={"format": fmt, "content": fixture(name), "filename": name, **kw})


def lines(st):
    with st.conn() as c:
        return {(r["provider_ref"] or f"#{r['id']}"): dict(r) for r in c.execute("SELECT * FROM recon_lines ORDER BY id")}


# ---------------------------------------------------------------- parsers

def test_csv_profiles():
    mtn, errs = parsers.parse_csv(fixture("mtn_momo.csv"), parsers.DEFAULT_PROFILES["mtn_momo_merchant"])
    assert [ln.provider_ref for ln in mtn] == ["MTN1001", "MTN1002", "MTN1003", "MTN1005"]
    assert any("pending" in e["error"] for e in errs)
    assert mtn[1].amount == 20000 and isinstance(mtn[1].amount, int) and mtn[1].direction == "credit"
    assert mtn[2].txn_status == "failed"
    assert mtn[3].direction == "debit" and mtn[3].amount == 5000
    assert mtn[0].payer_masked == "25677•••203" and mtn[0].payer_hash == parsers.payer_hash("0772441203")
    assert "772000111" not in mtn[3].narration and "•••" in mtn[3].narration
    assert mtn[0].value_ts == ts(D, 9, 15)

    air, _ = parsers.parse_csv(fixture("airtel.csv"), parsers.DEFAULT_PROFILES["airtel_money"])
    assert [(ln.provider_ref, ln.channel, ln.txn_status) for ln in air] == [("AIR77", "airtel", "success"),
                                                                            ("AIR78", "airtel", "failed")]
    flw, _ = parsers.parse_csv(fixture("flutterwave.csv"), parsers.DEFAULT_PROFILES["flutterwave"])
    assert flw[0].channel == "card" and "pi_01JABCDEFGHJKMNPQRSTVWXYZ0" in flw[0].narration
    assert flw[0].payer_masked == "m•••@example.org"
    bank, _ = parsers.parse_csv(fixture("bank.csv"), parsers.DEFAULT_PROFILES["generic_bank"])
    assert [(ln.amount, ln.direction) for ln in bank] == [(250000, "credit"), (40000, "credit"), (5000, "debit")]
    assert bank[0].value_ts is None and bank[0].value_date == D


def test_csv_rejects_fractional_ugx_and_missing_columns():
    lines_, errs = parsers.parse_csv("Date,Amount\n2026-01-02,100.50\n2026-01-02,100\n",
                                     {"channel": "bank", "columns": {"date": "Date", "amount": "Amount"}})
    assert len(lines_) == 1 and "whole UGX" in errs[0]["error"]
    with pytest.raises(parsers.ParseError):
        parsers.parse_csv("When,Amount\nx,1\n", {"channel": "bank", "columns": {"date": "Date", "amount": "Amount"}})


def test_mt940():
    out, errs = parsers.parse_mt940(fixture("statement.mt940"))
    assert not errs
    assert [(ln.provider_ref, ln.direction, ln.amount, ln.txn_status) for ln in out] == [
        ("FT2634100001", "credit", 250000, "success"), ("FT2634100002", "credit", 40000, "success"),
        ("FT2634100099", "credit", 70000, "reversed"), ("CHG001", "debit", 5000, "success")]
    assert "ZCS-BK1234" in out[0].narration and "772441203" not in out[0].narration
    assert out[0].payer_hash == parsers.payer_hash("256772441203")
    assert out[1].narration == "CASH DEPOSIT NO REFERENCE"
    assert all(ln.currency == "UGX" and ln.value_date == D for ln in out)


def test_camt053_and_xxe_refused():
    out, errs = parsers.parse_camt053(fixture("statement.camt053.xml"))
    assert [(ln.provider_ref, ln.amount, ln.txn_status) for ln in out] == [
        ("FT2634100001", 250000, "success"), ("B77-1", 50000, "success"), ("B77-2", 40000, "success"),
        ("FT2634100099", 70000, "reversed")]
    assert any("PDNG" in e["error"] for e in errs)
    assert "772441203" not in out[0].narration and out[0].payer_hash
    evil = ('<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
            '<Document><BkToCstmrStmt><Stmt><Ntry><Amt>&x;</Amt></Ntry></Stmt></BkToCstmrStmt></Document>')
    with pytest.raises(parsers.ParseError):
        parsers.parse_camt053(evil)


# ---------------------------------------------------------------- import

def test_duplicate_import_rejected_and_overlap_deduped(env):
    c, _, st, _ = env
    r = imp(c, "mt940", "statement.mt940")
    assert r.status_code == 200, r.text
    assert r.json()["newLines"] == 4
    again = imp(c, "mt940", "statement.mt940")
    assert again.status_code == 409 and again.json()["code"] == "duplicate_import"
    # CAMT for the same day overlaps on FT2634100001 and FT2634100099: only the batch lines are new.
    r2 = imp(c, "camt053", "statement.camt053.xml")
    assert r2.json()["newLines"] == 2 and r2.json()["duplicateLines"] == 2
    assert len(lines(st)) == 6


def test_preview_and_saved_profile(env):
    c, *_ = env
    mapping = {"channel": "bank", "provider": "stanbic", "columns": {"date": ["Value Date"], "credit": ["Credit"],
               "debit": ["Debit"], "provider_ref": ["Reference"], "narration": ["Narration"]}}
    assert c.post("/v1/admin/recon/profiles", headers=hdr("viewer"), json={"name": "stanbic", "mapping": mapping}).status_code == 403
    assert c.post("/v1/admin/recon/profiles", headers=hdr("maker"), json={"name": "stanbic", "mapping": mapping}).status_code == 200
    names = [p["name"] for p in c.get("/v1/admin/recon/profiles", headers=hdr("viewer")).json()["items"]]
    assert {"mtn_momo_merchant", "airtel_money", "flutterwave", "generic_bank", "stanbic"} <= set(names)
    p = c.post("/v1/admin/recon/imports/preview", headers=hdr("maker"),
               json={"format": "csv", "content": fixture("bank.csv"), "profile": "stanbic"}).json()
    assert p["count"] == 3 and p["credits"] == 290000 and p["debits"] == 5000 and p["provider"] == "stanbic"
    assert "772441203" not in json.dumps(p)


# ---------------------------------------------------------------- matcher

def test_match_rules(env):
    c, _, st, _ = env
    add_intent(st, "pi_mtn_ref", amount=50000, channel="mtn", provider_ref="MTN1001", txn=1)            # rule 1
    add_intent(st, "pi_mtn_zcs", amount=20000, channel="mtn", reference="ZCS-AB12CD", txn=2)           # rule 2
    add_intent(st, "pi_air_heur", amount=100000, channel="airtel", payer="0752 123 456",
               created=ts(D, 7, 50), txn=3)                                                            # rule 3
    add_intent(st, "pi_card_a", amount=75000, channel="card", created=ts(D, 17), txn=4)
    add_intent(st, "pi_01JABCDEFGHJKMNPQRSTVWXYZ0", amount=75000, channel="card", created=ts(D, 17), txn=5)
    for name, prof in (("mtn_momo.csv", "mtn_momo_merchant"), ("airtel.csv", "airtel_money"),
                       ("flutterwave.csv", "flutterwave")):
        assert imp(c, "csv", name, profile=prof).status_code == 200
    ls = lines(st)
    assert (ls["MTN1001"]["match_status"], ls["MTN1001"]["intent_id"]) == ("matched", "pi_mtn_ref")
    assert ls["MTN1001"]["match_reason"].startswith("rule 1")
    assert (ls["MTN1002"]["match_status"], ls["MTN1002"]["intent_id"]) == ("matched", "pi_mtn_zcs")
    assert "rule 2" in ls["MTN1002"]["match_reason"]
    assert (ls["AIR77"]["match_status"], ls["AIR77"]["intent_id"]) == ("matched", "pi_air_heur")
    assert "rule 3" in ls["AIR77"]["match_reason"]
    assert ls["FLW555"]["intent_id"] == "pi_01JABCDEFGHJKMNPQRSTVWXYZ0"           # intent id in tx_ref
    assert ls["MTN1003"]["match_status"] == "failed" and ls["AIR78"]["match_status"] == "failed"
    assert ls["MTN1005"]["match_status"] == "unmatched"                              # outgoing refund


def test_ambiguous_heuristic_gives_candidates(env):
    c, _, st, _ = env
    add_intent(st, "pi_air_1", amount=100000, channel="airtel", payer="0752123456", created=ts(D, 7), txn=11)
    add_intent(st, "pi_air_2", amount=100000, channel="airtel", payer="0752123456", created=ts(D, 8, 10), txn=12)
    imp(c, "csv", "airtel.csv", profile="airtel_money")
    ln = lines(st)["AIR77"]
    assert ln["match_status"] == "unmatched" and ln["intent_id"] is None
    detail = c.get(f"/v1/admin/recon/lines/{ln['id']}", headers=hdr("viewer")).json()
    assert {x["intentId"] for x in detail["candidates"]} == {"pi_air_1", "pi_air_2"}
    assert all(x["payerMatch"] for x in detail["candidates"])
    assert "candidate" in detail["matchReason"]


def test_exception_classification(env):
    c, _, st, _ = env
    add_intent(st, "pi_bank_bk", amount=250000, channel="bank", reference="ZCS-BK1234", txn=21)
    add_intent(st, "pi_bank_rv", amount=70000, channel="bank", reference="ZCS-RV0001", txn=22,
               provider_ref="FT2634100099")
    add_intent(st, "pi_bt1", amount=45000, channel="bank", reference="ZCS-BT0001", txn=23)      # amount mismatch
    add_intent(st, "pi_old", amount=33000, channel="mtn", txn=24, created=ts(D, 9), posted=ts(D, 9))  # missing
    imp(c, "mt940", "statement.mt940")
    imp(c, "camt053", "statement.camt053.xml")
    ls = lines(st)
    assert ls["FT2634100001"]["match_status"] == "matched"
    rv = ls["FT2634100099"]
    assert rv["match_status"] == "disputed" and rv["flag"] == "reversed_but_posted"
    assert ls["B77-1"]["match_status"] == "disputed" and "amount mismatch" in ls["B77-1"]["match_reason"]
    assert ls["B77-2"]["match_status"] == "unmatched"
    with st.conn() as cx:
        exc = cx.execute("SELECT * FROM recon_intent_exceptions WHERE status='open'").fetchall()
    assert [(e["intent_id"], e["kind"], e["day"]) for e in exc] == [("pi_old", "missing", D)]
    # A second bank statement repeats the ZCS-BK1234 payment with another bank reference: same intent twice.
    dup = ":20:X\n:60F:C{d}UGX0,00\n:61:{d}C250000,00NTRFNONREF//FT9999\n:86:ZCS-BK1234 again\n-".format(
        d=datetime.strptime(D, "%Y-%m-%d").strftime("%y%m%d"))
    c.post("/v1/admin/recon/imports", headers=hdr("maker"), json={"format": "mt940", "content": dup})
    assert lines(st)["FT9999"]["match_status"] == "duplicate"
    # Same provider reference reported twice with different content
    twin = "Value Date,Reference,Narration,Credit\n{d},FT2634100002,again,41000\n".format(d=D)
    c.post("/v1/admin/recon/imports", headers=hdr("maker"),
           json={"format": "csv", "content": twin, "profile": "generic_bank"})
    with st.conn() as cx:
        st2 = [r["match_status"] for r in cx.execute(
            "SELECT match_status FROM recon_lines WHERE provider_ref='FT2634100002' ORDER BY id")]
    assert st2 == ["unmatched", "duplicate"]


def test_failed_line_for_posted_intent_is_disputed(env):
    c, _, st, _ = env
    add_intent(st, "pi_air_fail", amount=15000, channel="airtel", provider_ref="AIR78", txn=31)
    imp(c, "csv", "airtel.csv", profile="airtel_money")
    ln = lines(st)["AIR78"]
    assert ln["match_status"] == "disputed" and ln["flag"] == "failed_but_posted"


def test_bank_line_confirms_pending_intent_once(env):
    c, _, st, pay = env
    add_intent(st, "pi_bank_pending", amount=250000, channel="bank", status="pending", reference="ZCS-BK1234")
    imp(c, "mt940", "statement.mt940")
    imp(c, "camt053", "statement.camt053.xml")          # overlapping line for the same transfer
    imp(c, "csv", "bank.csv", profile="generic_bank")    # and again from a CSV export
    c.post("/v1/admin/recon/match", headers=hdr("maker"))
    assert pay.confirmed == [("pi_bank_pending", "FT2634100001", "staff:maker")]
    with st.conn() as cx:
        it = cx.execute("SELECT status FROM payments_intents WHERE id='pi_bank_pending'").fetchone()
        n = cx.execute("SELECT COUNT(*) FROM recon_lines WHERE intent_id='pi_bank_pending' AND match_status='matched'").fetchone()[0]
    assert it["status"] == "posted" and n == 1


# ---------------------------------------------------------------- maker-checker

def test_allocation_requires_a_different_approver(env):
    c, _, st, pay = env
    imp(c, "mt940", "statement.mt940")
    line = lines(st)["FT2634100002"]
    body = {"lineId": line["id"], "action": "allocate", "reason": "Member called to confirm cash deposit",
            "clientId": 1, "purpose": "savings_deposit", "targetId": 11}
    assert c.post("/v1/admin/recon/proposals", headers=hdr("viewer"), json=body).status_code == 403
    bad = c.post("/v1/admin/recon/proposals", headers=hdr("maker"), json={**body, "targetId": 12})
    assert bad.status_code == 422 and bad.json()["code"] == "bad_target"
    p = c.post("/v1/admin/recon/proposals", headers=hdr("maker2"), json=body)
    assert p.status_code == 200, p.text
    pid = p.json()["id"]
    assert c.post("/v1/admin/recon/proposals", headers=hdr("maker"), json=body).status_code == 409
    same = c.post(f"/v1/admin/recon/proposals/{pid}/approve", headers=hdr("maker2"))
    assert same.status_code == 403 and same.json()["code"] == "same_user"
    assert c.post(f"/v1/admin/recon/proposals/{pid}/approve", headers=hdr("maker")).status_code == 403
    ok = c.post(f"/v1/admin/recon/proposals/{pid}/approve", headers=hdr("checker"))
    assert ok.status_code == 200 and ok.json()["status"] == "executed", ok.text
    intent_id = ok.json()["result"]["intentId"]
    assert pay.posted == [intent_id]
    with st.conn() as cx:
        it = cx.execute("SELECT * FROM payments_intents WHERE id=?", (intent_id,)).fetchone()
        audit = [r["action"] for r in cx.execute("SELECT action FROM audit ORDER BY id")]
        approved = json.loads(cx.execute("SELECT detail FROM audit WHERE action='recon_proposal_approved'").fetchone()[0])
    assert (it["status"], it["channel"], it["amount"], it["client_id"], it["target_id"]) == ("posted", "bank", 40000, 1, 11)
    assert it["reference"].startswith("ZCS-")
    ln = lines(st)["FT2634100002"]
    assert ln["match_status"] == "allocated" and "maker2" in ln["match_reason"] and "checker" in ln["match_reason"]
    assert "recon_proposal_created" in audit and "recon_proposal_approved" in audit
    assert approved["before"]["matchStatus"] == "unmatched" and approved["after"]["matchStatus"] == "allocated"
    assert c.post(f"/v1/admin/recon/proposals/{pid}/approve", headers=hdr("checker")).status_code == 409


def test_reversal_of_wrong_posting_needs_two_people(env):
    c, core, st, _ = env
    add_intent(st, "pi_wrong", amount=250000, channel="bank", reference="ZCS-BK1234", txn=901, target_id=11)
    imp(c, "mt940", "statement.mt940")
    assert lines(st)["FT2634100001"]["match_status"] == "matched"
    p = c.post("/v1/admin/recon/proposals", headers=hdr("maker"),
               json={"intentId": "pi_wrong", "action": "reverse_posting", "reason": "Posted to the wrong member"}).json()
    # CREATE_JOURNALENTRY_CHECKER alone is not enough for a reversal
    r = c.post(f"/v1/admin/recon/proposals/{p['id']}/approve", headers=hdr("maker2"))
    assert r.status_code == 403
    r = c.post(f"/v1/admin/recon/proposals/{p['id']}/approve", headers=hdr("checker"))
    assert r.status_code == 200 and r.json()["status"] == "executed", r.text
    assert core.undo_calls == [("savings", (11, 901))]
    with st.conn() as cx:
        assert cx.execute("SELECT status FROM payments_intents WHERE id='pi_wrong'").fetchone()[0] == "reversed"
    ln = lines(st)["FT2634100001"]
    assert ln["match_status"] == "disputed" and "reversed" in ln["match_reason"]   # re-opened for re-allocation
    p2 = c.post("/v1/admin/recon/proposals", headers=hdr("maker"),
                json={"lineId": ln["id"], "action": "allocate", "reason": "Correct member is client 2",
                      "clientId": 2, "purpose": "savings_deposit", "targetId": 12})
    assert p2.status_code == 200, p2.text


# ---------------------------------------------------------------- period lock

def test_close_day_lock(env):
    c, _, st, _ = env
    add_intent(st, "pi_bank_bk", amount=250000, channel="bank", reference="ZCS-BK1234", txn=41)
    imp(c, "mt940", "statement.mt940")
    r = c.post(f"/v1/admin/recon/days/{D}/close", headers=hdr("checker"), json={})
    assert r.status_code == 409 and r.json()["code"] == "open_exceptions"
    assert c.post(f"/v1/admin/recon/days/{D}/close", headers=hdr("maker"), json={}).status_code == 403
    ls = lines(st)
    for ref, action in (("FT2634100002", "not_ours"), ("FT2634100099", "refund_due"), ("CHG001", "accept")):
        p = c.post("/v1/admin/recon/proposals", headers=hdr("maker"),
                   json={"lineId": ls[ref]["id"], "action": action, "reason": f"Reviewed {ref} with bank"}).json()
        assert c.post(f"/v1/admin/recon/proposals/{p['id']}/approve", headers=hdr("checker")).json()["status"] == "executed"
    r = c.post(f"/v1/admin/recon/days/{D}/close", headers=hdr("checker"), json={"note": "all clear"})
    assert r.status_code == 200, r.text
    days = c.get(f"/v1/admin/recon/days?from={D}&to={D}", headers=hdr("viewer")).json()["items"]
    assert days[0]["status"] == "closed"
    # Later edits on the closed day: normal staff blocked, administrator allowed and audited.
    extra = ":20:Y\n:60F:C{d}UGX0,00\n:61:{d}C11000,00NTRFNONREF//LATE1\n:86:late\n-".format(
        d=datetime.strptime(D, "%Y-%m-%d").strftime("%y%m%d"))
    r = c.post("/v1/admin/recon/imports", headers=hdr("maker"), json={"format": "mt940", "content": extra})
    assert r.status_code == 200 and r.json()["skippedClosedDay"] == 1 and r.json()["newLines"] == 0
    assert "LATE1" not in lines(st)
    late = ":20:Z\n:60F:C{d}UGX0,00\n:61:{d}C12000,00NTRFNONREF//LATE2\n:86:late\n-".format(
        d=datetime.strptime(D, "%Y-%m-%d").strftime("%y%m%d"))
    r = c.post("/v1/admin/recon/imports", headers=hdr("admin"), json={"format": "mt940", "content": late})
    assert r.json()["newLines"] == 1
    late_id = lines(st)["LATE2"]["id"]
    r = c.post("/v1/admin/recon/proposals", headers=hdr("maker"),
               json={"lineId": late_id, "action": "not_ours", "reason": "late line on closed day"})
    assert r.status_code == 423
    r = c.post("/v1/admin/recon/proposals", headers=hdr("admin"),
               json={"lineId": late_id, "action": "not_ours", "reason": "late line on closed day"})
    assert r.status_code == 200
    with st.conn() as cx:
        overrides = cx.execute("SELECT COUNT(*) FROM audit WHERE action='recon_closed_day_override'").fetchone()[0]
    assert overrides >= 2
    assert c.post(f"/v1/admin/recon/days/{D}/reopen", headers=hdr("checker"), json={"reason": "fix it"}).status_code == 403
    assert c.post(f"/v1/admin/recon/days/{D}/reopen", headers=hdr("admin"), json={"reason": "late bank line"}).status_code == 200


# ---------------------------------------------------------------- reports and privacy

def _csv_summary(text):
    rows = list(csv.reader(io.StringIO(text)))
    summary = {r[0]: r for r in rows[2:9]}
    start = next(i for i, r in enumerate(rows) if r and r[0] == "line_id")
    body = []
    for r in rows[start + 1:]:
        if not r:
            break
        body.append(dict(zip(rows[start], r)))
    return summary, body


def test_report_totals_equal_underlying_lines(env):
    c, _, st, _ = env
    add_intent(st, "pi_mtn_ref", amount=50000, channel="mtn", provider_ref="MTN1001", txn=1)
    add_intent(st, "pi_mtn_zcs", amount=20000, channel="mtn", reference="ZCS-AB12CD", txn=2)
    add_intent(st, "pi_bank_bk", amount=250000, channel="bank", reference="ZCS-BK1234", txn=3)
    imp(c, "csv", "mtn_momo.csv", profile="mtn_momo_merchant")
    imp(c, "mt940", "statement.mt940")
    s = c.get(f"/v1/admin/recon/summary?from={D}&to={D}", headers=hdr("viewer")).json()
    with st.conn() as cx:
        reconciled = cx.execute("""SELECT COALESCE(SUM(l.amount),0), COUNT(*) FROM recon_lines l
                                   JOIN payments_intents p ON p.id=l.intent_id
                                   WHERE l.match_status IN ('matched','allocated') AND p.status='posted'""").fetchone()
        all_lines = cx.execute("SELECT COUNT(*), SUM(CASE WHEN direction='credit' THEN amount ELSE 0 END) FROM recon_lines").fetchone()
        intents_sum = cx.execute("""SELECT SUM(amount) FROM payments_intents WHERE id IN
                                    (SELECT intent_id FROM recon_lines WHERE match_status='matched')""").fetchone()[0]
    assert s["buckets"]["reconciled"]["credit"] == reconciled[0] == intents_sum == 320000
    assert s["buckets"]["reconciled"]["count"] == reconciled[1] == 3
    assert s["total"]["count"] == all_lines[0] and s["total"]["credit"] == all_lines[1]
    assert sum(b["count"] for b in s["buckets"].values()) == s["total"]["count"]
    r = c.get(f"/v1/admin/recon/report.csv?from={D}&to={D}", headers=hdr("viewer"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    summary, body = _csv_summary(r.text)
    assert int(summary["reconciled"][2]) == 320000
    for bucket in ("reconciled", "unreconciled", "disputed", "failed", "resolved"):
        rows = [b for b in body if b["bucket"] == bucket]
        assert int(summary[bucket][1]) == len(rows)
        assert int(summary[bucket][2]) == sum(int(b["amount"]) for b in rows if b["direction"] == "credit")
    pdf = c.get(f"/v1/admin/recon/report.pdf?from={D}&to={D}", headers=hdr("viewer"))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_no_msisdn_in_api_reports_or_logs(env, caplog):
    c, _, st, _ = env
    caplog.set_level(logging.DEBUG)
    add_intent(st, "pi_x", amount=50000, channel="mtn", provider_ref="MTN1001", txn=1, payer="0772441203")
    imp(c, "csv", "mtn_momo.csv", profile="mtn_momo_merchant")
    imp(c, "csv", "airtel.csv", profile="airtel_money")
    imp(c, "mt940", "statement.mt940")
    blobs = [c.get(f"/v1/admin/recon/lines?from={D}&to={D}&limit=500", headers=hdr("viewer")).text,
             c.get(f"/v1/admin/recon/report.csv?from={D}&to={D}", headers=hdr("viewer")).text,
             c.get("/v1/admin/recon/proposals?status=open", headers=hdr("viewer")).text]
    for ln in lines(st).values():
        blobs.append(c.get(f"/v1/admin/recon/lines/{ln['id']}", headers=hdr("viewer")).text)
    with st.conn() as cx:
        blobs.append(json.dumps([dict(r) for r in cx.execute("SELECT payer_masked, narration FROM recon_lines")]))
        blobs.append(json.dumps([dict(r) for r in cx.execute("SELECT detail FROM audit")]))
    blobs.append(caplog.text)
    joined = "\n".join(blobs)
    for digits in PHONE_DIGITS:
        assert digits not in joined, digits
    assert "payer_hash" not in blobs[0] and "payerHash" not in blobs[0]


def test_permissions(env):
    c, *_ = env
    assert c.get("/v1/admin/recon/summary").status_code == 401
    assert c.get("/v1/admin/recon/summary", headers=hdr("viewer")).status_code == 200
    assert imp(c, "mt940", "statement.mt940", user="viewer").status_code == 403
    assert c.post("/v1/admin/recon/match", headers=hdr("viewer")).status_code == 403
    assert c.post(f"/v1/admin/recon/days/{D}/reopen", headers=hdr("maker"), json={"reason": "xxxxx"}).status_code == 403


# ---------------------------------------------------------------- jobs, pulls, Fineract cross-check

def test_api_pull_and_daily_job(env, monkeypatch):
    c, _, st, _ = env
    add_intent(st, "pi_api", amount=30000, channel="mtn", provider_ref="API-1", txn=51)

    class Adapter:
        name, channel = "mtn", "mtn"
        calls = []

        async def list_transactions(self, frm, to):
            self.calls.append((frm, to))
            return [{"id": "API-1", "amount": "30000", "currency": "UGX", "status": "SUCCESSFUL",
                     "timestamp": ts(D, 10), "msisdn": "0772441203", "description": "member deposit"},
                    {"id": "API-2", "amount": 1000, "status": "PENDING", "timestamp": ts(D, 11)}]

    a = Adapter()
    mod = types.ModuleType("app.payments")
    mod.ADAPTERS = {"mtn": a}
    monkeypatch.setitem(sys.modules, "app.payments", mod)
    monkeypatch.setenv("RECON_RUN_AT", "00:00")
    res = c.post("/v1/admin/recon/pull", headers=hdr("maker"), json={"from": D, "to": D}).json()
    assert res["pulled"][0]["newLines"] == 1
    assert lines(st)["API-1"]["match_status"] == "matched"
    # pulling the same data again changes nothing
    assert c.post("/v1/admin/recon/pull", headers=hdr("maker"), json={"from": D, "to": D}).json()["pulled"][0]["newLines"] == 0
    asyncio.run(recon.daily_job())
    asyncio.run(recon.daily_job())                       # second tick the same day: no second run
    yday = (datetime.now(TZ).date() - timedelta(days=1)).isoformat()
    with st.conn() as cx:
        runs = cx.execute("SELECT * FROM recon_job_runs").fetchall()
        rep = cx.execute("SELECT day, pdf FROM recon_reports").fetchall()
    assert len(runs) == 1 and json.loads(runs[0]["result"])["day"] == yday
    assert [r["day"] for r in rep] == [yday] and bytes(rep[0]["pdf"]).startswith(b"%PDF")
    assert a.calls[-1] == ((datetime.now(TZ).date() - timedelta(days=2)).isoformat(), yday)


def test_fineract_cross_check(env):
    c, core, st, _ = env
    add_intent(st, "pi_ok", amount=1000, channel="mtn", txn=901, target_id=11)
    add_intent(st, "pi_rev", amount=2000, channel="mtn", txn=902, target_id=11)
    add_intent(st, "pi_gone", amount=3000, channel="mtn", txn=903, target_id=11)
    add_intent(st, "pi_fee", amount=50000, channel="mtn", txn=801, target_type="charge", target_id=3,
               purpose="joining_fee")
    core.savings_txns[(11, 902)] = {"id": 902, "reversed": True}
    r = c.post("/v1/admin/recon/fineract-check", headers=hdr("maker"), json={"from": D, "to": D}).json()
    assert r == {"checked": 4, "exceptions": 2}
    ex = c.get(f"/v1/admin/recon/exceptions?from={D}&to={D}", headers=hdr("viewer")).json()["items"]
    assert sorted((e["intentId"], e["kind"]) for e in ex if e["kind"] != "missing") == [
        ("pi_gone", "fineract_missing"), ("pi_rev", "fineract_reversed")]
    # Accepting an intent exception is also maker-checker
    e = next(x for x in ex if x["intentId"] == "pi_gone")
    p = c.post("/v1/admin/recon/proposals", headers=hdr("maker"),
               json={"intentId": "pi_gone", "exceptionId": e["id"], "action": "accept",
                     "reason": "Fineract txn re-posted manually as 904"}).json()
    assert c.post(f"/v1/admin/recon/proposals/{p['id']}/approve", headers=hdr("maker")).status_code == 403
    assert c.post(f"/v1/admin/recon/proposals/{p['id']}/approve", headers=hdr("checker")).json()["status"] == "executed"


def test_allocate_refused_while_line_has_a_live_intent(env):
    c, _, st, _ = env
    add_intent(st, "pi_air_pending", amount=100000, channel="airtel", status="pending", provider_ref="AIR77")
    imp(c, "csv", "airtel.csv", profile="airtel_money")
    ln = lines(st)["AIR77"]
    assert ln["match_status"] == "disputed" and "re-verify" in ln["match_reason"]
    r = c.post("/v1/admin/recon/proposals", headers=hdr("maker"),
               json={"lineId": ln["id"], "action": "allocate", "reason": "member says it is savings",
                     "clientId": 1, "purpose": "savings_deposit", "targetId": 11})
    assert r.status_code == 422 and r.json()["code"] == "has_intent"
