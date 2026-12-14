"""Card payments (Visa / Mastercard, local and international) through a hosted checkout.

No card data ever touches the gateway or the app: the member is sent to the provider's hosted page
(PCI DSS SAQ-A). The gateway only sees references and the verified result.

The card provider is pluggable: CARD_PROVIDER picks a class from CARD_PROVIDERS. Flutterwave
Standard (v3) is implemented. To add Pesapal or DPO, write a Provider subclass with the same four
methods (see docs/zera/payments.md, "Adding a card provider") and register it here.

Flutterwave env:
  PAYMENTS_CARD_MODE         mock | sandbox | live
  CARD_PROVIDER              flutterwave (default)
  FLW_BASE_URL               default https://api.flutterwave.com (sandbox uses test keys on the same host)
  FLW_SECRET_KEY             FLWSECK_TEST-... in sandbox, FLWSECK-... live
  FLW_WEBHOOK_HASH           the "secret hash" set in the Flutterwave dashboard; sent back as verif-hash
  CARD_REDIRECT_URL          where Flutterwave returns the member after paying (the app's payment result page)
  CARD_PAYMENT_OPTIONS       default "card"
"""

from __future__ import annotations

import hmac
import json
import logging

import httpx

from .base import (DEFAULT_TIMEOUT, FAILED, PENDING, REVERSED, SUCCEEDED, CallbackRejected, Initiated, IntentView,
                   Provider, ProviderError, ProviderStatus, TxnLine, env, require, to_int_amount)

log = logging.getLogger("gateway.payments.card")

FLW_STATUS = {"successful": SUCCEEDED, "failed": FAILED, "cancelled": FAILED, "pending": PENDING,
              "reversed": REVERSED, "refunded": REVERSED}


class FlutterwaveProvider(Provider):
    channel = "card"
    supports_listing = True

    def __init__(self, mode: str, transport: httpx.AsyncBaseTransport | None = None, **overrides):
        self.mode = mode
        self.name = f"flutterwave:{mode}"
        get = lambda k, d="": overrides.get(k, env(k, d))  # noqa: E731
        self.base_url = get("FLW_BASE_URL", "https://api.flutterwave.com").rstrip("/")
        self.secret_key = overrides.get("FLW_SECRET_KEY") or require("FLW_SECRET_KEY")
        if mode == "live" and "TEST" in self.secret_key.upper():
            raise RuntimeError("PAYMENTS_CARD_MODE=live with a Flutterwave test key")
        if mode == "sandbox" and "TEST" not in self.secret_key.upper():
            raise RuntimeError("PAYMENTS_CARD_MODE=sandbox needs a Flutterwave TEST secret key")
        self.webhook_hash = overrides.get("FLW_WEBHOOK_HASH") or require("FLW_WEBHOOK_HASH")
        self.redirect_url = overrides.get("CARD_REDIRECT_URL") or require("CARD_REDIRECT_URL")
        self.payment_options = get("CARD_PAYMENT_OPTIONS", "card")
        self.title = get("CARD_CHECKOUT_TITLE", "Zera Covenant Scheme")
        self.expire_after = int(get("CARD_EXPIRE_SECONDS", str(2 * 3600)))
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=DEFAULT_TIMEOUT, transport=transport,
                                         headers={"Authorization": f"Bearer {self.secret_key}"})
        self._ids: dict[str, int] = {}   # tx_ref -> Flutterwave transaction id, learnt from webhooks

    async def close(self):
        await self._client.aclose()

    def assign_ref(self, intent: IntentView) -> str:
        # tx_ref: our reference. Verification checks the provider echoes it back unchanged.
        return intent.reference

    async def initiate(self, intent: IntentView) -> Initiated:
        tx_ref = intent.provider_ref or intent.reference
        body = {
            "tx_ref": tx_ref, "amount": intent.amount, "currency": intent.currency,
            "redirect_url": self.redirect_url, "payment_options": self.payment_options,
            "customer": {"email": intent.payer or ""},
            "customizations": {"title": self.title, "description": f"{intent.description} {intent.reference}"},
            "meta": {"intent": intent.id},
        }
        try:
            res = await self._client.post("/v3/payments", json=body)
        except httpx.HTTPError as exc:
            raise ProviderError(f"Flutterwave unreachable: {exc.__class__.__name__}") from exc
        try:
            data = res.json()
        except ValueError:
            data = {}
        link = (data.get("data") or {}).get("link")
        if res.status_code == 200 and data.get("status") == "success" and link:
            return Initiated(provider_ref=tx_ref, status=PENDING, checkout_url=link,
                             instructions={"message": "Complete the card payment on the secure payment page."})
        if res.status_code >= 500:
            raise ProviderError(f"Flutterwave HTTP {res.status_code}")
        # No checkout link means no payment can happen against this tx_ref.
        return Initiated(provider_ref=tx_ref, status=FAILED, reason="The card payment page could not be opened.")

    def _status_from(self, d: dict) -> ProviderStatus:
        st = str(d.get("status") or "").lower()
        status = FLW_STATUS.get(st, PENDING)
        return ProviderStatus(
            status=status, amount=to_int_amount(d.get("amount")), currency=d.get("currency"),
            payer=(d.get("customer") or {}).get("email"), provider_txn_id=str(d["id"]) if d.get("id") else None,
            reference=d.get("tx_ref"),
            reason="The card payment was not completed." if status == FAILED else None,
            raw_minimal={"status": st, "id": d.get("id"), "flw_ref": d.get("flw_ref"),
                         "charged_amount": d.get("charged_amount"), "app_fee": d.get("app_fee"),
                         "payment_type": d.get("payment_type")})

    async def status(self, provider_ref: str) -> ProviderStatus:
        """Verify by tx_ref (our reference). Flutterwave answers 'No transaction was found' until the
        member submits the checkout form, which is still pending for us. When a webhook told us
        Flutterwave's transaction id, verify by id (the documented check) instead."""
        if provider_ref in self._ids:
            return await self.verify_by_id(str(self._ids[provider_ref]))
        try:
            res = await self._client.get("/v3/transactions/verify_by_reference", params={"tx_ref": provider_ref})
        except httpx.HTTPError as exc:
            raise ProviderError(f"Flutterwave verify unreachable: {exc.__class__.__name__}") from exc
        if res.status_code >= 500:
            raise ProviderError(f"Flutterwave verify HTTP {res.status_code}")
        data = res.json() if res.content else {}
        if res.status_code != 200 or data.get("status") != "success":
            return ProviderStatus(PENDING, raw_minimal={"http": res.status_code})
        return self._status_from(data.get("data") or {})

    async def verify_by_id(self, transaction_id: str) -> ProviderStatus:
        """GET /v3/transactions/{id}/verify (used for webhooks, which carry Flutterwave's id)."""
        try:
            res = await self._client.get(f"/v3/transactions/{int(transaction_id)}/verify")
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"Flutterwave verify failed: {exc.__class__.__name__}") from exc
        if res.status_code != 200:
            raise ProviderError(f"Flutterwave verify HTTP {res.status_code}", definite=res.status_code < 500)
        return self._status_from((res.json() or {}).get("data") or {})

    async def verify_callback(self, headers: dict, body: bytes, client_ip: str) -> str:
        given = headers.get("verif-hash") or ""
        if not given or not hmac.compare_digest(given, self.webhook_hash):
            raise CallbackRejected("bad verif-hash")
        try:
            data = json.loads(body or b"{}")
        except ValueError as exc:
            raise CallbackRejected("bad json") from exc
        d = data.get("data") if isinstance(data, dict) else None
        tx_ref = (d or {}).get("tx_ref") or (data or {}).get("txRef")
        if not tx_ref:
            raise CallbackRejected("no tx_ref")
        try:
            if (d or {}).get("id") is not None and len(self._ids) < 10000:
                self._ids[str(tx_ref)] = int(d["id"])
        except (TypeError, ValueError):
            pass
        return str(tx_ref)

    async def list_transactions(self, start: str, end: str) -> list[TxnLine]:
        lines: list[TxnLine] = []
        page = 1
        while page <= 50:
            try:
                res = await self._client.get("/v3/transactions", params={"from": start, "to": end, "page": page})
            except httpx.HTTPError as exc:
                raise ProviderError(f"Flutterwave list unreachable: {exc.__class__.__name__}") from exc
            if res.status_code != 200:
                raise ProviderError(f"Flutterwave list HTTP {res.status_code}")
            data = res.json()
            for d in data.get("data") or []:
                s = self._status_from(d)
                lines.append(TxnLine(provider_ref=d.get("tx_ref"), provider_txn_id=s.provider_txn_id,
                                     reference=d.get("tx_ref"), amount=s.amount or 0, currency=d.get("currency") or "",
                                     status=s.status, payer=s.payer, occurred_at=d.get("created_at"),
                                     narration=d.get("narration"), raw_minimal=s.raw_minimal))
            info = (data.get("meta") or {}).get("page_info") or {}
            if not info or page >= int(info.get("total_pages") or 1):
                break
            page += 1
        return lines


CARD_PROVIDERS: dict[str, type[Provider]] = {"flutterwave": FlutterwaveProvider}


def build_card_provider(mode: str, transport=None, **overrides) -> Provider:
    name = (overrides.pop("CARD_PROVIDER", None) or env("CARD_PROVIDER", "flutterwave")).lower()
    cls = CARD_PROVIDERS.get(name)
    if cls is None:
        raise RuntimeError(f"CARD_PROVIDER {name!r} is not one of {sorted(CARD_PROVIDERS)}")
    return cls(mode, transport=transport, **overrides)
