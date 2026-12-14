"""Payment intents: provider verification, posting to Fineract, receipts, the poller.

The one rule: money reaches Fineract only from an intent in `succeeded` (the provider's status API
confirmed it, or reconciliation matched a bank statement line), and each intent is posted at most once.

Guards against double posting, from the outside in:
  1. a per-intent asyncio lock (one gateway process; see Dockerfile);
  2. a DB claim (`post_lock`, compare-and-set) so only one poster runs even across restarts;
  3. every post carries externalId = receiptNumber = intent.reference (ZCS-XXXXXX). Fineract keeps
     savings and client transaction external ids UNIQUE, so a replay is refused by Fineract itself;
  4. after any earlier attempt (timeout, 5xx, crash), Fineract is searched by that external id first;
  5. UNIQUE(provider_ref), UNIQUE(reference), UNIQUE(target_type, fineract_txn_id), UNIQUE(share_txn_id).

Statuses (contract in docs/zera/PLATFORM.md, plus `posted_pending_approval`):
  created -> pending -> succeeded -> posted
                     -> failed | expired | reversed
           succeeded -> post_failed (retried with backoff) -> posted
           succeeded -> posted_pending_approval (Fineract maker-checker held the command; the poller
                        promotes it to posted once a checker approves — never reported as posted before)
           verifying: the provider says paid but amount/currency/reference do not match; held for staff.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from .. import scheme
from ..deps import alert, awaiting_approval, core, now, store, today_local
from ..fineract import FineractError
from . import provider
from .base import (FAILED, PENDING, PURPOSE_LABELS, REVERSED, SUCCEEDED, IntentView, ProviderError, ProviderStatus,
                   mask)

log = logging.getLogger("gateway.payments")

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments_intents (
    id                   TEXT PRIMARY KEY,               -- pi_<ulid>
    client_id            INTEGER NOT NULL,               -- the paying member
    purpose              TEXT NOT NULL,
    target_type          TEXT NOT NULL,                  -- savings | share | charge
    target_id            INTEGER NOT NULL,               -- savings / share account id, or client charge id
    target_client_id     INTEGER,                        -- owner of the target (child, institution, or the member)
    amount               INTEGER NOT NULL CHECK (amount > 0),
    currency             TEXT NOT NULL,
    channel              TEXT NOT NULL,                  -- mtn | airtel | card | bank
    payer_ref            TEXT,                           -- msisdn or email (masked in every API response)
    provider             TEXT NOT NULL,
    provider_ref         TEXT UNIQUE,
    provider_txn_id      TEXT,
    reference            TEXT NOT NULL UNIQUE,           -- ZCS-XXXXXX
    status               TEXT NOT NULL,
    failure_reason       TEXT,
    checkout_url         TEXT,
    instructions         TEXT,                           -- JSON
    shares               INTEGER,                        -- share_purchase: number of shares
    share_txn_id         INTEGER UNIQUE,                 -- Fineract share purchase transaction claimed by this intent
    fineract_txn_id      INTEGER,
    fineract_command_id  INTEGER,
    held_step            TEXT,                           -- Fineract command held by maker-checker
    receipt_no           TEXT UNIQUE,
    idempotency_key      TEXT NOT NULL,
    post_attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at      INTEGER,
    post_lock            TEXT,
    post_lock_at         INTEGER,
    reversal_flag        INTEGER NOT NULL DEFAULT 0,     -- provider reversed it after it was posted: staff action
    statement_line_ref   TEXT,
    confirmed_by         TEXT,
    expires_at           INTEGER NOT NULL,
    last_checked_at      INTEGER,
    created_at           INTEGER NOT NULL,
    updated_at           INTEGER NOT NULL,
    posted_at            INTEGER,
    UNIQUE (client_id, idempotency_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS payments_intents_fineract_txn
    ON payments_intents (target_type, fineract_txn_id) WHERE fineract_txn_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS payments_intents_status ON payments_intents (status, next_attempt_at);
CREATE INDEX IF NOT EXISTS payments_intents_client ON payments_intents (client_id, created_at);
CREATE INDEX IF NOT EXISTS payments_intents_created ON payments_intents (created_at);
CREATE TABLE IF NOT EXISTS payments_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    intent_id   TEXT NOT NULL,
    at          INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    status_from TEXT,
    status_to   TEXT,
    detail      TEXT                                     -- JSON, never contains msisdn / email / card data
);
CREATE INDEX IF NOT EXISTS payments_events_intent ON payments_events (intent_id, id);
CREATE TABLE IF NOT EXISTS payments_receipt_seq (
    year  INTEGER PRIMARY KEY,
    last  INTEGER NOT NULL
);
"""

OPEN = ("created", "pending")
POSTABLE = ("succeeded", "post_failed")
# Statuses a provider confirmation may lift to `succeeded` (a late MoMo approval after expiry is real money).
CONFIRMABLE = ("created", "pending", "expired", "failed")
# Intents that still hold a share / charge slot (used for limits and "payment in progress").
IN_FLIGHT = ("created", "pending", "succeeded", "post_failed", "posted_pending_approval", "verifying")


@dataclass(frozen=True)
class PaymentsSettings:
    min_amount: int = field(default_factory=lambda: int(os.environ.get("PAYMENTS_MIN_AMOUNT", "1000")))
    max_mobile: int = field(default_factory=lambda: int(os.environ.get("PAYMENTS_MAX_MOBILE", "5000000")))
    max_card: int = field(default_factory=lambda: int(os.environ.get("PAYMENTS_MAX_CARD", "20000000")))
    max_bank: int = field(default_factory=lambda: int(os.environ.get("PAYMENTS_MAX_BANK", "500000000")))
    max_post_attempts: int = field(default_factory=lambda: int(os.environ.get("PAYMENTS_MAX_POST_ATTEMPTS", "8")))
    poll_seconds: int = field(default_factory=lambda: int(os.environ.get("PAYMENTS_POLL_SECONDS", "60")))
    tz: str = field(default_factory=lambda: os.environ.get("TENANT_TZ", "Africa/Kampala"))

    def max_for(self, channel: str) -> int:
        return {"mtn": self.max_mobile, "airtel": self.max_mobile, "card": self.max_card}.get(channel, self.max_bank)


_settings: PaymentsSettings | None = None


def settings() -> PaymentsSettings:
    global _settings
    if _settings is None:
        _settings = PaymentsSettings()
    return _settings


def reset_settings() -> None:  # tests
    global _settings
    _settings = None


_locks: dict[str, asyncio.Lock] = collections.defaultdict(asyncio.Lock)


def intent_lock(intent_id: str) -> asyncio.Lock:
    return _locks[intent_id]


class PostingRefused(Exception):
    """A pre-check failed before anything was sent to Fineract (config missing, charge already paid...)."""


# ---------------------------------------------------------------- ids and references

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_REF_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I: read out over the phone


def new_intent_id() -> str:
    """pi_<ULID>: 48-bit ms timestamp + 80 random bits, Crockford base32 (sortable by creation time)."""
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "pi_" + "".join(reversed(chars))


def new_reference() -> str:
    return "ZCS-" + "".join(secrets.choice(_REF_ALPHABET) for _ in range(6))


# ---------------------------------------------------------------- DB helpers

def get(intent_id: str):
    with store().conn() as c:
        return c.execute("SELECT * FROM payments_intents WHERE id=?", (intent_id,)).fetchone()


def find_by_ref(ref: str):
    with store().conn() as c:
        return c.execute("SELECT * FROM payments_intents WHERE provider_ref=? OR reference=? LIMIT 1",
                         (ref, ref)).fetchone()


def event(intent_id: str, kind: str, status_from=None, status_to=None, detail: dict | None = None):
    with store().conn() as c:
        c.execute("INSERT INTO payments_events (intent_id, at, kind, status_from, status_to, detail) VALUES (?,?,?,?,?,?)",
                  (intent_id, now(), kind, status_from, status_to, json.dumps(detail) if detail else None))


def events(intent_id: str) -> list[dict]:
    with store().conn() as c:
        rows = c.execute("SELECT * FROM payments_events WHERE intent_id=? ORDER BY id", (intent_id,)).fetchall()
    return [{"at": r["at"], "kind": r["kind"], "from": r["status_from"], "to": r["status_to"],
             "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]


def update(intent_id: str, **fields) -> None:
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    with store().conn() as c:
        c.execute(f"UPDATE payments_intents SET {cols} WHERE id=?", (*fields.values(), intent_id))


def transition(intent_id: str, from_statuses: tuple[str, ...], to: str, kind: str = "status",
               detail: dict | None = None, **fields) -> bool:
    """Compare-and-set the status. Returns False (and changes nothing) if the intent moved meanwhile."""
    fields["status"] = to
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    marks = ",".join("?" * len(from_statuses))
    with store().conn() as c:
        row = c.execute("SELECT status FROM payments_intents WHERE id=?", (intent_id,)).fetchone()
        cur = c.execute(f"UPDATE payments_intents SET {cols} WHERE id=? AND status IN ({marks})",
                        (*fields.values(), intent_id, *from_statuses))
        changed = cur.rowcount == 1
    if changed:
        event(intent_id, kind, row["status"] if row else None, to, detail)
    return changed


def _claim(intent_id: str, token: str) -> bool:
    t = now()
    with store().conn() as c:
        cur = c.execute(
            """UPDATE payments_intents SET post_lock=?, post_lock_at=?, updated_at=?
               WHERE id=? AND status IN ('succeeded','post_failed','posted_pending_approval')
                 AND (post_lock IS NULL OR post_lock_at < ?)""",
            (token, t, t, intent_id, t - 300))
        return cur.rowcount == 1


def _release(intent_id: str, token: str) -> None:
    with store().conn() as c:
        c.execute("UPDATE payments_intents SET post_lock=NULL, post_lock_at=NULL WHERE id=? AND post_lock=?",
                  (intent_id, token))


def _year() -> int:
    return datetime.now(ZoneInfo(settings().tz)).year


def _mark_posted(row, fineract_txn_id: int, via: str) -> bool:
    """posted + receipt number in one SQLite transaction, so receipt numbers have no gaps."""
    year = _year()
    with store().conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            cur = c.execute("SELECT status FROM payments_intents WHERE id=?", (row["id"],)).fetchone()
            if cur["status"] not in ("succeeded", "post_failed", "posted_pending_approval"):
                c.execute("ROLLBACK")
                return False
            seq = c.execute("""INSERT INTO payments_receipt_seq (year, last) VALUES (?, 1)
                               ON CONFLICT(year) DO UPDATE SET last=last+1 RETURNING last""", (year,)).fetchone()[0]
            receipt = f"RCP-{year}-{seq:06d}"
            t = now()
            c.execute("""UPDATE payments_intents SET status='posted', fineract_txn_id=?, receipt_no=?, posted_at=?,
                         updated_at=?, failure_reason=NULL, next_attempt_at=NULL WHERE id=?""",
                      (int(fineract_txn_id), receipt, t, t, row["id"]))
            c.execute("COMMIT")
        except sqlite3.IntegrityError:
            c.execute("ROLLBACK")
            log.error("payment %s: Fineract txn %s already belongs to another intent", row["id"], fineract_txn_id)
            update(row["id"], status="post_failed", next_attempt_at=None,
                   failure_reason="Fineract transaction already linked to another payment: staff review needed.")
            event(row["id"], "duplicate_fineract_txn", cur["status"], "post_failed", {"fineractTxnId": fineract_txn_id})
            return False
    event(row["id"], "posted", cur["status"], "posted", {"fineractTxnId": int(fineract_txn_id), "receiptNo": receipt,
                                                          "via": via})
    store().audit("system:payments", "payment_posted", row["client_id"],
                  {"intent": row["id"], "reference": row["reference"], "purpose": row["purpose"],
                   "amount": row["amount"], "channel": row["channel"], "fineractTxnId": int(fineract_txn_id),
                   "receiptNo": receipt})
    _alert("payment_received", row, {"amount": row["amount"], "reference": receipt})
    return True


def _alert(kind: str, row, context: dict):
    try:
        alert(kind, row["client_id"], f"{kind}:{row['id']}", context)
    except ValueError:
        # Alert type not yet known to this gateway build's Alerts client (added by Registration).
        log.info("alert type %s not available; skipped for %s", kind, row["id"])
    except Exception as exc:  # alerts never affect money
        log.warning("alert %s for %s failed: %s", kind, row["id"], exc.__class__.__name__)


# ---------------------------------------------------------------- provider verification

def _verification_problem(row, st: ProviderStatus) -> str | None:
    """None if the provider's confirmation matches the intent; otherwise why it does not."""
    p = provider(row["channel"])
    intent = IntentView.from_row(row)
    reports_amount = getattr(p, "reports_amount", True) and row["channel"] != "airtel"
    if st.amount is None and reports_amount:
        return "provider did not report the amount"
    if st.amount is not None and st.amount != int(row["amount"]):
        return f"amount mismatch: provider reported {st.amount}, expected {row['amount']}"
    if st.currency and st.currency.upper() != p.currency_for(intent).upper():
        return f"currency mismatch: provider reported {st.currency}"
    if row["channel"] == "card" and st.reference != row["provider_ref"]:
        return "tx_ref mismatch"
    if row["channel"] == "mtn" and st.reference and st.reference not in (row["reference"], row["provider_ref"]):
        return "externalId mismatch"
    if row["channel"] == "airtel" and st.reference and st.reference != row["provider_ref"]:
        return "transaction id mismatch"
    return None


def apply_status(row, st: ProviderStatus, source: str) -> str:
    """Move an intent according to a (re-queried) provider status. Returns the resulting status."""
    iid = row["id"]
    detail = {"source": source, **{k: v for k, v in st.raw_minimal.items() if v is not None}}
    if st.status == SUCCEEDED:
        problem = _verification_problem(row, st)
        if problem:
            if transition(iid, CONFIRMABLE, "verifying", "verification_failed", {**detail, "problem": problem},
                          failure_reason=problem[:200], provider_txn_id=st.provider_txn_id, last_checked_at=now()):
                store().audit("system:payments", "payment_verification_failed", row["client_id"],
                              {"intent": iid, "reference": row["reference"], "problem": problem})
                log.warning("payment %s held for review: %s", iid, problem)
        else:
            transition(iid, CONFIRMABLE, "succeeded", "provider_confirmed", detail,
                       provider_txn_id=st.provider_txn_id, failure_reason=None, last_checked_at=now())
    elif st.status == FAILED:
        if transition(iid, OPEN, "failed", "provider_failed", detail,
                      failure_reason=(st.reason or "The payment did not go through.")[:200], last_checked_at=now()):
            _alert("payment_failed", row, {"amount": row["amount"], "reference": row["reference"]})
    elif st.status == REVERSED:
        cur = get(iid)
        if cur["status"] in ("posted", "posted_pending_approval"):
            if not cur["reversal_flag"]:
                update(iid, reversal_flag=1, last_checked_at=now())
                event(iid, "provider_reversed_after_posting", cur["status"], cur["status"], detail)
                store().audit("system:payments", "payment_reversed_after_posting", row["client_id"],
                              {"intent": iid, "reference": row["reference"], "fineractTxnId": cur["fineract_txn_id"]})
                log.warning("payment %s reversed by provider after posting: staff must reverse in Fineract", iid)
        else:
            # Not yet posted: make sure no poster holds it, then it is simply reversed (no balance created).
            with store().conn() as c:
                changed = c.execute(
                    """UPDATE payments_intents SET status='reversed', updated_at=?, last_checked_at=?,
                       failure_reason='Reversed by the provider.'
                       WHERE id=? AND status IN ('created','pending','succeeded','post_failed','verifying','expired')
                         AND post_lock IS NULL""", (now(), now(), iid)).rowcount
            if changed:
                event(iid, "provider_reversed", cur["status"], "reversed", detail)
    else:
        update(iid, last_checked_at=now())
    return get(iid)["status"]


async def refresh_intent(intent_id: str, source: str = "poll") -> dict:
    """Re-query the provider (never trust a callback body), apply the result, post if succeeded."""
    async with intent_lock(intent_id):
        row = get(intent_id)
        if row is None:
            raise KeyError(intent_id)
        if row["status"] in OPEN + ("expired",) and row["provider_ref"] and row["channel"] != "bank":
            try:
                st = await provider(row["channel"]).status(row["provider_ref"])
            except ProviderError as exc:
                update(intent_id, last_checked_at=now())
                event(intent_id, "status_check_failed", row["status"], row["status"], {"source": source,
                                                                                      "error": exc.message[:120]})
                st = None
            if st is not None:
                apply_status(row, st, source)
        elif row["status"] in OPEN:
            update(intent_id, last_checked_at=now())
    row = get(intent_id)
    if row["status"] in POSTABLE or row["status"] == "posted_pending_approval":
        if row["status"] != "post_failed" or (row["next_attempt_at"] or 0) <= now() or source == "staff":
            await post_intent(intent_id)
    return view(get(intent_id))


async def expire_if_stale(row) -> None:
    """Final provider check, then expire. A bank transfer simply expires (recon can still confirm it)."""
    if row["channel"] != "bank" and row["provider_ref"]:
        await refresh_intent(row["id"], "expiry_check")
        row = get(row["id"])
    if row["status"] in OPEN and row["expires_at"] <= now():
        transition(row["id"], OPEN, "expired", "expired", failure_reason="The payment was not completed in time.")


# ---------------------------------------------------------------- posting to Fineract

def _payment_type_id(channel: str) -> int:
    ids = (scheme.get().get("fineract") or {}).get("paymentTypeIds") or {}
    pid = ids.get(channel)
    if not pid:
        raise PostingRefused(f"Fineract payment type for channel '{channel}' is not set in scheme settings "
                             "(fineract.paymentTypeIds).")
    return int(pid)


def _body_common(row) -> dict:
    return {"dateFormat": "yyyy-MM-dd", "locale": "en", "paymentTypeId": _payment_type_id(row["channel"]),
            "receiptNumber": row["reference"], "externalId": row["reference"]}


async def _lookup(path: str):
    try:
        return await core().get(path)
    except FineractError as exc:
        if exc.status == 422:      # Fineract 404 (not found) is mapped to 422 by the client
            return None
        raise


async def _find_existing(row) -> int | None:
    """After an attempt whose outcome we do not know, look for the transaction in Fineract."""
    ref = row["reference"]
    if row["target_type"] == "savings":
        tx = await _lookup(f"/savingsaccounts/{int(row['target_id'])}/transactions/external-id/{ref}")
    elif row["target_type"] == "charge":
        tx = await _lookup(f"/clients/{int(row['target_client_id'])}/transactions/external-id/{ref}")
    else:
        return None
    if not tx or not tx.get("id"):
        return None
    if tx.get("reversed"):
        raise PostingRefused("A Fineract transaction with this reference exists but was reversed: staff review needed.")
    return int(tx["id"])


async def _post_savings(row) -> tuple[str, int | None]:
    label = PURPOSE_LABELS.get(row["purpose"], "Payment")
    body = {**_body_common(row), "transactionDate": today_local(), "transactionAmount": int(row["amount"]),
            "note": f"{label} {row['reference']} via {row['channel'].upper()} ({row['provider_ref'] or row['statement_line_ref'] or ''})"[:500]}
    res = await core().post(f"/savingsaccounts/{int(row['target_id'])}/transactions?command=deposit", body)
    if awaiting_approval(res):
        return _held(row, "deposit", res)
    return "posted", int(res["resourceId"])


async def _post_charge(row) -> tuple[str, int | None]:
    cid, charge_id = int(row["target_client_id"]), int(row["target_id"])
    charge = await core().get(f"/clients/{cid}/charges/{charge_id}")
    outstanding = float(charge.get("amountOutstanding") or 0)
    if charge.get("isPaid") or charge.get("isWaived") or outstanding < int(row["amount"]):
        raise PostingRefused(f"The charge no longer has {row['amount']} outstanding ({outstanding:.0f}); "
                             "money received needs staff allocation or refund.")
    body = {**_body_common(row), "transactionDate": today_local(), "amount": int(row["amount"])}
    res = await core().post(f"/clients/{cid}/charges/{charge_id}?command=paycharge", body)
    if awaiting_approval(res):
        return _held(row, "paycharge", res)
    txn = res.get("subResourceId") or res.get("transactionId")
    if txn is None:
        raise FineractError("paycharge returned no transaction id", 502)
    return "posted", int(txn)


def _held(row, step: str, res) -> tuple[str, int | None]:
    update(row["id"], held_step=step)
    return "pending_approval", (res or {}).get("commandId")


def _share_status(acct: dict) -> dict:
    return acct.get("status") or {}


def _purchases(acct: dict) -> list[dict]:
    return [p for p in acct.get("purchasedShares") or []
            if "purchased" in str((p.get("type") or {}).get("code", "purchased")).lower()]


def _purchase_state(p: dict) -> str:
    code = str((p.get("status") or {}).get("code") or "").lower()
    return "approved" if code.endswith("approved") else "rejected" if code.endswith("rejected") else "applied"


def _check_share_price(acct: dict) -> None:
    unit = int(scheme.get()["shares"]["unitPrice"])
    price = acct.get("currentMarketPrice")
    if price is not None and int(round(float(price))) != unit:
        raise PostingRefused(f"Share product price in Fineract ({price}) differs from the scheme unit price ({unit}).")


async def _post_share(row) -> tuple[str, int | None]:
    """Share purchase, two auditable Fineract commands:
      active account:  applyadditionalshares (pending purchase) -> approveadditionalshares [{id}]
      account still 'submitted and pending approval' (first subscription opened at member approval):
                       the paid subscription is the application itself -> approve -> activate.
    The purchase transaction id is stored on the intent as soon as Fineract returns it, so a retry
    continues with the approval step instead of applying twice."""
    sid, shares = int(row["target_id"]), int(row["shares"])
    acct = await core().get(f"/accounts/share/{sid}")
    _check_share_price(acct)
    st = _share_status(acct)
    date = today_local()
    common = {"dateFormat": "yyyy-MM-dd", "locale": "en"}
    if st.get("submittedAndPendingApproval") or st.get("approved"):
        pending = [p for p in _purchases(acct) if _purchase_state(p) == "applied"]
        total = sum(int(p.get("numberOfShares") or 0) for p in pending)
        if st.get("submittedAndPendingApproval") and total != shares:
            raise PostingRefused(f"The share application is for {total} shares but {shares} were paid for.")
        if pending and row["share_txn_id"] is None:
            update(row["id"], share_txn_id=int(pending[0]["id"]))
        if st.get("submittedAndPendingApproval"):
            res = await core().post(f"/accounts/share/{sid}?command=approve",
                                    {**common, "approvedDate": date, "note": f"Paid {row['reference']}"})
            if awaiting_approval(res):
                return _held(row, "approve", res)
        res = await core().post(f"/accounts/share/{sid}?command=activate", {**common, "activatedDate": date})
        if awaiting_approval(res):
            return _held(row, "activate", res)
        txn = get(row["id"])["share_txn_id"]
        return "posted", int(txn) if txn else None
    if not st.get("active"):
        raise PostingRefused("The share account is not active.")
    txn_id = get(row["id"])["share_txn_id"]
    if txn_id is None:
        res = await core().post(f"/accounts/share/{sid}?command=applyadditionalshares",
                                {**common, "requestedDate": date, "requestedShares": shares})
        if awaiting_approval(res):
            return _held(row, "apply", res)
        txn_id = ((res or {}).get("changes") or {}).get("additionalshares")
        if txn_id is None:
            raise FineractError("applyadditionalshares returned no purchase id", 502)
        update(row["id"], share_txn_id=int(txn_id))
        event(row["id"], "share_purchase_applied", "posting", "posting", {"shareTxnId": int(txn_id)})
    res = await core().post(f"/accounts/share/{sid}?command=approveadditionalshares",
                            {"requestedShares": [{"id": int(txn_id)}]})
    if awaiting_approval(res):
        return _held(row, "approve_additional", res)
    return "posted", int(txn_id)


async def _find_share_purchase(row) -> tuple[str, int | None] | None:
    """Recover a share purchase whose outcome we did not see (timeout / maker-checker approval).
    Returns ('approved', id) | ('applied', id) | None."""
    acct = await core().get(f"/accounts/share/{int(row['target_id'])}")
    txn_id = row["share_txn_id"]
    if txn_id is None:
        # An applied purchase for exactly this many shares, not already claimed by another intent.
        with store().conn() as c:
            claimed = {r[0] for r in c.execute(
                "SELECT share_txn_id FROM payments_intents WHERE share_txn_id IS NOT NULL").fetchall()}
        for p in sorted(_purchases(acct), key=lambda p: -int(p.get("id") or 0)):
            if int(p.get("numberOfShares") or 0) == int(row["shares"]) and int(p["id"]) not in claimed \
                    and _purchase_state(p) != "rejected":
                try:
                    update(row["id"], share_txn_id=int(p["id"]))
                except sqlite3.IntegrityError:
                    continue
                txn_id = int(p["id"])
                break
    if txn_id is None:
        return None
    for p in _purchases(acct):
        if int(p.get("id") or 0) == int(txn_id):
            state = _purchase_state(p)
            if state == "approved" and _share_status(acct).get("active"):
                return "approved", int(txn_id)
            if state == "rejected":
                raise PostingRefused("The share purchase was rejected in Fineract: staff review needed.")
            return "applied", int(txn_id)
    return None


async def _share_held_progress(row) -> tuple[str, int | None]:
    """For a share purchase held by maker-checker: 'posted' | 'continue' (next step) | 'wait'."""
    step = row["held_step"]
    if step in ("apply", "approve_additional"):
        found = await _find_share_purchase(row)
        if found and found[0] == "approved":
            return "posted", found[1]
        if found and step == "apply":
            return "continue", None
        return "wait", None
    acct = await core().get(f"/accounts/share/{int(row['target_id'])}")
    st = _share_status(acct)
    if st.get("active"):
        return ("posted", int(row["share_txn_id"])) if row["share_txn_id"] else ("continue", None)
    if step == "approve" and not st.get("submittedAndPendingApproval"):
        return "continue", None
    return "wait", None


def _backoff(attempt: int) -> int:
    return now() + min(3600, 60 * (2 ** max(0, attempt - 1)))


async def post_intent(intent_id: str) -> dict:
    """Post a succeeded intent to Fineract exactly once. Idempotent and safe to call concurrently:
    returns the intent view whatever happens (posted, posted_pending_approval, post_failed, or
    unchanged when the intent is not postable). Used by the poller, callbacks, staff recheck and
    Reconciliation (manual allocation)."""
    async with intent_lock(intent_id):
        row = get(intent_id)
        if row is None:
            raise KeyError(intent_id)
        if row["status"] not in POSTABLE + ("posted_pending_approval",):
            return view(row)
        token = secrets.token_hex(8)
        if not _claim(intent_id, token):
            return view(get(intent_id))
        try:
            await _post_claimed(get(intent_id))
        finally:
            _release(intent_id, token)
    return view(get(intent_id))


async def _post_claimed(row) -> None:
    iid = row["id"]
    prior_attempts = row["post_attempts"]
    try:
        # 1. Was it already posted (earlier attempt timed out, or a checker approved a held command)?
        if row["status"] == "posted_pending_approval":
            if row["target_type"] == "share":
                progress, txn = await _share_held_progress(row)
            else:
                txn = await _find_existing(row)
                progress = "posted" if txn else "wait"
            if progress == "posted":
                _mark_posted(get(iid), txn, "approved_by_checker")
                return
            if progress == "wait":
                update(iid, last_checked_at=now())
                return              # the Fineract checker has not approved yet
            update(iid, held_step=None)   # an earlier step was approved: continue with the next one
        elif row["target_type"] == "share":
            if prior_attempts or row["share_txn_id"]:
                found = await _find_share_purchase(row)
                if found and found[0] == "approved":
                    _mark_posted(get(iid), found[1], "share_purchase_found")
                    return
        elif prior_attempts:
            found_id = await _find_existing(row)
            if found_id:
                _mark_posted(row, found_id, "found_by_external_id")
                return
        # 2. Post.
        update(iid, post_attempts=prior_attempts + 1)
        poster = {"savings": _post_savings, "charge": _post_charge, "share": _post_share}[row["target_type"]]
        outcome, ref = await poster(get(iid))
    except PostingRefused as exc:
        _post_failed(row, str(exc), retry=True)
        return
    except FineractError as exc:
        unknown = exc.status in (502, 503)
        _post_failed(row, ("Core banking unavailable or timed out; will check before retrying."
                           if unknown else f"Fineract refused: {exc.message}"), retry=True)
        return
    if outcome == "pending_approval":
        transition(iid, POSTABLE + ("posted_pending_approval",), "posted_pending_approval", "held_by_maker_checker",
                   {"commandId": ref}, fineract_command_id=ref, failure_reason=None, next_attempt_at=None,
                   last_checked_at=now())
        store().audit("system:payments", "payment_pending_approval", row["client_id"],
                      {"intent": iid, "reference": row["reference"], "commandId": ref})
        return
    if ref is None:
        _post_failed(row, "Fineract did not return a transaction id.", retry=True)
        return
    _mark_posted(get(iid), ref, "posted")


def _post_failed(row, reason: str, retry: bool) -> None:
    cur = get(row["id"])
    attempts = cur["post_attempts"]
    give_up = attempts >= settings().max_post_attempts
    next_at = None if (give_up or not retry) else _backoff(attempts)
    transition(row["id"], POSTABLE + ("posted_pending_approval",), "post_failed", "post_failed",
               {"reason": reason[:200], "attempt": attempts, "gaveUp": give_up},
               failure_reason=reason[:300], next_attempt_at=next_at)
    log.warning("payment %s post attempt %s failed%s", row["id"], attempts, " (giving up)" if give_up else "")
    if give_up:
        store().audit("system:payments", "payment_post_gave_up", row["client_id"],
                      {"intent": row["id"], "reference": row["reference"], "attempts": attempts})


# ---------------------------------------------------------------- bank confirmations (Reconciliation)

async def mark_bank_confirmed(intent_id: str, statement_line_ref: str, staff: str, amount: int | None = None) -> dict:
    """Reconciliation matched a bank statement line to this bank-transfer intent: mark it succeeded and post it.
    `statement_line_ref` must be unique per statement line (it becomes the intent's provider_ref,
    so one line can never confirm two intents). `amount`, if given, must equal the intent amount."""
    if not statement_line_ref:
        raise ValueError("statement_line_ref is required")
    async with intent_lock(intent_id):
        row = get(intent_id)
        if row is None:
            raise KeyError(intent_id)
        if row["channel"] != "bank":
            raise ValueError("only bank-transfer intents are confirmed by statement")
        if row["status"] not in ("created", "pending", "expired"):
            if row["statement_line_ref"] == statement_line_ref:
                return view(row)                         # same line again: idempotent
            raise ValueError(f"intent is {row['status']}, not awaiting a bank transfer")
        if amount is not None and int(amount) != int(row["amount"]):
            raise ValueError(f"statement amount {amount} does not equal the intent amount {row['amount']}")
        try:
            ok = transition(intent_id, ("created", "pending", "expired"), "succeeded", "bank_confirmed",
                            {"statementLine": statement_line_ref, "by": staff},
                            provider_ref=f"bank:{statement_line_ref}", statement_line_ref=statement_line_ref,
                            confirmed_by=staff, failure_reason=None)
        except sqlite3.IntegrityError as exc:
            raise ValueError("this statement line already confirmed another payment") from exc
        if not ok:
            return view(get(intent_id))
        store().audit(f"staff:{staff}", "payment_bank_confirmed", row["client_id"],
                      {"intent": intent_id, "reference": row["reference"], "statementLine": statement_line_ref})
    return await post_intent(intent_id)


# ---------------------------------------------------------------- poller

async def poll_once() -> dict:
    """One poller pass (the JOB runs it every PAYMENTS_POLL_SECONDS)."""
    t = now()
    counts = collections.Counter()
    with store().conn() as c:
        pending = c.execute(
            """SELECT * FROM payments_intents WHERE status IN ('created','pending')
               AND (expires_at <= ? OR (channel != 'bank' AND COALESCE(last_checked_at,0) < ?))
               ORDER BY created_at LIMIT 200""", (t, t - 30)).fetchall()
        retry = c.execute(
            """SELECT id FROM payments_intents WHERE
                 (status='post_failed' AND next_attempt_at IS NOT NULL AND next_attempt_at <= ?)
              OR (status='succeeded' AND (post_lock IS NULL OR post_lock_at < ?))
              OR (status='posted_pending_approval' AND COALESCE(last_checked_at,0) < ?)
               ORDER BY updated_at LIMIT 200""", (t, t - 300, t - 300)).fetchall()
    for row in pending:
        try:
            if row["expires_at"] <= t:
                await expire_if_stale(row)
                counts["expiry_checked"] += 1
            else:
                await refresh_intent(row["id"], "poll")
                counts["refreshed"] += 1
        except Exception as exc:
            log.warning("poll %s failed: %s", row["id"], exc.__class__.__name__)
    for r in retry:
        try:
            await post_intent(r["id"])
            counts["posted_or_retried"] += 1
        except Exception as exc:
            log.warning("post retry %s failed: %s", r["id"], exc.__class__.__name__)
    return dict(counts)


# ---------------------------------------------------------------- views

MEMBER_MESSAGES = {
    "created": "Starting your payment.",
    "pending": "Waiting for your payment to be confirmed.",
    "verifying": "Your payment is being checked by the SACCO.",
    "succeeded": "Payment confirmed. Updating your account.",
    "post_failed": "Payment confirmed. Your account will be updated shortly.",
    "posted_pending_approval": "Payment confirmed. Waiting for branch approval before your account is updated.",
    "posted": "Payment received.",
    "failed": "The payment did not go through. No money was taken from your account.",
    "expired": "The payment was not completed in time.",
    "reversed": "The payment was reversed by the provider.",
}


def view(row, admin: bool = False) -> dict:
    instructions = json.loads(row["instructions"]) if row["instructions"] else None
    out = {
        "id": row["id"],
        "purpose": row["purpose"],
        "targetType": row["target_type"],
        "targetId": row["target_id"],
        "amount": row["amount"],
        "currency": row["currency"],
        "channel": row["channel"],
        "payer": mask(row["payer_ref"]),
        "status": row["status"],
        "message": MEMBER_MESSAGES.get(row["status"], ""),
        "reference": row["reference"],
        "receiptNo": row["receipt_no"],
        "shares": row["shares"],
        "checkoutUrl": row["checkout_url"] if row["status"] in OPEN else None,
        "bankInstructions": instructions if row["channel"] == "bank" and row["status"] in OPEN + ("expired",) else None,
        "instructions": instructions if row["channel"] != "bank" and row["status"] in OPEN else None,
        "failureReason": row["failure_reason"] if row["status"] in ("failed", "expired", "reversed") else None,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "postedAt": row["posted_at"],
        "expiresAt": row["expires_at"],
    }
    if admin:
        out.update({
            "clientId": row["client_id"], "targetClientId": row["target_client_id"], "provider": row["provider"],
            "providerRef": row["provider_ref"], "providerTxnId": row["provider_txn_id"],
            "fineractTxnId": row["fineract_txn_id"], "fineractCommandId": row["fineract_command_id"],
            "shareTxnId": row["share_txn_id"], "postAttempts": row["post_attempts"],
            "nextAttemptAt": row["next_attempt_at"], "failureReason": row["failure_reason"],
            "reversalFlag": bool(row["reversal_flag"]), "statementLineRef": row["statement_line_ref"],
            "confirmedBy": row["confirmed_by"], "lastCheckedAt": row["last_checked_at"],
        })
    return out
