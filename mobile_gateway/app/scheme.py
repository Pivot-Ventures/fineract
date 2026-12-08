"""Scheme rules (fees, shares, savings, eligibility) and the Fineract ids they map to.

Read from the JSON file at SCHEME_CONFIG (default /data/scheme.json), editable from Desk ->
Scheme settings (PUT /v1/admin/scheme-config), so changing a fee needs no software change.
Missing keys fall back to DEFAULTS (Zera Covenant Scheme scope v1.0, 23 Nov 2026).
Amounts are whole UGX. Fineract ids are null until scripts in deploy/finance create the products.
"""

import copy
import json
import os
import threading

DEFAULTS: dict = {
    "brand": {"name": "Zera Covenant Scheme", "short": "Zera", "currency": "UGX"},
    "fees": {
        "joiningFee": 50000,           # one-time, Fineract client charge
        "annualSubscription": 20000,   # raised each renewal date by a gateway job
        "renewalMonths": 12,
        "graceDays": 30,
    },
    "shares": {
        "unitPrice": 50000,
        "minSharesForMembership": 1,
        "maxShares": {"ordinary": 100, "founder": 100},
    },
    "savings": {
        "monthlyMinimum": 20000,
        "eligibilityMonths": 12,       # before withdrawals / borrowing (policy, Phase 3)
        "inactiveAfterMonths": 3,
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
    "fineract": {
        # Filled in by deploy/finance/apply_config.py for the tenant; null = feature not wired.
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

_lock = threading.Lock()
_cache: dict | None = None


def _path() -> str:
    return os.environ.get("SCHEME_CONFIG", "/data/scheme.json")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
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


def save(update: dict) -> dict:
    """Merge `update` into the stored config and persist atomically."""
    global _cache
    merged = _merge(get(), update)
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
