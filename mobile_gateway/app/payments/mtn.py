"""MTN MoMo Collection API (Request to Pay).

Flow: POST /collection/v1_0/requesttopay with our own X-Reference-Id (UUID4) -> the member approves
on their phone -> GET /collection/v1_0/requesttopay/{ref} says SUCCESSFUL | FAILED | PENDING.
MTN callbacks (PUT or POST to X-Callback-Url) carry no signature, so they are only a hint: the
callback route checks the optional IP allowlist and then always re-queries the status.

Env (see docs/zera/payments.md):
  PAYMENTS_MTN_MODE          mock | sandbox | live
  MTN_BASE_URL               default sandbox https://sandbox.momodeveloper.mtn.com, live https://proxy.momoapi.mtn.com
  MTN_TARGET_ENVIRONMENT     sandbox | mtnuganda (live)
  MTN_SUBSCRIPTION_KEY       Collection product primary key (Ocp-Apim-Subscription-Key)
  MTN_API_USER, MTN_API_KEY  API user id (UUID) and its key
  MTN_CURRENCY               default EUR in sandbox (MTN's sandbox only accepts EUR), UGX live
  MTN_CALLBACK_URL           public URL of POST /v1/payments/callbacks/mtn (optional)
  MTN_CALLBACK_IPS           comma-separated allowlist of MTN callback source IPs (optional)
"""

from __future__ import annotations

import base64
import json
import logging
import time
import uuid

import httpx

from .base import (DEFAULT_TIMEOUT, FAILED, PENDING, SUCCEEDED, CallbackRejected, Initiated, IntentView, Provider,
                   ProviderError, ProviderStatus, env, require, to_int_amount)

log = logging.getLogger("gateway.payments.mtn")

URLS = {"sandbox": "https://sandbox.momodeveloper.mtn.com", "live": "https://proxy.momoapi.mtn.com"}


class MtnProvider(Provider):
    channel = "mtn"
    supports_listing = False

    def __init__(self, mode: str, transport: httpx.AsyncBaseTransport | None = None, **overrides):
        self.mode = mode
        self.name = f"mtn:{mode}"
        get = lambda k, d="": overrides.get(k, env(k, d))  # noqa: E731
        self.base_url = get("MTN_BASE_URL", URLS[mode]).rstrip("/")
        self.target_env = get("MTN_TARGET_ENVIRONMENT", "sandbox" if mode == "sandbox" else "mtnuganda")
        self.subscription_key = overrides.get("MTN_SUBSCRIPTION_KEY") or require("MTN_SUBSCRIPTION_KEY")
        self.api_user = overrides.get("MTN_API_USER") or require("MTN_API_USER")
        self.api_key = overrides.get("MTN_API_KEY") or require("MTN_API_KEY")
        self.currency = get("MTN_CURRENCY", "EUR" if mode == "sandbox" else "UGX")
        self.callback_url = get("MTN_CALLBACK_URL", "")
        self.callback_ips = {ip.strip() for ip in get("MTN_CALLBACK_IPS", "").split(",") if ip.strip()}
        self.expire_after = int(get("MTN_EXPIRE_SECONDS", "900"))
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=DEFAULT_TIMEOUT, transport=transport)
        self._token: str | None = None
        self._token_until = 0.0

    async def close(self):
        await self._client.aclose()

    def currency_for(self, intent: IntentView) -> str:
        return self.currency

    def assign_ref(self, intent: IntentView) -> str:
        return str(uuid.uuid4())

    async def _bearer(self) -> str:
        if self._token and time.monotonic() < self._token_until:
            return self._token
        basic = base64.b64encode(f"{self.api_user}:{self.api_key}".encode()).decode()
        try:
            res = await self._client.post("/collection/token/", headers={
                "Authorization": f"Basic {basic}", "Ocp-Apim-Subscription-Key": self.subscription_key})
        except httpx.HTTPError as exc:
            raise ProviderError(f"MTN token request failed: {exc.__class__.__name__}") from exc
        if res.status_code != 200:
            # Bad credentials: nothing was sent to the member, so the request definitely did not happen.
            raise ProviderError(f"MTN token rejected: HTTP {res.status_code}", definite=True)
        data = res.json()
        self._token = data["access_token"]
        self._token_until = time.monotonic() + max(30, int(data.get("expires_in", 3600)) - 60)
        return self._token

    async def _headers(self) -> dict:
        return {"Authorization": f"Bearer {await self._bearer()}", "X-Target-Environment": self.target_env,
                "Ocp-Apim-Subscription-Key": self.subscription_key}

    async def initiate(self, intent: IntentView) -> Initiated:
        ref = intent.provider_ref or self.assign_ref(intent)
        msisdn = (intent.payer or "").lstrip("+")
        headers = {**await self._headers(), "X-Reference-Id": ref, "Content-Type": "application/json"}
        if self.callback_url:
            headers["X-Callback-Url"] = self.callback_url
        body = {
            "amount": str(intent.amount), "currency": self.currency, "externalId": intent.reference,
            "payer": {"partyIdType": "MSISDN", "partyId": msisdn},
            "payerMessage": f"Zera {intent.description} {intent.reference}"[:160],
            "payeeNote": intent.reference,
        }
        try:
            res = await self._client.post("/collection/v1_0/requesttopay", json=body, headers=headers)
        except httpx.HTTPError as exc:
            # Unknown outcome: the reference is ours, so the poller re-queries it.
            log.warning("MTN requesttopay %s: %s", ref, exc.__class__.__name__)
            return Initiated(provider_ref=ref, status=PENDING)
        if res.status_code == 202:
            return Initiated(provider_ref=ref, status=PENDING,
                             instructions={"message": "Approve the payment on your phone with your MoMo PIN."})
        if res.status_code >= 500:
            return Initiated(provider_ref=ref, status=PENDING)
        log.info("MTN requesttopay %s refused: HTTP %s", ref, res.status_code)
        return Initiated(provider_ref=ref, status=FAILED, reason="MTN MoMo refused the request. Check the number and try again.")

    async def status(self, provider_ref: str) -> ProviderStatus:
        try:
            res = await self._client.get(f"/collection/v1_0/requesttopay/{provider_ref}", headers=await self._headers())
        except httpx.HTTPError as exc:
            raise ProviderError(f"MTN status unreachable: {exc.__class__.__name__}") from exc
        if res.status_code == 404:
            return ProviderStatus(FAILED, reason="MTN has no record of this request.", raw_minimal={"http": 404})
        if res.status_code != 200:
            raise ProviderError(f"MTN status HTTP {res.status_code}")
        d = res.json()
        st = str(d.get("status", "")).upper()
        status = {"SUCCESSFUL": SUCCEEDED, "FAILED": FAILED, "REJECTED": FAILED, "TIMEOUT": FAILED,
                  "EXPIRED": FAILED}.get(st, PENDING)
        reason = d.get("reason")
        if isinstance(reason, dict):
            reason = reason.get("message") or reason.get("code")
        return ProviderStatus(
            status=status, amount=to_int_amount(d.get("amount")), currency=d.get("currency"),
            payer=(d.get("payer") or {}).get("partyId"), provider_txn_id=d.get("financialTransactionId"),
            reference=d.get("externalId"),
            reason=("The payment was declined or timed out on the phone." if status == FAILED else None),
            raw_minimal={"status": st, "reason": str(reason)[:80] if reason else None,
                         "financialTransactionId": d.get("financialTransactionId")})

    async def verify_callback(self, headers: dict, body: bytes, client_ip: str) -> str:
        if self.callback_ips and client_ip not in self.callback_ips:
            raise CallbackRejected("source not allowlisted")
        ref = headers.get("x-reference-id") or ""
        if not ref:
            try:
                data = json.loads(body or b"{}")
            except ValueError as exc:
                raise CallbackRejected("bad json") from exc
            ref = str(data.get("referenceId") or data.get("externalId") or "")
        try:
            uuid.UUID(ref)
        except ValueError as exc:
            # MTN's callback body echoes externalId (our ZCS reference), not always the UUID.
            if ref.startswith("ZCS-"):
                return ref
            raise CallbackRejected("no reference") from exc
        return ref
