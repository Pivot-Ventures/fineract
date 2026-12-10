"""Scheme rules (fees, shares, savings, eligibility) and the Fineract ids they map to.

Read from the JSON file at SCHEME_CONFIG (default /data/scheme.json), editable from Desk ->
Scheme settings (PUT /v1/admin/scheme-config), so changing a fee needs no software change.
Missing keys fall back to DEFAULTS (Zera Covenant Scheme scope v1.0, 23 Nov 2026).
Amounts are whole UGX. Fineract ids are null until deploy/finance/zera/apply_zera.py creates the
products and prints the "fineract" fragment for this file.

API (stable): get() -> effective config copy; save(update) -> merged config, validated and
persisted atomically (raises SchemeValidationError with .errors). validate(), diff() and RULES
support the admin API (app/routers/obligations.py keeps the versioned change history).
"""

import copy
import json
import os
import re
import threading

DEFAULTS: dict = {
    "brand": {"name": "Zera Covenant Scheme", "short": "Zera", "currency": "UGX"},
    "fees": {
        "joiningFee": 50000,           # one-time, Fineract client charge
        "annualSubscription": 20000,   # raised each renewal date by a gateway job
        "renewalMonths": 12,
        "graceDays": 30,
        # First subscription falls due on the joining (activation) date; false = one renewal period later.
        "firstSubscriptionAtJoining": True,
        "reminderDaysBefore": 14,      # subscription_due alert this many days before the due date
        "appliesTo": {"individual": True, "institution": True, "child": False},
    },
    "shares": {
        "unitPrice": 50000,
        "minSharesForMembership": 1,
        "maxShares": {"ordinary": 100, "founder": 100},
        "nearLimitPercent": 90,        # share register flags holders at or above this % of their limit
    },
    "savings": {
        "monthlyMinimum": 20000,
        "eligibilityMonths": 12,       # before withdrawals / borrowing (policy, Phase 3)
        "inactiveAfterMonths": 3,
        "reminderDay": 25,             # savings_reminder on/after this day if the month is below minimum
        "minimumAppliesTo": {"individual": True, "institution": True, "child": False},
    },
    "reminders": {
        "enabled": True,
        "runAtHour": 8,                # Africa/Kampala; the daily obligations pass runs at/after this hour
        "subscriptionDue": True,
        "subscriptionOverdue": True,
        "savingsReminder": True,
        "contributionMissed": True,
    },
    "eligibility": {
        "nationalities": "any",        # "any" or a list of ISO 3166 alpha-2 codes
        "minAgeYears": 18,
        "requirePhanerooMembership": False,
        "idTypesUganda": ["NATIONAL_ID"],
        "idTypesForeign": ["PASSPORT"],
        "requireAdminApproval": True,
    },
    "terms": {"version": "2026-11", "rulesUrl": "", "privacyUrl": "", "membershipTermsUrl": ""},
    "children": {"adultAgeYears": 18, "noticeDaysBeforeAdult": 60, "withdrawalsAllowed": False},
    "institutions": {"defaultApprovalsRequired": 2},
    "finance": {
        # Collections dashboard: one row per financial category, read from these GL accounts
        # (Fineract journal entries are the source of truth). `purposes` are payments_intents
        # purposes used for the channel split and the GL-vs-gateway check.
        "categories": [
            {"key": "joining_fee", "label": "Joining fees", "glCodes": ["4110"], "purposes": ["joining_fee"]},
            {"key": "annual_subscription", "label": "Annual subscriptions", "glCodes": ["4120"],
             "purposes": ["annual_subscription"]},
            {"key": "share_capital", "label": "Share capital", "glCodes": ["3110", "3120"],
             "purposes": ["share_purchase"]},
            {"key": "member_savings", "label": "Member savings", "glCodes": ["2110"], "purposes": ["savings_deposit"]},
            {"key": "children_savings", "label": "Children's savings", "glCodes": ["2120"],
             "purposes": ["child_savings_deposit"]},
            {"key": "institution_savings", "label": "Institutional savings", "glCodes": ["2130"],
             "purposes": ["institution_savings_deposit"]},
        ],
        "interestExpenseGlCodes": ["5110", "5120", "5130"],
    },
    "fineract": {
        # Filled in by deploy/finance/zera/apply_zera.py for the tenant; null = feature not wired.
        "officeId": 1,
        "joiningFeeChargeId": None,
        "annualSubscriptionChargeId": None,
        "savingsProductId": None,          # created for every active member
        "childSavingsProductId": None,
        "institutionSavingsProductId": None,
        "shareProductIdOrdinary": None,
        "shareProductIdFounder": None,
        "legalFormPerson": 1,
        "legalFormEntity": 2,
        "paymentTypeIds": {"mtn": None, "airtel": None, "bank": None, "card": None},
    },
}


class SchemeValidationError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# ---------------------------------------------------------------- validation rules
# path (dot separated, "*" matches any key) -> rule. Paths without a rule are type-checked against
# DEFAULTS. Keys that are not in DEFAULTS are refused when they appear in an update (typos).

def _int(lo, hi):
    return {"type": "int", "min": lo, "max": hi}


_URL = {"type": "url"}
_ID = {"type": "id"}
_BOOL = {"type": "bool"}

RULES: dict[str, dict] = {
    "brand.name": {"type": "str", "min": 1, "max": 80},
    "brand.short": {"type": "str", "min": 1, "max": 20},
    "brand.currency": {"type": "str", "pattern": r"^[A-Z]{3}$"},
    "fees.joiningFee": _int(0, 10_000_000),
    "fees.annualSubscription": _int(0, 10_000_000),
    "fees.renewalMonths": _int(1, 60),
    "fees.graceDays": _int(0, 365),
    "fees.reminderDaysBefore": _int(0, 90),
    "fees.firstSubscriptionAtJoining": _BOOL,
    "fees.appliesTo.*": _BOOL,
    "shares.unitPrice": _int(1, 100_000_000),
    "shares.minSharesForMembership": _int(0, 1_000_000),
    "shares.maxShares.ordinary": _int(1, 10_000_000),
    "shares.maxShares.founder": _int(1, 10_000_000),
    "shares.nearLimitPercent": _int(1, 100),
    "savings.monthlyMinimum": _int(0, 100_000_000),
    "savings.eligibilityMonths": _int(0, 120),
    "savings.inactiveAfterMonths": _int(1, 60),
    "savings.reminderDay": _int(1, 28),
    "savings.minimumAppliesTo.*": _BOOL,
    "reminders.enabled": _BOOL,
    "reminders.runAtHour": _int(0, 23),
    "reminders.subscriptionDue": _BOOL,
    "reminders.subscriptionOverdue": _BOOL,
    "reminders.savingsReminder": _BOOL,
    "reminders.contributionMissed": _BOOL,
    "eligibility.nationalities": {"type": "nationalities"},
    "eligibility.minAgeYears": _int(0, 120),
    "eligibility.requirePhanerooMembership": _BOOL,
    "eligibility.idTypesUganda": {"type": "strlist", "pattern": r"^[A-Z_]{2,40}$"},
    "eligibility.idTypesForeign": {"type": "strlist", "pattern": r"^[A-Z_]{2,40}$"},
    "eligibility.requireAdminApproval": _BOOL,
    "terms.version": {"type": "str", "min": 1, "max": 40},
    "terms.rulesUrl": _URL,
    "terms.privacyUrl": _URL,
    "terms.membershipTermsUrl": _URL,
    "children.adultAgeYears": _int(14, 25),
    "children.noticeDaysBeforeAdult": _int(0, 365),
    "children.withdrawalsAllowed": _BOOL,
    "institutions.defaultApprovalsRequired": _int(1, 10),
    "finance.categories": {"type": "categories"},
    "finance.interestExpenseGlCodes": {"type": "strlist", "pattern": r"^[0-9A-Za-z.-]{1,20}$"},
    "fineract.officeId": _ID,
    "fineract.joiningFeeChargeId": _ID,
    "fineract.annualSubscriptionChargeId": _ID,
    "fineract.savingsProductId": _ID,
    "fineract.childSavingsProductId": _ID,
    "fineract.institutionSavingsProductId": _ID,
    "fineract.shareProductIdOrdinary": _ID,
    "fineract.shareProductIdFounder": _ID,
    "fineract.legalFormPerson": _int(1, 2),
    "fineract.legalFormEntity": _int(1, 2),
    "fineract.paymentTypeIds.*": _ID,
}


def _rule_for(path: str):
    if path in RULES:
        return RULES[path]
    parent = path.rsplit(".", 1)[0] + ".*" if "." in path else None
    return RULES.get(parent) if parent else None


def _check(path: str, value, rule: dict, errors: list[str]):
    t = rule["type"]
    if t == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(f"{path} must be a whole number")
        elif not rule["min"] <= value <= rule["max"]:
            errors.append(f"{path} must be between {rule['min']:,} and {rule['max']:,}")
    elif t == "bool":
        if not isinstance(value, bool):
            errors.append(f"{path} must be true or false")
    elif t == "str":
        if not isinstance(value, str):
            errors.append(f"{path} must be text")
        elif "pattern" in rule and not re.fullmatch(rule["pattern"], value):
            errors.append(f"{path} has an invalid format")
        elif not rule.get("min", 0) <= len(value.strip()) <= rule.get("max", 10_000):
            errors.append(f"{path} must be {rule.get('min', 0)}-{rule.get('max')} characters")
    elif t == "url":
        if not isinstance(value, str) or (value and not re.fullmatch(r"https://[^\s<>\"']{3,500}", value)):
            errors.append(f"{path} must be empty or an https:// link")
    elif t == "id":
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 1):
            errors.append(f"{path} must be empty or a positive Fineract id")
    elif t == "strlist":
        if not isinstance(value, list) or not all(isinstance(v, str) and re.fullmatch(rule["pattern"], v) for v in value):
            errors.append(f"{path} must be a list of codes")
        elif len(value) > 50:
            errors.append(f"{path} has too many entries")
    elif t == "nationalities":
        ok = value == "any" or (isinstance(value, list) and value
                                and all(isinstance(v, str) and re.fullmatch(r"[A-Z]{2}", v) for v in value))
        if not ok:
            errors.append(f'{path} must be "any" or a list of 2-letter country codes')
    elif t == "categories":
        _check_categories(path, value, errors)


def _check_categories(path: str, value, errors: list[str]):
    if not isinstance(value, list) or not 1 <= len(value) <= 30:
        errors.append(f"{path} must be a list of 1-30 categories")
        return
    keys = set()
    for i, c in enumerate(value):
        p = f"{path}[{i}]"
        if not isinstance(c, dict) or set(c) - {"key", "label", "glCodes", "purposes"}:
            errors.append(f"{p} must have only key, label, glCodes, purposes")
            continue
        if not isinstance(c.get("key"), str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", c["key"]):
            errors.append(f"{p}.key must be lower_snake_case")
        elif c["key"] in keys:
            errors.append(f"{p}.key '{c['key']}' is repeated")
        else:
            keys.add(c["key"])
        _check(f"{p}.label", c.get("label"), {"type": "str", "min": 1, "max": 60}, errors)
        _check(f"{p}.glCodes", c.get("glCodes"), {"type": "strlist", "pattern": r"^[0-9A-Za-z.-]{1,20}$"}, errors)
        if not c.get("glCodes"):
            errors.append(f"{p}.glCodes needs at least one GL code")
        _check(f"{p}.purposes", c.get("purposes", []), {"type": "strlist", "pattern": r"^[a-z_]{2,40}$"}, errors)


def _walk(cfg: dict, defaults: dict, prefix: str, errors: list[str]):
    for k, v in cfg.items():
        path = f"{prefix}{k}"
        rule = _rule_for(path)
        if rule:
            _check(path, v, rule, errors)
        elif isinstance(defaults.get(k), dict):
            if not isinstance(v, dict):
                errors.append(f"{path} must be an object")
            else:
                _walk(v, defaults[k], path + ".", errors)
        elif k in defaults and defaults[k] is not None and type(v) is not type(defaults[k]):
            errors.append(f"{path} has the wrong type")


def unknown_keys(update: dict, defaults: dict | None = None, prefix: str = "") -> list[str]:
    """Paths in `update` that are not scheme settings (catches typos in an update)."""
    defaults = DEFAULTS if defaults is None else defaults
    out = []
    for k, v in (update or {}).items():
        path = f"{prefix}{k}"
        wildcard = f"{prefix}*" in RULES
        if k not in defaults and not wildcard:
            out.append(path)
        elif path not in RULES and not wildcard and isinstance(v, dict) and isinstance(defaults.get(k), dict):
            out += unknown_keys(v, defaults[k], path + ".")
    return out


def validate(cfg: dict) -> list[str]:
    """All problems with a full (merged) config; [] when valid."""
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["config must be an object"]
    _walk(cfg, DEFAULTS, "", errors)
    shares = cfg.get("shares") or {}
    mx = shares.get("maxShares") or {}
    mn = shares.get("minSharesForMembership")
    for kind in ("ordinary", "founder"):
        if isinstance(mn, int) and isinstance(mx.get(kind), int) and mn > mx[kind]:
            errors.append(f"shares.minSharesForMembership ({mn}) is above the {kind} limit ({mx[kind]})")
    fees = cfg.get("fees") or {}
    if isinstance(fees.get("reminderDaysBefore"), int) and isinstance(fees.get("renewalMonths"), int) \
            and fees["reminderDaysBefore"] > fees["renewalMonths"] * 28:
        errors.append("fees.reminderDaysBefore must be shorter than the renewal period")
    return errors


def diff(before, after, prefix: str = "") -> list[dict]:
    """Leaf-level changes [{path, from, to}] between two configs (lists compared whole)."""
    out = []
    if isinstance(before, dict) and isinstance(after, dict):
        for k in sorted(set(before) | set(after)):
            out += diff(before.get(k), after.get(k), f"{prefix}{k}.")
        return out
    if before != after:
        out.append({"path": prefix.rstrip("."), "from": before, "to": after})
    return out


# ---------------------------------------------------------------- storage

_lock = threading.Lock()
_cache: dict | None = None


def _path() -> str:
    return os.environ.get("SCHEME_CONFIG", "/data/scheme.json")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def get() -> dict:
    """The effective scheme config (a copy; mutate via save())."""
    global _cache
    with _lock:
        if _cache is None:
            try:
                with open(_path()) as f:
                    _cache = _merge(DEFAULTS, json.load(f))
            except FileNotFoundError:
                _cache = copy.deepcopy(DEFAULTS)
        return copy.deepcopy(_cache)


def preview(update: dict) -> tuple[dict, list[str]]:
    """(merged config, errors) for `update` without saving anything."""
    if not isinstance(update, dict):
        return get(), ["update must be an object"]
    current = get()
    merged = _merge(current, update)
    errors = [f"{p} is not a scheme setting" for p in unknown_keys(update)]
    errors += validate(merged)
    if merged["brand"].get("currency") != current["brand"].get("currency"):
        errors.append("brand.currency cannot be changed: every account and ledger entry is in "
                      f"{current['brand'].get('currency')}")
    return merged, errors


def save(update: dict) -> dict:
    """Merge `update` into the stored config, validate, and persist atomically."""
    global _cache
    merged, errors = preview(update)
    if errors:
        raise SchemeValidationError(errors)
    tmp = _path() + ".tmp"
    with _lock:
        with open(tmp, "w") as f:
            json.dump(merged, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _path())
        _cache = merged
    return copy.deepcopy(merged)


def reset_cache() -> None:  # tests
    global _cache
    with _lock:
        _cache = None
