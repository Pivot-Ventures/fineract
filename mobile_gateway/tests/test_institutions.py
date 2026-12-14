"""Institutions & groups (scope 4.1): registration, staff approval, signatories, N-of-M approvals.

ZeraCore extends the FakeCore pattern of test_gateway.py with what WS-E touches in Fineract: entity
clients (legalForm ENTITY + clientNonPersonDetails), groups, family members, datatables, documents,
savings for clients and groups, share accounts and account transfers. test_children.py reuses it.
"""

import asyncio
import base64
import json
import logging
import os
import sys
import types
from datetime import date

import httpx
import pytest

os.environ.setdefault("FINERACT_URL", "http://core")
os.environ.setdefault("FINERACT_USER", "svc")
os.environ.setdefault("FINERACT_PASSWORD", "x")
os.environ.setdefault("LIMIT_PER_TXN", "100000")
os.environ.setdefault("LIMIT_PER_DAY", "150000")

from fastapi.testclient import TestClient  # noqa: E402

from app import main, scheme  # noqa: E402
from app.fineract import Fineract  # noqa: E402
from app.routers import children, institutions  # noqa: E402
from app.store import Store  # noqa: E402

STAFF = "Basic " + base64.b64encode(b"teller:secret").decode()
VIEWER = "Basic " + base64.b64encode(b"viewer:secret").decode()
PDF_BYTES = b"%PDF-1.4 test document"
PNG_BYTES = b"\x89PNG\r\n\x1a\n fake image"
PIN = "4826"


def doc(kind, data=PDF_BYTES, ctype="application/pdf"):
    return {"kind": kind, "fileName": f"{kind}.pdf", "contentType": ctype, "dataBase64": base64.b64encode(data).decode()}


def years_ago(years: int, days: int = 0) -> list[int]:
    today = date.fromisoformat(main.today_local())
    try:
        d = today.replace(year=today.year - years)
    except ValueError:
        d = today.replace(year=today.year - years, day=28)
    d = date.fromordinal(d.toordinal() - days)
    return [d.year, d.month, d.day]


class ZeraCore:
    """Enough of Fineract for WS-E. Ids: clients 1-9 are seeded members, new ones from 100."""

    def __init__(self):
        def person(cid, first, last, mobile=None, active=True, dob=None):
            return {"id": cid, "accountNo": f"{cid:09d}", "firstname": first, "lastname": last,
                    "displayName": f"{first} {last}", "officeId": 1, "officeName": "Head Office",
                    "active": active, "legalForm": {"id": 1}, "dateOfBirth": dob or years_ago(35),
                    **({"mobileNo": mobile} if mobile else {})}
        self.clients = {
            1: person(1, "Grace", "Nakato", "+256772441203"),
            2: person(2, "James", "Okello", "+256701555111"),
            3: person(3, "Agnes", "Auma", "+256752000333"),
            4: person(4, "Peter", "Mugisha", "+256782000444"),
            5: person(5, "Ruth", "Pending", active=False),
            6: person(6, "Tom", "Young", dob=years_ago(16)),
        }
        self.groups = {}
        self.savings = {}
        self.shares = {}
        self.datatables: dict[tuple[str, int], list[dict]] = {}
        self.documents = []
        self.family = []
        self.transfers = []
        self.commands = []
        self.created_clients = []
        self.fail_datatables = False
        self.next_id = 100
        self.staff = {"teller": ["ALL_FUNCTIONS"], "viewer": ["READ_CLIENT"]}
        for cid in (1, 2, 3, 4):   # each member's own savings account
            self.add_savings({"clientId": cid}, 1, 200000.0, active=True)

    def nid(self):
        self.next_id += 1
        return self.next_id

    def add_savings(self, owner: dict, product: int, balance=0.0, active=False) -> int:
        sid = self.nid()
        self.savings[sid] = {"id": sid, "accountNo": f"{sid:09d}", **owner, "productId": product, "balance": balance,
                             "status": "Active" if active else "Submitted and pending approval",
                             "blockDebit": False, "txns": []}
        return sid

    def sav_json(self, s, with_txns=False):
        out = {"id": s["id"], "accountNo": s["accountNo"], "savingsProductName": f"Product {s['productId']}",
               "status": {"value": s["status"], "active": s["status"] == "Active"}, "currency": {"code": "UGX"},
               "subStatus": {"blockDebit": s["blockDebit"]},
               "summary": {"accountBalance": s["balance"], "availableBalance": s["balance"]}}
        for k in ("clientId", "groupId"):
            if k in s:
                out[k] = s[k]
        if with_txns:
            out["transactions"] = list(reversed(s["txns"]))
        return out

    def post_txn(self, sid, amount, credit, d=None):
        s = self.savings[sid]
        s["balance"] += amount if credit else -amount
        today = d or [int(x) for x in main.today_local().split("-")]
        s["txns"].append({"id": self.nid(), "date": today, "amount": amount, "runningBalance": s["balance"],
                          "transactionType": {"value": "Deposit" if credit else "Withdrawal", "deposit": credit,
                                              "withdrawal": not credit}})

    @staticmethod
    def ok(body):
        return httpx.Response(200, json=body)

    @staticmethod
    def err(msg, status=400):
        return httpx.Response(status, json={"errors": [{"defaultUserMessage": msg}]})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q, method = request.url.path, request.url.params, request.method
        parts = path.strip("/").split("/")
        body = {}
        if method in ("POST", "PUT") and "multipart" not in request.headers.get("content-type", ""):
            body = json.loads(request.content or b"{}")
        cmd = q.get("command")
        if path == "/authentication":
            b = json.loads(request.content)
            if b.get("password") == "secret" and b.get("username") in self.staff:
                return self.ok({"authenticated": True, "username": b["username"], "permissions": self.staff[b["username"]]})
            return httpx.Response(401, json={})
        if path == "/search":
            hits = [{"entityId": c["id"], "entityAccountNo": c["accountNo"], "entityType": "CLIENT"}
                    for c in self.clients.values() if c["accountNo"] == q["query"]]
            return self.ok(hits)
        # ---- documents (multipart)
        if len(parts) == 3 and parts[2] == "documents" and method == "POST":
            raw = request.read()
            assert b"multipart" in request.headers["content-type"].encode()
            self.documents.append({"entity": parts[0], "id": int(parts[1]), "raw": raw})
            return self.ok({"resourceId": len(self.documents)})
        # ---- clients
        if parts[0] == "clients":
            if len(parts) == 1 and method == "POST":
                cid = self.nid()
                c = {"id": cid, "accountNo": f"{cid:09d}", "officeId": body["officeId"], "active": body.get("active", False),
                     "legalForm": {"id": body["legalFormId"]}}
                if body["legalFormId"] == 2:
                    assert "fullname" in body and "clientNonPersonDetails" in body
                    c.update(displayName=body["fullname"], fullname=body["fullname"],
                             clientNonPersonDetails=body["clientNonPersonDetails"])
                else:
                    c.update(firstname=body["firstname"], lastname=body["lastname"],
                             displayName=f"{body['firstname']} {body['lastname']}")
                    if body.get("dateOfBirth"):
                        c["dateOfBirth"] = [int(x) for x in body["dateOfBirth"].split("-")]
                self.clients[cid] = c
                self.created_clients.append(body)
                return self.ok({"clientId": cid, "resourceId": cid})
            cid = int(parts[1])
            if cid not in self.clients:
                return self.err("Client not found", 404)
            if len(parts) == 2 and method == "POST" and cmd == "activate":
                self.clients[cid]["active"] = True
                self.commands.append(("client_activate", cid))
                return self.ok({"resourceId": cid})
            if len(parts) == 3 and parts[2] == "accounts":
                sav = [{"id": s["id"], "status": {"active": s["status"] == "Active"}}
                       for s in self.savings.values() if s.get("clientId") == cid]
                return self.ok({"savingsAccounts": sav})
            if len(parts) == 3 and parts[2] == "familymembers" and method == "POST":
                assert set(body) <= {"firstName", "lastName", "dateOfBirth", "relationshipId", "dateFormat", "locale"}
                self.family.append({"clientId": cid, **body})
                return self.ok({"resourceId": len(self.family)})
            if method == "GET":
                return self.ok(self.clients[cid])
        # ---- groups
        if parts[0] == "groups":
            if len(parts) == 1 and method == "POST":
                gid = self.nid()
                self.groups[gid] = {"id": gid, "name": body["name"], "active": body.get("active", False),
                                    "clientMembers": body.get("clientMembers", []), "officeId": body["officeId"]}
                return self.ok({"groupId": gid, "resourceId": gid})
            gid = int(parts[1])
            if cmd == "activate":
                self.groups[gid]["active"] = True
                self.commands.append(("group_activate", gid))
                return self.ok({"resourceId": gid})
            return self.ok(self.groups[gid])
        # ---- datatables
        if parts[0] == "datatables":
            if self.fail_datatables:
                return self.err("Datatable not found", 404)
            key = (parts[1], int(parts[2]))
            rows = self.datatables.setdefault(key, [])
            if method == "GET":
                assert q.get("genericResultSet") == "false"
                return self.ok(rows)
            values = {k: v for k, v in body.items() if k not in ("dateFormat", "locale")}
            if method == "POST":
                rows.append({"id": len(rows) + 1, **values})
                return self.ok({"resourceId": key[1]})
            if method == "PUT":
                if len(parts) == 4:
                    row = next(r for r in rows if r["id"] == int(parts[3]))
                else:
                    assert len(rows) == 1
                    row = rows[0]
                row.update(values)
                return self.ok({"resourceId": key[1]})
        # ---- savings
        if parts[0] == "savingsaccounts":
            if len(parts) == 1 and method == "POST":
                owner = {"clientId": body["clientId"]} if "clientId" in body else {"groupId": body["groupId"]}
                sid = self.add_savings(owner, body["productId"])
                return self.ok({"savingsId": sid, "resourceId": sid})
            sid = int(parts[1])
            if sid not in self.savings:
                return self.err("Savings account not found", 404)
            s = self.savings[sid]
            if len(parts) == 2 and method == "POST":
                self.commands.append((f"savings_{cmd}", sid))
                if cmd == "approve":
                    s["status"] = "Approved"
                elif cmd == "activate":
                    assert s["status"] == "Approved"
                    s["status"] = "Active"
                elif cmd == "blockDebit":
                    s["blockDebit"] = True
                elif cmd == "unblockDebit":
                    s["blockDebit"] = False
                return self.ok({"resourceId": sid})
            if len(parts) == 3 and parts[2] == "transactions" and cmd == "deposit":
                self.post_txn(sid, body["transactionAmount"], True)
                return self.ok({"resourceId": self.nid()})
            return self.ok(self.sav_json(s, q.get("associations") == "transactions"))
        # ---- shares
        if parts[:2] == ["accounts", "share"]:
            if len(parts) == 2 and method == "POST":
                assert self.savings[body["savingsAccountId"]].get("clientId") == body["clientId"]
                sid = self.nid()
                self.shares[sid] = {"id": sid, "clientId": body["clientId"], "productId": body["productId"],
                                    "shares": body["requestedShares"], "status": "Submitted"}
                return self.ok({"resourceId": sid})
            sid = int(parts[2])
            sh = self.shares[sid]
            if method == "POST":
                self.commands.append((f"share_{cmd}", sid))
                sh["status"] = {"approve": "Approved", "activate": "Active"}.get(cmd, sh["status"])
                return self.ok({"resourceId": sid})
            return self.ok({"id": sid, "accountNo": f"{sid:09d}", "productName": "Ordinary shares",
                            "status": {"value": sh["status"]},
                            "summary": {"totalApprovedShares": sh["shares"] if sh["status"] == "Active" else 0,
                                        "totalPendingForApprovalShares": 0}, "purchasedShares": []})
        if path == "/accounttransfers":
            src, dst = self.savings[body["fromAccountId"]], self.savings[body["toAccountId"]]
            assert src.get("clientId") == body["fromClientId"] and dst.get("clientId") == body["toClientId"]
            if src["blockDebit"]:
                return self.err("Debits are blocked on this account")
            if body["transferAmount"] > src["balance"]:
                return self.err("Insufficient balance")
            self.post_txn(src["id"], body["transferAmount"], False)
            self.post_txn(dst["id"], body["transferAmount"], True)
            self.transfers.append(body)
            return self.ok({"resourceId": 700 + len(self.transfers)})
        return httpx.Response(404, json={})


class Alerts:
    def __init__(self):
        self.sent = []

    def __call__(self, kind, client_id, key, context=None, client=None):
        self.sent.append({"type": kind, "clientId": client_id, "key": key, "context": context or {}})

    def of(self, kind):
        return [a for a in self.sent if a["type"] == kind]


@pytest.fixture
def zenv(tmp_path, monkeypatch):
    cfg = tmp_path / "scheme.json"
    cfg.write_text(json.dumps({"fineract": {"institutionSavingsProductId": 10, "childSavingsProductId": 11,
                                            "shareProductIdOrdinary": 20},
                               "shares": {"unitPrice": 50000, "minSharesForMembership": 1}}))
    monkeypatch.setenv("SCHEME_CONFIG", str(cfg))
    scheme.reset_cache()
    core = ZeraCore()
    main.configure(Store(str(tmp_path / "g.sqlite3")),
                   Fineract("http://core", "default", "svc", "x", transport=httpx.MockTransport(core.handler)))
    main._client_locks.clear()
    main._ip_hits.clear()
    alerts = Alerts()
    monkeypatch.setattr(institutions, "alert", alerts)
    suspended_ids: set[int] = set()
    fake_reg = types.ModuleType("app.routers.registration")
    fake_reg.is_suspended = lambda cid: cid in suspended_ids
    monkeypatch.setitem(sys.modules, "app.routers.registration", fake_reg)
    yield types.SimpleNamespace(c=TestClient(main.app), core=core, alerts=alerts, suspended=suspended_ids,
                                scheme_path=cfg)
    scheme.reset_cache()


def set_scheme(z, update: dict):
    data = json.loads(z.scheme_path.read_text())
    z.scheme_path.write_text(json.dumps(scheme._merge(data, update)))
    scheme.reset_cache()


def enrol(z, client_id, pin=PIN):
    device = f"{client_id:02d}" + "d" * 41
    code = z.c.post(f"/v1/admin/members/{client_id}/activation", headers={"X-Staff-Authorization": STAFF}).json()["code"]
    r = z.c.post("/v1/auth/activate", json={"memberNo": f"{client_id:09d}", "code": code, "pin": pin,
                                            "deviceKey": device, "deviceName": "Phone"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}", "X-Device-Key": device}


STAFF_H = {"X-Staff-Authorization": STAFF}


def legal_body(**over):
    body = {
        "kind": "legal", "category": "business", "name": "Kampala Traders Ltd", "registrationNo": "80020001234567",
        "incorporationDate": "2015-03-02", "constitution": "Company limited by shares", "mainBusiness": "Retail",
        "phone": "+256414000999", "approvalsRequired": 2,
        "signatories": [{"memberNo": "000000002", "title": "director"},
                        {"memberNo": "000000003", "title": "secretary", "mandateLimit": 50000}],
        "beneficialOwners": [{"name": "Grace Nakato", "idNumber": "CM90010123ABCD", "nationality": "UG",
                              "ownershipPct": 60, "pep": False},
                             {"name": "James Okello", "idNumber": "CM80020456EFGH", "nationality": "UG",
                              "ownershipPct": 40, "pep": True}],
        "documents": [doc("certificate"), doc("constitution"), doc("resolution", PNG_BYTES, "image/png")],
    }
    body.update(over)
    return body


def make_active_legal(z, **over):
    """Grace registers, staff approve; returns (org id, headers for Grace, James, Agnes)."""
    hg, hj, ha = enrol(z, 1), enrol(z, 2), enrol(z, 3)
    r = z.c.post("/v1/institutions", headers=hg, json=legal_body(**over))
    assert r.status_code == 200, r.text
    org_id = r.json()["id"]
    r = z.c.post(f"/v1/admin/institutions/{org_id}/approve", headers=STAFF_H, json={})
    assert r.status_code == 200, r.text
    return org_id, hg, hj, ha


def transfer_request(z, org_id, h, amount=30000, key=None):
    org = institutions.org_row(org_id)
    second = z.core.add_savings({"clientId": org["fineract_client_id"]}, 10, 0.0, active=True)
    z.core.post_txn(org["savings_id"], 150000, True)
    body = {"action": "internal_transfer", "pin": PIN,
            "payload": {"fromAccountId": org["savings_id"], "toAccountId": second, "amount": amount, "note": "float"}}
    if key:
        body["idempotencyKey"] = key
    return z.c.post(f"/v1/institutions/{org_id}/requests", headers=h, json=body), second


# ================================================================== tests

def test_legal_registration_and_staff_approval(zenv, caplog):
    z = zenv
    caplog.set_level(logging.DEBUG)
    hg = enrol(z, 1)
    enrol(z, 2)
    r = z.c.post("/v1/institutions", headers=hg, json=legal_body())
    assert r.status_code == 200, r.text
    org = r.json()
    assert org["status"] == "submitted" and org["kind"] == "legal"
    assert org["myRole"] == {"representative": True, "signatory": True, "member": False, "mandateLimit": None}
    # Member view masks other people's personal data.
    assert org["phone"] == "+256•••999"
    assert {o["idNumber"] for o in org["beneficialOwners"]} == {"CM•••BCD", "CM•••FGH"}
    assert all(p["accountNo"] is None for p in org["people"])
    assert {p["name"] for p in org["people"]} == {"Grace N.", "James O.", "Agnes A."}

    # Fineract: a pending ENTITY client with its non-person details, documents, and datatable mirrors.
    created = z.core.created_clients[-1]
    assert created["legalFormId"] == 2 and created["active"] is False
    assert created["clientNonPersonDetails"]["incorpNumber"] == "80020001234567"
    cid = org["fineractClientId"]
    assert [d["entity"] for d in z.core.documents] == ["clients"] * 3
    assert all(d["id"] == cid for d in z.core.documents)
    assert PNG_BYTES in z.core.documents[2]["raw"]
    profile = z.core.datatables[("m_institution_profile", cid)]
    assert profile[0]["registration_no"] == "80020001234567" and profile[0]["profile_status"] == "submitted"
    sigs = z.core.datatables[("m_signatory", cid)]
    assert {s["signatory_client_id"] for s in sigs} == {1, 2, 3}
    assert next(s for s in sigs if s["signatory_client_id"] == 3)["mandate_limit"] == 50000
    owners = z.core.datatables[("m_beneficial_owner", cid)]
    assert [o["is_pep"] for o in owners] == [False, True]

    # Listed for the applicant and for a signatory; not for an outsider.
    assert [i["id"] for i in z.c.get("/v1/institutions", headers=hg).json()["institutions"]] == [org["id"]]
    hp = enrol(z, 4)
    assert z.c.get("/v1/institutions", headers=hp).json()["institutions"] == []
    assert z.c.get(f"/v1/institutions/{org['id']}", headers=hp).status_code == 404

    # Staff queue: full details, PEP flagged, audited view.
    lst = z.c.get("/v1/admin/institutions?status=submitted", headers=STAFF_H).json()
    assert lst["total"] == 1 and "pep" in lst["institutions"][0]["flags"]
    det = z.c.get(f"/v1/admin/institutions/{org['id']}", headers=STAFF_H).json()
    assert det["phone"] == "+256414000999" and det["beneficialOwners"][0]["idNumber"] == "CM90010123ABCD"

    r = z.c.post(f"/v1/admin/institutions/{org['id']}/approve", headers=STAFF_H, json={"shares": 4})
    assert r.status_code == 200, r.text
    det = r.json()
    assert det["status"] == "active"
    assert z.core.clients[cid]["active"] is True
    sav = z.core.savings[det["savingsId"]]
    assert sav["clientId"] == cid and sav["productId"] == 10 and sav["status"] == "Active"
    share = z.core.shares[det["shareId"]]
    assert share["productId"] == 20 and share["shares"] == 4 and share["status"] == "Active"
    assert det["shares"]["shares"] == 4
    assert z.core.datatables[("m_institution_profile", cid)][0]["profile_status"] == "active"
    assert {a["clientId"] for a in z.alerts.of("registration_approved")} == {1}
    # Approving twice is refused.
    assert z.c.post(f"/v1/admin/institutions/{org['id']}/approve", headers=STAFF_H, json={}).status_code == 409

    # Statement (JSON) for members of the institution.
    z.core.post_txn(det["savingsId"], 80000, True)
    st = z.c.get(f"/v1/institutions/{org['id']}/statement", headers=hg).json()
    acc = st["accounts"][0]
    assert acc["closingBalance"] == 80000 and acc["credits"] == 80000 and len(acc["transactions"]) == 1
    assert st["institution"]["name"] == "Kampala Traders Ltd"
    # Statement (PDF) for signatories; not for other members.
    pdf = z.c.get(f"/v1/statements/institution/{org['id']}.pdf", headers=hg)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-"), pdf.text
    assert z.c.get(f"/v1/statements/institution/{org['id']}.pdf", headers=hp).status_code == 404
    assert z.c.get(f"/v1/admin/statements/institution/{org['id']}.pdf", headers=STAFF_H).status_code == 200

    with main.store().conn() as conn:
        audit = [row["action"] for row in conn.execute("SELECT action FROM audit").fetchall()]
    assert {"institution_registered", "institution_viewed", "institution_approved"} <= set(audit)
    # Personal data never reaches the logs.
    for secret in ("CM90010123ABCD", "CM80020456EFGH", "414000999", "772441203", PIN):
        assert secret not in caplog.text


def test_two_of_three_executes_exactly_once(zenv):
    z = zenv
    org_id, hg, hj, ha = make_active_legal(z)
    r, second = transfer_request(z, org_id, hg, key="k-inst-0001")
    assert r.status_code == 200, r.text
    apr = r.json()
    assert apr["status"] == "pending" and apr["approvals"] == 1 and apr["required"] == 2
    assert z.core.transfers == []
    # The other signatories are alerted; the initiator is not.
    assert sorted(a["clientId"] for a in z.alerts.of("signatory_approval_needed")) == [2, 3]
    assert all(a["context"]["reference"] == apr["id"] for a in z.alerts.of("signatory_approval_needed"))
    # Idempotent replay returns the same request.
    again, _ = transfer_request(z, org_id, hg, key="k-inst-0001")
    assert again.json()["id"] == apr["id"]

    inbox = z.c.get("/v1/approvals", headers=hj).json()["approvals"]
    assert [a["id"] for a in inbox] == [apr["id"]]
    assert z.c.get("/v1/approvals", headers=hg).json()["approvals"] == []      # already signed by initiating

    assert z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": "9999"}).status_code == 401
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "executed" and r.json()["result"]["reference"].startswith("TRF-")
    assert len(z.core.transfers) == 1 and z.core.transfers[0]["transferAmount"] == 30000
    assert z.core.savings[second]["balance"] == 30000
    # A third signature after execution changes nothing.
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=ha, json={"pin": PIN})
    assert r.status_code == 409 and r.json()["code"] == "not_pending"
    assert len(z.core.transfers) == 1
    assert z.c.get("/v1/approvals", headers=ha).json()["approvals"] == []


def test_same_signatory_cannot_approve_twice(zenv):
    z = zenv
    org_id, hg, hj, ha = make_active_legal(z, approvalsRequired=3)
    r, _ = transfer_request(z, org_id, hg)
    apr = r.json()
    assert apr["required"] == 3
    assert z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN}).json()["approvals"] == 2
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN})
    assert r.status_code == 409 and r.json()["code"] == "already_voted"
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hg, json={"pin": PIN})   # initiator counted already
    assert r.status_code == 409 and r.json()["code"] == "already_voted"
    assert z.c.get(f"/v1/approvals/{apr['id']}", headers=hg).json()["status"] == "pending"
    assert z.core.transfers == []


def test_expired_request_cannot_be_approved(zenv):
    z = zenv
    org_id, hg, hj, _ = make_active_legal(z)
    apr = transfer_request(z, org_id, hg)[0].json()
    institutions._exec("UPDATE institutions_approvals SET expires_at=? WHERE id=?", (main.now() - 1, apr["id"]))
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN})
    assert r.status_code == 410 and r.json()["code"] == "expired"
    assert z.c.get(f"/v1/approvals/{apr['id']}", headers=hj).json()["status"] == "expired"
    assert z.c.get("/v1/approvals", headers=hj).json()["approvals"] == []
    assert z.core.transfers == []


def test_suspended_signatory_is_excluded(zenv):
    z = zenv
    org_id, hg, hj, ha = make_active_legal(z)
    z.suspended.add(3)
    r, _ = transfer_request(z, org_id, hg)
    apr = r.json()
    assert [a["clientId"] for a in z.alerts.of("signatory_approval_needed")] == [2]     # Agnes not alerted
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=ha, json={"pin": PIN})
    # A suspended member's session is refused before any module runs (app.main.member_ctx).
    assert r.status_code == 423 and r.json()["code"] == "suspended"
    # With two of three suspended, a 2-of-3 request cannot even start.
    z.suspended.add(2)
    r, _ = transfer_request(z, org_id, hg)
    assert r.status_code == 422 and r.json()["code"] == "not_enough_signatories"
    # A suspended initiator cannot start one.
    z.suspended.clear()
    z.suspended.add(1)
    assert transfer_request(z, org_id, hg)[0].status_code == 423   # refused by member_ctx


def test_rejected_when_quorum_unreachable_and_cancel(zenv):
    z = zenv
    org_id, hg, hj, ha = make_active_legal(z)
    apr = transfer_request(z, org_id, hg)[0].json()
    assert z.c.post(f"/v1/approvals/{apr['id']}/reject", headers=hj, json={"pin": PIN}).json()["status"] == "pending"
    assert z.c.post(f"/v1/approvals/{apr['id']}/reject", headers=ha, json={"pin": PIN}).json()["status"] == "rejected"
    apr2 = transfer_request(z, org_id, hg)[0].json()
    assert z.c.post(f"/v1/approvals/{apr2['id']}/cancel", headers=hj).status_code == 403
    assert z.c.post(f"/v1/approvals/{apr2['id']}/cancel", headers=hg).json()["status"] == "cancelled"
    assert z.core.transfers == []


def test_mandate_limit(zenv):
    z = zenv
    org_id, hg, hj, ha = make_active_legal(z)
    r, _ = transfer_request(z, org_id, ha, amount=60000)        # Agnes may sign up to 50,000
    assert r.status_code == 403 and r.json()["code"] == "over_mandate"
    apr = transfer_request(z, org_id, hg, amount=60000)[0].json()
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=ha, json={"pin": PIN})
    assert r.status_code == 403 and r.json()["code"] == "over_mandate"
    assert z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN}).json()["status"] == "executed"


def test_transfer_only_between_own_accounts_and_insufficient_funds(zenv):
    z = zenv
    org_id, hg, hj, _ = make_active_legal(z)
    org = institutions.org_row(org_id)
    r = z.c.post(f"/v1/institutions/{org_id}/requests", headers=hg, json={
        "action": "internal_transfer", "pin": PIN,
        "payload": {"fromAccountId": org["savings_id"], "toAccountId": 101, "amount": 1000}})   # Grace's own account
    assert r.status_code == 422 and r.json()["code"] == "bad_account"
    apr = transfer_request(z, org_id, hg, amount=900000)[0].json()
    r = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN}).json()
    assert r["status"] == "failed" and "Not enough" in r["error"]
    assert z.core.transfers == []


def test_share_purchase_approval_authorises_payment(zenv):
    z = zenv
    org_id, hg, hj, _ = make_active_legal(z)
    org = institutions.org_row(org_id)
    assert institutions.authorise_payment(1, "share_purchase", org["share_id"]) is False   # nothing approved yet
    r = z.c.post(f"/v1/institutions/{org_id}/requests", headers=hg,
                 json={"action": "share_purchase_from_savings", "pin": PIN, "payload": {"shares": 2}})
    apr = r.json()
    assert apr["amount"] == 100000
    done = z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN}).json()
    assert done["status"] == "executed"
    assert done["result"] | {"payBy": 0} == {"next": "payment", "purpose": "share_purchase", "targetId": org["share_id"],
                                             "amount": 100000, "shares": 2, "payBy": 0}
    assert institutions.authorise_payment(2, "share_purchase", org["share_id"]) is True
    assert institutions.authorise_payment(4, "share_purchase", org["share_id"]) is False
    # Deposits into the institution's savings: any signatory, single authorisation.
    assert institutions.authorise_payment(3, "institution_savings_deposit", org["savings_id"]) is True
    assert institutions.authorise_payment(4, "institution_savings_deposit", org["savings_id"]) is False
    assert institutions.authorise_payment(1, "institution_savings_deposit", 101) is None
    assert institutions.authorise_payment(1, "savings_deposit", org["savings_id"]) is None


def test_signatory_change_needs_approvals(zenv):
    z = zenv
    org_id, hg, hj, ha = make_active_legal(z)
    hp = enrol(z, 4)
    r = z.c.post(f"/v1/institutions/{org_id}/requests", headers=hg, json={
        "action": "signatory_change", "pin": PIN,
        "payload": {"add": [{"memberNo": "000000006"}], "remove": []}})
    assert r.status_code == 422 and r.json()["code"] == "minor"            # Tom is 16
    r = z.c.post(f"/v1/institutions/{org_id}/requests", headers=hg, json={
        "action": "signatory_change", "pin": PIN,
        "payload": {"add": [{"memberNo": "000000004", "title": "treasurer"}], "remove": [3]}})
    apr = r.json()
    assert apr["status"] == "pending"
    assert z.c.get(f"/v1/institutions/{org_id}", headers=hp).status_code == 404
    assert z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hj, json={"pin": PIN}).json()["status"] == "executed"
    det = z.c.get(f"/v1/institutions/{org_id}", headers=hp).json()
    assert det["myRole"]["signatory"] is True
    assert z.c.get(f"/v1/institutions/{org_id}", headers=ha).status_code == 404    # Agnes removed
    cid = institutions.org_row(org_id)["fineract_client_id"]
    rows = {r["signatory_client_id"]: r for r in z.core.datatables[("m_signatory", cid)]}
    assert rows[3]["active"] is False and rows[3]["ended_on"] and rows[4]["active"] is True
    assert rows[4]["role"] == "treasurer" and rows[4]["full_name"]
    # Removing below the mandate is refused.
    r = z.c.post(f"/v1/institutions/{org_id}/requests", headers=hg, json={
        "action": "signatory_change", "pin": PIN, "payload": {"remove": [2, 4]}})
    assert r.status_code == 422 and r.json()["code"] == "not_enough_signatories"


def test_informal_group_flow(zenv):
    z = zenv
    hg, hj, ha, hp = enrol(z, 1), enrol(z, 2), enrol(z, 3), enrol(z, 4)
    r = z.c.post("/v1/institutions", headers=hg, json={
        "kind": "informal", "category": "savings_group", "name": "Ntinda Fellowship Savers",
        "signatories": [{"clientId": 2, "title": "treasurer"}],
        "members": [{"clientId": 3}, {"memberNo": "000000004"}],
        "documents": [doc("constitution"), doc("resolution")]})
    assert r.status_code == 200, r.text
    org = r.json()
    gid = org["fineractGroupId"]
    assert org["fineractClientId"] is None
    assert sorted(z.core.groups[gid]["clientMembers"]) == [1, 2, 3, 4] and z.core.groups[gid]["active"] is False
    assert [d["entity"] for d in z.core.documents] == ["groups", "groups"]
    assert z.core.datatables[("m_group_profile", gid)][0]["institution_kind"] == "informal"
    assert {s["signatory_client_id"] for s in z.core.datatables[("m_group_signatory", gid)]} == {1, 2}
    assert "beneficial_owners_incomplete" not in z.c.get(f"/v1/admin/institutions/{org['id']}", headers=STAFF_H).json()["flags"]

    det = z.c.post(f"/v1/admin/institutions/{org['id']}/approve", headers=STAFF_H, json={}).json()
    assert det["status"] == "active" and det["shareId"] is None
    assert z.core.groups[gid]["active"] is True
    sav = z.core.savings[det["savingsId"]]
    assert sav["groupId"] == gid and "clientId" not in sav and sav["status"] == "Active"
    # Group members may contribute; outsiders may not.
    assert institutions.authorise_payment(4, "institution_savings_deposit", det["savingsId"]) is True
    assert institutions.authorise_payment(5, "institution_savings_deposit", det["savingsId"]) is False
    # Fineract cannot transfer out of a group savings account: not offered.
    r = z.c.post(f"/v1/institutions/{org['id']}/requests", headers=hg, json={
        "action": "internal_transfer", "pin": PIN, "payload": {}})
    assert r.status_code == 422 and r.json()["code"] == "unsupported_action"
    # A plain member is not a signatory.
    r = z.c.post(f"/v1/institutions/{org['id']}/requests", headers=hp, json={
        "action": "signatory_change", "pin": PIN, "payload": {"add": [{"clientId": 3}]}})
    assert r.status_code == 403 and r.json()["code"] == "not_signatory"
    r = z.c.post(f"/v1/institutions/{org['id']}/requests", headers=hj, json={
        "action": "signatory_change", "pin": PIN, "payload": {"add": [{"clientId": 3}]}})
    apr = r.json()
    assert z.c.post(f"/v1/approvals/{apr['id']}/approve", headers=hg, json={"pin": PIN}).json()["status"] == "executed"
    assert z.c.get(f"/v1/institutions/{org['id']}", headers=ha).json()["myRole"]["signatory"] is True


def test_registration_validation(zenv):
    z = zenv
    hg = enrol(z, 1)
    bad = [
        (legal_body(signatories=[{"memberNo": "000000005"}]), "not_active"),
        (legal_body(signatories=[{"memberNo": "000000006"}]), "minor"),
        (legal_body(signatories=[{"memberNo": "000000099"}]), "member_not_found"),
        (legal_body(signatories=[], approvalsRequired=2), "not_enough_signatories"),
        (legal_body(registrationNo=None), "registration_no_required"),
        (legal_body(category="fellowship"), "bad_category"),
        (legal_body(documents=[doc("certificate", b"not a pdf")]), "bad_document"),
        (legal_body(documents=[doc("selfie")]), "bad_document"),
    ]
    for body, code in bad:
        r = z.c.post("/v1/institutions", headers=hg, json=body)
        assert r.status_code == 422 and r.json()["code"] == code, (code, r.text)
    assert z.core.created_clients == [] and z.core.documents == []
    z.suspended.add(1)
    r = z.c.post("/v1/institutions", headers=hg, json=legal_body())
    assert r.status_code == 423 and r.json()["code"] == "suspended"   # refused by member_ctx
    z.suspended.clear()
    hg = enrol(z, 1)                 # the suspension ended the old session: sign in again
    # Missing documents block approval unless staff explicitly override; signatories never.
    org = z.c.post("/v1/institutions", headers=hg, json=legal_body(documents=[doc("certificate")])).json()
    r = z.c.post(f"/v1/admin/institutions/{org['id']}/approve", headers=STAFF_H, json={})
    assert r.status_code == 422 and "missing documents" in r.json()["message"]
    hp = enrol(z, 4)
    r = z.c.post(f"/v1/institutions/{org['id']}/documents", headers=hp, json=doc("constitution"))
    assert r.status_code == 404
    r = z.c.post(f"/v1/institutions/{org['id']}/documents", headers=hg, json=doc("constitution"))
    assert [d["kind"] for d in r.json()["documents"]] == ["certificate", "constitution"]
    r = z.c.post(f"/v1/admin/institutions/{org['id']}/approve", headers=STAFF_H,
                 json={"override": ["missing_documents"]})
    assert r.status_code == 200 and "missing_documents" in r.json()["flags"]


def test_staff_permissions_and_suspension(zenv):
    z = zenv
    org_id, hg, hj, _ = make_active_legal(z)
    viewer = {"X-Staff-Authorization": VIEWER}
    assert z.c.get("/v1/admin/institutions").status_code == 401
    assert z.c.get("/v1/admin/institutions", headers=viewer).status_code == 200
    for path in ("suspend", "reject"):
        r = z.c.post(f"/v1/admin/institutions/{org_id}/{path}", headers=viewer, json={"reason": "test reason"})
        assert r.status_code == 403
    r = z.c.post(f"/v1/admin/institutions/{org_id}/signatories", headers=viewer,
                 json={"remove": [3], "reason": "resolution"})
    assert r.status_code == 403
    assert z.c.post("/v1/admin/institutions", headers=viewer, json=legal_body()).status_code == 403

    apr = transfer_request(z, org_id, hg)[0].json()
    r = z.c.post(f"/v1/admin/institutions/{org_id}/suspend", headers=STAFF_H, json={"reason": "dispute between directors"})
    assert r.json()["status"] == "suspended"
    assert z.c.get(f"/v1/approvals/{apr['id']}", headers=hg).json()["status"] == "cancelled"
    assert transfer_request(z, org_id, hg)[0].status_code == 423
    org = institutions.org_row(org_id)
    assert institutions.authorise_payment(1, "institution_savings_deposit", org["savings_id"]) is False
    r = z.c.post(f"/v1/admin/institutions/{org_id}/reinstate", headers=STAFF_H, json={"reason": "resolved"})
    assert r.json()["status"] == "active"

    # Staff signatory change (on a resolution) bypasses the N-of-M flow, and is audited.
    r = z.c.post(f"/v1/admin/institutions/{org_id}/signatories", headers=STAFF_H,
                 json={"add": [{"clientId": 4, "title": "chair"}], "remove": [3], "approvalsRequired": 3,
                       "reason": "board resolution 2026-12-01"})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["signatories"]) == [1, 2, 4] and r.json()["approvalsRequired"] == 3
    r = z.c.post(f"/v1/admin/institutions/{org_id}/signatories", headers=STAFF_H,
                 json={"remove": [4], "reason": "resignation"})
    assert r.status_code == 422          # would leave 2 signatories for a 3-signature mandate


def test_beneficial_owner_and_sync_flags(zenv):
    z = zenv
    hg = enrol(z, 1)
    enrol(z, 2)
    z.core.fail_datatables = True
    org = z.c.post("/v1/institutions", headers=hg, json=legal_body(beneficialOwners=[])).json()
    assert org["status"] == "submitted"          # the workflow continues; staff see the flag
    flags = z.c.get(f"/v1/admin/institutions/{org['id']}", headers=STAFF_H).json()["flags"]
    assert {"beneficial_owners_incomplete", "core_sync_failed"} <= set(flags)
    assert z.c.get("/v1/admin/institutions?flag=core_sync_failed", headers=STAFF_H).json()["total"] == 1
    z.core.fail_datatables = False
    r = z.c.put(f"/v1/admin/institutions/{org['id']}/beneficial-owners", headers=STAFF_H, json={"beneficialOwners": [
        {"name": "Grace Nakato", "idNumber": "CM90010123ABCD", "nationality": "ug", "ownershipPct": 100}]})
    assert r.status_code == 200 and r.json()["beneficialOwners"][0]["nationality"] == "UG"
    flags = z.c.get(f"/v1/admin/institutions/{org['id']}", headers=STAFF_H).json()["flags"]
    assert "beneficial_owners_incomplete" not in flags
    r = z.c.put(f"/v1/admin/institutions/{org['id']}/beneficial-owners", headers=STAFF_H, json={"beneficialOwners": [
        {"name": "A Person", "idNumber": "X123", "nationality": "UG", "ownershipPct": 70},
        {"name": "B Person", "idNumber": "Y123", "nationality": "UG", "ownershipPct": 40}]})
    assert r.status_code == 422


def test_dormant_flag_job(zenv):
    z = zenv
    org_id, *_ = make_active_legal(z)
    institutions._exec("UPDATE institutions_orgs SET last_txn_date='2020-01-01' WHERE id=?", (org_id,))
    assert "dormant" in z.c.get(f"/v1/admin/institutions/{org_id}", headers=STAFF_H).json()["flags"]
    z.core.post_txn(institutions.org_row(org_id)["savings_id"], 1000, True)
    asyncio.run(institutions.refresh_activity())
    assert "dormant" not in z.c.get(f"/v1/admin/institutions/{org_id}", headers=STAFF_H).json()["flags"]
    assert any(j.name == "institutions_activity" for j in institutions.JOBS)


def test_payments_authoriser_registration(monkeypatch):
    registered = []
    fake = types.ModuleType("app.routers.payments")
    fake.register_target_authoriser = registered.append
    monkeypatch.setitem(sys.modules, "app.routers.payments", fake)
    assert institutions._register_authoriser() is True
    assert children._register_authoriser() is True
    assert registered == [institutions.authorise_payment, children.authorise_payment]
    monkeypatch.delitem(sys.modules, "app.routers.payments")
    # Without the payments module (not merged yet) registration is skipped and the gateway still starts.
    import importlib.util
    if importlib.util.find_spec("app.routers.payments") is None:
        assert institutions._register_authoriser() is False


def test_routes_mounted():
    paths = {r.path for r in main.app.routes}
    for p in ("/v1/institutions", "/v1/institutions/{org_id}", "/v1/institutions/{org_id}/requests",
              "/v1/institutions/{org_id}/statement", "/v1/approvals", "/v1/approvals/{approval_id}/approve",
              "/v1/approvals/{approval_id}/reject", "/v1/admin/institutions", "/v1/admin/institutions/{org_id}/approve",
              "/v1/children", "/v1/children/{child_id}", "/v1/admin/children", "/v1/admin/children/{child_id}/verify"):
        assert p in paths, p
