"""Bank transfer: the member pays into the Scheme's bank account quoting the intent's reference.

There is no bank API call. `initiate` returns the account details and the unique `ZCS-XXXXXX`
reference; the intent stays pending until Reconciliation (WS-C) matches a bank statement line and
calls `app.routers.payments.mark_bank_confirmed(intent_id, statement_line_ref, staff)`, which marks it
succeeded and posts it.

Env:
  PAYMENTS_BANK_MODE   mock | sandbox | live (only changes the provider name; behaviour is identical)
  BANK_ACCOUNT_NAME, BANK_ACCOUNT_NO, BANK_NAME, BANK_BRANCH, BANK_SWIFT
  BANK_EXPIRE_DAYS     default 14
"""

from __future__ import annotations

from .base import PENDING, Initiated, IntentView, Provider, ProviderStatus, env


class BankTransferProvider(Provider):
    channel = "bank"
    supports_listing = False

    def __init__(self, mode: str = "mock", **overrides):
        self.mode = mode
        self.name = f"bank:{mode}"
        get = lambda k, d="": overrides.get(k, env(k, d))  # noqa: E731
        self.account = {
            "accountName": get("BANK_ACCOUNT_NAME", "Zera Covenant Scheme"),
            "accountNo": get("BANK_ACCOUNT_NO", ""),
            "bank": get("BANK_NAME", ""),
            "branch": get("BANK_BRANCH", ""),
            "swift": get("BANK_SWIFT", ""),
        }
        if mode == "live" and not (self.account["accountNo"] and self.account["bank"]):
            raise RuntimeError("PAYMENTS_BANK_MODE=live needs BANK_ACCOUNT_NO and BANK_NAME")
        self.expire_after = int(get("BANK_EXPIRE_DAYS", "14")) * 86400

    async def initiate(self, intent: IntentView) -> Initiated:
        return Initiated(provider_ref=None, status=PENDING, instructions={
            **self.account, "reference": intent.reference, "amount": intent.amount, "currency": intent.currency,
            "message": (f"Pay exactly {intent.currency} {intent.amount:,} and write {intent.reference} as the "
                        "payment reference/narration. Your payment is confirmed when the bank statement is "
                        "reconciled, usually within one working day."),
        })

    async def status(self, provider_ref: str) -> ProviderStatus:
        # Only reconciliation confirms bank transfers.
        return ProviderStatus(PENDING)
