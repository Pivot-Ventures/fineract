"""Payments: member payment intents, provider callbacks, the poller job and staff views.

Contract: docs/zera/PLATFORM.md, "Payment intents". Provider onboarding: docs/zera/payments.md.

Python API for other modules:
  post_intent(intent_id) -> dict                      idempotent; Reconciliation's manual allocation
  mark_bank_confirmed(intent_id, statement_line_ref, staff, amount=None) -> dict
  refresh_intent(intent_id, source) -> dict           re-query the provider, then post if confirmed
  register_target_authoriser(fn)                      fn(client_id, purpose, target_id) -> bool | awaitable
  authorised_for(client_id, purpose, target_id)       default deny
  app.payments.provider(channel).list_transactions(from, to)   provider pulls (may raise NotSupported)
"""

from __future__ import annotations

import collections
import inspect
import json
import logging
import re
import sqlite3
from datetime import datetime
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from .. import scheme
from ..deps import ApiError, MemberContext, client_ip, client_locks, core, member_ctx, now, staff_with, store, throttle
from ..fineract import FineractError
from ..jobs import Job
from ..momo import NETWORKS, network_for, normalize_msisdn
from ..payments import CHANNELS, CallbackRejected, IntentView, ProviderError, enabled_channels, provider
from ..payments import posting
from ..payments.posting import (IN_FLIGHT, PaymentsSettings, mark_bank_confirmed, new_intent_id,  # noqa: F401
                                new_reference, poll_once, post_intent, refresh_intent, settings, view)

log = logging.getLogger("gateway.payments")

SCHEMA = posting.SCHEMA
router = APIRouter()

PURPOSES = ("joining_fee", "annual_subscription", "share_purchase", "savings_deposit", "child_savings_deposit",
            "institution_savings_deposit")
SAVINGS_PURPOSES = ("savings_deposit", "child_savings_deposit", "institution_savings_deposit")
CHARGE_PURPOSES = {"joining_fee": "joiningFeeChargeId", "annual_subscription": "annualSubscriptionChargeId"}

# Staff permissions. ALL_FUNCTIONS always passes. The custom codes can be created in Fineract
# (m_permission) and granted to a role; READ_CLIENT lets existing Desk roles see the list.
PERM_VIEW = ("READ_PAYMENTINTENT", "READ_CLIENT")
PERM_RECHECK = ("RECHECK_PAYMENTINTENT",)

_callback_hits: dict = collections.defaultdict(collections.deque)
_create_hits: dict = collections.defaultdict(collections.deque)


# ---------------------------------------------------------------- target authorisation hook

Authoriser = Callable[[int, str, int], "bool | Awaitable[bool]"]
_authorisers: list[Authoriser] = []


def register_target_authoriser(fn: Authoriser) -> Authoriser:
    """Let another module (Children, Institutions) authorise a member to pay into an account they do
    not own. fn(client_id, purpose, target_id) returns True to allow; anything else is a no.
    Usable as a decorator."""
    if fn not in _authorisers:
        _authorisers.append(fn)
    return fn


async def authorised_for(client_id: int, purpose: str, target_id: int) -> bool:
    """Default deny: True only if a registered authoriser says so."""
    for fn in list(_authorisers):
        try:
            result = fn(client_id, purpose, target_id)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            log.warning("target authoriser %s failed: %s", getattr(fn, "__name__", fn), exc.__class__.__name__)
            continue
        if result is True:
            return True
    return False


# ---------------------------------------------------------------- target resolution

async def _get_or_404(path: str, what: str) -> dict:
    try:
        return await core().get(path)
    except FineractError as exc:
        if exc.status == 422:
            raise ApiError(404, "not_found", f"{what} not found.")
        raise


def _fineract_ids() -> dict:
    return scheme.get().get("fineract") or {}


async def _resolve_savings(ctx: MemberContext, purpose: str, target_id: int | None) -> tuple[int, int]:
    """Return (savings_id, owner_client_id)."""
    cid = ctx.client_id
    if target_id is None:
        if purpose != "savings_deposit":
            raise ApiError(422, "target_required", "Choose the account to pay into.")
        accounts = await core().get(f"/clients/{cid}/accounts") or {}
        want = _fineract_ids().get("savingsProductId")
        active = [a for a in accounts.get("savingsAccounts") or [] if (a.get("status") or {}).get("active")]
        preferred = [a for a in active if want and a.get("productId") == want]
        pick = (preferred or active or [None])[0]
        if not pick:
            raise ApiError(422, "no_savings_account", "You have no active savings account yet.")
        target_id = int(pick["id"])
    acct = await _get_or_404(f"/savingsaccounts/{int(target_id)}", "Account")
    owner = acct.get("clientId")
    if purpose == "savings_deposit":
        if owner != cid:
            raise ApiError(404, "not_found", "Account not found.")
    elif not await authorised_for(cid, purpose, int(target_id)):
        raise ApiError(404, "not_found", "Account not found.")
    if not (acct.get("status") or {}).get("active"):
        raise ApiError(422, "inactive_account", "That account is not active.")
    product_key = {"child_savings_deposit": "childSavingsProductId",
                   "institution_savings_deposit": "institutionSavingsProductId"}.get(purpose)
    want = _fineract_ids().get(product_key) if product_key else None
    if want and acct.get("savingsProductId") not in (None, want):
        raise ApiError(422, "wrong_account_type", "That account cannot receive this kind of payment.")
    return int(target_id), int(owner) if owner is not None else cid


def _open_shares(share_id: int) -> int:
    marks = ",".join("?" * len(IN_FLIGHT))
    with store().conn() as c:
        row = c.execute(f"""SELECT COALESCE(SUM(shares),0) FROM payments_intents
                            WHERE target_type='share' AND target_id=? AND status IN ({marks})""",
                        (share_id, *IN_FLIGHT)).fetchone()
    return int(row[0])


async def _resolve_share(ctx: MemberContext, target_id: int | None, amount: int) -> tuple[int, int, int]:
    """Return (share_account_id, owner_client_id, shares). Enforces unit price and max holding."""
    cfg = scheme.get()["shares"]
    unit = int(cfg["unitPrice"])
    if amount % unit:
        raise ApiError(422, "bad_amount", f"Shares cost UGX {unit:,} each. Enter a multiple of UGX {unit:,}.")
    shares = amount // unit
    cid = ctx.client_id
    if target_id is None:
        accounts = await core().get(f"/clients/{cid}/accounts") or {}
        usable = [a for a in accounts.get("shareAccounts") or []
                  if not (a.get("status") or {}).get("closed") and not (a.get("status") or {}).get("rejected")]
        if not usable:
            raise ApiError(422, "no_share_account", "You have no share account yet.")
        target_id = int(usable[0]["id"])
    acct = await _get_or_404(f"/accounts/share/{int(target_id)}", "Share account")
    market = acct.get("currentMarketPrice")
    if market is not None and int(round(float(market))) != unit:
        # Posting would refuse it (posting._check_share_price): stop before the member pays.
        log.warning("share account %s: Fineract price %s differs from scheme unit price %s", target_id, market, unit)
        raise ApiError(503, "share_price_mismatch", "Share purchases are paused while the share price is updated. "
                                                    "Try again later or contact the Scheme office.")
    owner = acct.get("clientId")
    if owner != cid and not await authorised_for(cid, "share_purchase", int(target_id)):
        raise ApiError(404, "not_found", "Share account not found.")
    st = acct.get("status") or {}
    summary = acct.get("summary") or {}
    approved = int(summary.get("totalApprovedShares") or 0)
    fineract_pending = int(summary.get("totalPendingForApprovalShares") or 0)
    if st.get("submittedAndPendingApproval"):
        # First subscription: the share application opened at member approval is what gets paid.
        if shares != fineract_pending:
            raise ApiError(422, "bad_amount", f"Your share application is for {fineract_pending} share(s): "
                                              f"pay UGX {fineract_pending * unit:,}.")
        if _open_shares(int(target_id)):
            raise ApiError(409, "payment_in_progress", "A payment for these shares is already in progress.")
        holding = 0
    elif st.get("active"):
        holding = approved + fineract_pending + _open_shares(int(target_id))
    else:
        raise ApiError(422, "inactive_account", "That share account cannot take purchases yet.")
    founder_id = _fineract_ids().get("shareProductIdFounder")
    kind = "founder" if founder_id and acct.get("productId") == founder_id else "ordinary"
    max_shares = int((cfg.get("maxShares") or {}).get(kind, 0) or 0)
    if max_shares and holding + shares > max_shares:
        left = max(0, max_shares - holding)
        raise ApiError(422, "over_share_limit",
                       f"Members can hold at most {max_shares} shares. You can buy {left} more.")
    return int(target_id), int(owner) if owner is not None else cid, shares


async def _resolve_charge(ctx: MemberContext, purpose: str, target_id: int | None, amount: int) -> int:
    """Return the client charge instance id; the amount must equal what is outstanding on it."""
    definition = _fineract_ids().get(CHARGE_PURPOSES[purpose])
    if not definition:
        raise ApiError(503, "unavailable", "This payment is not available yet. Contact the SACCO.")
    async def due_charges() -> list:
        page = await core().get(f"/clients/{ctx.client_id}/charges", chargeStatus="active", pendingPayment="true")
        items = page.get("pageItems") if isinstance(page, dict) else page
        out = [c for c in items or [] if c.get("chargeId") == definition and float(c.get("amountOutstanding") or 0) > 0
               and not c.get("isPaid") and not c.get("isWaived")]
        out.sort(key=lambda c: (c.get("dueDate") or [9999], c.get("id")))
        return out if target_id is None else [c for c in out if c.get("id") == target_id]

    due = await due_charges()
    if not due and target_id is None and purpose == "annual_subscription":
        # Paying before the daily job has raised this period's charge: raise it now.
        try:
            from ..routers import obligations  # type: ignore
            raised = await obligations.raise_current_subscription(ctx.client_id)
        except (ImportError, AttributeError):
            raised = False
        if raised:
            due = await due_charges()
    if not due:
        label = "joining fee" if purpose == "joining_fee" else "annual subscription"
        raise ApiError(409, "nothing_due", f"You have no {label} to pay.")
    charge = due[0]
    outstanding = float(charge["amountOutstanding"])
    if amount != outstanding:
        more = " Earlier charges are paid first, one at a time." if len(due) > 1 else ""
        raise ApiError(422, "bad_amount", f"The amount due is UGX {outstanding:,.0f}. Pay exactly that amount.{more}")
    marks = ",".join("?" * len(IN_FLIGHT))
    with store().conn() as c:
        busy = c.execute(f"""SELECT id FROM payments_intents WHERE target_type='charge' AND target_id=?
                             AND status IN ({marks}) LIMIT 1""", (int(charge["id"]), *IN_FLIGHT)).fetchone()
    if busy:
        raise ApiError(409, "payment_in_progress", f"A payment for this is already in progress ({busy['id']}).")
    return int(charge["id"])


# ---------------------------------------------------------------- member endpoints

class PaymentBody(BaseModel):
    purpose: str = Field(max_length=40)
    targetId: int | None = None
    amount: int
    channel: str = Field(max_length=10)
    payer: str = Field(default="", max_length=120)
    idempotencyKey: str = Field(min_length=8, max_length=64)


EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")


def _payer(channel: str, payer: str) -> str | None:
    if channel in ("mtn", "airtel"):
        msisdn = normalize_msisdn(payer)
        if not msisdn:
            raise ApiError(422, "bad_phone", "Enter a valid Ugandan mobile number, e.g. 0772 123456.")
        if network_for(msisdn) != channel:
            raise ApiError(422, "wrong_network", f"That number is not a {NETWORKS[channel]['label']} number.")
        return msisdn
    if channel == "card":
        email = payer.strip().lower()
        if not EMAIL.match(email):
            raise ApiError(422, "bad_email", "Enter your email address for the card receipt.")
        return email
    return None


def _same_request(row, body: PaymentBody) -> bool:
    return (row["purpose"] == body.purpose and int(row["amount"]) == body.amount and row["channel"] == body.channel
            and (body.targetId is None or row["target_id"] == body.targetId))


@router.post("/v1/payments")
async def create_payment(body: PaymentBody, ctx: MemberContext = Depends(member_ctx)):
    """Start a payment. Nothing is credited until the provider confirms it (or recon matches a bank line)."""
    throttle(_create_hits, ctx.client_id, 20, 3600, "Too many payment attempts. Try again later.")
    channel, purpose = body.channel.lower(), body.purpose
    if purpose not in PURPOSES:
        raise ApiError(422, "bad_purpose", "Choose what you are paying for.")
    if channel not in CHANNELS or channel not in enabled_channels():
        raise ApiError(422, "bad_channel", "That payment method is not available.")
    try:
        prov = provider(channel)
    except Exception as exc:          # misconfigured provider: refuse, never fall back silently
        log.error("payments channel %s unavailable: %s", channel, exc)
        raise ApiError(503, "unavailable", "That payment method is temporarily unavailable.")
    st, cfg = store(), settings()
    async with client_locks[ctx.client_id]:
        with st.conn() as c:
            prior = c.execute("SELECT * FROM payments_intents WHERE client_id=? AND idempotency_key=?",
                              (ctx.client_id, body.idempotencyKey)).fetchone()
        if prior is not None:
            if not _same_request(prior, body):
                raise ApiError(409, "idempotency_conflict", "This request key was already used for a different payment.")
            return view(prior)
        amount = body.amount
        if amount <= 0:
            raise ApiError(422, "bad_amount", "Enter an amount in whole shillings.")
        if amount > cfg.max_for(channel):
            raise ApiError(422, "over_limit", f"The most you can pay this way is UGX {cfg.max_for(channel):,}.")
        if purpose in SAVINGS_PURPOSES and amount < cfg.min_amount:
            raise ApiError(422, "bad_amount", f"The smallest deposit is UGX {cfg.min_amount:,}.")
        payer = _payer(channel, body.payer)
        shares = None
        if purpose in SAVINGS_PURPOSES:
            target_type = "savings"
            target_id, target_client = await _resolve_savings(ctx, purpose, body.targetId)
        elif purpose == "share_purchase":
            target_type = "share"
            target_id, target_client, shares = await _resolve_share(ctx, body.targetId, amount)
        else:
            target_type, target_client = "charge", ctx.client_id
            target_id = await _resolve_charge(ctx, purpose, body.targetId, amount)
        currency = (scheme.get().get("brand") or {}).get("currency", "UGX")
        intent_id, t = new_intent_id(), now()
        for _ in range(5):
            reference = new_reference()
            iv = IntentView(id=intent_id, reference=reference, amount=amount, currency=currency, channel=channel,
                            payer=payer, purpose=purpose)
            provider_ref = prov.assign_ref(iv)
            try:
                with st.conn() as c:
                    c.execute(
                        """INSERT INTO payments_intents (id, client_id, purpose, target_type, target_id, target_client_id,
                           amount, currency, channel, payer_ref, provider, provider_ref, reference, status, shares,
                           idempotency_key, expires_at, created_at, updated_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'created', ?,?,?,?,?)""",
                        (intent_id, ctx.client_id, purpose, target_type, target_id, target_client, amount, currency,
                         channel, payer, prov.name, provider_ref, reference, shares, body.idempotencyKey,
                         t + prov.expire_after, t, t))
                break
            except sqlite3.IntegrityError as exc:  # reference collision (1 in ~10^9): pick another
                if "payments_intents.reference" not in str(exc):
                    raise
        else:
            raise ApiError(503, "unavailable", "Could not start the payment. Try again.")
        posting.event(intent_id, "created", None, "created", {"channel": channel, "purpose": purpose,
                                                               "amount": amount})
        st.audit("member", "payment_created", ctx.client_id,
                 {"intent": intent_id, "reference": reference, "purpose": purpose, "channel": channel,
                  "amount": amount, "targetType": target_type, "targetId": target_id}, ctx.ip)
        iv.provider_ref = provider_ref
        try:
            res = await prov.initiate(iv)
        except ProviderError as exc:
            log.warning("payment %s initiate failed: %s", intent_id, exc.message)
            if exc.definite or not provider_ref or channel == "card":
                posting.transition(intent_id, ("created",), "failed", "initiate_failed", {"error": exc.message[:120]},
                                   failure_reason="The payment could not be started. Try again.")
            else:
                posting.transition(intent_id, ("created",), "pending", "initiate_unknown", {"error": exc.message[:120]})
            return view(posting.get(intent_id))
        fields = {"checkout_url": res.checkout_url,
                  "instructions": json.dumps(res.instructions) if res.instructions else None}
        if res.provider_ref and res.provider_ref != provider_ref:
            fields["provider_ref"] = res.provider_ref
        if res.status == "failed":
            posting.transition(intent_id, ("created",), "failed", "initiate_refused", None,
                               failure_reason=(res.reason or "The payment could not be started.")[:200], **fields)
        else:
            posting.transition(intent_id, ("created",), "pending", "initiated", None, **fields)
        return view(posting.get(intent_id))


def _own(intent_id: str, ctx: MemberContext):
    row = posting.get(intent_id)
    if not row or row["client_id"] != ctx.client_id:
        raise ApiError(404, "not_found", "Payment not found.")
    return row


@router.get("/v1/payments")
async def list_payments(ctx: MemberContext = Depends(member_ctx), status: str | None = None,
                        purpose: str | None = None, limit: int = Query(50, ge=1, le=200),
                        offset: int = Query(0, ge=0)):
    where, args = ["client_id=?"], [ctx.client_id]
    if status:
        where.append("status=?")
        args.append(status)
    if purpose:
        where.append("purpose=?")
        args.append(purpose)
    with store().conn() as c:
        rows = c.execute(f"SELECT * FROM payments_intents WHERE {' AND '.join(where)} "
                         "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        total = c.execute(f"SELECT COUNT(*) FROM payments_intents WHERE {' AND '.join(where)}", args).fetchone()[0]
    return {"items": [view(r) for r in rows], "total": total}


@router.get("/v1/payments/{intent_id}")
async def get_payment(intent_id: str, ctx: MemberContext = Depends(member_ctx)):
    """Poll a payment. While pending, re-checks the provider (at most every 5 seconds)."""
    row = _own(intent_id, ctx)
    if row["status"] in posting.OPEN and row["channel"] != "bank" and (row["last_checked_at"] or 0) < now() - 5:
        return await refresh_intent(intent_id, "member_poll")
    if row["status"] == "succeeded":
        return await post_intent(intent_id)
    return view(row)


# ---------------------------------------------------------------- provider callbacks (public)

@router.api_route("/v1/payments/callbacks/{channel}", methods=["POST", "PUT"])
async def provider_callback(channel: str, request: Request):
    """Provider notification. Authenticated (signature / allowlist), then only used as a trigger to
    re-query the provider. Duplicates are harmless: posting is idempotent."""
    ip = client_ip(request)
    throttle(_callback_hits, ip, 300, 60, "Too many callbacks.")
    if channel not in CHANNELS:
        raise ApiError(404, "not_found", "Unknown provider.")
    try:
        prov = provider(channel)
    except Exception:
        raise ApiError(503, "unavailable", "Provider not configured.")
    body = await request.body()
    if len(body) > 64 * 1024:
        raise ApiError(413, "too_large", "Callback too large.")
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        ref = await prov.verify_callback(headers, body, ip)
    except CallbackRejected as exc:
        log.warning("payments callback %s rejected from %s: %s", channel, ip, exc)
        raise ApiError(401, "rejected", "Callback not accepted.")
    row = posting.find_by_ref(ref)
    if row is None or row["channel"] != channel:
        log.info("payments callback %s for unknown reference", channel)
        return {"ok": True}
    posting.event(row["id"], "callback", row["status"], row["status"], {"channel": channel})
    try:
        await refresh_intent(row["id"], "callback")
    except Exception as exc:  # the poller retries; never make the provider retry-storm us
        log.warning("payments callback %s processing failed: %s", row["id"], exc.__class__.__name__)
    return {"ok": True}


# ---------------------------------------------------------------- staff endpoints

def _day_bounds(day: str, end: bool) -> int:
    try:
        d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ZoneInfo(settings().tz))
    except ValueError:
        raise ApiError(422, "bad_date", "Dates are YYYY-MM-DD.")
    return int(d.timestamp()) + (86400 if end else 0)


@router.get("/v1/admin/payments")
async def admin_list(request: Request, staff: str = Depends(staff_with(*PERM_VIEW)),
                     status: str | None = None, channel: str | None = None, purpose: str | None = None,
                     clientId: int | None = None, q: str | None = Query(None, max_length=64),
                     from_: str | None = Query(None, alias="from"), to: str | None = None,
                     limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)):
    where, args = [], []
    for col, val in (("status", status), ("channel", channel), ("purpose", purpose), ("client_id", clientId)):
        if val is not None and val != "":
            where.append(f"{col}=?")
            args.append(val)
    if from_:
        where.append("created_at>=?")
        args.append(_day_bounds(from_, False))
    if to:
        where.append("created_at<?")
        args.append(_day_bounds(to, True))
    if q:
        where.append("(id=? OR reference=? OR provider_ref=? OR receipt_no=? OR provider_txn_id=?)")
        args += [q.strip()] * 5
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with store().conn() as c:
        rows = c.execute(f"SELECT * FROM payments_intents {clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                         (*args, limit, offset)).fetchall()
        total = c.execute(f"SELECT COUNT(*) FROM payments_intents {clause}", args).fetchone()[0]
        sums = c.execute(f"SELECT status, COUNT(*) n, COALESCE(SUM(amount),0) s FROM payments_intents {clause} "
                         "GROUP BY status", args).fetchall()
    store().audit(f"staff:{staff}", "payments_viewed", clientId,
                  {"filters": {"status": status, "channel": channel, "purpose": purpose, "q": bool(q)}},
                  client_ip(request))
    return {"items": [view(r, admin=True) for r in rows], "total": total,
            "byStatus": {r["status"]: {"count": r["n"], "amount": r["s"]} for r in sums}}


@router.get("/v1/admin/payments/{intent_id}")
async def admin_detail(intent_id: str, request: Request, staff: str = Depends(staff_with(*PERM_VIEW))):
    row = posting.get(intent_id)
    if not row:
        raise ApiError(404, "not_found", "Payment not found.")
    store().audit(f"staff:{staff}", "payment_viewed", row["client_id"], {"intent": intent_id}, client_ip(request))
    return {**view(row, admin=True), "events": posting.events(intent_id)}


@router.post("/v1/admin/payments/{intent_id}/recheck")
async def admin_recheck(intent_id: str, request: Request, staff: str = Depends(staff_with(*PERM_RECHECK))):
    """Re-query the provider and (re)try posting now, ignoring the retry backoff and attempt cap."""
    row = posting.get(intent_id)
    if not row:
        raise ApiError(404, "not_found", "Payment not found.")
    if row["status"] == "post_failed":
        posting.update(intent_id, next_attempt_at=now(), post_attempts=min(row["post_attempts"],
                                                                           settings().max_post_attempts - 1))
    store().audit(f"staff:{staff}", "payment_rechecked", row["client_id"],
                  {"intent": intent_id, "status": row["status"]}, client_ip(request))
    posting.event(intent_id, "staff_recheck", row["status"], row["status"], {"by": staff})
    try:
        await refresh_intent(intent_id, "staff")
    except ProviderError as exc:
        raise ApiError(502, "provider_unavailable", f"Provider check failed: {exc.message}")
    return {**view(posting.get(intent_id), admin=True), "events": posting.events(intent_id)}


# ---------------------------------------------------------------- job

async def _poll_job():
    result = await poll_once()
    if result:
        log.info("payments poller: %s", result)


JOBS = [Job("payments_poller", settings().poll_seconds, _poll_job)]
