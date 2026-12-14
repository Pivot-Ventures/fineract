"""Provider adapter interface shared by every payment channel (MTN, Airtel, card, bank, mock).

An adapter only talks to its provider. It never touches Fineract or the intents table: the payments
router and posting.py decide what a provider answer means for the member's money.

Rules every adapter follows:
- every outbound call has a timeout (`Timeouts`), secrets come from the environment;
- `mode` is mock | sandbox | live; live is never a default (it needs an explicit env value);
- a callback is only a hint: `verify_callback` authenticates it and returns the provider reference,
  then the router re-queries `status()` before acting;
- phone numbers, emails and card data never go in logs (use `mask()`).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

MODES = ("mock", "sandbox", "live")

# Normalised provider statuses.
SUCCEEDED, PENDING, FAILED, REVERSED = "succeeded", "pending", "failed", "reversed"

DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=8.0)


class ProviderError(Exception):
    """A provider call failed. `definite` is True when the provider clearly refused the request
    (nothing was collected); False when the outcome is unknown (timeout, 5xx) and must be re-queried."""

    def __init__(self, message: str, definite: bool = False):
        super().__init__(message)
        self.message = message
        self.definite = definite


class CallbackRejected(Exception):
    """The callback failed authentication (signature, allowlist) or is malformed."""


class NotSupported(Exception):
    """The provider has no API for this (e.g. transaction listing): use statement import instead."""


@dataclass
class Initiated:
    provider_ref: str | None
    status: str = PENDING                    # pending | failed
    checkout_url: str | None = None          # card: hosted payment page
    instructions: dict | None = None         # bank: account + reference; mobile money: "approve on your phone"
    reason: str | None = None


@dataclass
class ProviderStatus:
    status: str                              # succeeded | pending | failed | reversed
    amount: int | None = None                # whole currency units as reported by the provider
    currency: str | None = None
    payer: str | None = None                 # msisdn / email as reported (never logged)
    provider_txn_id: str | None = None       # MTN financialTransactionId, Airtel airtel_money_id, Flutterwave id
    reference: str | None = None             # our reference echoed by the provider (card tx_ref), if any
    reason: str | None = None
    raw_minimal: dict = field(default_factory=dict)  # small, PII-free subset for the events log


@dataclass
class TxnLine:
    """One provider-side transaction for reconciliation (WS-C)."""
    provider_ref: str | None
    provider_txn_id: str | None
    reference: str | None
    amount: int
    currency: str
    status: str
    payer: str | None
    occurred_at: str | None                  # ISO 8601 as given by the provider
    narration: str | None = None
    raw_minimal: dict = field(default_factory=dict)


@dataclass
class IntentView:
    """What an adapter is told about an intent (a plain copy of the DB row's relevant columns)."""
    id: str
    reference: str
    amount: int
    currency: str
    channel: str
    payer: str | None
    purpose: str
    provider_ref: str | None = None
    description: str = ""

    @classmethod
    def from_row(cls, row: Any) -> "IntentView":
        return cls(id=row["id"], reference=row["reference"], amount=int(row["amount"]), currency=row["currency"],
                   channel=row["channel"], payer=row["payer_ref"], purpose=row["purpose"],
                   provider_ref=row["provider_ref"],
                   description=PURPOSE_LABELS.get(row["purpose"], "Payment"))


PURPOSE_LABELS = {
    "joining_fee": "Joining fee",
    "annual_subscription": "Annual subscription",
    "share_purchase": "Share purchase",
    "savings_deposit": "Savings deposit",
    "child_savings_deposit": "Child savings deposit",
    "institution_savings_deposit": "Institution savings deposit",
}


class Provider:
    """Base class. Subclasses set `channel`, `name`, `mode` and implement the async methods."""

    channel: str = ""
    name: str = ""
    mode: str = "mock"
    supports_listing: bool = False
    # Seconds after which an intent still pending is expired by the poller.
    expire_after: int = 15 * 60

    def currency_for(self, intent: IntentView) -> str:
        """Currency the provider will report for this intent (MTN's sandbox only accepts EUR)."""
        return intent.currency

    def assign_ref(self, intent: IntentView) -> str | None:
        """Provider reference chosen by us before the call, so a timed-out request can be re-queried.
        None when the provider assigns it (or there is none, as for bank transfers)."""
        return None

    async def initiate(self, intent: IntentView) -> Initiated:
        raise NotImplementedError

    async def status(self, provider_ref: str) -> ProviderStatus:
        raise NotImplementedError

    async def verify_callback(self, headers: dict, body: bytes, client_ip: str) -> str:
        """Authenticate a callback and return the provider reference it is about.
        Raise CallbackRejected if it is not authentic. Never trust its payment status."""
        raise CallbackRejected("callbacks not supported")

    async def list_transactions(self, start: str, end: str) -> list[TxnLine]:
        """Provider transactions between two ISO dates (inclusive). Raise NotSupported if no API."""
        raise NotSupported(f"{self.name} has no transaction listing API; import a statement file")

    async def close(self) -> None:
        return None


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def mode_for(channel: str) -> str:
    """PAYMENTS_<CHANNEL>_MODE: mock (default) | sandbox | live."""
    value = env(f"PAYMENTS_{channel.upper()}_MODE", "mock").lower() or "mock"
    if value not in MODES:
        raise RuntimeError(f"PAYMENTS_{channel.upper()}_MODE must be one of {MODES}")
    return value


def require(name: str) -> str:
    value = env(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value


def mask(value: str | None) -> str:
    """Mask an msisdn or email for API responses and logs."""
    v = (value or "").strip()
    if not v:
        return ""
    if "@" in v:
        local, _, domain = v.partition("@")
        return f"{local[:1]}•••@{domain}"
    digits = re.sub(r"\s", "", v)
    if len(digits) <= 5:
        return "•••"
    return digits[:6] + "•••" + digits[-3:] if len(digits) > 9 else digits[:2] + "•••" + digits[-2:]


def to_int_amount(value) -> int | None:
    """Provider amounts arrive as strings or floats. Whole units only; None if not a whole number."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return int(round(f)) if abs(f - round(f)) < 1e-6 else None
