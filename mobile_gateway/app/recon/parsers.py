"""Statement parsers: provider/bank CSV (mapping profiles), SWIFT MT940 and ISO 20022 CAMT.053.

Every parser returns normalised lines (see `Line`) and per-row errors. Amounts are whole UGX
integers. Payer phone numbers never leave this module in clear: lines carry a masked form for
display and a keyed hash used only for matching. Phone numbers found in narrations are masked.
"""

import csv
import hashlib
import hmac
import io
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

CHANNELS = ("mtn", "airtel", "card", "bank")
TXN_STATUSES = ("success", "failed", "reversed")


class ParseError(ValueError):
    """The whole file is unusable (wrong format, unsafe XML, missing required columns)."""


# ---------------------------------------------------------------- personal data

_PHONE_IN_TEXT = re.compile(r"(?<![\dA-Za-z])(?:\+?256|0)?\s?7\d{2}\s?\d{3}\s?\d{3}(?!\d)")


def normalize_payer(value: str | None) -> str:
    """Canonical payer key: 2567XXXXXXXX for Ugandan mobiles, lowercased e-mail, else digits/text."""
    v = (value or "").strip()
    if not v:
        return ""
    if "@" in v:
        return v.lower()
    digits = re.sub(r"\D", "", v)
    if len(digits) == 10 and digits.startswith("0"):
        digits = "256" + digits[1:]
    elif len(digits) == 9 and digits.startswith("7"):
        digits = "256" + digits
    return digits or v.lower()


def payer_hash(value: str | None) -> str | None:
    """Keyed hash of the normalised payer (RECON_PAYER_KEY). Same function for lines and intents."""
    norm = normalize_payer(value)
    if not norm:
        return None
    key = os.environ.get("RECON_PAYER_KEY", "zcs-recon-payer").encode()
    return hmac.new(key, norm.encode(), hashlib.sha256).hexdigest()


def mask_payer(value: str | None) -> str | None:
    norm = normalize_payer(value)
    if not norm:
        return None
    if "@" in norm:
        name, _, domain = norm.partition("@")
        return (name[:1] + "•••@" + domain) if name else "•••@" + domain
    if len(norm) > 7:
        return norm[:5] + "•••" + norm[-3:]
    return "•••" + norm[-2:]


def mask_text(text: str | None) -> str:
    """Mask phone numbers inside free text (narrations, remittance info)."""
    def repl(m):
        d = re.sub(r"\D", "", m.group(0))
        return (mask_payer(d) or "•••") if len(d) >= 9 else m.group(0)
    return _PHONE_IN_TEXT.sub(repl, re.sub(r"[\x00-\x1f]+", " ", text or "")).strip()[:300]


# ---------------------------------------------------------------- normalised line

@dataclass
class Line:
    provider: str
    channel: str
    provider_ref: str | None
    direction: str               # credit | debit
    amount: int                  # whole UGX, > 0
    currency: str
    value_date: str              # YYYY-MM-DD (tenant local)
    value_ts: int | None         # epoch seconds when the source has a time
    payer_masked: str | None
    payer_hash: str | None
    narration: str
    txn_status: str = "success"  # success | failed | reversed
    raw_hash: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


def assign_raw_hashes(lines: list[Line]) -> None:
    """Stable dedupe key per line. Identical lines inside one file get an occurrence counter, so two
    genuine same-day, same-amount payments stay distinct while the same line seen again in an
    overlapping statement collapses onto the existing row."""
    seen: dict[str, int] = {}
    for ln in lines:
        if ln.provider_ref:
            base = "|".join([ln.provider, ln.provider_ref, ln.direction, str(ln.amount), ln.txn_status])
        else:
            narr = re.sub(r"\s+", " ", ln.narration.lower()).strip()
            base = "|".join([ln.provider, ln.value_date, ln.direction, str(ln.amount), ln.txn_status, narr,
                             ln.payer_hash or ""])
        n = seen.get(base, 0)
        seen[base] = n + 1
        ln.raw_hash = hashlib.sha256(f"{base}#{n}".encode()).hexdigest()


# ---------------------------------------------------------------- field parsing

def parse_amount(text) -> Decimal:
    if text is None:
        raise ValueError("missing amount")
    s = str(text).strip()
    neg = s.startswith("-") or (s.startswith("(") and s.endswith(")")) or s.endswith("-")
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        raise ValueError("missing amount")
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        # "50,000" (thousands) vs "50000,00" (decimal comma)
        s = s.replace(",", ".") if re.fullmatch(r"\d+,\d{1,2}", s) else s.replace(",", "")
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"bad amount {text!r}")
    return -value if neg else value


def whole_ugx(value: Decimal) -> int:
    if value != value.to_integral_value():
        raise ValueError(f"amount {value} is not whole UGX")
    return int(value)


DEFAULT_DATE_FORMATS = [
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y", "%d.%m.%Y",
    "%d-%b-%Y", "%d %b %Y", "%d-%b-%Y %H:%M:%S", "%d %b %Y %H:%M",
]


def parse_when(text, formats=None, tz: str = "Africa/Kampala") -> tuple[str, int | None]:
    """Return (YYYY-MM-DD local, epoch or None when the source has no time of day)."""
    s = str(text or "").strip()
    if not s:
        raise ValueError("missing date")
    zone = ZoneInfo(tz)
    iso = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is not None:
            local = dt.astimezone(zone)
            return local.strftime("%Y-%m-%d"), int(dt.timestamp())
        has_time = "T" in s or ":" in s
        if has_time:
            return dt.strftime("%Y-%m-%d"), int(dt.replace(tzinfo=zone).timestamp())
        return dt.strftime("%Y-%m-%d"), None
    except ValueError:
        pass
    for fmt in formats or DEFAULT_DATE_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        has_time = "%H" in fmt
        return dt.strftime("%Y-%m-%d"), (int(dt.replace(tzinfo=zone).timestamp()) if has_time else None)
    raise ValueError(f"unrecognised date {s!r}")


def norm_status(value, status_map: dict | None) -> str | None:
    """Map a provider status to success|failed|reversed. None = skip the row (pending etc.)."""
    v = str(value or "").strip().lower()
    if status_map and v in status_map:
        return status_map[v]
    if not v:
        return "success"
    if any(k in v for k in ("revers", "refund", "rollback", "chargeback")):
        return "reversed"
    if any(k in v for k in ("fail", "declin", "reject", "cancel", "error", "expired", "timeout")):
        return "failed"
    if any(k in v for k in ("pend", "process", "initiat", "queued", "ongoing")):
        return None
    return "success"


# ---------------------------------------------------------------- CSV profiles

# Column names are matched case-insensitively; a list means "first one present". These defaults
# follow the providers' usual export headers and can be adjusted (and saved) from Desk.
DEFAULT_PROFILES: dict[str, dict] = {
    "mtn_momo_merchant": {
        "label": "MTN MoMo merchant statement",
        "provider": "mtn", "channel": "mtn", "currency": "UGX",
        "columns": {
            "provider_ref": ["Financial Transaction Id", "Transaction Id", "Id", "External Transaction Id"],
            "date": ["Date", "Transaction Date", "Date Time"],
            "amount": ["Amount", "Transaction Amount"],
            "currency": ["Currency"],
            "payer": ["From", "From Account", "Payer", "Sender", "MSISDN"],
            "status": ["Status"],
            "direction": ["Type", "Transaction Type"],
            "narration": ["Note", "Message", "Payer Message", "External Transaction Id", "Reference"],
        },
        "directionMap": {"payment": "credit", "debit": "credit", "deposit": "credit", "transfer": "credit",
                         "collection": "credit", "refund": "debit", "withdrawal": "debit",
                         "disbursement": "debit", "cash out": "debit"},
    },
    "airtel_money": {
        "label": "Airtel Money statement",
        "provider": "airtel", "channel": "airtel", "currency": "UGX",
        "columns": {
            "provider_ref": ["Transaction ID", "Transaction Id", "Txn Id", "Airtel Money ID"],
            "date": ["Transaction Date", "Date", "Txn Date"],
            "amount": ["Amount", "Transaction Amount"],
            "currency": ["Currency"],
            "payer": ["Sender MSISDN", "Sender Msisdn", "MSISDN", "From"],
            "status": ["Status", "Transaction Status"],
            "direction": ["Transaction Type", "Type"],
            "narration": ["Reference", "Remarks", "Description"],
        },
        "directionMap": {"collection": "credit", "merchant payment": "credit", "payment": "credit",
                         "deposit": "credit", "refund": "debit", "disbursement": "debit",
                         "withdrawal": "debit"},
    },
    "flutterwave": {
        "label": "Flutterwave transactions export",
        "provider": "flutterwave", "channel": "card", "currency": "UGX",
        "columns": {
            "provider_ref": ["id", "Transaction ID", "flw_ref", "Flutterwave Reference"],
            "date": ["created_at", "Date", "Created At", "Transaction Date"],
            "amount": ["amount", "Amount"],
            "currency": ["currency", "Currency"],
            "payer": ["customer_email", "Customer Email", "customer.email"],
            "status": ["status", "Status"],
            "narration": ["tx_ref", "Transaction Reference", "narration", "Narration"],
        },
        "extraNarration": ["narration", "Narration", "payment_type", "Payment Type"],
    },
    "generic_bank": {
        "label": "Generic bank CSV",
        "provider": "bank", "channel": "bank", "currency": "UGX",
        "columns": {
            "provider_ref": ["Reference", "Ref", "Transaction Reference", "Bank Reference", "Cheque/Ref No"],
            "date": ["Value Date", "Transaction Date", "Date", "Posting Date"],
            "amount": ["Amount"],
            "credit": ["Credit", "Credit Amount", "Money In", "Deposits", "CR"],
            "debit": ["Debit", "Debit Amount", "Money Out", "Withdrawals", "DR"],
            "currency": ["Currency"],
            "narration": ["Narration", "Description", "Details", "Particulars", "Transaction Details"],
            "status": ["Status"],
        },
    },
}

_MAPPING_KEYS = {"provider_ref", "date", "amount", "credit", "debit", "currency", "payer", "status", "direction",
                 "narration"}


def validate_mapping(mapping: dict) -> dict:
    """Check a staff-supplied mapping; return a cleaned copy or raise ParseError."""
    if not isinstance(mapping, dict):
        raise ParseError("Mapping must be an object.")
    channel = mapping.get("channel")
    if channel not in CHANNELS:
        raise ParseError(f"Channel must be one of {', '.join(CHANNELS)}.")
    provider = str(mapping.get("provider") or channel).strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{2,32}", provider):
        raise ParseError("Provider must be 2-32 lowercase letters, digits or _.")
    cols = mapping.get("columns") or {}
    if not isinstance(cols, dict) or set(cols) - _MAPPING_KEYS:
        raise ParseError(f"Unknown mapping columns: {sorted(set(cols) - _MAPPING_KEYS)}")
    clean_cols = {}
    for k, v in cols.items():
        names = [v] if isinstance(v, str) else list(v or [])
        names = [str(n).strip()[:80] for n in names if str(n).strip()]
        if names:
            clean_cols[k] = names[:8]
    if "date" not in clean_cols:
        raise ParseError("Map the date column.")
    if "amount" not in clean_cols and not ("credit" in clean_cols or "debit" in clean_cols):
        raise ParseError("Map an amount column, or credit/debit columns.")
    out = {"provider": provider, "channel": channel, "currency": str(mapping.get("currency") or "UGX")[:3].upper(),
           "columns": clean_cols, "label": str(mapping.get("label") or "")[:80]}
    for key in ("directionMap", "statusMap"):
        m = mapping.get(key)
        if m:
            if not isinstance(m, dict):
                raise ParseError(f"{key} must be an object.")
            out[key] = {str(a).strip().lower()[:40]: str(b).strip().lower()[:10] for a, b in list(m.items())[:40]}
    if mapping.get("extraNarration"):
        out["extraNarration"] = [str(n)[:80] for n in mapping["extraNarration"]][:6]
    if mapping.get("dateFormats"):
        out["dateFormats"] = [str(f)[:40] for f in mapping["dateFormats"]][:6]
    if mapping.get("delimiter") in (",", ";", "\t", "|"):
        out["delimiter"] = mapping["delimiter"]
    if isinstance(mapping.get("skipRows"), int) and 0 <= mapping["skipRows"] <= 50:
        out["skipRows"] = mapping["skipRows"]
    return out


def _pick(row: dict, names: list[str] | None):
    if not names:
        return None
    for n in names:
        v = row.get(n.strip().lower())
        if v not in (None, ""):
            return v
    return None


def parse_csv(text: str, mapping: dict, tz: str = "Africa/Kampala") -> tuple[list[Line], list[dict]]:
    mapping = validate_mapping(mapping)
    lines_in = text.splitlines()[mapping.get("skipRows", 0):]
    sample = "\n".join(lines_in[:5])
    delimiter = mapping.get("delimiter")
    if not delimiter:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    reader = csv.reader(io.StringIO("\n".join(lines_in)), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise ParseError("The file is empty.")
    header = [h.strip().lstrip("﻿").lower() for h in header]
    cols = mapping["columns"]
    present = set(header)
    if not any(n.lower() in present for n in cols["date"]):
        raise ParseError(f"Date column not found (looked for {', '.join(cols['date'])}).")
    has_amount = any(n.lower() in present for n in cols.get("amount", []))
    has_split = any(n.lower() in present for n in cols.get("credit", []) + cols.get("debit", []))
    if not (has_amount or has_split):
        raise ParseError("Amount column not found.")
    out, errors = [], []
    for i, raw in enumerate(reader, start=2 + mapping.get("skipRows", 0)):
        if not any(c.strip() for c in raw):
            continue
        row = {header[j]: raw[j].strip() for j in range(min(len(header), len(raw)))}
        try:
            status = norm_status(_pick(row, cols.get("status")), mapping.get("statusMap"))
            if status is None:
                errors.append({"row": i, "error": "pending/in-progress status: skipped"})
                continue
            credit_v, debit_v = _pick(row, cols.get("credit")), _pick(row, cols.get("debit"))
            if credit_v or debit_v:
                if credit_v and parse_amount(credit_v) != 0:
                    amount, direction = parse_amount(credit_v), "credit"
                else:
                    amount, direction = parse_amount(debit_v), "debit"
                amount = abs(amount)
            else:
                amount = parse_amount(_pick(row, cols.get("amount")))
                direction = "debit" if amount < 0 else "credit"
                amount = abs(amount)
                dir_text = str(_pick(row, cols.get("direction")) or "").strip().lower()
                dmap = mapping.get("directionMap") or {}
                if dir_text in dmap:
                    direction = dmap[dir_text]
                elif dir_text in ("cr", "credit", "c", "in"):
                    direction = "credit"
                elif dir_text in ("dr", "debit", "d", "out"):
                    direction = "debit"
            if amount == 0:
                errors.append({"row": i, "error": "zero amount: skipped"})
                continue
            value_date, ts = parse_when(_pick(row, cols["date"]), mapping.get("dateFormats"), tz)
            narration = " ".join(str(v) for v in [_pick(row, cols.get("narration")),
                                                   *([_pick(row, [n]) for n in mapping.get("extraNarration", [])])]
                                 if v)
            payer = _pick(row, cols.get("payer"))
            ref = _pick(row, cols.get("provider_ref"))
            out.append(Line(
                provider=mapping["provider"], channel=mapping["channel"],
                provider_ref=str(ref).strip()[:80] if ref else None,
                direction=direction if direction in ("credit", "debit") else "credit",
                amount=whole_ugx(amount),
                currency=str(_pick(row, cols.get("currency")) or mapping["currency"]).upper()[:3],
                value_date=value_date, value_ts=ts,
                payer_masked=mask_payer(payer), payer_hash=payer_hash(payer),
                narration=mask_text(narration), txn_status=status))
        except ValueError as exc:
            errors.append({"row": i, "error": mask_text(str(exc))[:160]})
    assign_raw_hashes(out)
    return out, errors


# ---------------------------------------------------------------- MT940

_MT_TAG = re.compile(r"^:(\d{2}[A-Z]?):(.*)$")
_MT61 = re.compile(
    r"^(?P<vdate>\d{6})(?P<edate>\d{4})?(?P<mark>RC|RD|C|D)(?P<fund>[A-Z])?(?P<amount>\d+,\d{0,2})"
    r"(?P<type>[NSF][A-Z0-9]{3})(?P<cref>[^/]*?)(?://(?P<bref>.*))?$")
_MT_BAL = re.compile(r"^[CD](\d{6})([A-Z]{3})([\d,]+)$")


def _mt_date(yymmdd: str) -> str:
    return datetime.strptime(yymmdd, "%y%m%d").strftime("%Y-%m-%d")


def parse_mt940(text: str, provider: str = "bank", channel: str = "bank") -> tuple[list[Line], list[dict]]:
    if ":61:" not in text and ":20:" not in text:
        raise ParseError("This is not an MT940 statement (no :20: or :61: tags).")
    fields: list[list[str]] = []  # [tag, value-with-continuations]
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        if "{4:" in line:
            line = line.split("{4:", 1)[1]
        if not line or line in ("-", "-}", "}") or line.startswith("{"):
            continue
        m = _MT_TAG.match(line)
        if m:
            fields.append([m.group(1), m.group(2)])
        elif fields:
            fields[-1][1] += "\n" + line
    out, errors = [], []
    currency = "UGX"
    current: Line | None = None
    for idx, (tag, value) in enumerate(fields):
        if tag in ("60F", "60M", "62F", "62M"):
            m = _MT_BAL.match(value.strip())
            if m:
                currency = m.group(2)
            current = None
        elif tag == "61":
            first, _, supplementary = value.partition("\n")
            m = _MT61.match(first.strip())
            if not m:
                errors.append({"row": idx + 1, "error": "unreadable :61: line"})
                current = None
                continue
            try:
                amount = whole_ugx(parse_amount(m.group("amount")))
            except ValueError as exc:
                errors.append({"row": idx + 1, "error": str(exc)})
                current = None
                continue
            mark = m.group("mark")
            cref = (m.group("cref") or "").strip()
            bref = (m.group("bref") or "").strip()
            ref = bref or (cref if cref and cref.upper() != "NONREF" else None)
            current = Line(provider=provider, channel=channel, provider_ref=ref[:80] if ref else None,
                           direction="credit" if mark in ("C", "RC") else "debit", amount=amount,
                           currency=currency, value_date=_mt_date(m.group("vdate")), value_ts=None,
                           payer_masked=None, payer_hash=None,
                           narration=mask_text(" ".join(x for x in [cref if cref.upper() != "NONREF" else "",
                                                                    supplementary.strip()] if x)),
                           txn_status="reversed" if mark.startswith("R") else "success")
            out.append(current)
        elif tag == "86" and current is not None:
            info = re.sub(r"\s*\n\s*", " ", value).strip()
            current.narration = mask_text((current.narration + " " + info).strip())
            phone = _PHONE_IN_TEXT.search(info)
            if phone:
                digits = re.sub(r"\D", "", phone.group(0))
                current.payer_masked, current.payer_hash = mask_payer(digits), payer_hash(digits)
        elif tag == "20":
            current = None
    assign_raw_hashes(out)
    return out, errors


# ---------------------------------------------------------------- CAMT.053

MAX_XML_BYTES = 10 * 1024 * 1024


def safe_xml(text: str) -> ET.Element:
    """Parse untrusted XML without DTDs or entities (blocks XXE and entity expansion)."""
    if len(text.encode()) > MAX_XML_BYTES:
        raise ParseError("The file is too large.")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I):
        raise ParseError("XML with a DTD or entities is not accepted.")
    parser = ET.XMLParser()
    try:
        parser.parser.EntityDeclHandler = _refuse  # belt and braces: any declaration aborts
        parser.parser.UnparsedEntityDeclHandler = _refuse
        parser.parser.ExternalEntityRefHandler = _refuse
    except AttributeError:
        pass
    try:
        parser.feed(text)
        return parser.close()
    except ET.ParseError as exc:
        raise ParseError(f"Unreadable XML: {exc}")


def _refuse(*_):
    raise ParseError("XML entities are not accepted.")


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _txt(el, path: str) -> str | None:
    if el is None:
        return None
    found = el.find(path)
    return found.text.strip() if found is not None and found.text else None


def parse_camt053(text: str, provider: str = "bank", channel: str = "bank",
                  tz: str = "Africa/Kampala") -> tuple[list[Line], list[dict]]:
    root = _strip_ns(safe_xml(text))
    stmts = root.findall(".//Stmt")
    if not stmts:
        raise ParseError("This is not a CAMT.053 statement (no Stmt element).")
    out, errors = [], []
    n = 0
    for stmt in stmts:
        for ntry in stmt.findall("Ntry"):
            n += 1
            status = (_txt(ntry, "Sts/Cd") or _txt(ntry, "Sts") or "BOOK").upper()
            if status != "BOOK":
                errors.append({"row": n, "error": f"entry status {status}: skipped"})
                continue
            reversed_ = (_txt(ntry, "RvslInd") or "").lower() == "true"
            direction = "credit" if (_txt(ntry, "CdtDbtInd") or "").upper() == "CRDT" else "debit"
            when = (_txt(ntry, "ValDt/DtTm") or _txt(ntry, "ValDt/Dt") or _txt(ntry, "BookgDt/DtTm")
                    or _txt(ntry, "BookgDt/Dt"))
            entry_ref = _txt(ntry, "AcctSvcrRef") or _txt(ntry, "NtryRef")
            entry_info = _txt(ntry, "AddtlNtryInf") or ""
            txs = ntry.findall("NtryDtls/TxDtls")
            parts = txs if len(txs) > 1 else [txs[0] if txs else None]
            for tx in parts:
                try:
                    amt_el = None
                    if tx is not None and len(txs) > 1:
                        amt_el = tx.find("Amt")
                        if amt_el is None:
                            amt_el = tx.find("AmtDtls/TxAmt/Amt")
                    if amt_el is None:
                        amt_el = ntry.find("Amt")
                    if amt_el is None or not amt_el.text:
                        raise ValueError("missing amount")
                    amount = whole_ugx(abs(parse_amount(amt_el.text)))
                    value_date, ts = parse_when(when, None, tz)
                    ref = None
                    narr = []
                    if tx is not None:
                        ref = (_txt(tx, "Refs/AcctSvcrRef") or _txt(tx, "Refs/TxId")
                               or (lambda e: e if e and e.upper() != "NOTPROVIDED" else None)(_txt(tx, "Refs/EndToEndId")))
                        narr += [u.text.strip() for u in tx.findall("RmtInf/Ustrd") if u.text]
                        narr += [_txt(tx, "RmtInf/Strd/CdtrRefInf/Ref") or ""]
                        narr += [_txt(tx, "AddtlTxInf") or ""]
                    ref = ref or entry_ref
                    narr.append(entry_info)
                    narration = " ".join(x for x in narr if x)
                    phone = _PHONE_IN_TEXT.search(narration)
                    digits = re.sub(r"\D", "", phone.group(0)) if phone else None
                    out.append(Line(provider=provider, channel=channel, provider_ref=ref[:80] if ref else None,
                                    direction=direction, amount=amount,
                                    currency=(amt_el.get("Ccy") or "UGX").upper()[:3],
                                    value_date=value_date, value_ts=ts,
                                    payer_masked=mask_payer(digits) if digits else None,
                                    payer_hash=payer_hash(digits) if digits else None,
                                    narration=mask_text(narration),
                                    txn_status="reversed" if reversed_ else "success"))
                except ValueError as exc:
                    errors.append({"row": n, "error": str(exc)[:160]})
    assign_raw_hashes(out)
    return out, errors


# ---------------------------------------------------------------- provider API rows

def from_api_rows(rows, provider: str, channel: str, tz: str = "Africa/Kampala") -> tuple[list[Line], list[dict]]:
    """Normalise rows from a payment adapter's list_transactions(from, to). Keys accepted (any of):
    provider_ref|id|transaction_id|reference, amount, currency, status, direction (credit|debit),
    timestamp|occurred_at|date|created_at, payer|msisdn|phone|email, narration|description|message."""
    out, errors = [], []
    for i, r in enumerate(rows or [], start=1):
        if not isinstance(r, dict):
            r = getattr(r, "__dict__", {}) or {}
        try:
            status = norm_status(r.get("status"), None)
            if status is None:
                continue
            amount = parse_amount(r.get("amount"))
            direction = str(r.get("direction") or ("debit" if amount < 0 else "credit")).lower()
            when = r.get("timestamp") or r.get("occurred_at") or r.get("date") or r.get("created_at") or r.get("value_date")
            if isinstance(when, (int, float)):
                dt = datetime.fromtimestamp(int(when), ZoneInfo(tz))
                value_date, ts = dt.strftime("%Y-%m-%d"), int(when)
            else:
                value_date, ts = parse_when(when, None, tz)
            payer = r.get("payer") or r.get("msisdn") or r.get("phone") or r.get("email")
            ref = r.get("provider_ref") or r.get("id") or r.get("transaction_id") or r.get("financialTransactionId")
            narration = " ".join(str(x) for x in [r.get("reference"), r.get("narration") or r.get("description")
                                                  or r.get("message")] if x)
            out.append(Line(provider=provider, channel=channel, provider_ref=str(ref)[:80] if ref else None,
                            direction="debit" if direction.startswith("d") else "credit",
                            amount=whole_ugx(abs(amount)), currency=str(r.get("currency") or "UGX").upper()[:3],
                            value_date=value_date, value_ts=ts, payer_masked=mask_payer(payer),
                            payer_hash=payer_hash(payer), narration=mask_text(narration), txn_status=status))
        except ValueError as exc:
            errors.append({"row": i, "error": str(exc)[:160]})
    assign_raw_hashes(out)
    return out, errors


def parse_statement(fmt: str, text: str, mapping: dict | None = None, provider: str | None = None,
                    channel: str | None = None, tz: str = "Africa/Kampala") -> tuple[list[Line], list[dict]]:
    if fmt == "csv":
        if not mapping:
            raise ParseError("Choose a column mapping profile.")
        return parse_csv(text, mapping, tz)
    if fmt == "mt940":
        return parse_mt940(text, provider or "bank", channel or "bank")
    if fmt == "camt053":
        return parse_camt053(text, provider or "bank", channel or "bank", tz)
    raise ParseError("Format must be csv, mt940 or camt053.")
