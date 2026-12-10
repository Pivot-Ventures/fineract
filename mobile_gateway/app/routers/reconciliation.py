"""Financial reconciliation and accounting controls (scope 3.7 / 3.8).

Statement import (CSV profiles, MT940, CAMT.053, provider API pulls) → normalised recon_lines →
deterministic matcher against payments_intents → exceptions worked by staff with maker-checker
proposals (allocation, link, not-ours, refund due, write-off, accept, reversal of a wrong posting)
→ daily report (CSV/PDF) and day close (period lock).

Permissions (real Fineract codes, checked on every call; ALL_FUNCTIONS always passes):
  READ_JOURNALENTRY              view dashboard, lines, reports
  CREATE_JOURNALENTRY            import statements, save mappings, run matching/pulls, propose (maker)
  CREATE_JOURNALENTRY_CHECKER    approve/reject proposals, close a day (checker)
  REVERSE_JOURNALENTRY           approve a reversal of a wrong Fineract posting (checker)
  ALL_FUNCTIONS                  reopen a closed day; any change touching a closed day
The checker must be a different user from the maker.

Contract with Payments (app.routers.payments, imported lazily): post_intent(intent_id) and
mark_bank_confirmed(intent_id, line_ref, staff); sync or async. Provider adapters (app.payments)
expose list_transactions(from_date, to_date).
"""

import asyncio
import importlib
import inspect
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from hashlib import sha256 as _sha256
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..deps import ApiError, awaiting_approval, client_ip, core, now, staff_identity, store
from ..fineract import FineractError
from ..jobs import Job
from ..recon import matcher, parsers, report
from ..recon.parsers import CHANNELS, ParseError, mask_payer

log = logging.getLogger("gateway.recon")

VIEW = ("READ_JOURNALENTRY",)
MAKER = ("CREATE_JOURNALENTRY",)
CHECKER = ("CREATE_JOURNALENTRY_CHECKER",)
REVERSAL_CHECKER = ("REVERSE_JOURNALENTRY",)

LINE_ACTIONS = ("allocate", "link", "not_ours", "refund_due", "write_off", "accept")
INTENT_ACTIONS = ("reverse_posting", "accept")
PURPOSE_TARGET = {
    "joining_fee": "charge", "annual_subscription": "charge", "share_purchase": "share",
    "savings_deposit": "savings", "child_savings_deposit": "savings", "institution_savings_deposit": "savings",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS recon_statements (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT NOT NULL,              -- csv | mt940 | camt053 | api
    provider     TEXT NOT NULL,
    channel      TEXT NOT NULL,
    profile      TEXT,
    filename     TEXT,
    file_hash    TEXT NOT NULL UNIQUE,       -- blocks importing the same file twice
    period_from  TEXT,
    period_to    TEXT,
    line_count   INTEGER NOT NULL DEFAULT 0,
    new_lines    INTEGER NOT NULL DEFAULT 0,
    dup_lines    INTEGER NOT NULL DEFAULT 0,
    skipped      INTEGER NOT NULL DEFAULT 0,
    uploaded_by  TEXT NOT NULL,
    created_at   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recon_lines (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    statement_id  INTEGER NOT NULL REFERENCES recon_statements(id),
    provider      TEXT NOT NULL,
    channel       TEXT NOT NULL,             -- mtn | airtel | card | bank
    provider_ref  TEXT,
    direction     TEXT NOT NULL,             -- credit | debit
    amount        INTEGER NOT NULL,          -- whole UGX
    currency      TEXT NOT NULL,
    value_date    TEXT NOT NULL,             -- YYYY-MM-DD, tenant local
    value_ts      INTEGER,
    payer_masked  TEXT,
    payer_hash    TEXT,                      -- keyed hash, matching only; never returned
    narration     TEXT,
    txn_status    TEXT NOT NULL,             -- success | failed | reversed (as the provider reports it)
    raw_hash      TEXT NOT NULL UNIQUE,      -- dedupe across overlapping statements
    match_status  TEXT NOT NULL DEFAULT 'unmatched',  -- matched|unmatched|duplicate|failed|reversed|disputed|allocated
    intent_id     TEXT,
    match_reason  TEXT,
    candidates    TEXT,
    flag          TEXT,
    resolution    TEXT,                      -- not_ours | refund_due | write_off | accept
    resolution_reason TEXT,
    resolved_by   TEXT,
    resolved_at   INTEGER,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS recon_lines_day ON recon_lines (value_date, channel);
CREATE INDEX IF NOT EXISTS recon_lines_ref ON recon_lines (provider, provider_ref);
CREATE INDEX IF NOT EXISTS recon_lines_intent ON recon_lines (intent_id);
CREATE UNIQUE INDEX IF NOT EXISTS recon_lines_one_match ON recon_lines (intent_id)
    WHERE match_status IN ('matched','allocated');
CREATE TABLE IF NOT EXISTS recon_allocations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    line_id     INTEGER REFERENCES recon_lines(id),
    intent_id   TEXT,
    exception_id INTEGER,
    day         TEXT NOT NULL,
    action      TEXT NOT NULL,
    payload     TEXT,
    reason      TEXT NOT NULL,
    status      TEXT NOT NULL,               -- proposed | executed | rejected | withdrawn | failed | awaiting_fineract
    maker       TEXT NOT NULL,
    made_at     INTEGER NOT NULL,
    checker     TEXT,
    checked_at  INTEGER,
    result      TEXT,
    before_state TEXT,
    after_state  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS recon_alloc_open_line ON recon_allocations (line_id)
    WHERE status IN ('proposed','failed','executing') AND line_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS recon_alloc_open_intent ON recon_allocations (intent_id, action)
    WHERE status IN ('proposed','failed','executing') AND line_id IS NULL;
CREATE TABLE IF NOT EXISTS recon_intent_exceptions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    intent_id   TEXT NOT NULL,
    kind        TEXT NOT NULL,               -- missing | fineract_missing | fineract_reversed
    day         TEXT NOT NULL,
    detail      TEXT,
    status      TEXT NOT NULL DEFAULT 'open', -- open | cleared | accepted
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL,
    resolved_by TEXT,
    resolution_reason TEXT,
    UNIQUE (intent_id, kind)
);
CREATE TABLE IF NOT EXISTS recon_mappings (
    name        TEXT PRIMARY KEY,
    mapping     TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recon_days (
    day         TEXT PRIMARY KEY,
    status      TEXT NOT NULL,               -- closed | reopened
    closed_by   TEXT,
    closed_at   INTEGER,
    note        TEXT,
    summary     TEXT,
    reopened_by TEXT,
    reopened_at INTEGER,
    reopen_reason TEXT
);
CREATE TABLE IF NOT EXISTS recon_reports (
    day          TEXT PRIMARY KEY,
    summary      TEXT NOT NULL,
    csv          TEXT NOT NULL,
    pdf          BLOB,
    generated_by TEXT NOT NULL,
    generated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recon_job_runs (
    run_day     TEXT PRIMARY KEY,
    started_at  INTEGER NOT NULL,
    finished_at INTEGER,
    result      TEXT
);
"""


# ---------------------------------------------------------------- settings

def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class ReconSettings:
    tz: str = field(default_factory=lambda: _env("TENANT_TZ", "Africa/Kampala"))
    window_hours: int = field(default_factory=lambda: int(_env("RECON_MATCH_WINDOW_HOURS", "48")))
    missing_after_days: int = field(default_factory=lambda: int(_env("RECON_MISSING_AFTER_DAYS", "2")))
    start_date: str = field(default_factory=lambda: _env("RECON_START_DATE", ""))
    run_at: str = field(default_factory=lambda: _env("RECON_RUN_AT", "06:00"))
    max_import_bytes: int = field(default_factory=lambda: int(_env("RECON_MAX_IMPORT_BYTES", str(5 * 1024 * 1024))))
    fineract_check_limit: int = field(default_factory=lambda: int(_env("RECON_FINERACT_CHECK_LIMIT", "500")))
    report_emails: str = field(default_factory=lambda: _env("RECON_REPORT_EMAILS", ""))
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST", ""))
    smtp_port: int = field(default_factory=lambda: int(_env("SMTP_PORT", "587")))
    smtp_user: str = field(default_factory=lambda: _env("SMTP_USER", ""))
    smtp_password: str = field(default_factory=lambda: _env("SMTP_PASSWORD", ""))
    smtp_from: str = field(default_factory=lambda: _env("SMTP_FROM", ""))
    smtp_starttls: bool = field(default_factory=lambda: _env("SMTP_STARTTLS", "true").lower() != "false")


def cfg() -> ReconSettings:
    return ReconSettings()


def local_today() -> date:
    return datetime.now(ZoneInfo(cfg().tz)).date()


def local_day(ts) -> str | None:
    return datetime.fromtimestamp(int(ts), ZoneInfo(cfg().tz)).strftime("%Y-%m-%d") if ts else None


def check_day(day: str) -> str:
    try:
        return datetime.strptime(day or "", "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise ApiError(422, "bad_date", "Dates must be YYYY-MM-DD.")


def period(day_from: str | None, day_to: str | None) -> tuple[str, str]:
    t = local_today().isoformat()
    f, to = check_day(day_from or t), check_day(day_to or day_from or t)
    if f > to:
        raise ApiError(422, "bad_period", "The start date is after the end date.")
    return f, to


# ---------------------------------------------------------------- staff

@dataclass
class Staff:
    username: str
    perms: set
    ip: str

    @property
    def actor(self) -> str:
        return f"staff:{self.username}"

    def has(self, *codes) -> bool:
        return "ALL_FUNCTIONS" in self.perms or bool(self.perms.intersection(codes))

    @property
    def superuser(self) -> bool:
        return "ALL_FUNCTIONS" in self.perms


def staff_need(*codes: str, message: str = "Your role cannot do this in reconciliation."):
    async def dep(request: Request, x_staff_authorization: str = Header(default="")) -> Staff:
        username, perms = await staff_identity(x_staff_authorization)
        s = Staff(username, set(perms), client_ip(request))
        if not s.has(*codes):
            raise ApiError(403, "staff_forbidden", message)
        return s
    return dep


def audit(staff: Staff | None, action: str, detail: dict, client_id=None):
    store().audit(staff.actor if staff else "system:recon", action, client_id, detail, staff.ip if staff else None)


# ---------------------------------------------------------------- period lock

def day_closed(c, day: str | None) -> bool:
    if not day:
        return False
    row = c.execute("SELECT status FROM recon_days WHERE day=?", (day,)).fetchone()
    return bool(row and row["status"] == "closed")


def guard_closed(c, day: str | None, staff: Staff, what: str):
    """Changes to a closed day need ALL_FUNCTIONS and are audited as overrides."""
    if day_closed(c, day):
        if not staff.superuser:
            raise ApiError(423, "day_closed", f"{day} is closed. Only an administrator (ALL_FUNCTIONS) can change it.")
        audit(staff, "recon_closed_day_override", {"day": day, "what": what})


# ---------------------------------------------------------------- payments contract (lazy)

def _payments():
    try:
        return importlib.import_module("app.routers.payments")
    except ImportError:
        raise ApiError(503, "payments_unavailable", "The payments module is not installed on this gateway.")


async def _call(fn, *args):
    res = fn(*args)
    if inspect.isawaitable(res):
        res = await res
    return res


async def post_intent(intent_id: str):
    return await _call(_payments().post_intent, intent_id)


async def mark_bank_confirmed(intent_id: str, line_ref: str, staff: str):
    return await _call(_payments().mark_bank_confirmed, intent_id, line_ref, staff)


_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _ulid() -> str:
    n = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(_CROCKFORD[(n >> (5 * i)) & 31] for i in range(25, -1, -1))


def create_manual_intent(line, *, client_id: int, purpose: str, target_type: str, target_id: int,
                         proposal_id: int) -> str:
    """Contract helper: record a staff-allocated statement line as a payment intent (status
    succeeded, channel/provider from the line) so Payments can post it with post_intent().
    Idempotent per proposal. provider_ref is 'recon-<line>-<proposal>' so the UNIQUE constraint
    still allows at most one intent per approved allocation."""
    key = f"recon-{proposal_id}"
    st = store()
    with st.conn() as c:
        row = c.execute("SELECT id FROM payments_intents WHERE idempotency_key=? AND client_id=?",
                        (key, client_id)).fetchone()
        if row:
            return row["id"]
        t = now()
        for _ in range(10):
            intent_id = "pi_" + _ulid()
            reference = "ZCS-" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
            try:
                c.execute(
                    """INSERT INTO payments_intents (id, client_id, purpose, target_type, target_id, amount, currency,
                       channel, payer_ref, provider, provider_ref, reference, status, idempotency_key, expires_at,
                       created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'succeeded', ?, ?, ?, ?)""",
                    (intent_id, client_id, purpose, target_type, target_id, int(line["amount"]), line["currency"],
                     line["channel"], line["payer_masked"], line["provider"], f"recon-{line['id']}-{proposal_id}",
                     reference, key, t, t, t))
                return intent_id
            except sqlite3.IntegrityError as exc:
                if "reference" in str(exc) or "payments_intents.id" in str(exc):
                    continue
                raise
    raise ApiError(500, "intent_failed", "Could not create a payment reference. Try again.")


def intent_view(it) -> dict | None:
    if it is None:
        return None
    return {"id": it["id"], "reference": it["reference"], "clientId": it["client_id"], "purpose": it["purpose"],
            "targetType": it["target_type"], "targetId": it["target_id"], "amount": it["amount"],
            "currency": it["currency"], "channel": it["channel"], "provider": it["provider"],
            "providerRef": it["provider_ref"], "status": it["status"], "fineractTxnId": it["fineract_txn_id"],
            "payer": mask_payer(it["payer_ref"]) if it["payer_ref"] and "•" not in str(it["payer_ref"]) else it["payer_ref"],
            "createdAt": it["created_at"], "postedAt": it["posted_at"]}


def get_intent(c, intent_id):
    if not intent_id or not matcher.has_intents(c):
        return None
    return c.execute("SELECT * FROM payments_intents WHERE id=?", (intent_id,)).fetchone()


def intent_day(it) -> str | None:
    return local_day(it["posted_at"] or it["created_at"]) if it else None


# ---------------------------------------------------------------- line views

def line_view(r, detail: bool = False) -> dict:
    v = {"id": r["id"], "statementId": r["statement_id"], "provider": r["provider"], "channel": r["channel"],
         "providerRef": r["provider_ref"], "direction": r["direction"], "amount": r["amount"],
         "currency": r["currency"], "valueDate": r["value_date"], "valueTs": r["value_ts"],
         "payer": r["payer_masked"], "narration": r["narration"], "txnStatus": r["txn_status"],
         "matchStatus": r["match_status"], "bucket": report.bucket_of(r["match_status"], r["resolution"]),
         "intentId": r["intent_id"], "matchReason": r["match_reason"], "flag": r["flag"],
         "resolution": r["resolution"], "resolutionReason": r["resolution_reason"], "resolvedBy": r["resolved_by"],
         "resolvedAt": r["resolved_at"]}
    if detail:
        v["candidates"] = json.loads(r["candidates"]) if r["candidates"] else []
    return v


def proposal_view(p) -> dict:
    return {"id": p["id"], "lineId": p["line_id"], "intentId": p["intent_id"], "exceptionId": p["exception_id"],
            "day": p["day"], "action": p["action"], "payload": json.loads(p["payload"]) if p["payload"] else {},
            "reason": p["reason"], "status": p["status"], "maker": p["maker"], "madeAt": p["made_at"],
            "checker": p["checker"], "checkedAt": p["checked_at"],
            "result": json.loads(p["result"]) if p["result"] else None}


# ---------------------------------------------------------------- import

def insert_statement(lines: list, *, source: str, provider: str, channel: str, profile: str | None,
                     filename: str | None, file_hash: str, uploaded_by: str, allow_closed: bool) -> dict:
    """Store a statement and its lines. Duplicate files raise 409; duplicate lines (same raw_hash,
    e.g. overlapping statements) are skipped; lines on closed days are skipped unless allowed."""
    st = store()
    t = now()
    dates = sorted(ln.value_date for ln in lines)
    with st.conn() as c:
        prior = c.execute("SELECT id, created_at, uploaded_by FROM recon_statements WHERE file_hash=?",
                          (file_hash,)).fetchone()
        if prior:
            raise ApiError(409, "duplicate_import",
                           f"This file was already imported (statement #{prior['id']}).")
        c.execute("BEGIN IMMEDIATE")
        try:
            cur = c.execute(
                """INSERT INTO recon_statements (source, provider, channel, profile, filename, file_hash, period_from,
                   period_to, line_count, uploaded_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (source, provider, channel, profile, (filename or "")[:120], file_hash, dates[0] if dates else None,
                 dates[-1] if dates else None, len(lines), uploaded_by, t))
            sid = cur.lastrowid
            new = dup = skipped = 0
            closed_days = set()
            for ln in lines:
                if day_closed(c, ln.value_date) and not allow_closed:
                    skipped += 1
                    closed_days.add(ln.value_date)
                    continue
                res = c.execute(
                    """INSERT OR IGNORE INTO recon_lines (statement_id, provider, channel, provider_ref, direction, amount,
                       currency, value_date, value_ts, payer_masked, payer_hash, narration, txn_status, raw_hash,
                       match_status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'unmatched', ?, ?)""",
                    (sid, ln.provider, ln.channel, ln.provider_ref, ln.direction, ln.amount, ln.currency,
                     ln.value_date, ln.value_ts, ln.payer_masked, ln.payer_hash, ln.narration, ln.txn_status,
                     ln.raw_hash, t, t))
                if res.rowcount:
                    new += 1
                    if day_closed(c, ln.value_date):
                        closed_days.add(ln.value_date)
                else:
                    dup += 1
            c.execute("UPDATE recon_statements SET new_lines=?, dup_lines=?, skipped=? WHERE id=?",
                      (new, dup, skipped, sid))
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return {"statementId": sid, "lines": len(lines), "newLines": new, "duplicateLines": dup,
            "skippedClosedDay": skipped, "closedDays": sorted(closed_days),
            "periodFrom": dates[0] if dates else None, "periodTo": dates[-1] if dates else None}


def resolve_mapping(profile: str | None, mapping: dict | None) -> tuple[str | None, dict | None]:
    if mapping:
        return profile or "custom", parsers.validate_mapping(mapping)
    if not profile:
        return None, None
    if profile in parsers.DEFAULT_PROFILES:
        return profile, parsers.DEFAULT_PROFILES[profile]
    with store().conn() as c:
        row = c.execute("SELECT mapping FROM recon_mappings WHERE name=?", (profile,)).fetchone()
    if not row:
        raise ApiError(404, "unknown_profile", "That mapping profile does not exist.")
    return profile, json.loads(row["mapping"])


# ---------------------------------------------------------------- matching

async def run_matcher(actor: str = "system:recon", line_ids: list[int] | None = None) -> dict:
    """Match every open line (unmatched, not resolved, no open proposal). Safe to run repeatedly."""
    st, s = store(), cfg()
    stats: dict[str, int] = {}
    with st.conn() as c:
        q = """SELECT * FROM recon_lines WHERE match_status='unmatched' AND resolution IS NULL
               AND id NOT IN (SELECT line_id FROM recon_allocations WHERE line_id IS NOT NULL
                              AND status IN ('proposed','failed','executing'))"""
        params: list = []
        if line_ids:
            q += f" AND id IN ({','.join('?' * len(line_ids))})"
            params = list(line_ids)
        rows = c.execute(q + " ORDER BY id", params).fetchall()
    for line in rows:
        with st.conn() as c:
            d = matcher.decide(c, line, s.window_hours, s.tz)
            if d.get("action") == "bank_confirm":
                # Claim the line first, so the bank confirmation is requested exactly once.
                try:
                    claimed = c.execute(
                        """UPDATE recon_lines SET match_status='matched', intent_id=?, match_reason=?, updated_at=?
                           WHERE id=? AND match_status='unmatched' AND resolution IS NULL""",
                        (d["intent_id"], d["reason"] + " (confirming)", now(), line["id"])).rowcount
                except sqlite3.IntegrityError:
                    claimed = 0
                    d = {"status": "duplicate", "intent_id": d["intent_id"], "candidates": d.get("candidates"),
                         "reason": "intent already reconciled by another line (possible double payment)"}
                if claimed:
                    await _bank_confirm(line, d, actor)
                    stats["matched"] = stats.get("matched", 0) + 1
                    continue
            try:
                c.execute(
                    """UPDATE recon_lines SET match_status=?, intent_id=?, match_reason=?, candidates=?, flag=?,
                       updated_at=? WHERE id=? AND match_status='unmatched' AND resolution IS NULL""",
                    (d["status"], d["intent_id"], d["reason"], matcher.dumps(d.get("candidates") or []),
                     d.get("flag"), now(), line["id"]))
            except sqlite3.IntegrityError:
                c.execute(
                    """UPDATE recon_lines SET match_status='duplicate', intent_id=?, match_reason=?, updated_at=?
                       WHERE id=?""",
                    (d["intent_id"], "intent already reconciled by another line (possible double payment)", now(),
                     line["id"]))
                d["status"] = "duplicate"
        stats[d["status"]] = stats.get(d["status"], 0) + 1
    detect_missing()
    return {"processed": len(rows), **stats}


async def _bank_confirm(line, d: dict, actor: str):
    line_ref = line["provider_ref"] or f"recon-line-{line['id']}"
    try:
        await mark_bank_confirmed(d["intent_id"], line_ref, actor)
    except Exception as exc:  # the line stays visible as an exception; never lose it
        log.warning("recon: bank confirmation failed for line %s: %s", line["id"], exc.__class__.__name__)
        with store().conn() as c:
            c.execute("UPDATE recon_lines SET match_status='disputed', match_reason=?, updated_at=? WHERE id=?",
                      (d["reason"] + f"; bank confirmation failed ({exc.__class__.__name__}): retry", now(), line["id"]))
        return
    with store().conn() as c:
        it = get_intent(c, d["intent_id"])
        status = it["status"] if it else "?"
        reason = d["reason"] + f"; bank confirmation sent, intent now {status}"
        c.execute("UPDATE recon_lines SET match_reason=?, updated_at=? WHERE id=?", (reason, now(), line["id"]))
    store().audit(actor, "recon_bank_confirmed", it["client_id"] if it else None,
                  {"line": line["id"], "intent": d["intent_id"], "intentStatus": status})


def detect_missing() -> dict:
    """Posted intents with no statement line after N days → 'missing'. Clears ones now matched."""
    s, st = cfg(), store()
    t = now()
    cutoff = t - s.missing_after_days * 86400
    since = 0
    if s.start_date:
        since = matcher.day_bounds(check_day(s.start_date), s.tz)[0]
    with st.conn() as c:
        if not matcher.has_intents(c):
            return {"missing": 0}
        rows = c.execute(
            """SELECT id, posted_at, created_at, amount FROM payments_intents WHERE status='posted'
               AND COALESCE(posted_at, created_at) <= ? AND COALESCE(posted_at, created_at) >= ?
               AND id NOT IN (SELECT intent_id FROM recon_lines WHERE intent_id IS NOT NULL)""",
            (cutoff, since)).fetchall()
        added = 0
        for it in rows:
            res = c.execute(
                """INSERT OR IGNORE INTO recon_intent_exceptions (intent_id, kind, day, detail, status, created_at, updated_at)
                   VALUES (?, 'missing', ?, ?, 'open', ?, ?)""",
                (it["id"], intent_day(it), f"posted {s.missing_after_days}+ days ago, no statement line", t, t))
            added += res.rowcount
        c.execute(
            """UPDATE recon_intent_exceptions SET status='cleared', updated_at=? WHERE kind='missing' AND status='open'
               AND intent_id IN (SELECT intent_id FROM recon_lines WHERE intent_id IS NOT NULL)""", (t,))
    return {"missing": added}


async def fineract_check(day_from: str, day_to: str) -> dict:
    """Cross-check posted intents against Fineract: the transaction exists and is not reversed."""
    s, st = cfg(), store()
    start = matcher.day_bounds(day_from, s.tz)[0]
    end = matcher.day_bounds(day_to, s.tz)[1]
    with st.conn() as c:
        if not matcher.has_intents(c):
            return {"checked": 0, "exceptions": 0}
        rows = c.execute(
            """SELECT * FROM payments_intents WHERE status='posted' AND fineract_txn_id IS NOT NULL
               AND COALESCE(posted_at, created_at) >= ? AND COALESCE(posted_at, created_at) < ?
               ORDER BY posted_at LIMIT ?""", (start, end, s.fineract_check_limit)).fetchall()
    checked = flagged = 0
    for it in rows:
        kind, detail = None, ""
        txn = int(it["fineract_txn_id"])
        try:
            if it["target_type"] == "savings":
                data = await core().get(f"/savingsaccounts/{int(it['target_id'])}/transactions/{txn}")
                if (data or {}).get("reversed"):
                    kind, detail = "fineract_reversed", f"savings txn {txn} is reversed in Fineract"
            elif it["target_type"] == "charge":
                data = await core().get(f"/clients/{int(it['client_id'])}/transactions/{txn}")
                if (data or {}).get("reversed"):
                    kind, detail = "fineract_reversed", f"client txn {txn} is reversed in Fineract"
            elif it["target_type"] == "share":
                data = await core().get(f"/accounts/share/{int(it['target_id'])}")
                found = [p for p in (data or {}).get("purchasedShares") or [] if p.get("id") == txn]
                if not found:
                    kind, detail = "fineract_missing", f"share purchase {txn} not found on share account"
                elif "reject" in str((found[0].get("status") or {}).get("code", "")).lower():
                    kind, detail = "fineract_reversed", f"share purchase {txn} is rejected in Fineract"
        except FineractError as exc:
            if exc.status == 422:
                kind, detail = "fineract_missing", f"{it['target_type']} txn {txn} not found in Fineract"
            else:
                return {"checked": checked, "exceptions": flagged, "error": "Fineract unavailable"}
        checked += 1
        t = now()
        with st.conn() as c:
            if kind:
                flagged += c.execute(
                    """INSERT OR IGNORE INTO recon_intent_exceptions (intent_id, kind, day, detail, status, created_at,
                       updated_at) VALUES (?,?,?,?, 'open', ?, ?)""",
                    (it["id"], kind, intent_day(it), detail, t, t)).rowcount
            else:
                c.execute("""UPDATE recon_intent_exceptions SET status='cleared', updated_at=?
                             WHERE intent_id=? AND kind IN ('fineract_missing','fineract_reversed') AND status='open'""",
                          (t, it["id"]))
    return {"checked": checked, "exceptions": flagged}


# ---------------------------------------------------------------- provider API pulls

def adapters() -> list[tuple[str, str, object]]:
    """[(provider, channel, adapter)] for adapters exposing list_transactions(from, to)."""
    try:
        mod = importlib.import_module("app.payments")
    except ImportError:
        return []
    found = {}
    if callable(getattr(mod, "adapters", None)):
        found = dict(mod.adapters() or {})
    elif isinstance(getattr(mod, "ADAPTERS", None), dict):
        found = dict(mod.ADAPTERS)
    elif callable(getattr(mod, "get_adapter", None)):
        for name in ("mtn", "airtel", "card", "bank"):
            try:
                a = mod.get_adapter(name)
            except Exception:
                a = None
            if a is not None:
                found[name] = a
    out = []
    for name, a in found.items():
        if not callable(getattr(a, "list_transactions", None)):
            continue
        channel = getattr(a, "channel", None) or (name if name in CHANNELS else ("card" if name in ("flutterwave", "card") else "bank"))
        if channel not in CHANNELS:
            continue
        provider = re.sub(r"[^a-z0-9_]", "", str(getattr(a, "name", None) or name).lower())[:32] or channel
        out.append((provider, channel, a))
    return out


async def pull(day_from: str, day_to: str, actor: str) -> list[dict]:
    results = []
    for provider, channel, a in adapters():
        try:
            rows = await _call(a.list_transactions, day_from, day_to)
        except Exception as exc:
            log.warning("recon: pull from %s failed: %s", provider, exc.__class__.__name__)
            results.append({"provider": provider, "error": "pull failed"})
            continue
        lines, errors = parsers.from_api_rows(rows, provider, channel, cfg().tz)
        digest = _sha256(json.dumps(sorted(ln.raw_hash for ln in lines)).encode()).hexdigest()
        file_hash = f"api:{provider}:{day_from}:{day_to}:{digest}"
        try:
            res = insert_statement(lines, source="api", provider=provider, channel=channel, profile=None,
                                   filename=f"{provider} API {day_from}..{day_to}", file_hash=file_hash,
                                   uploaded_by=actor, allow_closed=False)
        except ApiError as exc:
            if exc.code != "duplicate_import":
                raise
            res = {"lines": len(lines), "newLines": 0, "unchanged": True}
        results.append({"provider": provider, "errors": len(errors), **res})
    return results


# ---------------------------------------------------------------- reports

def build_report(day_from: str, day_to: str) -> tuple[dict, list, list]:
    with store().conn() as c:
        has = matcher.has_intents(c)
        summary = report.summarize(c, day_from, day_to, has)
        rows = report.report_rows(c, day_from, day_to, has)
        exc = report.exception_rows(c, day_from, day_to, has)
    return summary, rows, exc


def render_report(day_from: str, day_to: str, with_pdf: bool = True) -> tuple[dict, str, bytes | None]:
    summary, rows, exc = build_report(day_from, day_to)
    csv_text = report.to_csv(summary, rows, exc)
    pdf = None
    if with_pdf:
        stamp = datetime.now(ZoneInfo(cfg().tz)).strftime("Generated %Y-%m-%d %H:%M (%Z).")
        pdf = report.to_pdf(summary, rows, exc, generated=stamp)
    return summary, csv_text, pdf


def store_report(day: str, by: str) -> dict:
    summary, csv_text, pdf = render_report(day, day)
    with store().conn() as c:
        if day_closed(c, day) and c.execute("SELECT 1 FROM recon_reports WHERE day=?", (day,)).fetchone():
            return summary  # a closed day keeps the snapshot taken when it was closed
        c.execute("""INSERT INTO recon_reports (day, summary, csv, pdf, generated_by, generated_at) VALUES (?,?,?,?,?,?)
                     ON CONFLICT(day) DO UPDATE SET summary=excluded.summary, csv=excluded.csv, pdf=excluded.pdf,
                     generated_by=excluded.generated_by, generated_at=excluded.generated_at""",
                  (day, json.dumps(summary), csv_text, pdf, by, now()))
    return summary


def send_report_email(day: str, summary: dict) -> bool:
    s = cfg()
    to = [a.strip() for a in s.report_emails.split(",") if a.strip()]
    if not (to and s.smtp_host and s.smtp_from):
        return False
    with store().conn() as c:
        row = c.execute("SELECT csv, pdf FROM recon_reports WHERE day=?", (day,)).fetchone()
    msg = EmailMessage()
    msg["Subject"] = f"Reconciliation {day}: {summary['openExceptions']} open exception(s)"
    msg["From"] = s.smtp_from
    msg["To"] = ", ".join(to)
    b = summary["buckets"]
    msg.set_content("\n".join([
        f"Daily reconciliation for {day}.",
        f"Reconciled: {b['reconciled']['count']} lines, UGX {b['reconciled']['credit']:,}",
        f"Unreconciled: {b['unreconciled']['count']} lines, UGX {b['unreconciled']['credit']:,}",
        f"Disputed: {b['disputed']['count']} lines, UGX {b['disputed']['credit']:,}",
        f"Missing statement lines: {summary['missing']['count']}",
        f"Fineract cross-check exceptions: {summary['fineract']['count']}",
        "Open Desk > Reconciliation to work the exceptions."]))
    if row:
        msg.add_attachment(row["csv"].encode(), maintype="text", subtype="csv", filename=f"recon-{day}.csv")
        if row["pdf"]:
            msg.add_attachment(bytes(row["pdf"]), maintype="application", subtype="pdf", filename=f"recon-{day}.pdf")
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=30) as smtp:
        if s.smtp_starttls:
            smtp.starttls()
        if s.smtp_user:
            smtp.login(s.smtp_user, s.smtp_password)
        smtp.send_message(msg)
    return True


async def run_daily(day: str, actor: str = "system:recon") -> dict:
    """Pull (day and the day before), match, find missing, cross-check Fineract, store the report."""
    prev = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=1)).isoformat()
    result = {"day": day, "pulled": await pull(prev, day, actor)}
    result["matched"] = await run_matcher(actor)
    s = cfg()
    lookback = (datetime.strptime(day, "%Y-%m-%d").date() - timedelta(days=max(1, s.missing_after_days) + 1)).isoformat()
    result["fineract"] = await fineract_check(lookback, day)
    summary = store_report(day, actor)
    result["openExceptions"] = summary["openExceptions"]
    try:
        result["emailed"] = await asyncio.to_thread(send_report_email, day, summary)
    except Exception as exc:
        log.warning("recon: report e-mail failed: %s", exc.__class__.__name__)
        result["emailed"] = False
    store().audit(actor, "recon_daily_run", None, {"day": day, "openExceptions": summary["openExceptions"]})
    return result


async def daily_job():
    s = cfg()
    local = datetime.now(ZoneInfo(s.tz))
    hh, mm = (int(x) for x in s.run_at.split(":"))
    if (local.hour, local.minute) < (hh, mm):
        return
    run_day = local.date().isoformat()
    with store().conn() as c:
        if c.execute("INSERT OR IGNORE INTO recon_job_runs (run_day, started_at) VALUES (?,?)",
                     (run_day, now())).rowcount == 0:
            return
    result = await run_daily((local.date() - timedelta(days=1)).isoformat())
    with store().conn() as c:
        c.execute("UPDATE recon_job_runs SET finished_at=?, result=? WHERE run_day=?",
                  (now(), json.dumps(result, default=str), run_day))


JOBS = [Job("recon_daily", 300, daily_job)]


# ---------------------------------------------------------------- routes

router = APIRouter()


@router.get("/v1/admin/recon/summary")
async def summary(from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                  staff: Staff = Depends(staff_need(*VIEW))):
    f, t = period(from_, to)
    s, _, _ = build_report(f, t)
    with store().conn() as c:
        s["closedDays"] = [r["day"] for r in c.execute(
            "SELECT day FROM recon_days WHERE status='closed' AND day BETWEEN ? AND ? ORDER BY day", (f, t))]
    return s


@router.get("/v1/admin/recon/lines")
async def list_lines(from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                     status: str | None = None, bucket: str | None = None, channel: str | None = None,
                     q: str | None = Query(default=None, max_length=80), limit: int = Query(default=50, ge=1, le=500),
                     offset: int = Query(default=0, ge=0), staff: Staff = Depends(staff_need(*VIEW))):
    f, t = period(from_, to)
    where, params = ["l.value_date BETWEEN ? AND ?"], [f, t]
    if status:
        where.append("l.match_status=?")
        params.append(status)
    if bucket:
        if bucket not in report.BUCKETS:
            raise ApiError(422, "bad_bucket", "Unknown status group.")
        where.append(f"({report.BUCKET_SQL})=?")
        params.append(bucket)
    if channel:
        where.append("l.channel=?")
        params.append(channel)
    if q:
        where.append("(l.provider_ref LIKE ? OR l.narration LIKE ? OR l.intent_id LIKE ? OR CAST(l.amount AS TEXT)=?)")
        like = f"%{q.strip()}%"
        params += [like, like, like, re.sub(r"\D", "", q)]
    sql = " AND ".join(where)
    with store().conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM recon_lines l WHERE {sql}", params).fetchone()[0]
        rows = c.execute(f"SELECT l.* FROM recon_lines l WHERE {sql} ORDER BY l.value_date DESC, l.id DESC LIMIT ? OFFSET ?",
                         params + [limit, offset]).fetchall()
    return {"total": total, "items": [line_view(r) for r in rows]}


@router.get("/v1/admin/recon/lines/{line_id}")
async def line_detail(line_id: int, staff: Staff = Depends(staff_need(*VIEW))):
    with store().conn() as c:
        r = c.execute("SELECT * FROM recon_lines WHERE id=?", (line_id,)).fetchone()
        if not r:
            raise ApiError(404, "not_found", "Line not found.")
        v = line_view(r, detail=True)
        it = get_intent(c, r["intent_id"])
        v["intent"] = intent_view(it)
        for cand in v["candidates"]:
            cand["intent"] = intent_view(get_intent(c, cand["intentId"]))
        v["proposals"] = [proposal_view(p) for p in c.execute(
            "SELECT * FROM recon_allocations WHERE line_id=? ORDER BY id DESC", (line_id,))]
        st = c.execute("SELECT id, source, provider, filename, uploaded_by, created_at FROM recon_statements WHERE id=?",
                       (r["statement_id"],)).fetchone()
        v["statement"] = dict(st) if st else None
        v["dayClosed"] = day_closed(c, r["value_date"])
    audit(staff, "recon_line_viewed", {"line": line_id}, it["client_id"] if it else None)
    return v


@router.get("/v1/admin/recon/exceptions")
async def intent_exceptions(from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                            status: str = "open", staff: Staff = Depends(staff_need(*VIEW))):
    f, t = period(from_, to)
    with store().conn() as c:
        rows = c.execute("SELECT * FROM recon_intent_exceptions WHERE day BETWEEN ? AND ? AND status=? ORDER BY day, id",
                         (f, t, status)).fetchall()
        items = []
        for e in rows:
            items.append({"id": e["id"], "intentId": e["intent_id"], "kind": e["kind"], "day": e["day"],
                          "detail": e["detail"], "status": e["status"], "resolvedBy": e["resolved_by"],
                          "resolutionReason": e["resolution_reason"],
                          "intent": intent_view(get_intent(c, e["intent_id"]))})
    return {"items": items}


# ----- imports

class ImportBody(BaseModel):
    format: str = Field(pattern="^(csv|mt940|camt053)$")
    content: str
    filename: str = Field(default="", max_length=200)
    profile: str | None = Field(default=None, max_length=60)
    mapping: dict | None = None
    provider: str | None = Field(default=None, max_length=32)
    channel: str | None = Field(default=None, max_length=10)


def _parse_body(body: ImportBody):
    s = cfg()
    if len(body.content.encode()) > s.max_import_bytes:
        raise ApiError(413, "too_large", f"Statements are limited to {s.max_import_bytes // (1024 * 1024)} MB.")
    profile, mapping = (None, None)
    if body.format == "csv":
        profile, mapping = resolve_mapping(body.profile, body.mapping)
        if not mapping:
            raise ApiError(422, "no_mapping", "Choose a column mapping profile for a CSV file.")
        provider, channel = mapping["provider"], mapping["channel"]
    else:
        channel = body.channel or "bank"
        if channel not in CHANNELS:
            raise ApiError(422, "bad_channel", "Unknown channel.")
        provider = re.sub(r"[^a-z0-9_]", "", (body.provider or "bank").lower())[:32] or "bank"
    try:
        lines, errors = parsers.parse_statement(body.format, body.content, mapping, provider, channel, s.tz)
    except ParseError as exc:
        raise ApiError(422, "bad_statement", str(exc))
    return profile, provider, channel, lines, errors


def _preview_line(ln) -> dict:
    return {"providerRef": ln.provider_ref, "direction": ln.direction, "amount": ln.amount, "currency": ln.currency,
            "valueDate": ln.value_date, "payer": ln.payer_masked, "narration": ln.narration, "txnStatus": ln.txn_status}


@router.get("/v1/admin/recon/profiles")
async def profiles(staff: Staff = Depends(staff_need(*VIEW))):
    out = [{"name": k, "builtIn": True, **v} for k, v in parsers.DEFAULT_PROFILES.items()]
    with store().conn() as c:
        for r in c.execute("SELECT * FROM recon_mappings ORDER BY name"):
            out.append({"name": r["name"], "builtIn": False, "createdBy": r["created_by"], **json.loads(r["mapping"])})
    return {"items": out}


class MappingBody(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9_]{3,40}$")
    mapping: dict


@router.post("/v1/admin/recon/profiles")
async def save_profile(body: MappingBody, staff: Staff = Depends(staff_need(*MAKER))):
    if body.name in parsers.DEFAULT_PROFILES:
        raise ApiError(422, "reserved", "That name is a built-in profile. Choose another name.")
    try:
        mapping = parsers.validate_mapping(body.mapping)
    except ParseError as exc:
        raise ApiError(422, "bad_mapping", str(exc))
    with store().conn() as c:
        before = c.execute("SELECT mapping FROM recon_mappings WHERE name=?", (body.name,)).fetchone()
        c.execute("""INSERT INTO recon_mappings (name, mapping, created_by, created_at) VALUES (?,?,?,?)
                     ON CONFLICT(name) DO UPDATE SET mapping=excluded.mapping, created_by=excluded.created_by,
                     created_at=excluded.created_at""", (body.name, json.dumps(mapping), staff.username, now()))
    audit(staff, "recon_mapping_saved", {"name": body.name, "before": json.loads(before["mapping"]) if before else None,
                                         "after": mapping})
    return {"name": body.name, **mapping}


@router.post("/v1/admin/recon/imports/preview")
async def import_preview(body: ImportBody, staff: Staff = Depends(staff_need(*MAKER))):
    profile, provider, channel, lines, errors = _parse_body(body)
    hashes = [ln.raw_hash for ln in lines]
    known = 0
    with store().conn() as c:
        for i in range(0, len(hashes), 500):
            chunk = hashes[i:i + 500]
            known += c.execute(f"SELECT COUNT(*) FROM recon_lines WHERE raw_hash IN ({','.join('?' * len(chunk))})",
                               chunk).fetchone()[0]
        already = c.execute("SELECT id FROM recon_statements WHERE file_hash=?",
                            (_sha256(body.content.encode()).hexdigest(),)).fetchone()
    dates = sorted(ln.value_date for ln in lines)
    return {"provider": provider, "channel": channel, "profile": profile, "count": len(lines),
            "credits": sum(ln.amount for ln in lines if ln.direction == "credit" and ln.txn_status == "success"),
            "debits": sum(ln.amount for ln in lines if ln.direction == "debit" and ln.txn_status == "success"),
            "notSuccessful": sum(1 for ln in lines if ln.txn_status != "success"),
            "periodFrom": dates[0] if dates else None, "periodTo": dates[-1] if dates else None,
            "alreadyImportedLines": known, "alreadyImportedFile": already["id"] if already else None,
            "lines": [_preview_line(ln) for ln in lines[:50]], "errors": errors[:50], "errorCount": len(errors)}


@router.post("/v1/admin/recon/imports")
async def import_statement(body: ImportBody, staff: Staff = Depends(staff_need(*MAKER))):
    profile, provider, channel, lines, errors = _parse_body(body)
    if not lines:
        raise ApiError(422, "empty_statement", "No usable lines in this file." + (f" {len(errors)} row error(s)." if errors else ""))
    res = insert_statement(lines, source=body.format, provider=provider, channel=channel, profile=profile,
                           filename=body.filename, file_hash=_sha256(body.content.encode()).hexdigest(),
                           uploaded_by=staff.username, allow_closed=staff.superuser)
    audit(staff, "recon_statement_imported", {"statement": res["statementId"], "format": body.format,
                                              "provider": provider, "lines": res["lines"], "new": res["newLines"],
                                              "duplicates": res["duplicateLines"], "skipped": res["skippedClosedDay"]})
    if res["closedDays"] and staff.superuser:
        audit(staff, "recon_closed_day_override", {"what": "import", "days": res["closedDays"],
                                                   "statement": res["statementId"]})
    res["errors"] = errors[:50]
    res["errorCount"] = len(errors)
    res["matching"] = await run_matcher(staff.actor)
    return res


@router.get("/v1/admin/recon/imports")
async def list_imports(limit: int = Query(default=50, ge=1, le=200), staff: Staff = Depends(staff_need(*VIEW))):
    with store().conn() as c:
        rows = c.execute("""SELECT id, source, provider, channel, profile, filename, period_from, period_to, line_count,
                            new_lines, dup_lines, skipped, uploaded_by, created_at FROM recon_statements
                            ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    return {"items": [dict(r) for r in rows]}


# ----- matching, pulls, cross-checks

class PeriodBody(BaseModel):
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None


@router.post("/v1/admin/recon/match")
async def match_now(staff: Staff = Depends(staff_need(*MAKER))):
    res = await run_matcher(staff.actor)
    audit(staff, "recon_match_run", res)
    return res


@router.post("/v1/admin/recon/pull")
async def pull_now(body: PeriodBody, staff: Staff = Depends(staff_need(*MAKER))):
    f, t = period(body.from_, body.to)
    if not adapters():
        raise ApiError(503, "no_adapters", "No payment provider adapters with statement access are configured.")
    res = {"pulled": await pull(f, t, staff.username), "matching": await run_matcher(staff.actor)}
    audit(staff, "recon_pull", {"from": f, "to": t, "providers": [p.get("provider") for p in res["pulled"]]})
    return res


@router.post("/v1/admin/recon/fineract-check")
async def fineract_check_now(body: PeriodBody, staff: Staff = Depends(staff_need(*MAKER))):
    f, t = period(body.from_, body.to)
    res = await fineract_check(f, t)
    audit(staff, "recon_fineract_check", {"from": f, "to": t, **res})
    return res


# ----- proposals (maker-checker)

class ProposalBody(BaseModel):
    action: str = Field(max_length=20)
    reason: str = Field(min_length=5, max_length=500)
    lineId: int | None = None
    intentId: str | None = Field(default=None, max_length=40)
    exceptionId: int | None = None
    clientId: int | None = None
    purpose: str | None = Field(default=None, max_length=40)
    targetId: int | None = None
    linkIntentId: str | None = Field(default=None, max_length=40)


async def _check_target(client_id: int, purpose: str, target_id: int) -> str:
    target_type = PURPOSE_TARGET.get(purpose)
    if not target_type:
        raise ApiError(422, "bad_purpose", f"Purpose must be one of {', '.join(PURPOSE_TARGET)}.")
    try:
        if target_type == "savings":
            acc = await core().get(f"/savingsaccounts/{int(target_id)}")
            owner = acc.get("clientId")
        elif target_type == "share":
            acc = await core().get(f"/accounts/share/{int(target_id)}")
            owner = acc.get("clientId")
        else:
            await core().get(f"/clients/{int(client_id)}/charges/{int(target_id)}")
            owner = client_id
    except FineractError as exc:
        if exc.status == 422:
            raise ApiError(422, "bad_target", "That account or charge was not found in Fineract.")
        raise
    if owner != client_id:
        raise ApiError(422, "bad_target", "That account does not belong to the chosen member.")
    return target_type


@router.post("/v1/admin/recon/proposals")
async def propose(body: ProposalBody, staff: Staff = Depends(staff_need(*MAKER))):
    t = now()
    payload: dict = {}
    if body.lineId is not None:
        if body.action not in LINE_ACTIONS:
            raise ApiError(422, "bad_action", f"Action must be one of {', '.join(LINE_ACTIONS)}.")
        with store().conn() as c:
            line = c.execute("SELECT * FROM recon_lines WHERE id=?", (body.lineId,)).fetchone()
            if not line:
                raise ApiError(404, "not_found", "Line not found.")
            if line["resolution"] or line["match_status"] in ("matched", "allocated"):
                raise ApiError(409, "already_reconciled", "This line is already reconciled or resolved.")
            guard_closed(c, line["value_date"], staff, f"propose {body.action} on line {line['id']}")
            current = get_intent(c, line["intent_id"])
        day = line["value_date"]
        if body.action == "allocate":
            if line["direction"] != "credit" or line["txn_status"] != "success":
                raise ApiError(422, "not_allocatable", "Only successful incoming lines can be allocated to a member.")
            if current is not None and current["status"] not in ("failed", "expired", "reversed"):
                raise ApiError(422, "has_intent", f"This line is tied to payment {current['reference']} "
                                                  f"({current['status']}). Re-verify or reverse that payment first, "
                                                  "or resolve the line another way; allocating would credit twice.")
            if not (body.clientId and body.purpose and body.targetId):
                raise ApiError(422, "missing_fields", "Choose the member, purpose and account.")
            target_type = await _check_target(body.clientId, body.purpose, body.targetId)
            payload = {"clientId": body.clientId, "purpose": body.purpose, "targetType": target_type,
                       "targetId": body.targetId, "amount": line["amount"]}
        elif body.action == "link":
            with store().conn() as c:
                it = get_intent(c, body.linkIntentId)
                if not it:
                    raise ApiError(404, "not_found", "Payment intent not found.")
                busy = c.execute("SELECT id FROM recon_lines WHERE intent_id=? AND match_status IN ('matched','allocated')",
                                 (it["id"],)).fetchone()
            if busy:
                raise ApiError(409, "intent_taken", f"That intent is already reconciled by line #{busy['id']}.")
            if int(it["amount"]) != int(line["amount"]) or (it["currency"] or "UGX") != line["currency"]:
                raise ApiError(422, "amount_mismatch", "Amounts differ: accept the line with a reason instead of linking.")
            if line["direction"] != "credit" or line["txn_status"] != "success":
                raise ApiError(422, "not_linkable", "Only successful incoming lines can be linked.")
            if not (it["status"] in matcher.CONFIRMED or (it["status"] in matcher.OPEN and it["channel"] == "bank")):
                raise ApiError(422, "not_linkable", f"An intent in status {it['status']} cannot be linked; allocate instead.")
            payload = {"intentId": it["id"], "intentStatus": it["status"], "clientId": it["client_id"]}
        proposal = {"line_id": line["id"], "intent_id": None, "exception_id": None, "day": day}
        client_id = payload.get("clientId")
    elif body.intentId is not None:
        if body.action not in INTENT_ACTIONS:
            raise ApiError(422, "bad_action", "Action must be reverse_posting or accept.")
        with store().conn() as c:
            it = get_intent(c, body.intentId)
            if not it:
                raise ApiError(404, "not_found", "Payment intent not found.")
            exc_row = None
            if body.action == "accept":
                exc_row = c.execute("SELECT * FROM recon_intent_exceptions WHERE id=? AND intent_id=? AND status='open'",
                                    (body.exceptionId or 0, it["id"])).fetchone()
                if not exc_row:
                    raise ApiError(404, "not_found", "Open exception not found for this intent.")
            day = exc_row["day"] if exc_row else intent_day(it)
            guard_closed(c, day, staff, f"propose {body.action} on intent {it['id']}")
        if body.action == "reverse_posting":
            if it["status"] != "posted" or not it["fineract_txn_id"]:
                raise ApiError(422, "not_posted", "Only a posted intent with a Fineract transaction can be reversed.")
            if it["target_type"] not in ("savings", "charge"):
                raise ApiError(422, "unsupported", "Share purchases are reversed in Fineract (redeem or reject the "
                                                   "purchase); then accept the exception here with a reason.")
            payload = {"fineractTxnId": it["fineract_txn_id"], "targetType": it["target_type"],
                       "targetId": it["target_id"], "amount": it["amount"]}
        proposal = {"line_id": None, "intent_id": it["id"], "exception_id": exc_row["id"] if exc_row else None, "day": day}
        client_id = it["client_id"]
    else:
        raise ApiError(422, "missing_target", "Choose a statement line or a payment intent.")
    with store().conn() as c:
        try:
            cur = c.execute(
                """INSERT INTO recon_allocations (line_id, intent_id, exception_id, day, action, payload, reason, status,
                   maker, made_at) VALUES (?,?,?,?,?,?,?, 'proposed', ?, ?)""",
                (proposal["line_id"], proposal["intent_id"], proposal["exception_id"], proposal["day"], body.action,
                 json.dumps(payload), body.reason.strip(), staff.username, t))
        except sqlite3.IntegrityError:
            raise ApiError(409, "open_proposal", "There is already an open proposal for this item.")
        pid = cur.lastrowid
        p = c.execute("SELECT * FROM recon_allocations WHERE id=?", (pid,)).fetchone()
    audit(staff, "recon_proposal_created", {"proposal": pid, "action": body.action, **proposal, "payload": payload,
                                            "reason": body.reason.strip()}, client_id)
    return proposal_view(p)


@router.get("/v1/admin/recon/proposals")
async def list_proposals(status: str = "proposed", limit: int = Query(default=100, ge=1, le=500),
                         staff: Staff = Depends(staff_need(*VIEW))):
    statuses = ("proposed", "failed") if status == "open" else (status,)
    with store().conn() as c:
        rows = c.execute(f"SELECT * FROM recon_allocations WHERE status IN ({','.join('?' * len(statuses))}) "
                         "ORDER BY id DESC LIMIT ?", (*statuses, limit)).fetchall()
        out = []
        for p in rows:
            v = proposal_view(p)
            if p["line_id"]:
                ln = c.execute("SELECT * FROM recon_lines WHERE id=?", (p["line_id"],)).fetchone()
                v["line"] = line_view(ln) if ln else None
            if p["intent_id"]:
                v["intent"] = intent_view(get_intent(c, p["intent_id"]))
            out.append(v)
    return {"items": out}


class DecisionBody(BaseModel):
    reason: str = Field(default="", max_length=500)


def _load_proposal(c, pid: int):
    p = c.execute("SELECT * FROM recon_allocations WHERE id=?", (pid,)).fetchone()
    if not p:
        raise ApiError(404, "not_found", "Proposal not found.")
    return p


def _finish(pid: int, status: str, checker: str, result: dict, before=None, after=None):
    with store().conn() as c:
        c.execute("""UPDATE recon_allocations SET status=?, checker=?, checked_at=?, result=?, before_state=?,
                     after_state=? WHERE id=?""",
                  (status, checker, now(), json.dumps(result, default=str),
                   json.dumps(before, default=str) if before is not None else None,
                   json.dumps(after, default=str) if after is not None else None, pid))


@router.post("/v1/admin/recon/proposals/{pid}/approve")
async def approve(pid: int, staff: Staff = Depends(staff_need(*(CHECKER + REVERSAL_CHECKER)))):
    with store().conn() as c:
        p = _load_proposal(c, pid)
        if p["status"] not in ("proposed", "failed"):
            raise ApiError(409, "not_open", f"This proposal is already {p['status']}.")
        if p["maker"] == staff.username:
            raise ApiError(403, "same_user", "A different user must approve this (segregation of duties).")
        needed = REVERSAL_CHECKER if p["action"] == "reverse_posting" else CHECKER
        if not staff.has(*needed):
            raise ApiError(403, "staff_forbidden", f"Approving this needs the {needed[0]} permission.")
        guard_closed(c, p["day"], staff, f"approve proposal {pid}")
        # Claim it: a concurrent second approval sees status 'executing' and stops.
        if c.execute("UPDATE recon_allocations SET status='executing' WHERE id=? AND status IN ('proposed','failed')",
                     (pid,)).rowcount != 1:
            raise ApiError(409, "not_open", "This proposal is being processed.")
    payload = json.loads(p["payload"]) if p["payload"] else {}
    try:
        status, result, before, after, client_id = await _execute(p, payload, staff)
    except Exception as exc:
        msg = exc.message if isinstance(exc, (ApiError, FineractError)) else exc.__class__.__name__
        _finish(pid, "failed", staff.username, {"error": msg})
        audit(staff, "recon_proposal_failed", {"proposal": pid, "action": p["action"], "error": msg})
        if isinstance(exc, (ApiError, FineractError)):
            raise
        raise ApiError(500, "execution_failed", "The change could not be completed. It can be retried.")
    _finish(pid, status, staff.username, result, before, after)
    if result.get("reopenedLines"):
        await run_matcher(staff.actor, result["reopenedLines"])
    audit(staff, "recon_proposal_approved", {"proposal": pid, "action": p["action"], "maker": p["maker"],
                                             "status": status, "before": before, "after": after, "result": result},
          client_id)
    with store().conn() as c:
        return proposal_view(_load_proposal(c, pid))


async def _execute(p, payload: dict, staff: Staff):
    """Run an approved proposal. Returns (status, result, before, after, client_id)."""
    action = p["action"]
    with store().conn() as c:
        line = c.execute("SELECT * FROM recon_lines WHERE id=?", (p["line_id"],)).fetchone() if p["line_id"] else None
        before = line_view(line) if line else None
    if line is not None and action in ("not_ours", "refund_due", "write_off", "accept"):
        with store().conn() as c:
            c.execute("""UPDATE recon_lines SET resolution=?, resolution_reason=?, resolved_by=?, resolved_at=?,
                         updated_at=? WHERE id=? AND resolution IS NULL""",
                      (action, f"{p['reason']} (proposed by {p['maker']}, approved by {staff.username})",
                       staff.username, now(), now(), line["id"]))
            after = line_view(c.execute("SELECT * FROM recon_lines WHERE id=?", (line["id"],)).fetchone())
        return "executed", {"resolution": action}, before, after, None
    if action == "allocate":
        if line["match_status"] in ("matched", "allocated") or line["resolution"]:
            raise ApiError(409, "already_reconciled", "This line was reconciled meanwhile.")
        intent_id = create_manual_intent(line, client_id=payload["clientId"], purpose=payload["purpose"],
                                         target_type=payload["targetType"], target_id=payload["targetId"],
                                         proposal_id=p["id"])
        await post_intent(intent_id)
        with store().conn() as c:
            it = get_intent(c, intent_id)
            if it["status"] != "posted":
                result = {"intentId": intent_id, "intentStatus": it["status"]}
                return "failed", result, before, None, payload["clientId"]
            c.execute("""UPDATE recon_lines SET match_status='allocated', intent_id=?, match_reason=?, updated_at=?
                         WHERE id=?""",
                      (intent_id, f"manual allocation #{p['id']} to {payload['purpose']} {payload['targetType']} "
                                  f"{payload['targetId']}: proposed by {p['maker']}, approved by {staff.username}",
                       now(), line["id"]))
            after = line_view(c.execute("SELECT * FROM recon_lines WHERE id=?", (line["id"],)).fetchone())
        return "executed", {"intentId": intent_id, "reference": it["reference"], "fineractTxnId": it["fineract_txn_id"]}, \
            before, after, payload["clientId"]
    if action == "link":
        with store().conn() as c:
            it = get_intent(c, payload["intentId"])
            try:
                n = c.execute("""UPDATE recon_lines SET match_status='matched', intent_id=?, match_reason=?, flag=NULL,
                                 updated_at=? WHERE id=? AND resolution IS NULL
                                 AND match_status NOT IN ('matched','allocated')""",
                              (it["id"], f"manual link #{p['id']}: proposed by {p['maker']}, approved by {staff.username}",
                               now(), line["id"])).rowcount
            except sqlite3.IntegrityError:
                raise ApiError(409, "intent_taken", "That intent was reconciled by another line meanwhile.")
            if n != 1:
                raise ApiError(409, "already_reconciled", "This line was reconciled meanwhile.")
        if it["status"] in matcher.OPEN and it["channel"] == "bank":
            await mark_bank_confirmed(it["id"], line["provider_ref"] or f"recon-line-{line['id']}", staff.username)
        with store().conn() as c:
            it2 = get_intent(c, it["id"])
            after = line_view(c.execute("SELECT * FROM recon_lines WHERE id=?", (line["id"],)).fetchone())
        return "executed", {"intentId": it["id"], "intentStatus": it2["status"]}, before, after, it["client_id"]
    if action == "accept" and p["intent_id"]:
        with store().conn() as c:
            e = c.execute("SELECT * FROM recon_intent_exceptions WHERE id=?", (p["exception_id"],)).fetchone()
            c.execute("""UPDATE recon_intent_exceptions SET status='accepted', resolved_by=?, resolution_reason=?,
                         updated_at=? WHERE id=? AND status='open'""",
                      (staff.username, f"{p['reason']} (proposed by {p['maker']}, approved by {staff.username})", now(),
                       p["exception_id"]))
        return "executed", {"exception": p["exception_id"]}, dict(e) if e else None, {"status": "accepted"}, None
    if action == "reverse_posting":
        with store().conn() as c:
            it = get_intent(c, p["intent_id"])
        if it["status"] != "posted":
            raise ApiError(409, "not_posted", f"The intent is now {it['status']}; nothing to reverse.")
        txn = int(it["fineract_txn_id"])
        if it["target_type"] == "savings":
            res = await core().post(f"/savingsaccounts/{int(it['target_id'])}/transactions/{txn}?command=undo", {})
        else:
            res = await core().post(f"/clients/{int(it['client_id'])}/transactions/{txn}?command=undo", {})
        before = intent_view(it)
        if awaiting_approval(res):
            return "awaiting_fineract", {"commandId": (res or {}).get("commandId"),
                                         "note": "held by Fineract maker-checker; approve it in Fineract"}, \
                before, None, it["client_id"]
        with store().conn() as c:
            c.execute("UPDATE payments_intents SET status='reversed', updated_at=? WHERE id=? AND status='posted'",
                      (now(), it["id"]))
            reopened = [r["id"] for r in c.execute(
                "SELECT id FROM recon_lines WHERE intent_id=? AND match_status IN ('matched','allocated')", (it["id"],))]
            c.execute(f"""UPDATE recon_lines SET match_status='unmatched', intent_id=NULL, candidates=NULL,
                          match_reason=?, updated_at=? WHERE id IN ({','.join('?' * len(reopened)) or 'NULL'})""",
                      (f"posting of {it['id']} reversed by correction #{p['id']}: re-allocate", now(), *reopened))
            after = intent_view(get_intent(c, it["id"]))
        return "executed", {"undoneTxn": txn, "reopenedLines": reopened}, before, after, it["client_id"]
    raise ApiError(422, "bad_action", "Unknown action.")


@router.post("/v1/admin/recon/proposals/{pid}/reject")
async def reject(pid: int, body: DecisionBody, staff: Staff = Depends(staff_need(*(MAKER + CHECKER + REVERSAL_CHECKER)))):
    with store().conn() as c:
        p = _load_proposal(c, pid)
        if p["status"] not in ("proposed", "failed"):
            raise ApiError(409, "not_open", f"This proposal is already {p['status']}.")
        own = p["maker"] == staff.username
        if not own and not staff.has(*(CHECKER + REVERSAL_CHECKER)):
            raise ApiError(403, "staff_forbidden", "Only a checker or the proposer can close this proposal.")
        guard_closed(c, p["day"], staff, f"reject proposal {pid}")
        status = "withdrawn" if own else "rejected"
        c.execute("UPDATE recon_allocations SET status=?, checker=?, checked_at=?, result=? WHERE id=? AND status IN ('proposed','failed')",
                  (status, staff.username, now(), json.dumps({"reason": body.reason}), pid))
        p = _load_proposal(c, pid)
    audit(staff, f"recon_proposal_{status}", {"proposal": pid, "action": p["action"], "reason": body.reason})
    if p["line_id"]:
        await run_matcher(staff.actor, [p["line_id"]])
    return proposal_view(p)


# ----- days, reports

def day_open_items(c, day: str) -> dict:
    lines = c.execute(
        """SELECT COUNT(*) FROM recon_lines WHERE value_date=? AND resolution IS NULL
           AND match_status IN ('unmatched','disputed','duplicate')""", (day,)).fetchone()[0]
    intents = c.execute("SELECT COUNT(*) FROM recon_intent_exceptions WHERE day=? AND status='open'", (day,)).fetchone()[0]
    props = c.execute(
        """SELECT COUNT(*) FROM recon_allocations WHERE day=? AND status IN ('proposed','failed','executing')""",
        (day,)).fetchone()[0]
    return {"lines": lines, "intentExceptions": intents, "openProposals": props, "total": lines + intents + props}


@router.get("/v1/admin/recon/days")
async def list_days(from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                    staff: Staff = Depends(staff_need(*VIEW))):
    f, t = period(from_, to)
    if (datetime.strptime(t, "%Y-%m-%d") - datetime.strptime(f, "%Y-%m-%d")).days > 92:
        raise ApiError(422, "bad_period", "Choose at most 92 days.")
    out = []
    d = datetime.strptime(f, "%Y-%m-%d").date()
    with store().conn() as c:
        while d.isoformat() <= t:
            day = d.isoformat()
            r = c.execute("SELECT * FROM recon_days WHERE day=?", (day,)).fetchone()
            n = c.execute("SELECT COUNT(*) FROM recon_lines WHERE value_date=?", (day,)).fetchone()[0]
            rep = c.execute("SELECT generated_at, generated_by FROM recon_reports WHERE day=?", (day,)).fetchone()
            out.append({"day": day, "status": r["status"] if r else "open", "lines": n, "open": day_open_items(c, day),
                        "closedBy": r["closed_by"] if r else None, "closedAt": r["closed_at"] if r else None,
                        "note": r["note"] if r else None, "reportAt": rep["generated_at"] if rep else None})
            d += timedelta(days=1)
    return {"items": out}


class CloseBody(BaseModel):
    note: str = Field(default="", max_length=500)


@router.post("/v1/admin/recon/days/{day}/close")
async def close_day(day: str, body: CloseBody, staff: Staff = Depends(staff_need(*CHECKER))):
    day = check_day(day)
    if day >= local_today().isoformat():
        raise ApiError(422, "day_not_over", "Only past days can be closed.")
    with store().conn() as c:
        if day_closed(c, day):
            raise ApiError(409, "already_closed", f"{day} is already closed.")
        open_items = day_open_items(c, day)
    if open_items["total"]:
        raise ApiError(409, "open_exceptions",
                       f"{day} has {open_items['lines']} open line exception(s), {open_items['intentExceptions']} "
                       f"intent exception(s) and {open_items['openProposals']} open proposal(s). Resolve or accept them first.")
    summary = store_report(day, staff.username)
    with store().conn() as c:
        c.execute("""INSERT INTO recon_days (day, status, closed_by, closed_at, note, summary) VALUES (?, 'closed', ?, ?, ?, ?)
                     ON CONFLICT(day) DO UPDATE SET status='closed', closed_by=excluded.closed_by,
                     closed_at=excluded.closed_at, note=excluded.note, summary=excluded.summary""",
                  (day, staff.username, now(), body.note, json.dumps(summary)))
    audit(staff, "recon_day_closed", {"day": day, "note": body.note, "summary": summary["buckets"]})
    return {"day": day, "status": "closed", "summary": summary}


class ReopenBody(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post("/v1/admin/recon/days/{day}/reopen")
async def reopen_day(day: str, body: ReopenBody,
                     staff: Staff = Depends(staff_need("ALL_FUNCTIONS", message="Only an administrator can reopen a closed day."))):
    day = check_day(day)
    with store().conn() as c:
        r = c.execute("SELECT * FROM recon_days WHERE day=?", (day,)).fetchone()
        if not r or r["status"] != "closed":
            raise ApiError(409, "not_closed", f"{day} is not closed.")
        c.execute("""UPDATE recon_days SET status='reopened', reopened_by=?, reopened_at=?, reopen_reason=? WHERE day=?""",
                  (staff.username, now(), body.reason, day))
    audit(staff, "recon_day_reopened", {"day": day, "reason": body.reason, "closedBy": r["closed_by"]})
    return {"day": day, "status": "reopened"}


def _report_payload(day_from: str, day_to: str, kind: str) -> bytes | str:
    if day_from == day_to:
        with store().conn() as c:
            if day_closed(c, day_from):
                row = c.execute("SELECT csv, pdf FROM recon_reports WHERE day=?", (day_from,)).fetchone()
                if row and (kind == "csv" or row["pdf"]):
                    return row["csv"] if kind == "csv" else bytes(row["pdf"])
    _, csv_text, pdf = render_report(day_from, day_to, with_pdf=kind == "pdf")
    return csv_text if kind == "csv" else pdf


@router.get("/v1/admin/recon/report.csv")
async def report_csv(from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                     staff: Staff = Depends(staff_need(*VIEW))):
    f, t = period(from_, to)
    audit(staff, "recon_report_exported", {"from": f, "to": t, "format": "csv"})
    return Response(_report_payload(f, t, "csv"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="recon-{f}-{t}.csv"'})


@router.get("/v1/admin/recon/report.pdf")
async def report_pdf(from_: str | None = Query(default=None, alias="from"), to: str | None = None,
                     staff: Staff = Depends(staff_need(*VIEW))):
    f, t = period(from_, to)
    audit(staff, "recon_report_exported", {"from": f, "to": t, "format": "pdf"})
    return Response(_report_payload(f, t, "pdf"), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="recon-{f}-{t}.pdf"'})


@router.post("/v1/admin/recon/days/{day}/run")
async def run_day_now(day: str, staff: Staff = Depends(staff_need(*MAKER))):
    """On-demand version of the 06:00 job for one day (pull, match, cross-check, store report)."""
    day = check_day(day)
    res = await run_daily(day, staff.actor)
    audit(staff, "recon_daily_run_manual", {"day": day})
    return res
