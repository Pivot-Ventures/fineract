"""Deterministic, explainable matching of statement lines to payment intents.

Rules, in order (the first that finds an intent wins; the reason is stored on the line):
  1. provider reference: line.provider_ref == payments_intents.provider_ref
  2. payment reference: a ZCS-XXXXXX reference (or a pi_... intent id) in the narration / reference
  3. amount + payer hash + time window: exactly one candidate with the same channel, amount and
     payer, created within the window, and already confirmed (posted/succeeded). Otherwise the
     candidates are stored for manual review and the line stays unmatched.
Then the line is classified against the intent (see `classify`). The functions here only read the
database; the caller applies the decision (and performs any bank confirmation).
"""

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .parsers import payer_hash

REF_RE = re.compile(r"(?<![A-Z0-9])ZCS[-\s]?([A-Z0-9]{6})(?![A-Z0-9])", re.I)
INTENT_ID_RE = re.compile(r"(?<![A-Za-z0-9_])(pi_[0-9A-Za-z]{10,40})(?![0-9A-Za-z])")

# Intent statuses: money is in Fineract only when posted.
CONFIRMED = ("posted", "succeeded")
OPEN = ("created", "pending", "verifying")
RECONCILING = ("matched", "allocated")      # line statuses that reconcile an intent


def has_intents(c) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='payments_intents'").fetchone() is not None


def fmt_ugx(n) -> str:
    return f"UGX {int(n or 0):,}"


def day_bounds(day: str, tz: str) -> tuple[int, int]:
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ZoneInfo(tz))
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def _time_ok(line, intent_created: int, window_s: int, tz: str) -> bool:
    if intent_created is None:
        return False
    if line["value_ts"]:
        return abs(int(line["value_ts"]) - int(intent_created)) <= window_s
    start, end = day_bounds(line["value_date"], tz)
    return start - window_s <= int(intent_created) <= end + window_s


def candidates(c, line, window_hours: int, tz: str, limit: int = 10) -> list[dict]:
    """Intents that could explain the line: same channel and amount, created inside the window, not
    already reconciled by another line. Scored: payer match 2, same day 1."""
    window_s = window_hours * 3600
    if line["value_ts"]:
        lo, hi = int(line["value_ts"]) - window_s, int(line["value_ts"]) + window_s
    else:
        start, end = day_bounds(line["value_date"], tz)
        lo, hi = start - window_s, end + window_s
    rows = c.execute(
        """SELECT * FROM payments_intents WHERE channel=? AND amount=? AND created_at BETWEEN ? AND ?
           AND id NOT IN (SELECT intent_id FROM recon_lines WHERE intent_id IS NOT NULL
                          AND match_status IN ('matched','allocated'))
           ORDER BY created_at LIMIT 50""",
        (line["channel"], line["amount"], lo, hi)).fetchall()
    out = []
    for it in rows:
        if not _time_ok(line, it["created_at"], window_s, tz):
            continue
        payer_match = bool(line["payer_hash"]) and payer_hash(it["payer_ref"]) == line["payer_hash"]
        same_day = False
        if it["created_at"]:
            same_day = datetime.fromtimestamp(it["created_at"], ZoneInfo(tz)).strftime("%Y-%m-%d") == line["value_date"]
        out.append({"intentId": it["id"], "reference": it["reference"], "status": it["status"],
                    "amount": it["amount"], "payerMatch": payer_match,
                    "score": (2 if payer_match else 0) + (1 if same_day else 0)})
    out.sort(key=lambda x: (-x["score"], x["intentId"]))
    return out[:limit]


def find_intent(c, line, window_hours: int, tz: str):
    """Return (intent_row | None, reason, candidates)."""
    if line["provider_ref"]:
        it = c.execute("SELECT * FROM payments_intents WHERE provider_ref=?", (line["provider_ref"],)).fetchone()
        if it:
            return it, f"rule 1: provider reference {line['provider_ref']} = intent {it['id']}", []
    text = f"{line['narration'] or ''} {line['provider_ref'] or ''}"
    for m in REF_RE.finditer(text):
        ref = "ZCS-" + m.group(1).upper()
        it = c.execute("SELECT * FROM payments_intents WHERE reference=?", (ref,)).fetchone()
        if it:
            return it, f"rule 2: payment reference {ref} in narration = intent {it['id']}", []
    for m in INTENT_ID_RE.finditer(text):
        it = c.execute("SELECT * FROM payments_intents WHERE id=?", (m.group(1),)).fetchone()
        if it:
            return it, f"rule 2: intent id {it['id']} in narration", []
    cands = candidates(c, line, window_hours, tz)
    strong = [x for x in cands if x["payerMatch"]]
    if len(strong) == 1 and strong[0]["status"] in CONFIRMED and line["direction"] == "credit":
        it = c.execute("SELECT * FROM payments_intents WHERE id=?", (strong[0]["intentId"],)).fetchone()
        return it, (f"rule 3: amount {fmt_ugx(line['amount'])} + payer + within {window_hours}h "
                    f"(only candidate) = intent {it['id']}"), cands
    return None, "", cands


def classify(c, line, intent, reason: str) -> dict:
    """Decide the line status given the intent found. Returns
    {status, intent_id, reason, action?} where action == 'bank_confirm' asks the caller to call
    payments.mark_bank_confirmed for a pending bank intent."""
    iid = intent["id"]
    st = intent["status"]
    if line["txn_status"] in ("failed", "reversed"):
        if st == "posted":
            return {"status": "disputed", "intent_id": iid, "flag": f"{line['txn_status']}_but_posted",
                    "reason": f"{reason}; provider reports {line['txn_status'].upper()} but the intent is posted "
                              f"in Fineract (txn {intent['fineract_txn_id']}): reverse the posting or confirm with the provider"}
        return {"status": line["txn_status"], "intent_id": iid,
                "reason": f"{reason}; provider reports {line['txn_status']}, intent is {st}: nothing was credited"}
    other = c.execute(
        "SELECT id FROM recon_lines WHERE intent_id=? AND id<>? AND match_status IN ('matched','allocated')",
        (iid, line["id"])).fetchone()
    if other:
        return {"status": "duplicate", "intent_id": iid,
                "reason": f"{reason}; intent already reconciled by line #{other['id']} (possible double payment)"}
    if line["direction"] != "credit":
        return {"status": "disputed", "intent_id": iid, "reason": f"{reason}; outgoing (debit) line names a collection intent"}
    if (line["currency"] or "UGX") != (intent["currency"] or "UGX"):
        return {"status": "disputed", "intent_id": iid,
                "reason": f"{reason}; currency mismatch: statement {line['currency']} vs intent {intent['currency']}"}
    if int(line["amount"]) != int(intent["amount"]):
        return {"status": "disputed", "intent_id": iid, "flag": "amount_mismatch",
                "reason": f"{reason}; amount mismatch: statement {fmt_ugx(line['amount'])} vs intent {fmt_ugx(intent['amount'])}"}
    if intent["channel"] != line["channel"]:
        return {"status": "disputed", "intent_id": iid,
                "reason": f"{reason}; channel mismatch: statement {line['channel']} vs intent {intent['channel']}"}
    if st == "posted":
        return {"status": "matched", "intent_id": iid, "reason": f"{reason}; intent posted"}
    if st == "succeeded":
        return {"status": "matched", "intent_id": iid, "reason": f"{reason}; intent confirmed, Fineract posting pending"}
    if st in OPEN and line["channel"] == "bank":
        return {"status": "matched", "intent_id": iid, "action": "bank_confirm",
                "reason": f"{reason}; bank credit confirms the pending bank transfer"}
    if st in OPEN:
        return {"status": "disputed", "intent_id": iid,
                "reason": f"{reason}; provider statement shows success but the intent is still {st}: re-verify the payment"}
    if st in ("failed", "expired"):
        return {"status": "disputed", "intent_id": iid,
                "reason": f"{reason}; money received but the intent is {st}: allocate it or refund"}
    if st == "reversed":
        return {"status": "disputed", "intent_id": iid,
                "reason": f"{reason}; the intent's posting was reversed: re-allocate or refund"}
    if st == "post_failed":
        return {"status": "disputed", "intent_id": iid,
                "reason": f"{reason}; posting to Fineract failed: retry the posting"}
    return {"status": "disputed", "intent_id": iid, "reason": f"{reason}; unexpected intent status {st}"}


def decide(c, line, window_hours: int, tz: str) -> dict:
    """Full decision for one unmatched line."""
    if line["provider_ref"]:
        twin = c.execute(
            """SELECT id FROM recon_lines WHERE provider=? AND provider_ref=? AND txn_status=? AND id<?
               ORDER BY id LIMIT 1""",
            (line["provider"], line["provider_ref"], line["txn_status"], line["id"])).fetchone()
        if twin:
            return {"status": "duplicate", "intent_id": None, "candidates": [],
                    "reason": f"same provider reference {line['provider_ref']} as line #{twin['id']}"}
    if not has_intents(c):
        return {"status": "unmatched", "intent_id": None, "candidates": [],
                "reason": "payments module not installed: no intents to match"}
    intent, reason, cands = find_intent(c, line, window_hours, tz)
    if intent is None:
        if line["txn_status"] in ("failed", "reversed"):
            return {"status": line["txn_status"], "intent_id": None, "candidates": [],
                    "reason": f"provider reports {line['txn_status']}; no intent: nothing to credit"}
        if line["direction"] == "debit":
            return {"status": "unmatched", "intent_id": None, "candidates": [],
                    "reason": "outgoing (debit) line: no collection intent; explain it (refund, charge) or accept"}
        why = (f"no reference match; {len(cands)} candidate(s) by amount/channel/time for manual review"
               if cands else "no intent found by reference, amount, payer or time window")
        return {"status": "unmatched", "intent_id": None, "candidates": cands, "reason": why}
    out = classify(c, line, intent, reason)
    out["candidates"] = cands
    return out


def dumps(v) -> str:
    return json.dumps(v, separators=(",", ":"))
