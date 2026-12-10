"""Obligations, shares, savings summary, scheme config admin API, jobs and reports (WS-D)."""

import asyncio
import base64
import copy
import json
import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

os.environ.update(FINERACT_URL="http://core", FINERACT_USER="svc", FINERACT_PASSWORD="x")

from fastapi.testclient import TestClient  # noqa: E402

from app import main, scheme  # noqa: E402
from app.alerts import TYPES as ALERT_TYPES, Alerts  # noqa: E402
from app.fineract import Fineract  # noqa: E402
from app.routers import obligations as ob  # noqa: E402
from app.store import Store, sha256  # noqa: E402

TODAY = date(2026, 12, 8)
DEVICE = "d" * 43


def staff(user: str) -> dict:
    return {"X-Staff-Authorization": "Basic " + base64.b64encode(f"{user}:pw".encode()).decode()}


ADMIN, CLERK, NOBODY = staff("admin"), staff("clerk"), staff("nobody")
PERMS = {"admin": ["ALL_FUNCTIONS"], "clerk": ["READ_CLIENT", "READ_SAVINGSACCOUNT", "READ_SHAREACCOUNT", "READ_JOURNALENTRY"],
         "nobody": ["READ_LOAN"]}

IDS = {"joiningFeeChargeId": 11, "annualSubscriptionChargeId": 12, "savingsProductId": 21, "childSavingsProductId": 22,
       "institutionSavingsProductId": 23, "shareProductIdOrdinary": 41, "shareProductIdFounder": 42}


def charge(cid, charge_id, due, amount, paid=0.0, id_=None):
    return {"id": id_, "clientId": cid, "chargeId": charge_id, "dueDate": list(due), "amount": amount,
            "amountPaid": paid, "amountOutstanding": amount - paid, "isPaid": paid >= amount, "isWaived": False,
            "isActive": True}


def txn(id_, d, amount, kind="deposit", reversed_=False):
    return {"id": id_, "date": list(d), "amount": amount, "reversed": reversed_,
            "transactionType": {"value": kind, kind: True}}


class ZeraCore:
    """Just enough Fineract for obligations: clients, client charges, savings, shares, GL."""

    def __init__(self):
        self.clients = {
            1: {"id": 1, "accountNo": "000000001", "firstname": "GRACE", "displayName": "Grace Nakato",
                "activationDate": [2025, 12, 20], "legalForm": {"id": 1}, "active": True, "mobileNo": "+256772441203"},
            2: {"id": 2, "accountNo": "000000002", "firstname": "James", "displayName": "James Okello",
                "activationDate": [2026, 10, 1], "legalForm": {"id": 1}, "active": True},
            3: {"id": 3, "accountNo": "000000003", "firstname": "Ann", "displayName": "Ann Child",
                "activationDate": [2026, 1, 15], "legalForm": {"id": 1}, "active": True},
        }
        self.charges = {
            1: [charge(1, 11, (2025, 12, 20), 50000, 50000, 101), charge(1, 12, (2025, 12, 20), 20000, 20000, 102)],
            2: [charge(2, 11, (2026, 10, 1), 50000, 0, 103)],
            3: [],
        }
        self.savings = {
            1: {"id": 1, "accountNo": "SV1", "clientId": 1, "savingsProductId": 21, "savingsProductName": "Member Savings",
                "status": {"value": "Active", "active": True}, "timeline": {"activatedOnDate": [2025, 12, 20]},
                "lockinPeriodFrequency": 12, "lockinPeriodFrequencyType": {"id": 2},
                "summary": {"accountBalance": 430400, "availableBalance": 430400, "totalDeposits": 430000},
                "transactions": [txn(1, (2025, 12, 31), 100, "interestPosting"), txn(2, (2026, 6, 30), 300, "interestPosting"),
                                 txn(3, (2026, 11, 5), 25000), txn(4, (2026, 12, 2), 5000), txn(5, (2026, 12, 3), 9000, reversed_=True),
                                 txn(6, (2026, 9, 1), 400000), txn(7, (2026, 6, 30), 30, "withholdTax")]},
            2: {"id": 2, "accountNo": "SV2", "clientId": 2, "savingsProductId": 21, "savingsProductName": "Member Savings",
                "status": {"value": "Active", "active": True}, "timeline": {"activatedOnDate": [2026, 10, 1]},
                "summary": {"accountBalance": 0}, "transactions": []},
            3: {"id": 3, "accountNo": "SV3", "clientId": 3, "savingsProductId": 22, "savingsProductName": "Children's Savings",
                "status": {"value": "Active", "active": True}, "timeline": {"activatedOnDate": [2026, 1, 15]},
                "summary": {"accountBalance": 1000}, "transactions": []},
        }
        self.shares = {
            31: {"id": 31, "accountNo": "SH1", "clientId": 1, "clientName": "Grace Nakato", "productId": 41,
                 "productName": "Ordinary Shares", "status": {"value": "Active", "active": True},
                 "currentMarketPrice": 50000, "summary": {"totalApprovedShares": 2, "totalPendingForApprovalShares": 1},
                 "purchasedShares": [
                     {"id": 1, "purchasedDate": [2025, 12, 21], "numberOfShares": 2, "purchasedPrice": 50000, "amount": 100000,
                      "status": {"id": 300}, "type": {"id": 500}},
                     {"id": 2, "purchasedDate": [2026, 12, 1], "numberOfShares": 1, "purchasedPrice": 50000, "amount": 50000,
                      "status": {"id": 100}, "type": {"id": 500}}]},
            32: {"id": 32, "accountNo": "SH2", "clientId": 3, "clientName": "Founder Fiona", "productId": 42,
                 "productName": "Founder Shares", "status": {"value": "Active", "active": True},
                 "currentMarketPrice": 50000, "summary": {"totalApprovedShares": 95, "totalPendingForApprovalShares": 0},
                 "purchasedShares": [
                     {"id": 3, "purchasedDate": [2026, 2, 1], "numberOfShares": 95, "purchasedPrice": 50000, "amount": 4750000,
                      "status": {"id": 300}, "type": {"id": 500}}]},
        }
        self.gl = [{"id": 501, "glCode": "4110", "name": "Joining fees"}, {"id": 502, "glCode": "4120", "name": "Subscriptions"},
                   {"id": 503, "glCode": "3110", "name": "Ordinary share capital"},
                   {"id": 504, "glCode": "2110", "name": "Member savings"}, {"id": 505, "glCode": "5110", "name": "Interest"}]
        self.journal = {
            501: [{"entryType": {"value": "CREDIT"}, "amount": 50000, "transactionDate": [2026, 11, 3]}],
            503: [{"entryType": {"value": "CREDIT"}, "amount": 100000, "transactionDate": [2026, 10, 3]}],
            504: [{"entryType": {"value": "CREDIT"}, "amount": 25000, "transactionDate": [2026, 11, 5]},
                  {"entryType": {"value": "DEBIT"}, "amount": 5000, "transactionDate": [2026, 11, 20]}],
            505: [{"entryType": {"value": "DEBIT"}, "amount": 400, "transactionDate": [2026, 6, 30]}],
        }
        self.posted_charges = []
        self.charge_puts = []
        self.fail_charge_post = False
        self.hold_charge_post = False

    def accounts(self, cid):
        return {"savingsAccounts": [{"id": s["id"], "productId": s["savingsProductId"], "status": s["status"]}
                                    for s in self.savings.values() if s["clientId"] == cid],
                "shareAccounts": [{"id": a["id"], "productId": a["productId"], "status": a["status"],
                                   "totalApprovedShares": a["summary"]["totalApprovedShares"],
                                   "totalPendingForApprovalShares": a["summary"]["totalPendingForApprovalShares"]}
                                  for a in self.shares.values() if a["clientId"] == cid]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q, m = request.url.path, request.url.params, request.method
        if path == "/authentication":
            user = json.loads(request.content)["username"]
            return httpx.Response(200, json={"authenticated": True, "username": user, "permissions": PERMS[user]})
        if path == "/clients":
            assert q["status"] == "active"
            off, lim = int(q.get("offset", 0)), int(q["limit"])
            rows = list(self.clients.values())
            return httpx.Response(200, json={"totalFilteredRecords": len(rows), "pageItems": rows[off:off + lim]})
        parts = path.strip("/").split("/")
        if parts[0] == "clients" and len(parts) == 3 and parts[2] == "charges":
            cid = int(parts[1])
            if m == "POST":
                body = json.loads(request.content)
                if self.fail_charge_post:
                    return httpx.Response(400, json={"errors": [{"defaultUserMessage": "Charge refused"}]})
                self.posted_charges.append((cid, body))
                if self.hold_charge_post:
                    return httpx.Response(200, json={"commandId": 77})
                y, mo, d = (int(x) for x in body["dueDate"].split("-"))
                new = charge(cid, body["chargeId"], (y, mo, d), body["amount"], 0, 900 + len(self.posted_charges))
                self.charges[cid].append(new)
                return httpx.Response(200, json={"resourceId": new["id"], "clientId": cid})
            assert q["chargeStatus"] == "all"
            return httpx.Response(200, json={"totalFilteredRecords": len(self.charges[cid]), "pageItems": self.charges[cid]})
        if parts[0] == "clients" and len(parts) == 3 and parts[2] == "accounts":
            return httpx.Response(200, json=self.accounts(int(parts[1])))
        if parts[0] == "clients" and len(parts) == 2:
            return httpx.Response(200, json=self.clients[int(parts[1])])
        if parts[0] == "savingsaccounts":
            s = copy.deepcopy(self.savings[int(parts[1])])
            if q.get("associations") != "transactions":
                s.pop("transactions")
            return httpx.Response(200, json=s)
        if path == "/accounts/share":
            rows = [{k: a[k] for k in ("id", "accountNo", "clientId", "clientName", "productId", "productName")}
                    for a in self.shares.values()]
            return httpx.Response(200, json={"totalFilteredRecords": len(rows), "pageItems": rows})
        if parts[:2] == ["accounts", "share"]:
            return httpx.Response(200, json=self.shares[int(parts[2])])
        if parts[:2] == ["products", "share"]:
            pid = int(parts[2])
            return httpx.Response(200, json={"id": pid, "name": {41: "Ordinary Shares", 42: "Founder Shares"}[pid],
                                             "unitPrice": 50000, "totalShares": 100000, "totalSharesIssued": 100000})
        if path == "/glaccounts":
            return httpx.Response(200, json=self.gl)
        if path == "/journalentries":
            assert q["fromDate"] <= q["toDate"]
            rows = self.journal.get(int(q["glAccountId"]), [])
            return httpx.Response(200, json={"totalFilteredRecords": len(rows), "pageItems": rows})
        if parts[0] == "charges" and m == "PUT":
            self.charge_puts.append((int(parts[1]), json.loads(request.content), request.headers["Authorization"]))
            return httpx.Response(200, json={"resourceId": int(parts[1]), "changes": {"amount": 1}})
        return httpx.Response(404, json={"errors": [{"defaultUserMessage": f"no route {m} {path}"}]})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHEME_CONFIG", str(tmp_path / "scheme.json"))
    scheme.reset_cache()
    (tmp_path / "scheme.json").write_text(json.dumps({"fineract": IDS}))
    core = ZeraCore()
    main.configure(Store(str(tmp_path / "g.sqlite3")),
                   Fineract("http://core", "default", "svc", "x", transport=httpx.MockTransport(core.handler)))
    main._state["alerts"] = None
    monkeypatch.setattr(ob, "local_today", lambda: TODAY)
    sent = []
    monkeypatch.setattr(ob, "alert", lambda kind, cid, key, ctx=None, client=None: sent.append((kind, cid, key, ctx)))
    yield TestClient(main.app), core, sent
    scheme.reset_cache()


def member(client_id: int) -> dict:
    st = main.store()
    st.upsert_pending_member(client_id, str(client_id))
    st.update_member(client_id, status="active", device_hash=sha256(DEVICE))
    return {"Authorization": f"Bearer {st.create_session(client_id, sha256(DEVICE))}", "X-Device-Key": DEVICE}


def run(coro):
    return asyncio.run(coro)


def audit_actions(action: str | None = None):
    with main.store().conn() as c:
        if action:
            return [tuple(r) for r in c.execute("SELECT actor, action FROM audit WHERE action=?", (action,))]
        return [r["action"] for r in c.execute("SELECT action FROM audit")]


# ---------------------------------------------------------------- pure date logic

def test_add_months_clamps_month_ends_and_leap_days():
    assert ob.add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert ob.add_months(date(2023, 1, 31), 1) == date(2023, 2, 28)
    assert ob.add_months(date(2026, 8, 31), 1) == date(2026, 9, 30)
    assert ob.add_months(date(2026, 12, 15), 1) == date(2027, 1, 15)
    assert ob.add_months(date(2026, 1, 15), -1) == date(2025, 12, 15)


def test_renewal_periods_anchor_on_joining_date():
    leap = date(2024, 2, 29)
    # anchored to the joining date, so a 29 Feb member renews on 28 Feb and gets 29 Feb back in leap years
    assert ob.period_for(leap, date(2025, 2, 27), 12, True) == (leap, date(2025, 2, 28))
    assert ob.period_for(leap, date(2025, 2, 28), 12, True) == (date(2025, 2, 28), date(2026, 2, 28))
    assert ob.period_for(leap, date(2028, 3, 1), 12, True) == (date(2028, 2, 29), date(2029, 2, 28))
    jan31 = date(2026, 1, 31)
    assert ob.period_for(jan31, date(2026, 3, 30), 1, True) == (date(2026, 2, 28), date(2026, 3, 31))
    # first subscription one period after joining
    assert ob.period_for(date(2026, 6, 1), date(2027, 5, 31), 12, False) == (None, date(2027, 6, 1))
    assert ob.period_for(date(2026, 6, 1), date(2027, 6, 1), 12, False) == (date(2027, 6, 1), date(2028, 6, 1))


def cfg_with(**fees):
    c = scheme.get()
    c["fineract"].update(IDS)
    c["fees"].update(fees)
    return c


def test_subscription_status_paid_due_grace_overdue(env):
    joined = date(2026, 1, 10)
    unpaid = [charge(1, 12, (2026, 1, 10), 20000)]
    c = cfg_with(graceDays=30)
    s = ob.subscription_status(c, date(2026, 1, 10), joined, unpaid)
    assert (s["status"], s["dueDate"], s["graceEndsOn"], s["renewalDate"]) == ("due", "2026-01-10", "2026-02-09", "2027-01-10")
    assert ob.subscription_status(c, date(2026, 2, 9), joined, unpaid)["status"] == "grace"
    assert ob.subscription_status(c, date(2026, 2, 10), joined, unpaid)["status"] == "overdue"
    assert ob.subscription_status(cfg_with(graceDays=0), date(2026, 1, 11), joined, unpaid)["status"] == "overdue"
    # not raised yet by the job: still owed
    s = ob.subscription_status(c, date(2026, 1, 20), joined, [])
    assert (s["status"], s["outstanding"]) == ("grace", 20000)
    paid = [charge(1, 12, (2026, 1, 10), 20000, 20000)]
    assert ob.subscription_status(c, date(2026, 6, 1), joined, paid)["status"] == "paid"
    # renewal within reminderDaysBefore (14) -> due for the next period
    s = ob.subscription_status(c, date(2026, 12, 27), joined, paid)
    assert (s["status"], s["dueDate"], s["outstanding"]) == ("due", "2027-01-10", 0)
    assert ob.subscription_status(c, date(2026, 12, 26), joined, paid)["status"] == "paid"
    # last year's subscription still unpaid -> overdue whatever this year looks like
    arrears = [charge(1, 12, (2026, 1, 10), 20000), charge(1, 12, (2027, 1, 10), 20000, 20000)]
    s = ob.subscription_status(c, date(2027, 2, 1), joined, arrears)
    assert (s["status"], s["arrears"]) == ("overdue", 20000)
    # each unpaid charge is listed oldest first, so the app can pay them one at a time
    both = [charge(1, 12, (2027, 1, 10), 20000, id_=2), charge(1, 12, (2026, 1, 10), 15000, id_=1)]
    s = ob.subscription_status(c, date(2027, 2, 1), joined, both)
    assert [(d["chargeId"], d["dueDate"], d["amount"]) for d in s["dueCharges"]] == [
        (1, "2026-01-10", 15000), (2, "2027-01-10", 20000)]
    assert ob.subscription_status(c, date(2026, 6, 1), joined, paid)["dueCharges"] == []


def test_first_subscription_after_a_year_when_configured(env):
    c = cfg_with(firstSubscriptionAtJoining=False)
    s = ob.subscription_status(c, date(2026, 3, 1), date(2026, 1, 10), [])
    assert (s["status"], s["dueDate"], s["outstanding"]) == ("not_due", "2027-01-10", 0)
    assert ob.subscription_status(c, date(2026, 12, 30), date(2026, 1, 10), [])["status"] == "due"


def test_joining_fee_status(env):
    c = cfg_with()
    assert ob.joining_fee_status(c, [])["status"] == "not_raised"
    assert ob.joining_fee_status(c, [charge(1, 11, (2026, 1, 1), 50000, 20000)]) | {} == {
        "status": "outstanding", "amount": 50000, "paid": 20000, "outstanding": 30000, "dueDate": "2026-01-01"}
    waived = charge(1, 11, (2026, 1, 1), 50000)
    waived["isWaived"] = True
    assert ob.joining_fee_status(c, [waived])["status"] == "paid"
    c["fineract"]["joiningFeeChargeId"] = None
    assert ob.joining_fee_status(c, [])["status"] == "not_configured"


def test_tenant_timezone_decides_the_day(env):
    core = env[1]
    utc = timezone.utc
    # 04:59 UTC is 07:59 in Kampala: before runAtHour 8, nothing runs
    assert run(ob.daily_job(datetime(2026, 12, 8, 4, 59, tzinfo=utc))) is None
    # 21:30 UTC on 31 Dec is already 00:30 on 1 Jan in Kampala: still before 08:00
    assert run(ob.daily_job(datetime(2026, 12, 31, 21, 30, tzinfo=utc))) is None
    stats = run(ob.daily_job(datetime(2026, 12, 8, 5, 0, tzinfo=utc)))
    assert stats["members"] == 3 and stats["errors"] == 0
    assert run(ob.daily_job(datetime(2026, 12, 8, 20, 0, tzinfo=utc))) is None      # once per local day
    with main.store().conn() as c:
        assert [r["run_date"] for r in c.execute("SELECT run_date FROM obligations_runs")] == ["2026-12-08"]
    assert len(core.posted_charges) == 1


def test_daily_job_retries_when_fineract_is_down(env):
    _, core, _ = env
    down = Fineract("http://core", "default", "svc", "x",
                    transport=httpx.MockTransport(lambda r: httpx.Response(503, json={})))
    good = main._state["fineract"]
    main._state["fineract"] = down
    at = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)
    with pytest.raises(Exception):
        run(ob.daily_job(at))
    main._state["fineract"] = good
    assert run(ob.daily_job(at))["members"] == 3       # same day, retried on the next tick


# ---------------------------------------------------------------- member endpoints

def test_member_obligations(env):
    c, core, _ = env
    body = c.get("/v1/obligations", headers=member(1)).json()
    assert body["joiningFee"]["status"] == "paid"
    sub = body["subscription"]
    assert (sub["status"], sub["dueDate"], sub["renewalDate"], sub["periodStart"]) == ("due", "2026-12-20", "2026-12-20", "2025-12-20")
    assert body["shares"] | {} == {"held": 2, "pending": 1, "required": 1, "limit": 100, "kind": "ordinary",
                                   "unitPrice": 50000, "status": "ok"}
    sav = body["savings"]
    assert sav["thisMonth"] == 5000 and not sav["metThisMonth"] and sav["shortfallThisMonth"] == 15000
    assert sav["commencedOn"] == "2025-12-20" and sav["eligibleOn"] == "2026-12-20" and not sav["eligible"]
    assert "2026-10" in sav["missedMonths"] and "2026-11" not in sav["missedMonths"] and "2026-09" not in sav["missedMonths"]
    assert body["status"] == "action_needed"
    assert [a["kind"] for a in body["actions"]] == ["annual_subscription", "savings"]
    assert body["fees"]["joiningFee"] == 50000

    james = c.get("/v1/obligations", headers=member(2)).json()
    assert james["joiningFee"]["outstanding"] == 50000
    assert james["subscription"]["status"] == "overdue" and james["status"] == "overdue"
    assert james["shares"]["status"] == "below_minimum"
    assert james["savings"]["missedMonths"] == ["2026-10", "2026-11"]

    child = c.get("/v1/obligations", headers=member(3)).json()
    assert child["memberType"] == "child"
    assert child["subscription"]["status"] == "not_required" and child["joiningFee"]["status"] == "not_required"
    assert not child["savings"]["applies"] and child["status"] == "good_standing"
    assert c.get("/v1/obligations").status_code == 401


def test_member_shares(env):
    c, _, _ = env
    body = c.get("/v1/shares", headers=member(1)).json()
    assert (body["totalShares"], body["totalValue"], body["minRequired"], body["maxAllowed"]) == (2, 100000, 1, 100)
    acc = body["accounts"][0]
    assert acc["kind"] == "ordinary" and acc["paidUp"] == 100000
    assert acc["purchases"] == [{"id": 1, "date": "2025-12-21", "type": "purchase", "shares": 2, "unitPrice": 50000.0,
                                 "amount": 100000.0, "status": "approved"}]
    assert [p["shares"] for p in acc["pending"]] == [1]
    assert body["pendingPayments"] == []           # payments_intents not deployed in this test


def test_member_savings_summary_interest(env):
    c, _, _ = env
    body = c.get("/v1/savings/summary", headers=member(1)).json()
    assert body["interestEarned"] == {"total": 400.0, "ytd": 300.0, "taxWithheld": 30.0, "year": 2026}
    acc = body["accounts"][0]
    assert acc["category"] == "member" and acc["lockedUntil"] == "2026-12-20" and acc["eligibleOn"] == "2026-12-20"
    assert body["totalBalance"] == 430400 and body["cumulativeDeposits"] == 430000
    assert body["thisMonth"] == {"month": "2026-12", "deposited": 5000.0, "minimum": 20000, "met": False, "applies": True}


def _intent(conn, id, client_id, purpose, amount, channel, status, created, posted=None):
    """Insert a row into the real payments_intents table (schema owned by app.payments.posting)."""
    conn.execute("""INSERT INTO payments_intents (id, client_id, purpose, target_type, target_id, amount, currency, channel,
                    provider, reference, status, idempotency_key, expires_at, created_at, updated_at, posted_at)
                    VALUES (?,?,?,?,?,?, 'UGX', ?,?,?,?,?,?,?,?,?)""",
                 (id, client_id, purpose, "share" if purpose == "share_purchase" else "charge", 1, amount, channel,
                  channel, f"ZCS-{id.upper():0>6}", status, f"k-{id}", created + 3600, created, created, posted))


def test_pending_payments_read_from_payments_intents(env):
    c, _, _ = env
    with main.store().conn() as conn:
        _intent(conn, "pi_1", 1, "share_purchase", 50000, "mtn", "pending", 1)
        _intent(conn, "pi_2", 2, "share_purchase", 50000, "mtn", "pending", 1)
    body = c.get("/v1/shares", headers=member(1)).json()
    assert [p["id"] for p in body["pendingPayments"]] == ["pi_1"]


# ---------------------------------------------------------------- jobs

def test_subscription_raised_on_demand_once(env):
    _, core, _ = env
    assert run(ob.raise_current_subscription(2, TODAY)) is True
    assert run(ob.raise_current_subscription(2, TODAY)) is False      # idempotent, as for the job
    assert len(core.posted_charges) == 1
    assert run(ob.raise_current_subscription(1, TODAY)) is False      # already raised in Fineract


def test_subscription_job_is_idempotent(env):
    _, core, _ = env
    first = run(ob.run_pass(TODAY))
    assert first["raised"] == 1 and first["errors"] == 0
    assert core.posted_charges == [(2, {"chargeId": 12, "amount": 20000, "dueDate": "2026-10-01",
                                        "dateFormat": "yyyy-MM-dd", "locale": "en"})]
    second = run(ob.run_pass(TODAY))
    assert second["raised"] == 0 and len(core.posted_charges) == 1
    with main.store().conn() as c:
        rows = [dict(r) for r in c.execute("SELECT client_id, period_start, status FROM obligations_subscriptions ORDER BY client_id")]
    # member 1's charge for 2025-12-20 already existed in Fineract (recorded, not re-raised); the child is exempt
    assert rows == [{"client_id": 1, "period_start": "2025-12-20", "status": "raised"},
                    {"client_id": 2, "period_start": "2026-10-01", "status": "raised"}]
    # next renewal: member 1's new period starts 2026-12-20
    run(ob.run_pass(date(2026, 12, 20)))
    assert [p[0] for p in core.posted_charges] == [2, 1] and core.posted_charges[1][1]["dueDate"] == "2026-12-20"


def test_subscription_job_recovers_from_crash_and_failure(env):
    _, core, _ = env
    with main.store().conn() as c:   # a crash after the claim, before Fineract answered
        c.execute("INSERT INTO obligations_subscriptions (client_id, period_start, amount, status, created_at, updated_at) "
                  "VALUES (2, '2026-10-01', 20000, 'raising', 1, 1)")
    core.charges[2].append(charge(2, 12, (2026, 10, 1), 20000, 0, 555))   # ...but Fineract did create it
    run(ob.run_pass(TODAY))
    assert core.posted_charges == []
    core.charges[2].pop()
    with main.store().conn() as c:
        c.execute("DELETE FROM obligations_subscriptions")
    core.fail_charge_post = True
    assert run(ob.run_pass(TODAY))["raised"] == 0
    with main.store().conn() as c:
        assert c.execute("SELECT status FROM obligations_subscriptions WHERE client_id=2").fetchone()["status"] == "failed"
    core.fail_charge_post = False
    assert run(ob.run_pass(TODAY))["raised"] == 1                     # retried on the next run


def test_subscription_held_by_maker_checker_is_not_raised_twice(env):
    _, core, _ = env
    core.hold_charge_post = True
    run(ob.run_pass(TODAY))
    run(ob.run_pass(TODAY))
    assert len(core.posted_charges) == 1
    with main.store().conn() as c:
        row = c.execute("SELECT status, command_id FROM obligations_subscriptions WHERE client_id=2").fetchone()
    assert (row["status"], row["command_id"]) == ("pending_approval", 77)


def test_reminders_are_sent_once_per_member_and_period(env):
    _, core, sent = env
    run(ob.run_pass(date(2026, 12, 26)))
    kinds = sorted((k, cid, key) for k, cid, key, _ in sent)
    assert ("subscription_due", 1, "subscription_due:1:2026-12-20") not in kinds   # renewed 12-20: grace now
    assert ("subscription_overdue", 2, "subscription_overdue:2:2026-10-01") in kinds
    assert ("savings_reminder", 1, "savings_reminder:1:2026-12") in kinds
    assert ("savings_reminder", 2, "savings_reminder:2:2026-12") in kinds
    assert ("contribution_missed", 2, "contribution_missed:2:2026-11") in kinds
    assert not any(cid == 3 for _, cid, _ in kinds)                   # child: exempt by default
    ctx = next(c for k, cid, _, c in sent if k == "subscription_overdue")
    assert ctx == {"amount": 20000, "reference": "2026-10-01", "memberName": "James"}
    n = len(sent)
    run(ob.run_pass(date(2026, 12, 27)))
    assert len(sent) == n


def test_subscription_due_reminder_before_renewal(env):
    _, _, sent = env
    run(ob.run_pass(TODAY))      # 12 days before member 1's renewal on 2026-12-20
    assert ("subscription_due", 1, "subscription_due:1:2026-12-20") in [(k, c, key) for k, c, key, _ in sent]
    assert not any(k == "savings_reminder" for k, *_ in sent)        # before the 25th


def test_reminders_respect_switches(env):
    _, _, sent = env
    scheme.save({"reminders": {"enabled": False}})
    run(ob.run_pass(date(2026, 12, 26)))
    assert sent == []


def test_unknown_alert_type_keeps_reminder_for_next_run(env, monkeypatch):
    _, _, _ = env
    monkeypatch.setattr(ob, "alert", main.alert)       # the real helper, with the real Alerts client
    main._state["alerts"] = Alerts("http://alerts", "k", transport=httpx.MockTransport(lambda r: httpx.Response(202)))
    try:
        run(ob.run_pass(date(2026, 12, 26)))
    finally:
        main._state["alerts"] = None
    with main.store().conn() as c:
        kinds = {r["kind"] for r in c.execute("SELECT kind FROM obligations_reminders")}
    # types app/alerts.py refuses are not marked sent, so they go out once the alert client knows them
    assert kinds <= set(ALERT_TYPES)


# ---------------------------------------------------------------- staff lists

def test_obligations_and_contributions_reports(env):
    c, _, _ = env
    assert c.get("/v1/admin/obligations", headers=NOBODY).status_code == 403
    assert c.get("/v1/admin/obligations").status_code == 401
    run(ob.run_pass(TODAY, raise_charges=False, reminders=False))
    rep = c.get("/v1/admin/obligations", headers=CLERK).json()
    assert rep["summary"]["members"] == 3
    assert rep["summary"]["joiningOutstanding"] == {"count": 1, "amount": 50000}
    assert rep["summary"]["subscriptions"]["overdue"] == 1 and rep["summary"]["subscriptions"]["due"] == 1
    assert rep["summary"]["subscriptionOutstanding"] == 20000
    assert {m["month"] for m in rep["calendar"]} == {"2026-12", "2027-10"}
    overdue = c.get("/v1/admin/obligations?status=subscription_overdue", headers=CLERK).json()["items"]
    assert [o["memberNo"] for o in overdue] == ["000000002"]
    assert c.get("/v1/admin/obligations?q=grace", headers=CLERK).json()["items"][0]["clientId"] == 1

    con = c.get("/v1/admin/contributions?month=2026-11", headers=CLERK).json()
    by = {r["clientId"]: r for r in con["items"]}
    assert by[1]["deposited"] == 25000 and by[1]["met"]
    assert by[2]["deposited"] == 0 and not by[2]["met"] and by[2]["held"]
    assert by[3]["minimum"] == 0 and by[3]["met"]
    assert con["summary"]["below"] == 1
    assert c.get("/v1/admin/contributions?month=2020-01", headers=CLERK).status_code == 422
    below = c.get("/v1/admin/contributions?month=2026-11&status=below", headers=CLERK).json()["items"]
    assert [r["clientId"] for r in below] == [2]
    actions = audit_actions()
    assert "viewed_obligations" in actions and "viewed_contributions" in actions


def test_inactive_accounts(env):
    _, core, _ = env
    core.savings[1]["transactions"] = [txn(1, (2026, 8, 1), 50000)]
    run(ob.run_pass(TODAY, raise_charges=False, reminders=False))
    rows = {r["clientId"]: r for r in ob.contributions_report("2026-12", "inactive")["items"]}
    assert set(rows) == {1, 3}   # no deposit since 2026-09-08; member 2 opened in October, so not yet
    assert rows[1]["lastDepositOn"] == "2026-08-01"


def test_share_register(env):
    c, _, _ = env
    assert c.get("/v1/admin/share-register", headers=NOBODY).status_code == 403
    reg = c.get("/v1/admin/share-register", headers=CLERK).json()
    assert reg["totals"]["all"] == {"holders": 2, "shares": 97, "value": 4850000, "paidUp": 4850000}
    assert reg["totals"]["founder"]["shares"] == 95
    fiona = next(h for h in reg["holders"] if h["kind"] == "founder")
    assert (fiona["flag"], fiona["percentOfLimit"], fiona["firstPurchase"]) == ("near_limit", 95.0, "2026-02-01")
    assert reg["flagged"] == 1 and {p["kind"] for p in reg["products"]} == {"ordinary", "founder"}


def test_finance_summary_from_ledger(env):
    c, _, _ = env
    assert c.get("/v1/admin/finance/summary", headers=NOBODY).status_code == 403
    rep = c.get("/v1/admin/finance/summary?from=2026-01-01&to=2026-12-08", headers=CLERK).json()
    cats = {x["key"]: x for x in rep["categories"]}
    assert cats["joining_fee"]["credits"] == 50000
    assert {k: cats["member_savings"][k] for k in ("credits", "debits", "net")} == {"credits": 25000, "debits": 5000, "net": 20000}
    assert cats["member_savings"]["trend"][rep["months"].index("2026-11")] == 20000
    assert cats["share_capital"]["credits"] == 100000
    assert rep["interestExpense"] == 400 and rep["gatewayAvailable"]  # payments_intents always exists once Payments is mounted
    assert "3120" in rep["missingGlCodes"]
    with main.store().conn() as conn:
        ts = int(datetime(2026, 11, 3, 10, tzinfo=ZoneInfo("Africa/Kampala")).timestamp())
        _intent(conn, "a", 2, "joining_fee", 50000, "mtn", "posted", ts, ts)
        _intent(conn, "b", 2, "annual_subscription", 20000, "airtel", "posted", ts, ts)
        _intent(conn, "c", 2, "joining_fee", 9999, "mtn", "failed", ts, ts)
    rep = c.get("/v1/admin/finance/summary?from=2026-01-01&to=2026-12-08", headers=CLERK).json()
    cats = {x["key"]: x for x in rep["categories"]}
    assert cats["joining_fee"]["channels"] == {"mtn": 50000} and cats["joining_fee"]["unexplained"] == 0
    # subscription collected by the gateway but no ledger credit on 4120: flagged
    assert cats["annual_subscription"]["unexplained"] == 20000
    assert rep["channels"] == {"mtn": 50000, "airtel": 20000}
    assert c.get("/v1/admin/finance/summary?from=2026-12-09&to=2026-01-01", headers=CLERK).status_code == 422


def test_pdf_reports(env):
    c, _, _ = env
    run(ob.run_pass(TODAY, raise_charges=False, reminders=False))
    for name, perm_ok in (("obligations", CLERK), ("contributions", CLERK), ("share-register", CLERK),
                          ("finance-summary", CLERK)):
        r = c.get(f"/v1/admin/reports/{name}.pdf", headers=perm_ok)
        assert r.status_code == 200 and r.content[:5] == b"%PDF-", name
        assert r.headers["content-type"] == "application/pdf"
        assert c.get(f"/v1/admin/reports/{name}.pdf", headers=NOBODY).status_code == 403
    assert c.get("/v1/admin/reports/secrets.pdf", headers=ADMIN).status_code == 404
    assert c.get("/v1/admin/reports/obligations.pdf").status_code == 401


# ---------------------------------------------------------------- scheme config admin API

def test_scheme_config_validation(env):
    assert scheme.validate(scheme.DEFAULTS) == []
    _, errors = scheme.preview({"fees": {"joiningFee": -1, "graceDays": "30", "renewalMonths": True}})
    assert sorted(errors) == ["fees.graceDays must be a whole number", "fees.joiningFee must be between 0 and 10,000,000",
                              "fees.renewalMonths must be a whole number"]
    _, errors = scheme.preview({"shares": {"maxShares": {"founder": 0}}, "terms": {"rulesUrl": "http://x.test"},
                                "fineract": {"paymentTypeIds": {"mtn": -3, "visa": 4}}, "feez": {}})
    assert "feez is not a scheme setting" in errors
    assert "shares.maxShares.founder must be between 1 and 10,000,000" in errors
    assert "terms.rulesUrl must be empty or an https:// link" in errors
    assert "fineract.paymentTypeIds.mtn must be empty or a positive Fineract id" in errors
    assert not any("visa" in e for e in errors)        # paymentTypeIds accepts new channels
    _, errors = scheme.preview({"eligibility": {"nationalities": ["UG", "kenya"]}, "savings": {"reminderDay": 31}})
    assert sorted(errors) == ['eligibility.nationalities must be "any" or a list of 2-letter country codes',
                              "savings.reminderDay must be between 1 and 28"]
    _, errors = scheme.preview({"finance": {"categories": [{"key": "a", "label": "", "glCodes": []}]}})
    assert len(errors) == 3
    with pytest.raises(scheme.SchemeValidationError):
        scheme.save({"brand": {"currency": "USD"}})
    assert scheme.get()["brand"]["currency"] == "UGX"


def test_scheme_config_admin_api(env):
    c, core, _ = env
    assert c.get("/v1/admin/scheme-config", headers=NOBODY).status_code == 403
    got = c.get("/v1/admin/scheme-config", headers=CLERK).json()
    assert got["version"] == 0 and got["config"]["fineract"]["joiningFeeChargeId"] == 11
    upd = {"update": {"fees": {"joiningFee": 60000}, "shares": {"maxShares": {"founder": 500}}}, "reason": "AGM 2026"}
    assert c.put("/v1/admin/scheme-config", headers=CLERK, json=upd).status_code == 403
    preview = c.put("/v1/admin/scheme-config", headers=ADMIN, json={**upd, "dryRun": True}).json()
    assert preview["changes"] == [{"path": "fees.joiningFee", "from": 50000, "to": 60000},
                                  {"path": "shares.maxShares.founder", "from": 100, "to": 500}]
    assert "keeps its old amount" in preview["warnings"][0]
    assert scheme.get()["fees"]["joiningFee"] == 50000             # dry run saved nothing
    r = c.put("/v1/admin/scheme-config", headers=ADMIN, json={**upd, "baseVersion": 0, "syncFineract": True}).json()
    assert r["version"] == 1 and r["config"]["fees"]["joiningFee"] == 60000
    assert r["fineract"] == [{"setting": "fees.joiningFee", "chargeId": 11, "amount": 60000, "ok": True}]
    # the charge is changed with the administrator's own credentials, not the gateway service user
    assert core.charge_puts == [(11, {"amount": 60000, "locale": "en"}, ADMIN["X-Staff-Authorization"])]
    assert json.loads(open(os.environ["SCHEME_CONFIG"]).read())["fees"]["joiningFee"] == 60000
    stale = c.put("/v1/admin/scheme-config", headers=ADMIN, json={**upd, "baseVersion": 0})
    assert stale.status_code == 409
    bad = c.put("/v1/admin/scheme-config", headers=ADMIN, json={"update": {"brand": {"currency": "KES"}}})
    assert bad.status_code == 422 and "cannot be changed" in bad.json()["errors"][0]
    hist = c.get("/v1/admin/scheme-config/history", headers=CLERK).json()["items"]
    assert len(hist) == 1 and hist[0]["by"] == "admin" and hist[0]["reason"] == "AGM 2026"
    assert hist[0]["changes"][0]["path"] == "fees.joiningFee"
    assert audit_actions("scheme_config_changed") == [("staff:admin", "scheme_config_changed")]


def test_new_fee_used_by_subscription_job(env):
    _, core, _ = env
    scheme.save({"fees": {"annualSubscription": 25000}})
    run(ob.run_pass(TODAY))
    assert core.posted_charges[0][1]["amount"] == 25000


def test_zera_config_apply_dry_run():
    """deploy/finance/zera is outside this container's mount when run in docker: run it when present."""
    here = os.path.dirname(__file__)
    path = os.path.join(here, "..", "..", "deploy", "finance", "zera", "test_apply_zera.py")
    if not os.path.exists(path):
        pytest.skip("deploy/finance not mounted")
    import runpy
    import unittest
    mod = runpy.run_path(path)
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(mod["ApplyZeraTest"]))
    assert unittest.TextTestRunner(verbosity=0).run(suite).wasSuccessful()
