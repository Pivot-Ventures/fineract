"""Airtel Money (Airtel Africa Open API) Collections.

Flow: OAuth2 client-credentials token (POST /auth/oauth2/token) -> POST /merchant/v1/payments/ with our
own transaction id -> the member approves with their Airtel Money PIN -> GET /standard/v1/payments/{id}
returns TS (success) | TF (failed) | TIP (in progress) | TA (ambiguous, keep asking).
Callbacks may carry a `hash` (HMAC-SHA256, base64) when "callback authentication" is enabled for the
app in the Airtel portal; it is verified when AIRTEL_CALLBACK_HMAC_KEY is set. Either way the status
is re-queried before anything is posted.

Env (see docs/zera/payments.md):
  PAYMENTS_AIRTEL_MODE        mock | sandbox | live
  AIRTEL_BASE_URL             default sandbox https://openapiuat.airtel.africa, live https://openapi.airtel.africa
  AIRTEL_CLIENT_ID, AIRTEL_CLIENT_SECRET
  AIRTEL_COUNTRY, AIRTEL_CURRENCY   default UG / UGX
  AIRTEL_CALLBACK_HMAC_KEY    optional; when set, callbacks without a valid hash are rejected
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time

import httpx

from .base import (DEFAULT_TIMEOUT, FAILED, PENDING, SUCCEEDED, CallbackRejected, Initiated, IntentView, Provider,
                   ProviderError, ProviderStatus, env, require, to_int_amount)

log = logging.getLogger("gateway.payments.airtel")

URLS = {"sandbox": "https://openapiuat.airtel.africa", "live": "https://openapi.airtel.africa"}
STATUS = {"TS": SUCCEEDED, "TF": FAILED, "TE": FAILED, "TIP": PENDING, "TA": PENDING}


def signature(key: str, transaction: dict) -> str:
    """HMAC-SHA256 over the compact JSON of the callback's `transaction` object, base64-encoded."""
    msg = json.dumps(transaction, separators=(",", ":"), sort_keys=False).encode()
    return base64.b64encode(hmac.new(key.encode(), msg, hashlib.sha256).digest()).decode()


class AirtelProvider(Provider):
    channel = "airtel"
    supports_listing = False

    def __init__(self, mode: str, transport: httpx.AsyncBaseTransport | None = None, **overrides):
        self.mode = mode
        self.name = f"airtel:{mode}"
        get = lambda k, d="": overrides.get(k, env(k, d))  # noqa: E731
        self.base_url = get("AIRTEL_BASE_URL", URLS[mode]).rstrip("/")
        self.client_id = overrides.get("AIRTEL_CLIENT_ID") or require("AIRTEL_CLIENT_ID")
        self.client_secret = overrides.get("AIRTEL_CLIENT_SECRET") or require("AIRTEL_CLIENT_SECRET")
        self.country = get("AIRTEL_COUNTRY", "UG")
        self.currency = get("AIRTEL_CURRENCY", "UGX")
        self.hmac_key = get("AIRTEL_CALLBACK_HMAC_KEY", "")
        self.expire_after = int(get("AIRTEL_EXPIRE_SECONDS", "900"))
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=DEFAULT_TIMEOUT, transport=transport)
        self._token: str | None = None
        self._token_until = 0.0

    async def close(self):
        await self._client.aclose()

    def currency_for(self, intent: IntentView) -> str:
        return self.currency

    def assign_ref(self, intent: IntentView) -> str:
        # Airtel transaction ids: alphanumeric, unique per merchant.
        return f"ZCSA{secrets.token_hex(8).upper()}"

    async def _bearer(self) -> str:
        if self._token and time.monotonic() < self._token_until:
            return self._token
        try:
            res = await self._client.post("/auth/oauth2/token", json={
                "client_id": self.client_id, "client_secret": self.client_secret, "grant_type": "client_credentials"})
        except httpx.HTTPError as exc:
            raise ProviderError(f"Airtel token request failed: {exc.__class__.__name__}") from exc
        if res.status_code != 200:
            raise ProviderError(f"Airtel token rejected: HTTP {res.status_code}", definite=True)
        data = res.json()
        self._token = data["access_token"]
        self._token_until = time.monotonic() + max(30, int(data.get("expires_in", 180)) - 30)
        return self._token

    async def _headers(self) -> dict:
        return {"Authorization": f"Bearer {await self._bearer()}", "X-Country": self.country,
                "X-Currency": self.currency, "Accept": "*/*"}

    async def initiate(self, intent: IntentView) -> Initiated:
        ref = intent.provider_ref or self.assign_ref(intent)
        msisdn = (intent.payer or "").lstrip("+")
        if msisdn.startswith("256"):
            msisdn = msisdn[3:]          # Airtel wants the national number without the country code
        body = {
            "reference": intent.reference,
            "subscriber": {"country": self.country, "currency": self.currency, "msisdn": msisdn},
            "transaction": {"amount": intent.amount, "country": self.country, "currency": self.currency, "id": ref},
        }
        try:
            res = await self._client.post("/merchant/v1/payments/", json=body, headers=await self._headers())
        except httpx.HTTPError as exc:
            log.warning("Airtel payment %s: %s", ref, exc.__class__.__name__)
            return Initiated(provider_ref=ref, status=PENDING)
        if res.status_code >= 500:
            return Initiated(provider_ref=ref, status=PENDING)
        try:
            data = res.json()
        except ValueError:
            data = {}
        st = data.get("status") or {}
        if res.status_code == 200 and st.get("success") is not False:
            return Initiated(provider_ref=ref, status=PENDING,
                             instructions={"message": "Approve the payment on your phone with your Airtel Money PIN."})
        log.info("Airtel payment %s refused: HTTP %s code %s", ref, res.status_code, st.get("response_code") or st.get("code"))
        return Initiated(provider_ref=ref, status=FAILED,
                         reason="Airtel Money refused the request. Check the number and try again.")

    async def status(self, provider_ref: str) -> ProviderStatus:
        try:
            res = await self._client.get(f"/standard/v1/payments/{provider_ref}", headers=await self._headers())
        except httpx.HTTPError as exc:
            raise ProviderError(f"Airtel status unreachable: {exc.__class__.__name__}") from exc
        if res.status_code >= 500:
            raise ProviderError(f"Airtel status HTTP {res.status_code}")
        try:
            data = res.json()
        except ValueError as exc:
            raise ProviderError("Airtel status: bad JSON") from exc
        if res.status_code == 404:
            return ProviderStatus(FAILED, reason="Airtel has no record of this request.", raw_minimal={"http": 404})
        txn = (data.get("data") or {}).get("transaction") or {}
        code = str(txn.get("status") or "").upper()
        status = STATUS.get(code, PENDING)
        # Airtel's enquiry does not echo the amount; the router compares what it can (reference/id).
        return ProviderStatus(
            status=status, amount=to_int_amount(txn.get("amount")) if txn.get("amount") is not None else None,
            currency=self.currency, provider_txn_id=txn.get("airtel_money_id"), reference=txn.get("id"),
            reason=("The payment was declined or timed out on the phone." if status == FAILED else None),
            raw_minimal={"status": code, "message": str(txn.get("message") or "")[:80],
                         "airtel_money_id": txn.get("airtel_money_id")})

    async def verify_callback(self, headers: dict, body: bytes, client_ip: str) -> str:
        try:
            data = json.loads(body or b"{}")
        except ValueError as exc:
            raise CallbackRejected("bad json") from exc
        txn = data.get("transaction") if isinstance(data, dict) else None
        if not isinstance(txn, dict) or not txn.get("id"):
            raise CallbackRejected("no transaction id")
        if self.hmac_key:
            given = str(data.get("hash") or headers.get("x-signature") or "")
            if not given or not hmac.compare_digest(given, signature(self.hmac_key, txn)):
                raise CallbackRejected("bad signature")
        return str(txn["id"])
