"""Payments: intents, posting to Fineract, provider adapters (mocked httpx transports, no network)."""

import asyncio
import base64
import json
import logging
import os
import sqlite3

import httpx
import pytest

os.environ.update(FINERACT_URL="http://core", FINERACT_USER="svc", FINERACT_PASSWORD="x")

from fastapi.testclient import TestClient  # noqa: E402

from app import main, payments, scheme  # noqa: E402
from app.fineract import Fineract  # noqa: E402
from app.payments import posting  # noqa: E402
from app.payments.airtel import AirtelProvider, signature  # noqa: E402
from app.payments.bank import BankTransferProvider  # noqa: E402
from app.payments.card import FlutterwaveProvider  # noqa: E402
from app.payments.mock import MockProvider  # noqa: E402
from app.payments.mtn import MtnProvider  # noqa: E402
from app.routers import payments as pay_router  # noqa: E402
from app.store import Store  # noqa: E402

DEVICE = "d" * 43
TELLER = "Basic " + base64.b64encode(b"teller:secret").decode()
ADMIN = "Basic " + base64.b64encode(b"admin:secret").decode()
GRACE_MTN = "0772441203"
GRACE_AIRTEL = "0752441203"

SCHEME = {"fineract": {"joiningFeeChargeId": 11, "annualSubscriptionChargeId": 12, "savingsProductId": 1,
                       "childSavingsProductId": 3, "shareProductIdOrdinary": 21, "shareProductIdFounder": 22,
                       "paymentTypeIds": {"mtn": 5, "airtel": 6, "card": 7, "bank": 8}}}


def err(status, msg):
    return httpx.Response(status, json={"errors": [{"defaultUserMessage": msg}]})


class FakeCore:
    """Enough of Fineract for payments: savings deposits (externalId UNIQUE, as in Fineract), client
    charges + paycharge, share accounts (apply/approve additional shares, approve/activate)."""

    def __init__(self):
        self.clients = {
            1: {"id": 1, "accountNo": "000000001", "firstname": "Grace", "displayName": "Grace Nakato",
                "officeId": 1, "mobileNo": "+256772441203", "active": True},
            2: {"id": 2, "accountNo": "000000002", "firstname": "James", "displayName": "James Okello",
                "officeId": 1, "active": True},
            3: {"id": 3, "accountNo": "000000003", "firstname": "Tendo", "displayName": "Tendo N.",
                "officeId": 1, "active": True},
        }
        self.savings = {1: {"clientId": 1, "product": 1, "balance": 0},
                        2: {"clientId": 2, "product": 1, "balance": 0},
                        3: {"clientId": 3, "product": 3, "balance": 0}}
        self.sav_txns: dict[int, dict] = {}          # id -> {savingsId, amount, externalId, body}
        self.charges = {41: {"id": 41, "clientId": 1, "chargeId": 11, "amount": 50000, "paid": 0},
                        42: {"id": 42, "clientId": 1, "chargeId": 12, "amount": 20000, "paid": 0}}
        self.client_txns: dict[int, dict] = {}
        self.shares = {31: {"clientId": 1, "productId": 21, "status": "active", "price": 50000,
                            "purchases": [{"id": 1, "n": 2, "state": "approved"}]},
                       32: {"clientId": 2, "productId": 21, "status": "pending", "price": 50000,
                            "purchases": [{"id": 2, "n": 1, "state": "applied"}]}}
        self.next_share_txn = 100
        self.next_id = 500
        self.maker_checker: set[str] = set()
        self.held: list[tuple[str, callable]] = []
        self.timeout_after: set[str] = set()     # apply the command, then time out (outcome unknown)
        self.timeout_before: set[str] = set()    # time out without applying
        self.posts: list[tuple[str, dict]] = []
        self.delay = 0.0                          # > 0: every call yields, so concurrent requests interleave

    async def ahandler(self, request: httpx.Request) -> httpx.Response:
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.handler(request)

    # ---- helpers
    def nid(self):
        self.next_id += 1
        return self.next_id

    def approve_all(self):
        for _, fn in self.held:
            fn()
        self.held.clear()

    def run(self, kind, fn):
        """Execute a write, honouring maker-checker and injected timeouts."""
        if kind in self.timeout_before:
            self.timeout_before.discard(kind)
            raise httpx.ReadTimeout("timeout")
        if kind in self.maker_checker:
            self.held.append((kind, fn))
            return httpx.Response(200, json={"commandId": 900 + len(self.held)})
        res = fn()
        if kind in self.timeout_after:
            self.timeout_after.discard(kind)
            raise httpx.ReadTimeout("timeout")
        return res

    def sav_json(self, sid):
        s = self.savings[sid]
        return {"id": sid, "accountNo": f"00000000{sid}", "clientId": s["clientId"], "savingsProductId": s["product"],
                "status": {"value": "Active", "active": True}, "currency": {"code": "UGX"},
                "summary": {"accountBalance": s["balance"], "availableBalance": s["balance"]}}

    def share_json(self, aid):
        a = self.shares[aid]
        approved = sum(p["n"] for p in a["purchases"] if p["state"] == "approved")
        pending = sum(p["n"] for p in a["purchases"] if p["state"] == "applied")
        return {"id": aid, "clientId": a["clientId"], "productId": a["productId"], "currentMarketPrice": a["price"],
                "status": {"active": a["status"] == "active", "submittedAndPendingApproval": a["status"] == "pending",
                           "approved": a["status"] == "approved"},
                "summary": {"totalApprovedShares": approved, "totalPendingForApprovalShares": pending},
                "purchasedShares": [{"id": p["id"], "numberOfShares": p["n"], "purchasedPrice": a["price"],
                                     "type": {"code": "purchasedSharesType.purchased"},
                                     "status": {"code": f"purchasedSharesStatusType.{p['state']}"}}
                                    for p in a["purchases"]]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q, m = request.url.path, request.url.params, request.method
        body = json.loads(request.content) if request.content else {}
        parts = path.strip("/").split("/")
        if path == "/authentication":
            users = {("teller", "secret"): ["UPDATE_CLIENT", "READ_CLIENT"], ("admin", "secret"): ["ALL_FUNCTIONS"]}
            perms = users.get((body.get("username"), body.get("password")))
            if perms is None:
                return httpx.Response(401, json={})
            return httpx.Response(200, json={"authenticated": True, "username": body["username"], "permissions": perms})
        if parts[0] == "clients":
            cid = int(parts[1])
            if len(parts) == 2:
                return httpx.Response(200, json=self.clients[cid])
            if parts[2] == "accounts":
                return httpx.Response(200, json={
                    "savingsAccounts": [{"id": i, "productId": s["product"], "status": {"active": True}}
                                        for i, s in self.savings.items() if s["clientId"] == cid],
                    "shareAccounts": [{"id": i, "status": {"active": a["status"] == "active"}}
                                      for i, a in self.shares.items() if a["clientId"] == cid]})
            if parts[2] == "charges" and len(parts) == 3:
                items = [{"id": c["id"], "chargeId": c["chargeId"], "amount": c["amount"],
                          "amountOutstanding": c["amount"] - c["paid"], "isPaid": c["paid"] >= c["amount"],
                          "isWaived": False, "dueDate": c.get("dueDate", [2026, 12, 1])}
                         for c in self.charges.values() if c["clientId"] == cid]
                return httpx.Response(200, json={"totalFilteredRecords": len(items), "pageItems": items})
            if parts[2] == "charges":
                ch = self.charges[int(parts[3])]
                if m == "GET":
                    return httpx.Response(200, json={"id": ch["id"], "chargeId": ch["chargeId"],
                                                     "amountOutstanding": ch["amount"] - ch["paid"],
                                                     "isPaid": ch["paid"] >= ch["amount"], "isWaived": False})
                assert q["command"] == "paycharge"
                assert set(body) <= {"amount", "transactionDate", "dateFormat", "locale", "paymentTypeId",
                                     "receiptNumber", "externalId"}
                self.posts.append(("paycharge", body))

                def pay():
                    if any(t["externalId"] == body["externalId"] for t in self.client_txns.values()):
                        return err(403, "duplicate external id")
                    if body["amount"] > ch["amount"] - ch["paid"]:
                        return err(400, "amount exceeds outstanding")
                    ch["paid"] += body["amount"]
                    tid = self.nid()
                    self.client_txns[tid] = {"externalId": body["externalId"], "clientId": cid, "body": body}
                    return httpx.Response(200, json={"resourceId": ch["id"], "subResourceId": tid,
                                                     "transactionId": str(tid), "clientId": cid})
                return self.run("paycharge", pay)
            if parts[2] == "transactions" and parts[3] == "external-id":
                for tid, t in self.client_txns.items():
                    if t["externalId"] == parts[4] and t["clientId"] == cid:
                        return httpx.Response(200, json={"id": tid, "reversed": False})
                return err(404, "not found")
        if parts[0] == "savingsaccounts":
            sid = int(parts[1])
            if sid not in self.savings:
                return err(404, "not found")
            if len(parts) == 2:
                return httpx.Response(200, json=self.sav_json(sid))
            if parts[2:4] == ["transactions", "external-id"]:
                for tid, t in self.sav_txns.items():
                    if t["externalId"] == parts[4] and t["savingsId"] == sid:
                        return httpx.Response(200, json={"id": tid, "reversed": False})
                return err(404, "not found")
            assert m == "POST" and q["command"] == "deposit"
            self.posts.append(("deposit", body))

            def deposit():
                if any(t["externalId"] == body.get("externalId") for t in self.sav_txns.values()):
                    return err(403, "duplicate external id")      # uk_m_sat_external_id
                tid = self.nid()
                self.sav_txns[tid] = {"savingsId": sid, "amount": body["transactionAmount"],
                                      "externalId": body.get("externalId"), "body": body}
                self.savings[sid]["balance"] += body["transactionAmount"]
                return httpx.Response(200, json={"resourceId": tid, "savingsId": sid})
            return self.run("deposit", deposit)
        if parts[:2] == ["accounts", "share"]:
            aid = int(parts[2])
            a = self.shares[aid]
            if m == "GET":
                return httpx.Response(200, json=self.share_json(aid))
            cmd = q["command"]
            self.posts.append((cmd, body))

            def do():
                if cmd == "applyadditionalshares":
                    assert a["status"] == "active"
                    self.next_share_txn += 1
                    a["purchases"].append({"id": self.next_share_txn, "n": body["requestedShares"], "state": "applied"})
                    return httpx.Response(200, json={"resourceId": aid,
                                                      "changes": {"additionalshares": self.next_share_txn}})
                if cmd == "approveadditionalshares":
                    for r in body["requestedShares"]:
                        p = next(p for p in a["purchases"] if p["id"] == r["id"])
                        assert p["state"] == "applied", "approving twice"
                        p["state"] = "approved"
                    return httpx.Response(200, json={"resourceId": aid})
                if cmd == "approve":
                    assert a["status"] == "pending"
                    a["status"] = "approved"
                    for p in a["purchases"]:
                        p["state"] = "approved"
                    return httpx.Response(200, json={"resourceId": aid})
                if cmd == "activate":
                    assert a["status"] == "approved"
                    a["status"] = "active"
                    return httpx.Response(200, json={"resourceId": aid})
                raise AssertionError(cmd)
            return self.run(cmd, do)
        return httpx.Response(404, json={})

    # ---- assertions helpers
    def deposits(self):
        return list(self.sav_txns.values())


@pytest.fixture
def env(tmp_path, monkeypatch):
    cfg = tmp_path / "scheme.json"
    cfg.write_text(json.dumps(SCHEME))
    monkeypatch.setenv("SCHEME_CONFIG", str(cfg))
    scheme.reset_cache()
    posting.reset_settings()
    payments.reset()
    for ch in payments.CHANNELS:
        payments.set_provider(ch, MockProvider(ch))
    core = FakeCore()
    main.configure(Store(str(tmp_path / "g.sqlite3")),
                   Fineract("http://core", "default", "svc", "x", transport=httpx.MockTransport(core.ahandler)))
    main._client_locks.clear()
    main._ip_hits.clear()
    posting._locks.clear()
    pay_router._callback_hits.clear()
    pay_router._create_hits.clear()
    yield TestClient(main.app), core
    pay_router._authorisers.clear()
    scheme.reset_cache()
    payments.reset()


def enrol(c, client_id=1, member_no="000000001", pin="4826"):
    code = c.post(f"/v1/admin/members/{client_id}/activation", headers={"X-Staff-Authorization": TELLER}).json()["code"]
    r = c.post("/v1/auth/activate", json={"memberNo": member_no, "code": code, "pin": pin, "deviceKey": DEVICE})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}", "X-Device-Key": DEVICE}


_n = [0]


def pay(c, h, **kw):
    _n[0] += 1
    body = {"purpose": "savings_deposit", "targetId": 1, "amount": 20000, "channel": "mtn", "payer": GRACE_MTN,
            "idempotencyKey": f"key-{_n[0]:06d}", **kw}
    return c.post("/v1/payments", json=body, headers=h)


def mock(channel="mtn") -> MockProvider:
    return payments.provider(channel)


def age(intent_id, **fields):
    posting.update(intent_id, **fields)


# ---------------------------------------------------------------- happy path & basic statuses

def test_savings_deposit_posted_once_after_provider_confirms(env):
    c, core = env
    h = enrol(c)
    r = pay(c, h)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["status"] == "pending" and p["reference"].startswith("ZCS-") and p["payer"] == "256772•••203"
    assert core.deposits() == []                          # nothing before confirmation
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "posted"
    assert p["receiptNo"].startswith("RCP-") and p["receiptNo"].endswith("-000001")
    [dep] = core.deposits()
    assert dep["amount"] == 20000 and core.savings[1]["balance"] == 20000
    assert dep["body"]["receiptNumber"] == p["reference"] == dep["externalId"]
    assert dep["body"]["paymentTypeId"] == 5
    # Polling again, or the poller, never posts again.
    c.get(f"/v1/payments/{p['id']}", headers=h)
    asyncio.run(posting.poll_once())
    assert len(core.deposits()) == 1
    listed = c.get("/v1/payments", headers=h).json()
    assert listed["total"] == 1 and listed["items"][0]["status"] == "posted"


def test_receipt_numbers_are_sequential(env):
    c, _ = env
    h = enrol(c)
    nos = []
    for _ in range(3):
        p = pay(c, h).json()
        nos.append(c.get(f"/v1/payments/{p['id']}", headers=h).json()["receiptNo"])
    assert [n[-6:] for n in nos] == ["000001", "000002", "000003"]


def test_failed_payment_creates_no_balance(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441000").json()
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "failed" and p["failureReason"]
    asyncio.run(posting.poll_once())
    assert core.deposits() == [] and core.savings[1]["balance"] == 0
    # An explicit post attempt on a failed intent does nothing.
    assert asyncio.run(posting.post_intent(p["id"]))["status"] == "failed"
    assert core.deposits() == []


def test_reversed_before_posting_creates_no_balance(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441555").json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "reversed"
    assert core.deposits() == []


def test_reversal_after_posting_is_flagged_for_staff(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h).json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "posted"
    row = posting.get(p["id"])
    posting.apply_status(row, payments.ProviderStatus("reversed"), "callback")
    d = c.get(f"/v1/admin/payments/{p['id']}", headers={"X-Staff-Authorization": ADMIN}).json()
    assert d["status"] == "posted" and d["reversalFlag"] is True


def test_pending_then_succeeded_via_poller(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441999").json()            # stays pending
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "pending"
    mock().set_outcome(posting.get(p["id"])["provider_ref"], "succeeded")
    age(p["id"], last_checked_at=0)
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "posted"
    assert len(core.deposits()) == 1


def test_stale_pending_is_expired_after_final_check(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441999").json()
    age(p["id"], expires_at=0, last_checked_at=0)
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "expired"
    # A late provider confirmation is still real money: it is posted.
    mock().set_outcome(posting.get(p["id"])["provider_ref"], "succeeded")
    asyncio.run(posting.refresh_intent(p["id"], "callback"))
    assert posting.get(p["id"])["status"] == "posted" and len(core.deposits()) == 1


def test_idempotency_replay_and_conflict(env):
    c, core = env
    h = enrol(c)
    body = {"purpose": "savings_deposit", "targetId": 1, "amount": 20000, "channel": "mtn", "payer": GRACE_MTN,
            "idempotencyKey": "same-key-123"}
    a = c.post("/v1/payments", json=body, headers=h).json()
    b = c.post("/v1/payments", json=body, headers=h).json()
    assert a["id"] == b["id"]
    r = c.post("/v1/payments", json={**body, "amount": 30000}, headers=h)
    assert r.status_code == 409


# ---------------------------------------------------------------- duplicates and concurrency

async def _concurrent_callbacks(intent_id, n=3):
    row = posting.get(intent_id)
    m = mock()
    raw = json.dumps({"ref": row["provider_ref"]}).encode()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://gw") as ac:
        rs = await asyncio.gather(*[
            ac.post("/v1/payments/callbacks/mtn", content=raw,
                    headers={"X-Mock-Signature": m.sign(raw), "Content-Type": "application/json"})
            for _ in range(n)])
    return rs


def test_duplicate_concurrent_callbacks_credit_exactly_once(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h).json()
    core.delay = 0.02
    rs = asyncio.run(_concurrent_callbacks(p["id"], 3))
    assert [r.status_code for r in rs] == [200, 200, 200]
    assert posting.get(p["id"])["status"] == "posted"
    assert len(core.deposits()) == 1 and core.savings[1]["balance"] == 20000
    # ... and three more later (provider retries) change nothing.
    asyncio.run(_concurrent_callbacks(p["id"], 3))
    assert len(core.deposits()) == 1
    assert len([x for x in core.posts if x[0] == "deposit"]) == 1


def test_concurrent_post_intent_calls_post_once(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441999").json()
    posting.update(p["id"], status="succeeded")
    core.delay = 0.02

    async def go():
        return await asyncio.gather(*[posting.post_intent(p["id"]) for _ in range(5)])
    results = asyncio.run(go())
    assert {r["status"] for r in results} == {"posted"}
    assert len(core.deposits()) == 1


def test_db_claim_blocks_a_second_poster(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441999").json()
    posting.update(p["id"], status="succeeded")
    assert posting._claim(p["id"], "other-process")          # someone else is posting
    assert asyncio.run(posting.post_intent(p["id"]))["status"] == "succeeded"
    assert core.deposits() == []


def test_unique_constraints_enforced_by_database(env):
    c, _ = env
    h = enrol(c)
    a = pay(c, h).json()
    b = pay(c, h).json()
    c.get(f"/v1/payments/{a['id']}", headers=h)
    ra = posting.get(a["id"])
    with pytest.raises(sqlite3.IntegrityError):
        posting.update(b["id"], provider_ref=ra["provider_ref"])
    with pytest.raises(sqlite3.IntegrityError):
        posting.update(b["id"], fineract_txn_id=ra["fineract_txn_id"])
    with pytest.raises(sqlite3.IntegrityError):
        posting.update(b["id"], reference=ra["reference"])


def test_timeout_after_fineract_applied_does_not_double_post(env):
    c, core = env
    h = enrol(c)
    core.timeout_after.add("deposit")                         # Fineract posts, the response is lost
    p = pay(c, h).json()
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "post_failed" and p["receiptNo"] is None
    assert len(core.deposits()) == 1
    age(p["id"], next_attempt_at=0)
    asyncio.run(posting.poll_once())
    row = posting.get(p["id"])
    assert row["status"] == "posted"
    [(tid, dep)] = core.sav_txns.items()
    assert row["fineract_txn_id"] == tid
    assert len([x for x in core.posts if x[0] == "deposit"]) == 1   # found by externalId, not re-posted


def test_timeout_before_fineract_applied_is_retried(env):
    c, core = env
    h = enrol(c)
    core.timeout_before.add("deposit")
    p = pay(c, h).json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "post_failed"
    assert core.deposits() == []
    age(p["id"], next_attempt_at=0)
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "posted" and len(core.deposits()) == 1


def test_post_retries_back_off_and_give_up(env, monkeypatch):
    c, core = env
    monkeypatch.setenv("PAYMENTS_MAX_POST_ATTEMPTS", "2")
    posting.reset_settings()
    h = enrol(c)
    scheme.save({"fineract": {"paymentTypeIds": {"mtn": None}}})      # misconfigured: refuse, never guess
    p = pay(c, h).json()
    c.get(f"/v1/payments/{p['id']}", headers=h)
    row = posting.get(p["id"])
    assert row["status"] == "post_failed" and "payment type" in row["failure_reason"]
    assert row["next_attempt_at"] > posting.now()
    age(p["id"], next_attempt_at=0)
    asyncio.run(posting.poll_once())
    row = posting.get(p["id"])
    assert row["post_attempts"] == 2 and row["next_attempt_at"] is None    # gave up: staff recheck
    scheme.save({"fineract": {"paymentTypeIds": {"mtn": 5}}})
    r = c.post(f"/v1/admin/payments/{p['id']}/recheck", headers={"X-Staff-Authorization": ADMIN})
    assert r.status_code == 200 and r.json()["status"] == "posted"
    assert len(core.deposits()) == 1


# ---------------------------------------------------------------- maker-checker

def test_maker_checker_pending_is_never_reported_posted(env):
    c, core = env
    core.maker_checker.add("deposit")
    h = enrol(c)
    p = pay(c, h).json()
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "posted_pending_approval" and p["receiptNo"] is None
    assert core.deposits() == []
    asyncio.run(posting.poll_once())
    age(p["id"], last_checked_at=0)
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "posted_pending_approval"
    assert len(core.held) == 1                                 # never re-submitted while waiting
    core.approve_all()                                         # checker approves in Fineract
    age(p["id"], last_checked_at=0)
    asyncio.run(posting.poll_once())
    row = posting.get(p["id"])
    assert row["status"] == "posted" and row["receipt_no"]
    assert len(core.deposits()) == 1


def test_maker_checker_share_purchase_two_steps(env):
    c, core = env
    core.maker_checker.add("applyadditionalshares")
    h = enrol(c)
    p = pay(c, h, purpose="share_purchase", targetId=31, amount=100000).json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "posted_pending_approval"
    core.approve_all()                                         # apply approved -> purchase 'applied'
    age(p["id"], last_checked_at=0)
    asyncio.run(posting.poll_once())
    row = posting.get(p["id"])
    assert row["status"] == "posted"
    assert [pp for pp in core.shares[31]["purchases"] if pp["id"] == row["fineract_txn_id"]][0]["state"] == "approved"


# ---------------------------------------------------------------- shares, fees, ownership

def test_share_purchase_rules_and_posting(env):
    c, core = env
    h = enrol(c)
    r = pay(c, h, purpose="share_purchase", targetId=31, amount=75000)
    assert r.status_code == 422 and r.json()["code"] == "bad_amount"            # not a multiple of 50,000
    r = pay(c, h, purpose="share_purchase", targetId=31, amount=99 * 50000)
    assert r.status_code == 422 and r.json()["code"] == "over_share_limit"      # holds 2, max 100
    assert "98" in r.json()["message"]
    p = pay(c, h, purpose="share_purchase", targetId=31, amount=150000).json()
    assert p["shares"] == 3
    # In-flight purchases count toward the limit.
    r = pay(c, h, purpose="share_purchase", targetId=31, amount=96 * 50000)
    assert r.json()["code"] == "over_share_limit"
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "posted"
    cmds = [x[0] for x in core.posts]
    assert cmds == ["applyadditionalshares", "approveadditionalshares"]
    assert core.posts[0][1]["requestedShares"] == 3
    assert sum(pp["n"] for pp in core.shares[31]["purchases"] if pp["state"] == "approved") == 5


def test_share_purchase_timeout_after_apply_does_not_apply_twice(env):
    c, core = env
    core.timeout_after.add("applyadditionalshares")
    h = enrol(c)
    p = pay(c, h, purpose="share_purchase", targetId=31, amount=50000).json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "post_failed"
    age(p["id"], next_attempt_at=0)
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "posted"
    assert [x[0] for x in core.posts].count("applyadditionalshares") == 1
    assert len(core.shares[31]["purchases"]) == 2


def test_first_share_subscription_approves_and_activates_the_application(env):
    c, core = env
    h = enrol(c, client_id=2, member_no="000000002")
    r = pay(c, h, purpose="share_purchase", targetId=32, amount=100000, payer="0772000111")
    assert r.status_code == 422                                # application is for 1 share
    p = pay(c, h, purpose="share_purchase", targetId=32, amount=50000, payer="0772000111").json()
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "posted"
    assert [x[0] for x in core.posts] == ["approve", "activate"]
    assert core.shares[32]["status"] == "active" and posting.get(p["id"])["fineract_txn_id"] == 2


def test_joining_fee_must_be_exact_and_pays_the_client_charge(env):
    c, core = env
    h = enrol(c)
    r = pay(c, h, purpose="joining_fee", targetId=None, amount=40000)
    assert r.status_code == 422 and "50,000" in r.json()["message"]
    p = pay(c, h, purpose="joining_fee", targetId=None, amount=50000).json()
    assert p["targetType"] == "charge" and p["targetId"] == 41
    r = pay(c, h, purpose="joining_fee", targetId=None, amount=50000)
    assert r.status_code == 409 and r.json()["code"] == "payment_in_progress"
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "posted"
    [(name, body)] = core.posts
    assert name == "paycharge" and body["amount"] == 50000 and body["receiptNumber"] == p["reference"]
    assert body["paymentTypeId"] == 5 and core.charges[41]["paid"] == 50000
    assert core.savings[1]["balance"] == 0                     # kept separate from savings
    r = pay(c, h, purpose="joining_fee", targetId=None, amount=50000)
    assert r.status_code == 409 and r.json()["code"] == "nothing_due"


def test_subscription_paid_elsewhere_meanwhile_is_not_overpaid(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, purpose="annual_subscription", targetId=None, amount=20000, payer="0772441999").json()
    core.charges[42]["paid"] = 20000                           # paid at the branch in the meantime
    mock().set_outcome(posting.get(p["id"])["provider_ref"], "succeeded")
    asyncio.run(posting.refresh_intent(p["id"]))
    row = posting.get(p["id"])
    assert row["status"] == "post_failed" and "outstanding" in row["failure_reason"]
    assert not [x for x in core.posts if x[0] == "paycharge"]


def test_subscription_pays_oldest_charge_and_raises_current_on_demand(env, monkeypatch):
    c, core = env
    h = enrol(c)
    core.charges[43] = {"id": 43, "clientId": 1, "chargeId": 12, "amount": 20000, "paid": 0, "dueDate": [2027, 1, 1]}
    core.charges[42]["dueDate"] = [2026, 1, 1]
    core.charges[42]["amount"] = 15000
    r = pay(c, h, purpose="annual_subscription", targetId=None, amount=35000)
    assert r.status_code == 422 and "15,000" in r.json()["message"] and "one at a time" in r.json()["message"]
    p = pay(c, h, purpose="annual_subscription", targetId=None, amount=15000).json()
    assert p["targetId"] == 42
    assert pay(c, h, purpose="annual_subscription", targetId=43, amount=20000, payer="0772441999").json()["targetId"] == 43

    # Nothing raised yet for this period: the payment raises it first instead of refusing.
    core.charges.pop(42), core.charges.pop(43)
    from app.routers import obligations

    async def raise_now(cid, today=None):
        core.charges[44] = {"id": 44, "clientId": cid, "chargeId": 12, "amount": 20000, "paid": 0}
        return True
    monkeypatch.setattr(obligations, "raise_current_subscription", raise_now)
    p = pay(c, h, purpose="annual_subscription", targetId=None, amount=20000, payer="0772441998").json()
    assert p["targetType"] == "charge" and p["targetId"] == 44


def test_share_price_mismatch_is_refused_before_payment(env):
    c, core = env
    h = enrol(c)
    core.shares[31]["price"] = 55000
    r = pay(c, h, purpose="share_purchase", targetId=31, amount=50000)
    assert r.status_code == 503 and r.json()["code"] == "share_price_mismatch"


def test_ownership_and_target_authoriser(env):
    c, core = env
    h = enrol(c)
    assert pay(c, h, targetId=2).status_code == 404                                  # James's account
    assert pay(c, h, purpose="child_savings_deposit", targetId=3).status_code == 404  # default deny
    assert pay(c, h, purpose="share_purchase", targetId=32, amount=50000).status_code == 404

    calls = []

    async def guardian(client_id, purpose, target_id):
        calls.append((client_id, purpose, target_id))
        return client_id == 1 and purpose == "child_savings_deposit" and target_id == 3

    pay_router.register_target_authoriser(guardian)
    r = pay(c, h, purpose="child_savings_deposit", targetId=3)
    assert r.status_code == 200, r.text
    p = c.get(f"/v1/payments/{r.json()['id']}", headers=h).json()
    assert p["status"] == "posted" and core.savings[3]["balance"] == 20000
    assert posting.get(p["id"])["target_client_id"] == 3
    # The authoriser does not open other people's accounts for plain savings deposits.
    assert pay(c, h, purpose="savings_deposit", targetId=3).status_code == 404
    assert calls == [(1, "child_savings_deposit", 3)]
    # Another member cannot see the payment.
    h2 = enrol(c, client_id=2, member_no="000000002", pin="5937")
    assert c.get(f"/v1/payments/{p['id']}", headers=h2).status_code == 404


def test_validation(env):
    c, _ = env
    h = enrol(c)
    assert pay(c, h, payer=GRACE_AIRTEL).json()["code"] == "wrong_network"
    assert pay(c, h, channel="card", payer="not-an-email").json()["code"] == "bad_email"
    assert pay(c, h, amount=500).json()["code"] == "bad_amount"
    assert pay(c, h, purpose="loan").json()["code"] == "bad_purpose"
    assert pay(c, h, channel="paypal").json()["code"] == "bad_channel"
    assert c.post("/v1/payments", json={}, headers={}).status_code in (401, 422)


# ---------------------------------------------------------------- callbacks, staff, logs

def test_bad_callback_signature_is_rejected_and_changes_nothing(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h).json()
    raw = json.dumps({"ref": posting.get(p["id"])["provider_ref"]}).encode()
    r = c.post("/v1/payments/callbacks/mtn", content=raw, headers={"X-Mock-Signature": "0" * 64})
    assert r.status_code == 401
    assert posting.get(p["id"])["status"] == "pending" and core.deposits() == []
    assert c.post("/v1/payments/callbacks/nope", content=b"{}").status_code == 404


def test_callback_for_failed_payment_creates_no_balance(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, payer="0772441000").json()
    asyncio.run(_concurrent_callbacks(p["id"], 2))
    assert posting.get(p["id"])["status"] == "failed" and core.deposits() == []


def test_staff_routes_and_permissions(env):
    c, _ = env
    h = enrol(c)
    p = pay(c, h).json()
    c.get(f"/v1/payments/{p['id']}", headers=h)
    assert c.get("/v1/admin/payments").status_code == 401
    r = c.get("/v1/admin/payments", params={"status": "posted", "channel": "mtn"},
              headers={"X-Staff-Authorization": TELLER})
    assert r.status_code == 200 and r.json()["total"] == 1
    item = r.json()["items"][0]
    assert item["payer"] == "256772•••203" and item["fineractTxnId"]
    r = c.get("/v1/admin/payments", params={"q": p["reference"]}, headers={"X-Staff-Authorization": TELLER})
    assert r.json()["total"] == 1
    d = c.get(f"/v1/admin/payments/{p['id']}", headers={"X-Staff-Authorization": TELLER}).json()
    assert [e["kind"] for e in d["events"]][:2] == ["created", "initiated"] and d["events"][-1]["kind"] == "posted"
    assert c.post(f"/v1/admin/payments/{p['id']}/recheck",
                  headers={"X-Staff-Authorization": TELLER}).status_code == 403
    assert c.post(f"/v1/admin/payments/{p['id']}/recheck",
                  headers={"X-Staff-Authorization": ADMIN}).status_code == 200
    with main.store().conn() as conn:
        actions = [r["action"] for r in conn.execute("SELECT action FROM audit")]
    assert {"payments_viewed", "payment_viewed", "payment_rechecked", "payment_posted"} <= set(actions)


def test_no_msisdn_or_email_in_logs(env, caplog):
    c, core = env
    caplog.set_level(logging.DEBUG)
    h = enrol(c)
    for payer in (GRACE_MTN, "0772441000", "0772441999"):
        p = pay(c, h, payer=payer).json()
        c.get(f"/v1/payments/{p['id']}", headers=h)
    core.timeout_before.add("deposit")
    p = pay(c, h).json()
    c.get(f"/v1/payments/{p['id']}", headers=h)
    p = pay(c, h, channel="card", payer="grace.nakato@example.org").json()
    raw = json.dumps({"ref": "x"}).encode()
    c.post("/v1/payments/callbacks/card", content=raw, headers={"X-Mock-Signature": "bad"})
    text = caplog.text + json.dumps([e for r in [posting.get(p["id"])] for e in posting.events(r["id"])])
    for secret in ("772441203", "772441000", "772441999", "grace.nakato", "example.org"):
        assert secret not in text
    assert p["payer"] == "g•••@example.org"


# ---------------------------------------------------------------- bank transfers (Reconciliation path)

def test_bank_transfer_confirmed_only_by_reconciliation(env, monkeypatch):
    c, core = env
    monkeypatch.setenv("BANK_ACCOUNT_NO", "0123456789")
    monkeypatch.setenv("BANK_NAME", "Stanbic Bank Uganda")
    payments.set_provider("bank", BankTransferProvider("sandbox"))
    h = enrol(c)
    p = pay(c, h, channel="bank", payer="", amount=1500000).json()
    assert p["status"] == "pending"
    bi = p["bankInstructions"]
    assert bi["reference"] == p["reference"] and bi["accountNo"] == "0123456789" and bi["amount"] == 1500000
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "pending" and core.deposits() == []
    with pytest.raises(ValueError):
        asyncio.run(pay_router.mark_bank_confirmed(p["id"], "STMT-1:4", "recon.officer", amount=1400000))
    v = asyncio.run(pay_router.mark_bank_confirmed(p["id"], "STMT-1:4", "recon.officer", amount=1500000))
    assert v["status"] == "posted" and core.deposits()[0]["body"]["paymentTypeId"] == 8
    again = asyncio.run(pay_router.mark_bank_confirmed(p["id"], "STMT-1:4", "recon.officer"))
    assert again["status"] == "posted" and len(core.deposits()) == 1
    # One statement line cannot confirm a second intent.
    q = pay(c, h, channel="bank", payer="", amount=1500000).json()
    with pytest.raises(ValueError):
        asyncio.run(pay_router.mark_bank_confirmed(q["id"], "STMT-1:4", "recon.officer"))
    assert asyncio.run(pay_router.post_intent(p["id"]))["status"] == "posted"   # idempotent for WS-C
    assert len(core.deposits()) == 1


def test_bank_intent_expires_after_configured_days_but_can_still_be_confirmed(env):
    c, core = env
    h = enrol(c)
    p = pay(c, h, channel="bank", payer="").json()
    row = posting.get(p["id"])
    assert row["expires_at"] - row["created_at"] == 14 * 86400
    age(p["id"], expires_at=0)
    asyncio.run(posting.poll_once())
    assert posting.get(p["id"])["status"] == "expired"
    v = asyncio.run(pay_router.mark_bank_confirmed(p["id"], "STMT-9:1", "recon.officer"))
    assert v["status"] == "posted"


# ---------------------------------------------------------------- MTN adapter (mocked transport)

class FakeMtn:
    def __init__(self):
        self.requests = {}
        self.status = "SUCCESSFUL"
        self.amount = None
        self.headers = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(dict(request.headers))
        if request.url.path == "/collection/token/":
            assert request.headers["authorization"].startswith("Basic ")
            assert request.headers["ocp-apim-subscription-key"] == "sub"
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer tok"
        assert request.headers["x-target-environment"] == "sandbox"
        if request.method == "POST" and request.url.path == "/collection/v1_0/requesttopay":
            body = json.loads(request.content)
            ref = request.headers["x-reference-id"]
            assert body["payer"] == {"partyIdType": "MSISDN", "partyId": "256772441203"}
            self.requests[ref] = body
            return httpx.Response(202)
        ref = request.url.path.rsplit("/", 1)[1]
        if ref not in self.requests:
            return httpx.Response(404, json={})
        b = self.requests[ref]
        return httpx.Response(200, json={"amount": str(self.amount or b["amount"]), "currency": b["currency"],
                                         "externalId": b["externalId"], "financialTransactionId": "123456",
                                         "payer": b["payer"], "status": self.status})


def mtn_provider(fake, **kw):
    return MtnProvider("sandbox", transport=httpx.MockTransport(fake.handler), MTN_SUBSCRIPTION_KEY="sub",
                       MTN_API_USER="u", MTN_API_KEY="k", **kw)


def test_mtn_sandbox_end_to_end(env):
    c, core = env
    fake = FakeMtn()
    payments.set_provider("mtn", mtn_provider(fake))
    h = enrol(c)
    p = pay(c, h).json()
    row = posting.get(p["id"])
    assert row["provider"] == "mtn:sandbox" and row["provider_ref"] in fake.requests
    assert fake.requests[row["provider_ref"]]["currency"] == "EUR"   # MTN sandbox only takes EUR
    assert fake.requests[row["provider_ref"]]["externalId"] == p["reference"]
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "posted"
    assert len(core.deposits()) == 1


def test_mtn_callback_is_only_a_hint(env):
    c, core = env
    fake = FakeMtn()
    fake.status = "PENDING"
    payments.set_provider("mtn", mtn_provider(fake, MTN_CALLBACK_IPS="10.9.9.9"))
    h = enrol(c)
    p = pay(c, h).json()
    ref = posting.get(p["id"])["provider_ref"]
    forged = json.dumps({"referenceId": ref, "status": "SUCCESSFUL"}).encode()
    # Not from the allowlisted address: rejected.
    assert c.post("/v1/payments/callbacks/mtn", content=forged).status_code == 401
    # From MTN's address but MTN still says PENDING: the body's "SUCCESSFUL" is ignored.
    r = c.put("/v1/payments/callbacks/mtn", content=forged, headers={"X-Forwarded-For": "10.9.9.9"})
    assert r.status_code == 200 and posting.get(p["id"])["status"] == "pending" and core.deposits() == []
    fake.status = "FAILED"
    c.put("/v1/payments/callbacks/mtn", content=forged, headers={"X-Forwarded-For": "10.9.9.9"})
    assert posting.get(p["id"])["status"] == "failed" and core.deposits() == []


def test_mtn_amount_mismatch_is_held(env):
    c, core = env
    fake = FakeMtn()
    fake.amount = 2000
    payments.set_provider("mtn", mtn_provider(fake))
    h = enrol(c)
    p = pay(c, h).json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "verifying"
    assert core.deposits() == []


def test_mtn_timeout_on_request_is_requeried_not_failed():
    async def go():
        def handler(request):
            if request.url.path == "/collection/token/":
                return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
            raise httpx.ConnectTimeout("slow")
        p = MtnProvider("sandbox", transport=httpx.MockTransport(handler), MTN_SUBSCRIPTION_KEY="s",
                        MTN_API_USER="u", MTN_API_KEY="k")
        iv = payments.IntentView(id="pi_x", reference="ZCS-AAAAAA", amount=1000, currency="UGX", channel="mtn",
                                 payer="256772441203", purpose="savings_deposit", provider_ref="0b9e6f6e-1111-4c3b-9c1e-2d3c4b5a6f70")
        res = await p.initiate(iv)
        assert res.status == "pending" and res.provider_ref == iv.provider_ref
        with pytest.raises(payments.ProviderError):
            await p.status(iv.provider_ref)
    asyncio.run(go())


# ---------------------------------------------------------------- Airtel adapter

class FakeAirtel:
    def __init__(self):
        self.txns = {}
        self.code = "TS"

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/oauth2/token":
            body = json.loads(request.content)
            assert body["grant_type"] == "client_credentials" and body["client_secret"] == "sec"
            return httpx.Response(200, json={"access_token": "atok", "expires_in": 180})
        assert request.headers["authorization"] == "Bearer atok"
        assert request.headers["x-country"] == "UG" and request.headers["x-currency"] == "UGX"
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["subscriber"]["msisdn"] == "752441203"              # national format
            self.txns[body["transaction"]["id"]] = body
            return httpx.Response(200, json={"data": {"transaction": {"id": body["transaction"]["id"],
                                                                       "status": "Success."}},
                                             "status": {"success": True, "response_code": "DP00800001006"}})
        tid = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json={"data": {"transaction": {"id": tid, "status": self.code,
                                                                   "airtel_money_id": "AM123", "message": "ok"}},
                                         "status": {"success": True}})


def test_airtel_sandbox_end_to_end_with_hmac_callback(env):
    c, core = env
    fake = FakeAirtel()
    fake.code = "TIP"
    prov = AirtelProvider("sandbox", transport=httpx.MockTransport(fake.handler), AIRTEL_CLIENT_ID="id",
                          AIRTEL_CLIENT_SECRET="sec", AIRTEL_CALLBACK_HMAC_KEY="hk")
    payments.set_provider("airtel", prov)
    h = enrol(c)
    p = pay(c, h, channel="airtel", payer=GRACE_AIRTEL).json()
    ref = posting.get(p["id"])["provider_ref"]
    assert ref in fake.txns
    txn = {"id": ref, "message": "Paid", "status_code": "TS", "airtel_money_id": "AM123"}
    bad = json.dumps({"transaction": txn, "hash": "forged"}).encode()
    assert c.post("/v1/payments/callbacks/airtel", content=bad).status_code == 401
    good = json.dumps({"transaction": txn, "hash": signature("hk", txn)}).encode()
    assert c.post("/v1/payments/callbacks/airtel", content=good).status_code == 200
    assert posting.get(p["id"])["status"] == "pending"           # enquiry still says in progress
    fake.code = "TS"
    for _ in range(3):
        c.post("/v1/payments/callbacks/airtel", content=good)
    row = posting.get(p["id"])
    assert row["status"] == "posted" and row["provider_txn_id"] == "AM123"
    assert len(core.deposits()) == 1 and core.deposits()[0]["body"]["paymentTypeId"] == 6


# ---------------------------------------------------------------- card adapter (Flutterwave)

class FakeFlw:
    def __init__(self):
        self.payments = {}
        self.status = "successful"
        self.amount_override = None
        self.currency_override = None

    def tx(self, tx_ref, id_=777):
        b = self.payments[tx_ref]
        return {"id": id_, "tx_ref": tx_ref, "flw_ref": "FLW-1", "amount": self.amount_override or b["amount"],
                "currency": self.currency_override or b["currency"], "charged_amount": b["amount"],
                "status": self.status, "customer": {"email": b["customer"]["email"]}, "payment_type": "card"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer FLWSECK_TEST-abc"
        path = request.url.path
        if path == "/v3/payments":
            body = json.loads(request.content)
            assert body["payment_options"] == "card" and "card" not in json.dumps(body["customer"])
            self.payments[body["tx_ref"]] = body
            return httpx.Response(200, json={"status": "success",
                                             "data": {"link": f"https://checkout.flutterwave.com/v3/hosted/pay/{body['tx_ref']}"}})
        if path == "/v3/transactions/verify_by_reference":
            ref = request.url.params["tx_ref"]
            if ref not in self.payments:
                return httpx.Response(400, json={"status": "error", "message": "No transaction was found"})
            return httpx.Response(200, json={"status": "success", "data": self.tx(ref)})
        if path.endswith("/verify"):
            ref = next(iter(self.payments))
            return httpx.Response(200, json={"status": "success", "data": self.tx(ref)})
        if path == "/v3/transactions":
            return httpx.Response(200, json={"status": "success", "data": [self.tx(r) for r in self.payments],
                                             "meta": {"page_info": {"total_pages": 1}}})
        return httpx.Response(404, json={})


def flw(fake):
    return FlutterwaveProvider("sandbox", transport=httpx.MockTransport(fake.handler),
                               FLW_SECRET_KEY="FLWSECK_TEST-abc", FLW_WEBHOOK_HASH="whsec",
                               CARD_REDIRECT_URL="https://app.zera.example/pay/return")


def test_card_checkout_webhook_and_verify(env):
    c, core = env
    fake = FakeFlw()
    payments.set_provider("card", flw(fake))
    h = enrol(c)
    p = pay(c, h, channel="card", payer="grace@example.org", amount=250000).json()
    assert p["checkoutUrl"].startswith("https://checkout.flutterwave.com/")
    assert fake.payments[p["reference"]]["redirect_url"] == "https://app.zera.example/pay/return"
    hook = json.dumps({"event": "charge.completed", "data": {"id": 777, "tx_ref": p["reference"],
                                                             "status": "successful", "amount": 250000}}).encode()
    assert c.post("/v1/payments/callbacks/card", content=hook, headers={"verif-hash": "wrong"}).status_code == 401
    assert c.post("/v1/payments/callbacks/card", content=hook).status_code == 401
    assert posting.get(p["id"])["status"] == "pending"
    for _ in range(3):
        assert c.post("/v1/payments/callbacks/card", content=hook, headers={"verif-hash": "whsec"}).status_code == 200
    row = posting.get(p["id"])
    assert row["status"] == "posted" and row["provider_txn_id"] == "777"
    assert len(core.deposits()) == 1 and core.deposits()[0]["body"]["paymentTypeId"] == 7
    lines = asyncio.run(payments.provider("card").list_transactions("2026-12-01", "2026-12-31"))
    assert lines[0].reference == p["reference"] and lines[0].amount == 250000 and lines[0].status == "succeeded"


@pytest.mark.parametrize("field,value", [("amount_override", 2500), ("currency_override", "USD")])
def test_card_amount_or_currency_mismatch_is_not_posted(env, field, value):
    c, core = env
    fake = FakeFlw()
    setattr(fake, field, value)
    payments.set_provider("card", flw(fake))
    h = enrol(c)
    p = pay(c, h, channel="card", payer="grace@example.org", amount=250000).json()
    p = c.get(f"/v1/payments/{p['id']}", headers=h).json()
    assert p["status"] == "verifying" and core.deposits() == []
    asyncio.run(posting.poll_once())
    assert core.deposits() == []


def test_card_failed_and_mode_guards(env):
    c, core = env
    fake = FakeFlw()
    fake.status = "failed"
    payments.set_provider("card", flw(fake))
    h = enrol(c)
    p = pay(c, h, channel="card", payer="grace@example.org").json()
    assert c.get(f"/v1/payments/{p['id']}", headers=h).json()["status"] == "failed"
    assert core.deposits() == []
    with pytest.raises(RuntimeError):
        FlutterwaveProvider("live", FLW_SECRET_KEY="FLWSECK_TEST-abc", FLW_WEBHOOK_HASH="x", CARD_REDIRECT_URL="u")


def test_unsupported_listing_and_live_guard(monkeypatch):
    with pytest.raises(payments.NotSupported):
        asyncio.run(MtnProvider("sandbox", MTN_SUBSCRIPTION_KEY="s", MTN_API_USER="u",
                                MTN_API_KEY="k").list_transactions("2026-12-01", "2026-12-02"))
    payments.reset()
    monkeypatch.setenv("PAYMENTS_REQUIRE_LIVE", "true")
    with pytest.raises(RuntimeError):
        payments.provider("mtn")                        # default mock refused in production
    monkeypatch.setenv("PAYMENTS_MTN_MODE", "bogus")
    with pytest.raises(RuntimeError):
        payments.mode_for("mtn")
    payments.reset()
