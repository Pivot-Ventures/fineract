"""Deterministic in-process provider for tests and demos (the default mode for every channel).

Outcome by payer (msisdn or email):
  ends in 000 -> failed     ends in 999 -> stays pending (then the poller expires it)
  ends in 555 -> reversed   anything else -> succeeded on the first status check
Tests can force an outcome with `set_outcome(provider_ref, status, amount=None)`.
Callbacks are authenticated with header X-Mock-Signature = hex HMAC-SHA256(MOCK_CALLBACK_SECRET, body).
Never enable in production: `configure` refuses mock mode when PAYMENTS_REQUIRE_LIVE=true.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets

from .base import (FAILED, PENDING, REVERSED, SUCCEEDED, CallbackRejected, Initiated, IntentView, Provider,
                   ProviderStatus, TxnLine, env)


class MockProvider(Provider):
    supports_listing = True
    mode = "mock"

    def __init__(self, channel: str, expire_after: int | None = None):
        self.channel = channel
        self.name = f"{channel}:mock"
        self.secret = env("MOCK_CALLBACK_SECRET", "mock-callback-secret")
        self.expire_after = expire_after or {"card": 7200, "bank": 14 * 86400}.get(channel, 900)
        self.requests: dict[str, dict] = {}
        self.forced: dict[str, dict] = {}
        self.status_calls = 0

    def assign_ref(self, intent: IntentView) -> str | None:
        return None if self.channel == "bank" else f"MOCK-{self.channel.upper()}-{secrets.token_hex(6).upper()}"

    async def initiate(self, intent: IntentView) -> Initiated:
        if self.channel == "bank":
            from .bank import BankTransferProvider
            return await BankTransferProvider("mock").initiate(intent)
        ref = intent.provider_ref or self.assign_ref(intent)
        self.requests[ref] = {"amount": intent.amount, "currency": intent.currency, "payer": intent.payer or "",
                              "reference": intent.reference}
        res = Initiated(provider_ref=ref, status=PENDING,
                        instructions={"message": "Demo payment: no money moves."})
        if self.channel == "card":
            res.checkout_url = f"https://checkout.mock.invalid/pay/{ref}"
        return res

    def set_outcome(self, provider_ref: str, status: str, amount: int | None = None, currency: str | None = None):
        self.forced[provider_ref] = {"status": status, "amount": amount, "currency": currency}

    async def status(self, provider_ref: str) -> ProviderStatus:
        self.status_calls += 1
        req = self.requests.get(provider_ref)
        forced = self.forced.get(provider_ref)
        if not req and not forced:
            return ProviderStatus(FAILED, reason="Unknown request.")
        req = req or {}
        payer = req.get("payer", "")
        if forced:
            status = forced["status"]
        elif payer.endswith("000"):
            status = FAILED
        elif payer.endswith("999"):
            status = PENDING
        elif payer.endswith("555"):
            status = REVERSED
        else:
            status = SUCCEEDED
        amount = (forced or {}).get("amount") or req.get("amount")
        currency = (forced or {}).get("currency") or req.get("currency")
        return ProviderStatus(status=status, amount=amount, currency=currency, payer=payer,
                              provider_txn_id=f"TX{provider_ref[-8:]}", reference=req.get("reference"),
                              reason="Declined (demo)." if status == FAILED else None,
                              raw_minimal={"status": status})

    def sign(self, body: bytes) -> str:
        return hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()

    async def verify_callback(self, headers: dict, body: bytes, client_ip: str) -> str:
        given = headers.get("x-mock-signature") or ""
        if not given or not hmac.compare_digest(given, self.sign(body)):
            raise CallbackRejected("bad signature")
        try:
            ref = json.loads(body).get("ref")
        except (ValueError, AttributeError) as exc:
            raise CallbackRejected("bad json") from exc
        if not ref:
            raise CallbackRejected("no ref")
        return str(ref)

    async def list_transactions(self, start: str, end: str) -> list[TxnLine]:
        out = []
        for ref, req in self.requests.items():
            st = await self.status(ref)
            out.append(TxnLine(provider_ref=ref, provider_txn_id=st.provider_txn_id, reference=req["reference"],
                               amount=req["amount"], currency=req["currency"], status=st.status,
                               payer=req["payer"], occurred_at=None))
        return out
