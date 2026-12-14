"""Shared fakes for the WS-G tests (content, statements, engagement, ops): FakeCore from test_gateway
extended with staff roles, share accounts, loan transactions, the member-profile datatable and photos."""

import base64
import json
import os

import httpx
import pytest

os.environ.setdefault("MEMBER_CARD_KEY", "card-key-for-tests")
os.environ.setdefault("MONITOR_KEY", "monitor-key-for-tests")

from fastapi.testclient import TestClient  # noqa: E402

from app import main, notify  # noqa: E402
from app.fineract import Fineract  # noqa: E402
from app.store import Store  # noqa: E402
from tests.test_gateway import DEVICE, FakeCore, enrol  # noqa: E402,F401


def basic(user: str, pw: str = "secret") -> str:
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


# username -> permissions
STAFF_USERS = {
    "teller": ["UPDATE_CLIENT"],
    "comms": ["CREATE_SMSCAMPAIGN", "READ_CLIENT"],
    "officer": ["READ_CLIENT"],
    "auditor": ["READ_AUDIT"],
    "admin": ["ALL_FUNCTIONS"],
}
STAFF = {u: {"X-Staff-Authorization": basic(u)} for u in STAFF_USERS}

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class WsgCore(FakeCore):
    def __init__(self):
        super().__init__()
        self.clients[1].update(emailAddress="grace@example.org", activationDate=[2026, 3, 15], imagePresent=True)
        self.clients[2].update(activationDate=[2026, 1, 10])
        self.shares = {
            11: {"id": 11, "accountNo": "000000011", "clientId": 1, "productName": "Ordinary shares",
                 "status": {"value": "Active"}, "summary": {"totalApprovedShares": 3, "totalPendingForApprovalShares": 1},
                 "purchasedShares": [
                     {"id": 1, "purchasedDate": [2026, 4, 1], "numberOfShares": 2, "purchasedPrice": 50000,
                      "amount": 100000, "status": {"value": "Approved"}, "type": {"value": "Purchase"}},
                     {"id": 2, "purchasedDate": [2026, 9, 2], "numberOfShares": 1, "purchasedPrice": 50000,
                      "amount": 50000, "status": {"value": "Approved"}, "type": {"value": "Purchase"}},
                     {"id": 3, "purchasedDate": [2026, 11, 20], "numberOfShares": 1, "purchasedPrice": 50000,
                      "amount": 50000, "status": {"value": "Pending"}, "type": {"value": "Purchase"}}]},
            12: {"id": 12, "accountNo": "000000012", "clientId": 2, "productName": "Ordinary shares",
                 "status": {"value": "Active"}, "summary": {"totalApprovedShares": 9}, "purchasedShares": [
                     {"id": 9, "purchasedDate": [2026, 5, 5], "numberOfShares": 9, "purchasedPrice": 50000,
                      "amount": 450000, "status": {"value": "Approved"}, "type": {"value": "Purchase"}}]},
        }
        self.profiles = [{"client_id": 1, "referral_source": "Church service"},
                         {"client_id": 2, "referral_source": "Friend"},
                         {"client_id": 3, "referral_source": "Church service"},
                         {"client_id": 4, "referral_source": None}]
        self.datatable_queries = []

    def sav_json(self, s):
        out = super().sav_json(s)
        out["transactions"] = [
            {"id": 21, "date": [2026, 11, 5], "amount": 20000, "runningBalance": s["balance"],
             "transactionType": {"value": "Deposit", "deposit": True}},
            {"id": 20, "date": [2026, 10, 1], "amount": 5000, "runningBalance": s["balance"] - 20000,
             "transactionType": {"value": "Withdrawal", "withdrawal": True}},
            {"id": 19, "date": [2026, 6, 1], "amount": 15000, "runningBalance": s["balance"] - 15000,
             "transactionType": {"value": "Deposit", "deposit": True}, "note": "Opening deposit"},
        ]
        return out

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/authentication":
            body = json.loads(request.content)
            perms = STAFF_USERS.get(body.get("username"))
            if perms is not None and body.get("password") == "secret":
                return httpx.Response(200, json={"authenticated": True, "username": body["username"], "permissions": perms})
            return httpx.Response(401, json={})
        if path.startswith("/accounts/share/"):
            sid = int(path.split("/")[3])
            if sid not in self.shares:
                return httpx.Response(404, json={"errors": [{"defaultUserMessage": "not found"}]})
            return httpx.Response(200, json=self.shares[sid])
        if path.startswith("/loans/") and "transactions" in (request.url.params.get("associations") or ""):
            loan = self.loan_json()
            loan["transactions"] = [
                {"id": 1, "date": [2026, 8, 1], "type": {"value": "Disbursement"}, "amount": 50000,
                 "principalPortion": 0, "interestPortion": 0, "outstandingLoanBalance": 50000},
                {"id": 2, "date": [2026, 10, 1], "type": {"value": "Repayment"}, "amount": 20000,
                 "principalPortion": 20000, "interestPortion": 0, "outstandingLoanBalance": 30000}]
            return httpx.Response(200, json=loan)
        if path == "/datatables/m_member_profile/query":
            body = json.loads(request.content)
            self.datatable_queries.append(body)
            size, page = body["size"], body["page"]
            return httpx.Response(200, json={"content": [{"members": p} for p in self.profiles[page * size:(page + 1) * size]],
                                             "totalElements": len(self.profiles)})
        if path.endswith("/images") and path.startswith("/clients/"):
            cid = int(path.split("/")[2])
            if cid == 1:
                return httpx.Response(200, text="data:image/png;base64," + base64.b64encode(PNG).decode())
            return httpx.Response(404, json={})
        return super().handler(request)


@pytest.fixture
def wsg(tmp_path):
    core = WsgCore()
    main.configure(Store(str(tmp_path / "g.sqlite3")),
                   Fineract("http://core", "default", "svc", "x", transport=httpx.MockTransport(core.handler)))
    main._client_locks.clear()
    main._ip_hits.clear()
    main._lookup_hits.clear()
    n = notify.Notifier(fcm=notify.FcmSender(), email=notify.EmailSender())
    notify.configure(n)
    with TestClient(main.app) as c:
        c.drain = lambda: c.portal.call(n.drain)
        yield c, core, n
    notify.configure(None)
