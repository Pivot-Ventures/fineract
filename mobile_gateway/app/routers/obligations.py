"""Membership obligations, share holdings, savings compliance and the scheme-config admin API.

Scope v1.0 sections 3.2 (fees and subscriptions), 3.3 (share capital), 3.4 (savings contributions),
3.7 (financial dashboard, share and savings management, reporting) and 6.2 (interest shown to members).

Fineract is the system of record: the joining fee and each annual subscription are client charges
(`fineract.joiningFeeChargeId`, `fineract.annualSubscriptionChargeId`), shares are share accounts,
savings are savings accounts, and every collection is a double-entry journal in Fineract. This
module only reads them, raises the subscription charge on each renewal date, sends reminders, and
keeps a nightly per-member snapshot so staff lists do not hit Fineract once per member.

Member:  GET /v1/obligations, GET /v1/shares, GET /v1/savings/summary
Staff:   GET|PUT /v1/admin/scheme-config (PUT: ALL_FUNCTIONS; {update, baseVersion?, reason?, dryRun?,
         syncFineract?}), GET /v1/admin/scheme-config/history, GET /v1/admin/obligations[/{clientId}],
         POST /v1/admin/obligations/refresh, POST /v1/admin/obligations/run (ALL_FUNCTIONS),
         GET /v1/admin/contributions?month=, GET /v1/admin/share-register,
         GET /v1/admin/finance/summary?from=&to=, GET /v1/admin/reports/{name}.pdf
Job:     obligations_daily (once a local day at/after reminders.runAtHour, GATEWAY_JOBS=true)

Dates are local to the tenant (TENANT_TZ, Africa/Kampala). A renewal period starts on the
joining (Fineract activation) date plus a whole number of `fees.renewalMonths`; a day that does not
exist in the target month (31st, 29 Feb) is clamped to the month's last day.
"""

import asyncio
import calendar
import io
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.responses import Response

from .. import scheme
from ..config import get_settings
from ..deps import (ApiError, MemberContext, alert, awaiting_approval, client_ip, core, member_ctx, now,
                    staff_identity, staff_with, store)
from ..fineract import FineractError
from ..jobs import Job

log = logging.getLogger("gateway.obligations")

SCHEMA = """
CREATE TABLE IF NOT EXISTS obligations_scheme_history (
    version     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          INTEGER NOT NULL,
    actor       TEXT NOT NULL,
    reason      TEXT,
    diff        TEXT NOT NULL,              -- [{path, from, to}]
    snapshot    TEXT NOT NULL,              -- full config after the change
    fineract    TEXT                        -- charge sync results, if any
);
CREATE TABLE IF NOT EXISTS obligations_subscriptions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id           INTEGER NOT NULL,
    period_start        TEXT NOT NULL,      -- yyyy-mm-dd, also the charge due date
    amount              INTEGER NOT NULL,
    status              TEXT NOT NULL,      -- raising | raised | pending_approval | failed
    fineract_charge_id  INTEGER,            -- the client charge id (m_client_charge)
    command_id          INTEGER,            -- maker-checker command, when held
    error               TEXT,
    created_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL,
    UNIQUE (client_id, period_start)
);
CREATE TABLE IF NOT EXISTS obligations_reminders (
    client_id   INTEGER NOT NULL,
    kind        TEXT NOT NULL,              -- subscription_due | subscription_overdue | savings_reminder | contribution_missed
    period_key  TEXT NOT NULL,              -- due date or yyyy-mm
    sent_at     INTEGER NOT NULL,
    PRIMARY KEY (client_id, kind, period_key)
);
CREATE TABLE IF NOT EXISTS obligations_member_status (
    client_id   INTEGER PRIMARY KEY,
    member_no   TEXT,
    name        TEXT,
    member_type TEXT,
    overall     TEXT,
    data        TEXT NOT NULL,              -- the computed obligations (JSON)
    updated_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS obligations_runs (
    run_date    TEXT PRIMARY KEY,           -- local date of the daily pass
    started_at  INTEGER NOT NULL,
    finished_at INTEGER,
    members     INTEGER,
    raised      INTEGER,
    reminders   INTEGER,
    errors      INTEGER
);
"""

router = APIRouter()

# Fineract enum ids (PurchasedSharesStatusType)
SHARE_APPLIED, SHARE_APPROVED, SHARE_REJECTED, SHARE_PURCHASED, SHARE_REDEEMED = 100, 300, 400, 500, 600
MONTHS_TRACKED = 13          # monthly savings totals kept in the snapshot (this month + 12)
CONCURRENCY = 6              # parallel Fineract reads in staff reports


@dataclass(frozen=True)
class Settings:
    page_size: int = 200


SETTINGS = Settings()


# ================================================================ date helpers

def tz() -> ZoneInfo:
    return ZoneInfo(get_settings().tenant_tz)


def local_today() -> date:
    return datetime.now(tz()).date()


def fdate(v) -> date | None:
    """Fineract date ([y, m, d] or 'yyyy-mm-dd') -> date."""
    if isinstance(v, (list, tuple)) and len(v) >= 3:
        return date(int(v[0]), int(v[1]), int(v[2]))
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v[:10]):
        return date.fromisoformat(v[:10])
    return None


def iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def month_start(key: str) -> date:
    return date(int(key[:4]), int(key[5:7]), 1)


def month_end(key: str) -> date:
    d = month_start(key)
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def prev_month(key: str) -> str:
    return month_key(add_months(month_start(key), -1))


def last_months(today: date, n: int) -> list[str]:
    """[this month, previous, ...] n keys."""
    return [month_key(add_months(date(today.year, today.month, 1), -i)) for i in range(n)]


# ================================================================ pure computation

def period_for(joined: date, today: date, months: int, first_at_joining: bool) -> tuple[date | None, date]:
    """(start of the renewal period containing `today` or None if the first is still ahead,
    start of the next period)."""
    k0 = 0 if first_at_joining else 1
    elapsed = (today.year - joined.year) * 12 + today.month - joined.month
    k = max(k0, elapsed // months + 1)
    while k >= k0 and add_months(joined, k * months) > today:
        k -= 1
    if k < k0:
        return None, add_months(joined, k0 * months)
    return add_months(joined, k * months), add_months(joined, (k + 1) * months)


def charge_paid(c: dict) -> bool:
    return bool(c.get("isPaid") or c.get("isWaived")) or float(c.get("amountOutstanding") or 0) <= 0


def active_charges(charges: list, charge_id) -> list:
    return [c for c in charges or [] if charge_id and c.get("chargeId") == charge_id and c.get("isActive", True) is not False]


def joining_fee_status(cfg: dict, charges: list) -> dict:
    fee = cfg["fees"]["joiningFee"]
    cid = cfg["fineract"].get("joiningFeeChargeId")
    if not cid:
        return {"status": "not_configured", "amount": fee, "paid": 0, "outstanding": 0, "dueDate": None}
    mine = active_charges(charges, cid)
    if not mine:
        return {"status": "not_required" if fee <= 0 else "not_raised", "amount": fee, "paid": 0,
                "outstanding": 0 if fee <= 0 else fee, "dueDate": None}
    amount = sum(float(c.get("amount") or 0) for c in mine)
    paid = sum(float(c.get("amountPaid") or 0) for c in mine)
    outstanding = sum(0 if charge_paid(c) else float(c.get("amountOutstanding") or 0) for c in mine)
    due = min((fdate(c.get("dueDate")) for c in mine if fdate(c.get("dueDate"))), default=None)
    return {"status": "paid" if outstanding <= 0 else "outstanding", "amount": amount, "paid": paid,
            "outstanding": outstanding, "dueDate": iso(due)}


def subscription_status(cfg: dict, today: date, joined: date | None, charges: list) -> dict:
    """Status of the annual subscription: paid | due | grace | overdue | not_due | not_required."""
    fees = cfg["fees"]
    fee, months, grace = fees["annualSubscription"], fees["renewalMonths"], fees["graceDays"]
    cid = cfg["fineract"].get("annualSubscriptionChargeId")
    mine = active_charges(charges, cid)
    by_due = {}
    for c in mine:
        d = fdate(c.get("dueDate"))
        if d:
            by_due.setdefault(d, []).append(c)
    # Each unpaid subscription charge, oldest first. A payment settles one charge, so the app pays
    # dueCharges[0] (targetId = its id) and then the next; when the list is empty but the current
    # period is owed, a payment with no targetId raises this period's charge first.
    unpaid = sorted((c for c in mine if not charge_paid(c)), key=lambda c: (fdate(c.get("dueDate")) or date.max, c.get("id") or 0))
    out = {"amount": fee, "renewalMonths": months, "graceDays": grace,
           "dueCharges": [{"chargeId": c.get("id"), "dueDate": iso(fdate(c.get("dueDate"))),
                           "amount": float(c.get("amountOutstanding") or 0)} for c in unpaid]}
    if joined is None:
        return {**out, "status": "not_due", "periodStart": None, "periodEnd": None, "dueDate": None,
                "graceEndsOn": None, "renewalDate": None, "outstanding": 0, "arrears": 0}
    start, nxt = period_for(joined, today, months, fees["firstSubscriptionAtJoining"])
    # arrears: earlier periods' charges still unpaid
    arrears = sum(float(c.get("amountOutstanding") or 0) for d, cs in by_due.items()
                  if start is None or d < start for c in cs if not charge_paid(c))
    if start is None:
        status = "due" if (nxt - today).days <= fees["reminderDaysBefore"] and fee > 0 else "not_due"
        return {**out, "status": "overdue" if arrears > 0 else status, "periodStart": None, "periodEnd": None,
                "dueDate": iso(nxt), "graceEndsOn": iso(nxt + timedelta(days=grace)), "renewalDate": iso(nxt),
                "outstanding": 0, "arrears": arrears}
    cur = by_due.get(start, [])
    if cur:
        outstanding = sum(0 if charge_paid(c) else float(c.get("amountOutstanding") or 0) for c in cur)
        amount = sum(float(c.get("amount") or 0) for c in cur)
    else:
        outstanding = amount = float(fee)  # not raised yet (job runs daily) -- still owed
    due, grace_end = start, start + timedelta(days=grace)
    if outstanding > 0:
        status = "due" if today <= due else ("grace" if today <= grace_end else "overdue")
    elif fee > 0 and (nxt - today).days <= fees["reminderDaysBefore"]:
        status, due, grace_end = "due", nxt, nxt + timedelta(days=grace)   # renewal coming up
    else:
        status = "paid" if fee > 0 or cur else "not_required"
    if arrears > 0:
        status = "overdue"
    return {**out, "amount": amount, "status": status, "periodStart": iso(start), "periodEnd": iso(nxt - timedelta(days=1)),
            "dueDate": iso(due), "graceEndsOn": iso(grace_end), "renewalDate": iso(nxt),
            "outstanding": outstanding, "arrears": arrears}


def share_kind(cfg: dict, product_id) -> str:
    return "founder" if product_id and product_id == cfg["fineract"].get("shareProductIdFounder") else "ordinary"


def shares_status(cfg: dict, share_accounts: list) -> dict:
    held = pending = 0
    kinds = set()
    for a in share_accounts or []:
        st = a.get("status") or {}
        if st.get("active") or st.get("approved"):
            held += int(a.get("totalApprovedShares") or 0)
            kinds.add(share_kind(cfg, a.get("productId")))
        if st.get("active") or st.get("submittedAndPendingApproval") or st.get("approved"):
            pending += int(a.get("totalPendingForApprovalShares") or 0)
    kind = "founder" if "founder" in kinds else "ordinary"
    required = cfg["shares"]["minSharesForMembership"]
    limit = cfg["shares"]["maxShares"][kind]
    status = "over_limit" if held > limit else ("ok" if held >= required else "below_minimum")
    return {"held": held, "pending": pending, "required": required, "limit": limit, "kind": kind,
            "unitPrice": cfg["shares"]["unitPrice"], "status": status}


def member_type(cfg: dict, client: dict, savings: list) -> str:
    f = cfg["fineract"]
    legal = (client.get("legalForm") or {}).get("id") or client.get("legalFormId")
    if legal and legal == f.get("legalFormEntity") and f.get("legalFormEntity") != f.get("legalFormPerson"):
        return "institution"
    pids = {s.get("savingsProductId") or s.get("productId") for s in savings}
    if f.get("childSavingsProductId") and f["childSavingsProductId"] in pids:
        return "child"
    if f.get("institutionSavingsProductId") and f["institutionSavingsProductId"] in pids:
        return "institution"
    return "individual"


def savings_category(cfg: dict, product_id) -> str:
    f = cfg["fineract"]
    if product_id and product_id == f.get("childSavingsProductId"):
        return "children"
    if product_id and product_id == f.get("institutionSavingsProductId"):
        return "institution"
    if product_id and product_id == f.get("savingsProductId"):
        return "member"
    return "other"


def counts_for_minimum(cfg: dict, mtype: str, product_id) -> bool:
    """Accounts whose deposits count towards the monthly minimum for this member type."""
    f = cfg["fineract"]
    wanted = {"individual": f.get("savingsProductId"), "institution": f.get("institutionSavingsProductId"),
              "child": f.get("childSavingsProductId")}.get(mtype)
    return product_id == wanted if wanted else True


def txn_live(t: dict) -> bool:
    return not t.get("reversed")


def monthly_deposits(savings: list, keys: list[str]) -> dict:
    totals = {k: 0.0 for k in keys}
    for s in savings:
        for t in s.get("transactions") or []:
            d = fdate(t.get("date"))
            if d and txn_live(t) and (t.get("transactionType") or {}).get("deposit"):
                k = month_key(d)
                if k in totals:
                    totals[k] += float(t.get("amount") or 0)
    return totals


def last_deposit(savings: list) -> date | None:
    days = [fdate(t.get("date")) for s in savings for t in s.get("transactions") or []
            if txn_live(t) and (t.get("transactionType") or {}).get("deposit")]
    return max((d for d in days if d), default=None)


def commencement(savings: list) -> date | None:
    days = [fdate((s.get("timeline") or {}).get("activatedOnDate")) for s in savings]
    return min((d for d in days if d), default=None)


def month_counts(key: str, commenced: date | None) -> bool:
    """A month is held to the minimum once the account was active on its first day (the month an
    account opens is a free first month)."""
    return commenced is not None and commenced <= month_start(key)


def savings_status(cfg: dict, today: date, mtype: str, savings: list) -> dict:
    sv = cfg["savings"]
    applies = bool(sv["minimumAppliesTo"].get(mtype, True))
    counted = [s for s in savings if counts_for_minimum(cfg, mtype, s.get("savingsProductId"))]
    keys = last_months(today, MONTHS_TRACKED)
    totals = monthly_deposits(counted, keys)
    commenced = commencement(counted)
    minimum = sv["monthlyMinimum"]
    this = keys[0]
    missed = [k for k in keys[1:] if applies and minimum > 0 and month_counts(k, commenced) and totals[k] < minimum]
    last = last_deposit(counted)
    inactive_since = add_months(today, -sv["inactiveAfterMonths"])
    inactive = commenced is not None and commenced <= inactive_since and (last is None or last <= inactive_since)
    eligible_on = add_months(commenced, sv["eligibilityMonths"]) if commenced else None
    return {
        "applies": applies,
        "monthlyMinimum": minimum,
        "month": this,
        "thisMonth": totals[this],
        "metThisMonth": (not applies) or totals[this] >= minimum,
        "shortfallThisMonth": max(0.0, minimum - totals[this]) if applies else 0.0,
        "months": totals,
        "missedMonths": sorted(missed),
        "lastDepositOn": iso(last),
        "inactive": inactive,
        "commencedOn": iso(commenced),
        "eligibilityMonths": sv["eligibilityMonths"],
        "eligibleOn": iso(eligible_on),
        "eligible": bool(eligible_on and today >= eligible_on),
    }


def compute_obligations(cfg: dict, today: date, client: dict, charges: list, share_accounts: list,
                        savings: list) -> dict:
    """Everything a member owes or must keep up, from Fineract records. Pure: no I/O."""
    mtype = member_type(cfg, client, savings)
    fees_apply = bool(cfg["fees"]["appliesTo"].get(mtype, True))
    joined = fdate(client.get("activationDate") or (client.get("timeline") or {}).get("activatedOnDate"))
    joining = joining_fee_status(cfg, charges)
    sub = subscription_status(cfg, today, joined, charges)
    if not fees_apply:
        if joining["status"] in ("not_raised",):
            joining = {**joining, "status": "not_required", "outstanding": 0}
        if not active_charges(charges, cfg["fineract"].get("annualSubscriptionChargeId")):
            sub = {**sub, "status": "not_required", "outstanding": 0, "arrears": 0}
    shares = shares_status(cfg, share_accounts)
    sav = savings_status(cfg, today, mtype, savings)
    actions = []
    if joining["outstanding"] > 0:
        actions.append({"kind": "joining_fee", "amount": joining["outstanding"]})
    if sub["status"] in ("due", "grace", "overdue"):
        actions.append({"kind": "annual_subscription", "amount": (sub["outstanding"] or sub["amount"]) + sub["arrears"],
                        "dueDate": sub["dueDate"], "status": sub["status"]})
    if shares["status"] == "below_minimum":
        actions.append({"kind": "shares", "shares": shares["required"] - shares["held"],
                        "amount": (shares["required"] - shares["held"]) * shares["unitPrice"]})
    if sav["applies"] and not sav["metThisMonth"]:
        actions.append({"kind": "savings", "amount": sav["shortfallThisMonth"], "month": sav["month"]})
    if sub["status"] == "overdue" or (joining["outstanding"] > 0 and joined and (today - joined).days > cfg["fees"]["graceDays"]):
        overall = "overdue"
    elif any(a["kind"] in ("joining_fee", "annual_subscription", "shares") for a in actions):
        overall = "action_needed"
    else:
        overall = "good_standing"
    return {
        "clientId": client.get("id"),
        "memberNo": client.get("accountNo"),
        "name": client.get("displayName"),
        "memberType": mtype,
        "joinedOn": iso(joined),
        "currency": cfg["brand"]["currency"],
        "asOf": iso(today),
        "status": overall,
        "joiningFee": joining,
        "subscription": sub,
        "shares": shares,
        "savings": sav,
        "actions": actions,
    }


# ================================================================ Fineract reads

def page_items(resp) -> list:
    return resp.get("pageItems", []) if isinstance(resp, dict) else (resp or [])


async def client_charges(cid: int) -> list:
    return page_items(await core().get(f"/clients/{int(cid)}/charges", chargeStatus="all", limit=500))


async def savings_details(accounts: dict) -> list:
    out = []
    for item in accounts.get("savingsAccounts") or []:
        st = item.get("status") or {}
        if not (st.get("active") or st.get("value") in ("Active",)):
            continue
        out.append(await core().get(f"/savingsaccounts/{int(item['id'])}", associations="transactions"))
    return out


async def member_records(cid: int, client: dict | None = None):
    client = client or await core().get(f"/clients/{int(cid)}")
    charges = await client_charges(cid)
    accounts = await core().get(f"/clients/{int(cid)}/accounts") or {}
    savings = await savings_details(accounts)
    return client, charges, accounts, savings


async def raise_current_subscription(cid: int, today: date | None = None) -> bool:
    """Raise this period's subscription charge for one member now (instead of waiting for the daily
    job), e.g. when the member pays before the job has run. True when a charge was raised."""
    cfg, today = scheme.get(), today or local_today()
    client, charges, _, savings = await member_records(cid)
    if not cfg["fees"]["appliesTo"].get(member_type(cfg, client, savings), True):
        return False
    return bool(await ensure_subscription(cfg, today, client, charges))


async def all_active_clients():
    offset = 0
    while True:
        page = await core().get("/clients", status="active", limit=SETTINGS.page_size, offset=offset,
                                orderBy="id", sortOrder="ASC")
        rows = page_items(page)
        for c in rows:
            yield c
        offset += len(rows)
        total = page.get("totalFilteredRecords") if isinstance(page, dict) else None
        if not rows or (total is not None and offset >= total) or len(rows) < SETTINGS.page_size:
            return


# ================================================================ subscription charges (job)

def _db():
    return store().conn()


async def ensure_subscription(cfg: dict, today: date, client: dict, charges: list) -> dict | None:
    """Raise this period's subscription charge once. Returns the new charge (as Fineract would
    list it) when one was raised now. Idempotent: UNIQUE(client_id, period_start)."""
    cid = int(client["id"])
    charge_id = cfg["fineract"].get("annualSubscriptionChargeId")
    fee = int(cfg["fees"]["annualSubscription"])
    joined = fdate(client.get("activationDate") or (client.get("timeline") or {}).get("activatedOnDate"))
    if not charge_id or fee <= 0 or joined is None:
        return None
    start, _ = period_for(joined, today, cfg["fees"]["renewalMonths"], cfg["fees"]["firstSubscriptionAtJoining"])
    if start is None:
        return None
    key, t = start.isoformat(), now()
    existing = [c for c in active_charges(charges, charge_id) if fdate(c.get("dueDate")) == start]
    with _db() as c:
        row = c.execute("SELECT * FROM obligations_subscriptions WHERE client_id=? AND period_start=?", (cid, key)).fetchone()
        if existing:   # raised by an earlier run, a crashed run, or staff by hand
            if not row or row["status"] != "raised":
                c.execute("""INSERT INTO obligations_subscriptions (client_id, period_start, amount, status, fineract_charge_id,
                             created_at, updated_at) VALUES (?,?,?,'raised',?,?,?)
                             ON CONFLICT(client_id, period_start) DO UPDATE SET status='raised',
                             fineract_charge_id=excluded.fineract_charge_id, error=NULL, updated_at=excluded.updated_at""",
                          (cid, key, int(float(existing[0].get("amount") or fee)), existing[0].get("id"), t, t))
            return None
        if row and row["status"] in ("raised", "pending_approval"):
            return None   # raised before and since removed/waived by staff, or waiting for a checker
        claimed = c.execute("""INSERT OR IGNORE INTO obligations_subscriptions (client_id, period_start, amount, status,
                               created_at, updated_at) VALUES (?,?,?,'raising',?,?)""", (cid, key, fee, t, t)).rowcount
        if not claimed:
            c.execute("UPDATE obligations_subscriptions SET status='raising', amount=?, updated_at=? WHERE client_id=? AND period_start=?",
                      (fee, t, cid, key))
    try:
        res = await core().post(f"/clients/{cid}/charges", {
            "chargeId": charge_id, "amount": fee, "dueDate": key, "dateFormat": "yyyy-MM-dd", "locale": "en"})
    except FineractError as exc:
        with _db() as c:
            c.execute("UPDATE obligations_subscriptions SET status='failed', error=?, updated_at=? WHERE client_id=? AND period_start=?",
                      (exc.message[:300], now(), cid, key))
        log.warning("subscription charge for member %s period %s failed: %s", cid, key, exc.message[:120])
        return None
    with _db() as c:
        if awaiting_approval(res):
            c.execute("""UPDATE obligations_subscriptions SET status='pending_approval', command_id=?, error=NULL, updated_at=?
                         WHERE client_id=? AND period_start=?""", ((res or {}).get("commandId"), now(), cid, key))
            return None
        c.execute("""UPDATE obligations_subscriptions SET status='raised', fineract_charge_id=?, error=NULL, updated_at=?
                     WHERE client_id=? AND period_start=?""", (res.get("resourceId"), now(), cid, key))
    store().audit("system", "subscription_charge_raised", cid, {"period": key, "amount": fee, "chargeId": res.get("resourceId")})
    return {"id": res.get("resourceId"), "chargeId": charge_id, "dueDate": [start.year, start.month, start.day],
            "amount": fee, "amountPaid": 0, "amountOutstanding": fee, "isPaid": False, "isActive": True}


# ================================================================ reminders (job)

REMINDER_KINDS = ("subscription_due", "subscription_overdue", "savings_reminder", "contribution_missed")


def due_reminders(cfg: dict, today: date, ob: dict) -> list[tuple[str, str, dict]]:
    """(kind, period_key, context) reminders this member should have by now. Pure."""
    r = cfg["reminders"]
    if not r["enabled"]:
        return []
    out = []
    sub, sav = ob["subscription"], ob["savings"]
    amount = int(sub.get("outstanding") or sub.get("amount") or 0) + int(sub.get("arrears") or 0)
    if r["subscriptionDue"] and sub["status"] == "due" and sub["dueDate"]:
        out.append(("subscription_due", sub["dueDate"], {"amount": amount, "reference": sub["dueDate"]}))
    if r["subscriptionOverdue"] and sub["status"] == "overdue" and sub["dueDate"]:
        out.append(("subscription_overdue", sub["dueDate"], {"amount": amount, "reference": sub["dueDate"]}))
    if sav["applies"] and sav["monthlyMinimum"] > 0:
        this = sav["month"]
        if (r["savingsReminder"] and today.day >= cfg["savings"]["reminderDay"] and not sav["metThisMonth"]
                and month_counts(this, fdate(sav["commencedOn"]))):
            out.append(("savings_reminder", this, {"amount": int(sav["shortfallThisMonth"]), "reference": this}))
        prev = prev_month(this)
        if r["contributionMissed"] and prev in sav["missedMonths"]:
            out.append(("contribution_missed", prev, {"amount": int(sav["monthlyMinimum"] - sav["months"].get(prev, 0)),
                                                      "reference": prev}))
    return out


def claim_reminder(cid: int, kind: str, key: str) -> bool:
    with _db() as c:
        return c.execute("INSERT OR IGNORE INTO obligations_reminders (client_id, kind, period_key, sent_at) VALUES (?,?,?,?)",
                         (cid, kind, key, now())).rowcount == 1


def unclaim_reminder(cid: int, kind: str, key: str):
    with _db() as c:
        c.execute("DELETE FROM obligations_reminders WHERE client_id=? AND kind=? AND period_key=?", (cid, kind, key))


def send_reminders(cfg: dict, today: date, ob: dict, client: dict) -> int:
    sent = 0
    cid = int(ob["clientId"])
    for kind, key, ctx in due_reminders(cfg, today, ob):
        if not claim_reminder(cid, kind, key):
            continue
        try:
            alert(kind, cid, f"{kind}:{cid}:{key}", {**ctx, "memberName": (client.get("firstname") or "").title()}, client)
        except ValueError:
            # The gateway's alert client does not know this type yet: keep it unsent and retry next run.
            unclaim_reminder(cid, kind, key)
            log.warning("alert type %s is not enabled in app/alerts.py; reminder kept for the next run", kind)
            continue
        sent += 1
    return sent


# ================================================================ daily pass + snapshot

def save_snapshot(ob: dict):
    with _db() as c:
        c.execute("""INSERT INTO obligations_member_status (client_id, member_no, name, member_type, overall, data, updated_at)
                     VALUES (?,?,?,?,?,?,?) ON CONFLICT(client_id) DO UPDATE SET member_no=excluded.member_no,
                     name=excluded.name, member_type=excluded.member_type, overall=excluded.overall, data=excluded.data,
                     updated_at=excluded.updated_at""",
                  (ob["clientId"], ob["memberNo"], ob["name"], ob["memberType"], ob["status"], json.dumps(ob), now()))


_pass_lock = asyncio.Lock()


async def run_pass(today: date | None = None, raise_charges: bool = True, reminders: bool = True) -> dict:
    """One pass over every active member: raise due subscriptions, send reminders, refresh the
    snapshot. Each member is independent: one failure does not stop the pass."""
    cfg, today = scheme.get(), today or local_today()
    stats = {"members": 0, "raised": 0, "reminders": 0, "errors": 0}
    async with _pass_lock:
        seen = set()
        async for c in all_active_clients():
            cid = int(c["id"])
            seen.add(cid)
            stats["members"] += 1
            try:
                client, charges, accounts, savings = await member_records(cid, c)
                mtype = member_type(cfg, client, savings)
                if raise_charges and cfg["fees"]["appliesTo"].get(mtype, True):
                    new = await ensure_subscription(cfg, today, client, charges)
                    if new:
                        charges = charges + [new]
                        stats["raised"] += 1
                ob = compute_obligations(cfg, today, client, charges, accounts.get("shareAccounts") or [], savings)
                if reminders:
                    stats["reminders"] += send_reminders(cfg, today, ob, client)
                save_snapshot(ob)
            except Exception as exc:  # noqa: BLE001 -- keep going; logged without personal data
                stats["errors"] += 1
                log.warning("obligations pass: member %s skipped: %s", cid, exc.__class__.__name__)
        if stats["errors"] == 0:
            with _db() as conn:   # members no longer active drop out of the staff lists
                rows = conn.execute("SELECT client_id FROM obligations_member_status").fetchall()
                gone = [r["client_id"] for r in rows if r["client_id"] not in seen]
                conn.executemany("DELETE FROM obligations_member_status WHERE client_id=?", [(g,) for g in gone])
    return stats


async def daily_job(at: datetime | None = None):
    """Runs at most once per local day, at or after reminders.runAtHour."""
    at = (at or datetime.now(tz())).astimezone(tz())
    cfg = scheme.get()
    if at.hour < cfg["reminders"]["runAtHour"]:
        return None
    day = at.date().isoformat()
    with _db() as c:
        if not c.execute("INSERT OR IGNORE INTO obligations_runs (run_date, started_at) VALUES (?,?)", (day, now())).rowcount:
            return None
    try:
        stats = await run_pass(at.date())
    except Exception:
        with _db() as c:   # e.g. Fineract down while listing members: let the next tick retry today
            c.execute("DELETE FROM obligations_runs WHERE run_date=? AND finished_at IS NULL", (day,))
        raise
    with _db() as c:
        c.execute("UPDATE obligations_runs SET finished_at=?, members=?, raised=?, reminders=?, errors=? WHERE run_date=?",
                  (now(), stats["members"], stats["raised"], stats["reminders"], stats["errors"], day))
    return stats


JOBS = [Job("obligations_daily", 900, daily_job)]


# ================================================================ member endpoints

@router.get("/v1/obligations")
async def my_obligations(ctx: MemberContext = Depends(member_ctx)):
    cfg = scheme.get()
    client, charges, accounts, savings = await member_records(ctx.client_id)
    ob = compute_obligations(cfg, local_today(), client, charges, accounts.get("shareAccounts") or [], savings)
    ob["fees"] = {"joiningFee": cfg["fees"]["joiningFee"], "annualSubscription": cfg["fees"]["annualSubscription"],
                  "monthlyMinimumSavings": cfg["savings"]["monthlyMinimum"], "shareUnitPrice": cfg["shares"]["unitPrice"]}
    return ob


def map_purchase(p: dict) -> dict:
    status = (p.get("status") or {}).get("id")
    kind = (p.get("type") or {}).get("id")
    return {
        "id": p.get("id"),
        "date": iso(fdate(p.get("purchasedDate"))),
        "type": "redeem" if kind == SHARE_REDEEMED else ("charge" if kind == 700 else "purchase"),
        "shares": int(p.get("numberOfShares") or 0),
        "unitPrice": float(p.get("purchasedPrice") or 0),
        "amount": float(p.get("amount") or 0),
        "status": {SHARE_APPLIED: "pending", SHARE_APPROVED: "approved", SHARE_REJECTED: "rejected"}.get(status, "other"),
    }


def map_share_account(cfg: dict, d: dict) -> dict:
    summary = d.get("summary") or {}
    st = d.get("status") or {}
    purchases = [map_purchase(p) for p in d.get("purchasedShares") or [] if (p.get("type") or {}).get("id") != 700]
    approved = int(summary.get("totalApprovedShares") or sum(
        p["shares"] * (-1 if p["type"] == "redeem" else 1) for p in purchases if p["status"] == "approved"))
    # One price everywhere: the scheme unit price (payments charge it and posting refuses a Fineract
    # product price that differs). A mismatch is flagged so the app can say purchases are paused.
    unit = float(cfg["shares"]["unitPrice"])
    market = d.get("currentMarketPrice")
    mismatch = market is not None and int(round(float(market))) != int(unit)
    paid_up = sum(p["amount"] * (-1 if p["type"] == "redeem" else 1) for p in purchases if p["status"] == "approved")
    kind = share_kind(cfg, d.get("productId"))
    return {
        "id": d.get("id"), "accountNo": d.get("accountNo"), "product": d.get("productName"),
        "productId": d.get("productId"), "kind": kind, "status": st.get("value"), "active": bool(st.get("active")),
        "shares": approved, "pendingShares": int(summary.get("totalPendingForApprovalShares") or 0),
        "unitPrice": unit, "value": approved * unit, "paidUp": paid_up, "priceMismatch": mismatch,
        "limit": cfg["shares"]["maxShares"][kind],
        "purchases": sorted([p for p in purchases if p["status"] != "pending"], key=lambda p: (p["date"] or "", p["id"] or 0)),
        "pending": [p for p in purchases if p["status"] == "pending"],
    }


def pending_intents(client_id: int, purposes: tuple) -> list:
    """Unposted payments for these purposes (payments_intents is owned by the Payments module)."""
    try:
        with _db() as c:
            rows = c.execute(f"""SELECT id, purpose, amount, channel, status, created_at FROM payments_intents
                                 WHERE client_id=? AND purpose IN ({",".join("?" * len(purposes))})
                                 AND status IN ('created','pending','verifying','succeeded','post_failed')
                                 ORDER BY created_at DESC LIMIT 20""", (client_id, *purposes)).fetchall()
    except Exception:  # noqa: BLE001 -- table absent until the Payments module is deployed
        return []
    return [dict(r) for r in rows]


@router.get("/v1/shares")
async def my_shares(ctx: MemberContext = Depends(member_ctx)):
    cfg = scheme.get()
    accounts = await core().get(f"/clients/{ctx.client_id}/accounts") or {}
    out = []
    for a in accounts.get("shareAccounts") or []:
        st = a.get("status") or {}
        if st.get("rejected") or st.get("closed"):
            continue
        d = await core().get(f"/accounts/share/{int(a['id'])}")
        if d.get("clientId") not in (None, ctx.client_id):
            continue
        out.append(map_share_account(cfg, d))
    total = sum(a["shares"] for a in out if a["active"])
    kind = "founder" if any(a["kind"] == "founder" and a["active"] for a in out) else "ordinary"
    return {
        "currency": cfg["brand"]["currency"],
        "unitPrice": cfg["shares"]["unitPrice"],
        "totalShares": total,
        "totalValue": sum(a["value"] for a in out if a["active"]),
        "minRequired": cfg["shares"]["minSharesForMembership"],
        "maxAllowed": cfg["shares"]["maxShares"][kind],
        "kind": kind,
        "accounts": out,
        "purchasesOpen": not any(a["priceMismatch"] for a in out if a["active"]),
        "pendingPayments": pending_intents(ctx.client_id, ("share_purchase",)),
    }


def interest_totals(detail: dict, year: int) -> dict:
    total = ytd = tax = 0.0
    for t in detail.get("transactions") or []:
        if not txn_live(t):
            continue
        tt = t.get("transactionType") or {}
        d = fdate(t.get("date"))
        amt = float(t.get("amount") or 0)
        if tt.get("interestPosting"):
            total += amt
            if d and d.year == year:
                ytd += amt
        elif tt.get("withholdTax"):
            tax += amt
    summary = detail.get("summary") or {}
    if not detail.get("transactions") and summary.get("totalInterestPosted") is not None:
        total = float(summary["totalInterestPosted"])
    return {"total": total, "ytd": ytd, "taxWithheld": tax}


def locked_until(detail: dict, activated: date | None) -> date | None:
    """End of the product lock-in (Fineract blocks withdrawals until then)."""
    freq = detail.get("lockinPeriodFrequency")
    kind = (detail.get("lockinPeriodFrequencyType") or {}).get("id")
    if not activated or not freq:
        return None
    if kind == 0:
        return activated + timedelta(days=int(freq))
    if kind == 1:
        return activated + timedelta(weeks=int(freq))
    return add_months(activated, int(freq) * (12 if kind == 3 else 1))


@router.get("/v1/savings/summary")
async def my_savings_summary(ctx: MemberContext = Depends(member_ctx)):
    cfg, today = scheme.get(), local_today()
    accounts = await core().get(f"/clients/{ctx.client_id}/accounts") or {}
    savings = await savings_details(accounts)
    rows = []
    for d in savings:
        if d.get("clientId") not in (None, ctx.client_id):
            continue
        summary = d.get("summary") or {}
        live = [t for t in d.get("transactions") or [] if txn_live(t)]
        deposits = sum(float(t.get("amount") or 0) for t in live if (t.get("transactionType") or {}).get("deposit"))
        withdrawals = sum(float(t.get("amount") or 0) for t in live if (t.get("transactionType") or {}).get("withdrawal"))
        bal = float(summary.get("accountBalance") or 0)
        activated = fdate((d.get("timeline") or {}).get("activatedOnDate"))
        rows.append({
            "id": d["id"], "accountNo": d.get("accountNo"),
            "product": d.get("savingsProductName") or "Savings",
            "category": savings_category(cfg, d.get("savingsProductId")),
            "balance": bal,
            "available": float(summary.get("availableBalance") if summary.get("availableBalance") is not None else bal),
            "totalDeposits": float(summary.get("totalDeposits") or deposits),
            "totalWithdrawals": float(summary.get("totalWithdrawals") or withdrawals),
            "interest": interest_totals(d, today.year),
            "activatedOn": iso(activated),
            "lockedUntil": iso(locked_until(d, activated)),
            "eligibleOn": iso(add_months(activated, cfg["savings"]["eligibilityMonths"])) if activated else None,
        })
    mtype = member_type(cfg, await core().get(f"/clients/{ctx.client_id}"), savings)
    sav = savings_status(cfg, today, mtype, savings)
    return {
        "currency": cfg["brand"]["currency"],
        "totalBalance": sum(r["balance"] for r in rows),
        "cumulativeDeposits": sum(r["totalDeposits"] for r in rows),
        "interestEarned": {"total": sum(r["interest"]["total"] for r in rows),
                           "ytd": sum(r["interest"]["ytd"] for r in rows),
                           "taxWithheld": sum(r["interest"]["taxWithheld"] for r in rows), "year": today.year},
        "accounts": rows,
        "thisMonth": {"month": sav["month"], "deposited": sav["thisMonth"], "minimum": sav["monthlyMinimum"],
                      "met": sav["metThisMonth"], "applies": sav["applies"]},
        "commencedOn": sav["commencedOn"], "eligibleOn": sav["eligibleOn"], "eligible": sav["eligible"],
        "pendingPayments": pending_intents(ctx.client_id, ("savings_deposit", "child_savings_deposit",
                                                           "institution_savings_deposit")),
    }


# ================================================================ staff: scheme config

def history_version() -> int:
    with _db() as c:
        row = c.execute("SELECT MAX(version) AS v FROM obligations_scheme_history").fetchone()
    return int(row["v"] or 0)


@router.get("/v1/admin/scheme-config")
async def admin_scheme_config(staff: str = Depends(staff_with("READ_CLIENT", "READ_CONFIGURATION"))):
    return {"version": history_version(), "config": scheme.get(), "defaults": scheme.DEFAULTS,
            "rules": scheme.RULES}


@router.get("/v1/admin/scheme-config/history")
async def admin_scheme_history(limit: int = Query(50, ge=1, le=500),
                               staff: str = Depends(staff_with("READ_CLIENT", "READ_CONFIGURATION"))):
    with _db() as c:
        rows = c.execute("SELECT version, ts, actor, reason, diff, fineract FROM obligations_scheme_history "
                         "ORDER BY version DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [{"version": r["version"], "at": r["ts"], "by": r["actor"], "reason": r["reason"],
                       "changes": json.loads(r["diff"]), "fineract": json.loads(r["fineract"]) if r["fineract"] else None}
                      for r in rows]}


FEE_CHARGES = (("fees.joiningFee", "joiningFeeChargeId"), ("fees.annualSubscription", "annualSubscriptionChargeId"))


async def staff_fineract(x_staff_authorization: str, method: str, path: str, body: dict):
    """Call Fineract as the signed-in Desk user (their permissions, their maker-checker, their name in
    Fineract's audit), never as the gateway service user."""
    try:
        data = await core().as_staff(x_staff_authorization[6:], method, path, body)
    except FineractError as exc:
        return {"ok": False, "message": exc.message}
    if (data or {}).get("commandId") and not (data or {}).get("resourceId"):
        return {"ok": True, "pendingApproval": True, "message": "Waiting for a checker in Fineract"}
    return {"ok": True}


@router.put("/v1/admin/scheme-config")
async def admin_scheme_update(request: Request, body: dict = Body(...),
                              x_staff_authorization: str = Header(default=""),
                              staff: str = Depends(staff_with(message="Only a Desk administrator can change scheme settings."))):
    """Body: {update: {...partial config}, baseVersion?: int, reason?: str, dryRun?: bool,
    syncFineract?: bool}. A fee change also changes the Fineract charge's amount only when
    syncFineract is true (the Desk asks the user to confirm); otherwise the response warns."""
    update = body.get("update")
    if not isinstance(update, dict) or not update:
        raise ApiError(422, "invalid", "Send the settings to change in 'update'.")
    reason = str(body.get("reason") or "")[:300]
    base = body.get("baseVersion")
    version = history_version()
    if base is not None and base != version:
        raise ApiError(409, "conflict", "Someone else changed the scheme settings. Reload and try again.")
    before = scheme.get()
    merged, errors = scheme.preview(update)
    if errors:
        return Response(json.dumps({"code": "invalid", "message": "Some settings are not valid.", "errors": errors}),
                        status_code=422, media_type="application/json")
    changes = scheme.diff(before, merged)
    fee_changes = [(p, ck) for p, ck in FEE_CHARGES if any(c["path"] == p for c in changes)]
    warnings = []
    for p, ck in fee_changes:
        if not merged["fineract"].get(ck):
            warnings.append(f"{p} changed but fineract.{ck} is not set: nothing to sync in Fineract.")
        elif not body.get("syncFineract"):
            warnings.append(f"{p} changed: the Fineract charge {merged['fineract'][ck]} keeps its old amount until synced "
                            "(new charges raised by the gateway use the new amount).")
    if body.get("dryRun"):
        return {"version": version, "changes": changes, "warnings": warnings, "valid": True}
    if not changes:
        return {"version": version, "changes": [], "warnings": [], "config": before}
    sync = []
    if body.get("syncFineract"):
        for p, ck in fee_changes:
            charge_id = merged["fineract"].get(ck)
            if not charge_id:
                continue
            amount = merged["fees"][p.split(".")[1]]
            res = await staff_fineract(x_staff_authorization, "PUT", f"/charges/{int(charge_id)}",
                                       {"amount": amount, "locale": "en"})
            sync.append({"setting": p, "chargeId": charge_id, "amount": amount, **res})
        failed = [s for s in sync if not s["ok"]]
        if failed:
            raise ApiError(502, "fineract_sync_failed",
                           "Fineract refused the charge change, so nothing was saved: " + "; ".join(s["message"] for s in failed))
    try:
        saved = scheme.save(update)
    except scheme.SchemeValidationError as exc:  # changed between preview and save
        raise ApiError(422, "invalid", exc.errors[0])
    with _db() as c:
        cur = c.execute("""INSERT INTO obligations_scheme_history (ts, actor, reason, diff, snapshot, fineract)
                           VALUES (?,?,?,?,?,?)""", (now(), staff, reason, json.dumps(changes), json.dumps(saved),
                                                    json.dumps(sync) if sync else None))
        new_version = cur.lastrowid
    store().audit(f"staff:{staff}", "scheme_config_changed", None,
                  {"version": new_version, "changes": changes, "fineract": sync}, client_ip(request))
    return {"version": new_version, "changes": changes, "warnings": warnings, "fineract": sync, "config": saved}


# ================================================================ staff: obligations + contributions

def snapshot_rows() -> list[dict]:
    with _db() as c:
        rows = c.execute("SELECT data, updated_at FROM obligations_member_status ORDER BY name").fetchall()
    return [{**json.loads(r["data"]), "_updatedAt": r["updated_at"]} for r in rows]


def last_run() -> dict | None:
    with _db() as c:
        r = c.execute("SELECT * FROM obligations_runs ORDER BY run_date DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def _match(ob: dict, q: str) -> bool:
    q = q.strip().lower()
    return not q or q in (ob.get("name") or "").lower() or q in str(ob.get("memberNo") or "")


OBLIGATION_FILTERS = {
    "all": lambda o: True,
    "attention": lambda o: o["status"] != "good_standing",
    "joining_outstanding": lambda o: o["joiningFee"]["outstanding"] > 0,
    "subscription_due": lambda o: o["subscription"]["status"] == "due",
    "subscription_grace": lambda o: o["subscription"]["status"] == "grace",
    "subscription_overdue": lambda o: o["subscription"]["status"] == "overdue",
    "below_min_shares": lambda o: o["shares"]["status"] == "below_minimum",
}


def obligations_report(status: str = "all", q: str = "") -> dict:
    cfg, today = scheme.get(), local_today()
    rows = snapshot_rows()
    flt = OBLIGATION_FILTERS.get(status, OBLIGATION_FILTERS["all"])
    items = [o for o in rows if flt(o) and _match(o, q)]
    subs = [o["subscription"] for o in rows]
    calendar_ = {}
    horizon = add_months(today, 12)
    for o in rows:
        rd = fdate(o["subscription"].get("renewalDate"))
        if rd and today <= rd <= horizon and o["subscription"]["status"] != "not_required":
            k = month_key(rd)
            e = calendar_.setdefault(k, {"month": k, "count": 0, "amount": 0})
            e["count"] += 1
            e["amount"] += cfg["fees"]["annualSubscription"]
    return {
        "asOf": max((o["_updatedAt"] for o in rows), default=None),
        "lastRun": last_run(),
        "currency": cfg["brand"]["currency"],
        "summary": {
            "members": len(rows),
            "goodStanding": sum(1 for o in rows if o["status"] == "good_standing"),
            "joiningOutstanding": {"count": sum(1 for o in rows if o["joiningFee"]["outstanding"] > 0),
                                   "amount": sum(o["joiningFee"]["outstanding"] for o in rows)},
            "subscriptions": {s: sum(1 for x in subs if x["status"] == s) for s in ("paid", "due", "grace", "overdue", "not_due")},
            "subscriptionOutstanding": sum(x["outstanding"] + x["arrears"] for x in subs),
            "belowMinimumShares": sum(1 for o in rows if o["shares"]["status"] == "below_minimum"),
        },
        "calendar": sorted(calendar_.values(), key=lambda e: e["month"]),
        "items": [{k: v for k, v in o.items() if k not in ("savings", "_updatedAt")} for o in items],
    }


def contributions_report(month: str | None = None, status: str = "all", q: str = "") -> dict:
    cfg, today = scheme.get(), local_today()
    keys = last_months(today, MONTHS_TRACKED)
    month = month or keys[0]
    if month not in keys:
        raise ApiError(422, "invalid", f"Choose a month between {keys[-1]} and {keys[0]}.")
    rows = snapshot_rows()
    items = []
    for o in rows:
        s = o["savings"]
        deposited = float((s.get("months") or {}).get(month, 0))
        counts = s["applies"] and month_counts(month, fdate(s["commencedOn"]))
        met = (not s["applies"]) or deposited >= s["monthlyMinimum"]
        row = {"clientId": o["clientId"], "memberNo": o["memberNo"], "name": o["name"], "memberType": o["memberType"],
               "deposited": deposited, "minimum": s["monthlyMinimum"] if s["applies"] else 0, "met": met,
               "held": bool(counts), "lastDepositOn": s["lastDepositOn"], "inactive": s["inactive"],
               "missedMonths": s["missedMonths"], "commencedOn": s["commencedOn"], "eligibleOn": s["eligibleOn"]}
        if not _match(row, q):
            continue
        if status == "below" and (met or not counts):
            continue
        if status == "inactive" and not row["inactive"]:
            continue
        if status == "missed" and not row["missedMonths"]:
            continue
        items.append(row)
    held = [r for r in items if r["held"]]
    return {
        "asOf": max((o["_updatedAt"] for o in rows), default=None), "month": month, "months": keys,
        "currency": cfg["brand"]["currency"], "monthlyMinimum": cfg["savings"]["monthlyMinimum"],
        "inactiveAfterMonths": cfg["savings"]["inactiveAfterMonths"],
        "summary": {"members": len(items), "held": len(held), "met": sum(1 for r in held if r["met"]),
                    "below": sum(1 for r in held if not r["met"]), "inactive": sum(1 for r in items if r["inactive"]),
                    "withMissed": sum(1 for r in items if r["missedMonths"]),
                    "deposited": sum(r["deposited"] for r in items)},
        "items": items,
    }


@router.get("/v1/admin/obligations")
async def admin_obligations(request: Request, status: str = "all", q: str = "",
                            staff: str = Depends(staff_with("READ_CLIENT"))):
    rep = obligations_report(status, q)
    store().audit(f"staff:{staff}", "viewed_obligations", None, {"status": status, "rows": len(rep["items"])}, client_ip(request))
    return rep


@router.get("/v1/admin/obligations/{client_id}")
async def admin_member_obligations(client_id: int, request: Request, staff: str = Depends(staff_with("READ_CLIENT"))):
    cfg = scheme.get()
    client, charges, accounts, savings = await member_records(client_id)
    ob = compute_obligations(cfg, local_today(), client, charges, accounts.get("shareAccounts") or [], savings)
    save_snapshot(ob)
    store().audit(f"staff:{staff}", "viewed_member_obligations", client_id, None, client_ip(request))
    return ob


@router.post("/v1/admin/obligations/refresh")
async def admin_refresh(request: Request, staff: str = Depends(staff_with("READ_CLIENT"))):
    """Recompute the snapshot now (no charges, no reminders). Runs in the background."""
    if _pass_lock.locked():
        return Response(json.dumps({"status": "running"}), status_code=202, media_type="application/json")
    asyncio.get_running_loop().create_task(run_pass(raise_charges=False, reminders=False))
    store().audit(f"staff:{staff}", "obligations_refresh", None, None, client_ip(request))
    return Response(json.dumps({"status": "started"}), status_code=202, media_type="application/json")


@router.post("/v1/admin/obligations/run")
async def admin_run(request: Request, staff: str = Depends(staff_with(message="Only a Desk administrator can run the daily pass."))):
    """Run the full daily pass now: raise due subscription charges and send reminders (both idempotent)."""
    if _pass_lock.locked():
        raise ApiError(409, "running", "The daily pass is already running.")
    stats = await run_pass()
    store().audit(f"staff:{staff}", "obligations_run", None, stats, client_ip(request))
    return stats


@router.get("/v1/admin/contributions")
async def admin_contributions(request: Request, month: str | None = None, status: str = "all", q: str = "",
                              staff: str = Depends(staff_with("READ_SAVINGSACCOUNT"))):
    rep = contributions_report(month, status, q)
    store().audit(f"staff:{staff}", "viewed_contributions", None, {"month": rep["month"]}, client_ip(request))
    return rep


# ================================================================ staff: share register

async def _gather(coros):
    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(c):
        async with sem:
            return await c
    return await asyncio.gather(*(one(c) for c in coros))


async def share_register() -> dict:
    cfg = scheme.get()
    listed, offset = [], 0
    while True:
        page = await core().get("/accounts/share", offset=offset, limit=SETTINGS.page_size)
        rows = page_items(page)
        listed += rows
        offset += len(rows)
        total = page.get("totalFilteredRecords") if isinstance(page, dict) else None
        if not rows or len(rows) < SETTINGS.page_size or (total is not None and offset >= total):
            break
    details = await _gather([core().get(f"/accounts/share/{int(a['id'])}") for a in listed])
    pids = sorted({d.get("productId") for d in details if d.get("productId")}
                  | {p for p in (cfg["fineract"].get("shareProductIdOrdinary"), cfg["fineract"].get("shareProductIdFounder")) if p})
    products = []
    for pid in pids:
        try:
            p = await core().get(f"/products/share/{int(pid)}")
        except FineractError:
            continue
        products.append({"id": pid, "name": p.get("name"), "kind": share_kind(cfg, pid),
                         "unitPrice": float(p.get("unitPrice") or 0), "authorised": int(p.get("totalShares") or 0),
                         "issuable": int(p.get("totalSharesIssued") or 0),
                         "limit": cfg["shares"]["maxShares"][share_kind(cfg, pid)]})
    near = cfg["shares"]["nearLimitPercent"] / 100.0
    by_client: dict = {}
    for d in details:
        a = map_share_account(cfg, d)
        if not a["active"]:
            continue
        m = by_client.setdefault(d.get("clientId"), {"clientId": d.get("clientId"), "name": d.get("clientName"),
                                                     "accounts": [], "shares": 0, "value": 0.0, "paidUp": 0.0,
                                                     "kind": "ordinary", "firstPurchase": None, "lastPurchase": None})
        m["accounts"].append({k: a[k] for k in ("id", "accountNo", "product", "kind", "shares", "unitPrice", "value", "paidUp")})
        m["shares"] += a["shares"]
        m["value"] += a["value"]
        m["paidUp"] += a["paidUp"]
        if a["kind"] == "founder":
            m["kind"] = "founder"
        dates = [p["date"] for p in a["purchases"] if p["date"] and p["status"] == "approved" and p["type"] == "purchase"]
        if dates:
            m["firstPurchase"] = min([x for x in (m["firstPurchase"], min(dates)) if x])
            m["lastPurchase"] = max([x for x in (m["lastPurchase"], max(dates)) if x])
    holders = []
    for m in by_client.values():
        limit = cfg["shares"]["maxShares"][m["kind"]]
        m["limit"] = limit
        m["percentOfLimit"] = round(100.0 * m["shares"] / limit, 1) if limit else None
        m["flag"] = ("over_limit" if m["shares"] > limit else "near_limit" if m["shares"] >= near * limit
                     else "below_minimum" if m["shares"] < cfg["shares"]["minSharesForMembership"] else "ok")
        holders.append(m)
    holders.sort(key=lambda m: (-(m["shares"]), m["name"] or ""))
    totals = {kind: {"holders": sum(1 for m in holders if m["kind"] == kind),
                     "shares": sum(a["shares"] for m in holders for a in m["accounts"] if a["kind"] == kind),
                     "value": sum(a["value"] for m in holders for a in m["accounts"] if a["kind"] == kind),
                     "paidUp": sum(a["paidUp"] for m in holders for a in m["accounts"] if a["kind"] == kind)}
              for kind in ("ordinary", "founder")}
    totals["all"] = {k: totals["ordinary"][k] + totals["founder"][k] for k in ("holders", "shares", "value", "paidUp")}
    return {"currency": cfg["brand"]["currency"], "unitPrice": cfg["shares"]["unitPrice"],
            "limits": cfg["shares"]["maxShares"], "minShares": cfg["shares"]["minSharesForMembership"],
            "nearLimitPercent": cfg["shares"]["nearLimitPercent"], "products": products, "totals": totals,
            "flagged": sum(1 for m in holders if m["flag"] in ("over_limit", "near_limit")), "holders": holders}


@router.get("/v1/admin/share-register")
async def admin_share_register(request: Request, staff: str = Depends(staff_with("READ_SHAREACCOUNT"))):
    reg = await share_register()
    store().audit(f"staff:{staff}", "viewed_share_register", None, {"holders": len(reg["holders"])}, client_ip(request))
    return reg


# ================================================================ staff: collections dashboard

def parse_period(frm: str | None, to: str | None) -> tuple[date, date]:
    today = local_today()
    try:
        d_to = date.fromisoformat(to) if to else today
        d_from = date.fromisoformat(frm) if frm else date(d_to.year, 1, 1)
    except ValueError:
        raise ApiError(422, "invalid", "Dates must be yyyy-mm-dd.")
    if d_from > d_to or (d_to - d_from).days > 3 * 366:
        raise ApiError(422, "invalid", "Choose a period of at most three years, start before end.")
    return d_from, d_to


async def journal_entries(gl_id: int, d_from: date, d_to: date) -> list:
    out, offset = [], 0
    while True:
        page = await core().get("/journalentries", glAccountId=gl_id, fromDate=d_from.isoformat(), toDate=d_to.isoformat(),
                                dateFormat="yyyy-MM-dd", locale="en", offset=offset, limit=500)
        rows = page_items(page)
        out += rows
        offset += len(rows)
        total = page.get("totalFilteredRecords") if isinstance(page, dict) else None
        if not rows or len(rows) < 500 or (total is not None and offset >= total):
            return out


def gateway_collections(d_from: date, d_to: date) -> dict:
    """Posted payment intents by purpose and channel (payments_intents is owned by Payments)."""
    z = tz()
    start = int(datetime(d_from.year, d_from.month, d_from.day, tzinfo=z).timestamp())
    end = int((datetime(d_to.year, d_to.month, d_to.day, tzinfo=z) + timedelta(days=1)).timestamp())
    try:
        with _db() as c:
            rows = c.execute("""SELECT purpose, channel, SUM(amount) AS amount, COUNT(*) AS n FROM payments_intents
                                WHERE status='posted' AND COALESCE(posted_at, updated_at) >= ? AND COALESCE(posted_at, updated_at) < ?
                                GROUP BY purpose, channel""", (start, end)).fetchall()
    except Exception:  # noqa: BLE001 -- Payments module not deployed yet
        return {"available": False, "rows": []}
    return {"available": True, "rows": [dict(r) for r in rows]}


async def finance_summary(d_from: date, d_to: date) -> dict:
    cfg = scheme.get()
    gls = {g.get("glCode"): g for g in (await core().get("/glaccounts") or [])}
    months = []
    m = date(d_from.year, d_from.month, 1)
    while m <= d_to:
        months.append(month_key(m))
        m = add_months(m, 1)
    gw = gateway_collections(d_from, d_to)
    cats, missing = [], []
    for cat in cfg["finance"]["categories"]:
        credits = debits = 0.0
        trend = {k: 0.0 for k in months}
        for code in cat["glCodes"]:
            g = gls.get(code)
            if not g:
                missing.append(code)
                continue
            for e in await journal_entries(int(g["id"]), d_from, d_to):
                amt = float(e.get("amount") or 0)
                credit = ((e.get("entryType") or {}).get("value") or "").upper() == "CREDIT"
                d = fdate(e.get("transactionDate"))
                if credit:
                    credits += amt
                else:
                    debits += amt
                if d and month_key(d) in trend:
                    trend[month_key(d)] += amt if credit else -amt
        channels: dict = {}
        for r in gw["rows"]:
            if r["purpose"] in cat.get("purposes", []):
                channels[r["channel"]] = channels.get(r["channel"], 0) + (r["amount"] or 0)
        gateway_total = sum(channels.values())
        cats.append({"key": cat["key"], "label": cat["label"], "glCodes": cat["glCodes"],
                     "credits": credits, "debits": debits, "net": credits - debits,
                     "gateway": gateway_total if gw["available"] else None, "channels": channels,
                     "trend": [trend[k] for k in months],
                     # money the gateway posted that the ledger does not show (e.g. a charge with no income GL)
                     "unexplained": (gateway_total - credits) if gw["available"] and gateway_total > credits + 0.5 else 0})
    interest = 0.0
    for code in cfg["finance"].get("interestExpenseGlCodes", []):
        g = gls.get(code)
        if g:
            for e in await journal_entries(int(g["id"]), d_from, d_to):
                amt = float(e.get("amount") or 0)
                interest += amt if ((e.get("entryType") or {}).get("value") or "").upper() == "DEBIT" else -amt
    channel_totals: dict = {}
    for r in gw["rows"]:
        channel_totals[r["channel"]] = channel_totals.get(r["channel"], 0) + (r["amount"] or 0)
    return {"from": d_from.isoformat(), "to": d_to.isoformat(), "currency": cfg["brand"]["currency"],
            "months": months, "categories": cats,
            "totals": {"credits": sum(c["credits"] for c in cats), "debits": sum(c["debits"] for c in cats),
                       "net": sum(c["net"] for c in cats)},
            "interestExpense": interest, "channels": channel_totals, "gatewayAvailable": gw["available"],
            "missingGlCodes": sorted(set(missing))}


@router.get("/v1/admin/finance/summary")
async def admin_finance_summary(request: Request, frm: str | None = Query(None, alias="from"), to: str | None = None,
                                staff: str = Depends(staff_with("READ_JOURNALENTRY"))):
    d_from, d_to = parse_period(frm, to)
    rep = await finance_summary(d_from, d_to)
    store().audit(f"staff:{staff}", "viewed_finance_summary", None, {"from": rep["from"], "to": rep["to"]}, client_ip(request))
    return rep


# ================================================================ staff: PDF exports

def money(v) -> str:
    return f"{float(v or 0):,.0f}"


REPORT_PERMISSIONS = {"obligations": "READ_CLIENT", "contributions": "READ_SAVINGSACCOUNT",
                      "share-register": "READ_SHAREACCOUNT", "finance-summary": "READ_JOURNALENTRY"}


async def report_table(name: str, params: dict) -> tuple[str, str, list[str], list[list[str]]]:
    cfg = scheme.get()
    ccy = cfg["brand"]["currency"]
    if name == "obligations":
        rep = obligations_report(params.get("status") or "all", params.get("q") or "")
        rows = [[o["memberNo"] or "", o["name"] or "", o["memberType"], o["joinedOn"] or "",
                 o["joiningFee"]["status"], money(o["joiningFee"]["outstanding"]), o["subscription"]["status"],
                 o["subscription"]["dueDate"] or "", o["subscription"]["renewalDate"] or "",
                 money(o["subscription"]["outstanding"] + o["subscription"]["arrears"]),
                 f"{o['shares']['held']}/{o['shares']['required']}"] for o in rep["items"]]
        return ("Membership obligations", f"Status: {params.get('status') or 'all'} · {len(rows)} members · {ccy}",
                ["Member no", "Name", "Type", "Joined", "Joining fee", "Outstanding", "Subscription", "Due", "Renewal",
                 "Owed", "Shares"], rows)
    if name == "contributions":
        rep = contributions_report(params.get("month"), params.get("status") or "all", params.get("q") or "")
        rows = [[r["memberNo"] or "", r["name"] or "", r["memberType"], money(r["deposited"]), money(r["minimum"]),
                 ("met" if r["met"] else "below") if r["held"] else "n/a", r["lastDepositOn"] or "",
                 "yes" if r["inactive"] else "", ", ".join(r["missedMonths"])] for r in rep["items"]]
        return ("Savings contribution compliance", f"Month {rep['month']} · minimum {money(rep['monthlyMinimum'])} {ccy}",
                ["Member no", "Name", "Type", "Deposited", "Minimum", "Status", "Last deposit", "Inactive", "Missed months"], rows)
    if name == "share-register":
        reg = await share_register()
        rows = [[str(m["clientId"]), m["name"] or "", m["kind"], ", ".join(a["accountNo"] or "" for a in m["accounts"]),
                 str(m["shares"]), money(m["value"]), money(m["paidUp"]), m["firstPurchase"] or "", m["lastPurchase"] or "",
                 m["flag"].replace("_", " ")] for m in reg["holders"]]
        t = reg["totals"]["all"]
        rows.append(["", "TOTAL", "", "", str(t["shares"]), money(t["value"]), money(t["paidUp"]), "", "", ""])
        return ("Share register", f"Unit price {money(reg['unitPrice'])} {ccy} · {t['holders']} holders",
                ["Client", "Name", "Class", "Accounts", "Shares", "Value", "Paid-up", "First", "Last", "Flag"], rows)
    if name == "finance-summary":
        d_from, d_to = parse_period(params.get("from"), params.get("to"))
        rep = await finance_summary(d_from, d_to)
        rows = [[c["label"], ", ".join(c["glCodes"]), money(c["credits"]), money(c["debits"]), money(c["net"]),
                 money(c["gateway"]) if c["gateway"] is not None else "n/a"] for c in rep["categories"]]
        rows.append(["TOTAL", "", money(rep["totals"]["credits"]), money(rep["totals"]["debits"]), money(rep["totals"]["net"]), ""])
        rows.append(["Interest expense on savings", ", ".join(cfg["finance"].get("interestExpenseGlCodes", [])),
                     "", money(rep["interestExpense"]), "", ""])
        return ("Collections by financial category", f"{rep['from']} to {rep['to']} · {ccy} · source: Fineract general ledger",
                ["Category", "GL", "Credits", "Debits", "Net", "Gateway posted"], rows)
    raise ApiError(404, "not_found", "Unknown report.")


def render_pdf(title: str, subtitle: str, columns: list[str], rows: list[list[str]], brand: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title=title, author=brand)
    styles = getSampleStyleSheet()
    cell = styles["BodyText"].clone("cell", fontSize=7.5, leading=9)
    head = styles["BodyText"].clone("head", fontSize=7.5, leading=9, fontName="Helvetica-Bold")
    stamp = datetime.now(tz()).strftime("%Y-%m-%d %H:%M %Z")
    story = [Paragraph(f"{brand} — {title}", styles["Title"]),
             Paragraph(f"{subtitle} · generated {stamp}", styles["Normal"]), Spacer(1, 4 * mm)]
    data = [[Paragraph(c, head) for c in columns]] + [[Paragraph(str(v), cell) for v in r] for r in rows]
    if not rows:
        data.append([Paragraph("No rows", cell)] + [""] * (len(columns) - 1))
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef5")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#b0b8c4")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f7f9fb")]),
    ]))
    story.append(table)
    doc.build(story)
    return buf.getvalue()


@router.get("/v1/admin/reports/{name}.pdf")
async def admin_report_pdf(name: str, request: Request, x_staff_authorization: str = Header(default="")):
    if name not in REPORT_PERMISSIONS:
        raise ApiError(404, "not_found", "Unknown report.")
    username, perms = await staff_identity(x_staff_authorization)
    if "ALL_FUNCTIONS" not in perms and REPORT_PERMISSIONS[name] not in perms:
        raise ApiError(403, "staff_forbidden", "Your role cannot export this report.")
    params = {k: v[:100] for k, v in request.query_params.items() if k in ("status", "q", "month", "from", "to")}
    title, subtitle, columns, rows = await report_table(name, params)
    pdf = render_pdf(title, subtitle, columns, rows, scheme.get()["brand"]["name"])
    store().audit(f"staff:{username}", "exported_report", None, {"report": name, "params": params, "rows": len(rows)},
                  client_ip(request))
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}-{local_today().isoformat()}.pdf"'})
