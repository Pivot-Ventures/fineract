"""Thin Fineract client used by the gateway with its own service credentials."""

import base64
import contextvars

import httpx

# The Desk's two-factor access token for the current request (set by main's middleware from the
# X-Staff-TFA-Token header). staff_permissions() requires and checks it when Fineract says the
# user needs two-factor authentication.
staff_tfa_token: contextvars.ContextVar[str] = contextvars.ContextVar("staff_tfa_token", default="")


class FineractError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.message = message
        self.status = status


def _error_message(data, status: int) -> str:
    if isinstance(data, dict):
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            msgs = [e.get("defaultUserMessage") or e.get("developerMessage") or "" for e in errors if isinstance(e, dict)]
            msgs = [m for m in msgs if m]
            if msgs:
                return "; ".join(msgs)
        for k in ("defaultUserMessage", "developerMessage"):
            if data.get(k):
                return str(data[k])
    return f"Core banking returned HTTP {status}"


class Fineract:
    def __init__(self, base_url: str, tenant: str, user: str, password: str, verify_tls: bool = True,
                 transport: httpx.AsyncBaseTransport | None = None):
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={
                "Fineract-Platform-TenantId": tenant,
                "Authorization": f"Basic {token}",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(30.0, connect=10.0),
            verify=verify_tls,
            transport=transport,
        )
        self._base_url = base_url
        self._tenant = tenant
        self._verify = verify_tls
        self._transport = transport

    async def close(self):
        await self._client.aclose()

    async def _request(self, method: str, path: str, json=None, params=None, headers=None):
        try:
            res = await self._client.request(method, path, json=json, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise FineractError(f"Core banking unreachable: {exc.__class__.__name__}", 503) from exc
        try:
            data = res.json() if res.content else None
        except ValueError:
            data = None
        if res.status_code >= 400:
            # 4xx from Fineract is a business rule (insufficient funds, closed account...): pass the
            # message through as a 422. Anything else is our problem, not the member's.
            status = 422 if 400 <= res.status_code < 500 and res.status_code not in (401, 403) else 502
            raise FineractError(_error_message(data, res.status_code), status)
        return data

    async def get(self, path: str, **params):
        return await self._request("GET", path, params=params or None)

    async def post(self, path: str, body: dict):
        return await self._request("POST", path, json=body)

    async def put(self, path: str, body: dict):
        return await self._request("PUT", path, json=body)

    async def delete(self, path: str):
        return await self._request("DELETE", path)

    @staticmethod
    def _raise_for(res: httpx.Response, what: str):
        if res.status_code >= 400:
            try:
                data = res.json() if res.content else None
            except ValueError:
                data = None
            status = 422 if 400 <= res.status_code < 500 and res.status_code not in (401, 403) else 502
            msg = _error_message(data, res.status_code) if data else f"{what} failed (HTTP {res.status_code})"
            raise FineractError(msg, status)

    async def upload(self, path: str, fields: dict, filename: str, content: bytes, content_type: str) -> dict:
        """Multipart POST (Fineract documents / images APIs)."""
        try:
            res = await self._client.post(path, data=fields, files={"file": (filename, content, content_type)})
        except httpx.HTTPError as exc:
            raise FineractError(f"Core banking unreachable: {exc.__class__.__name__}", 503) from exc
        self._raise_for(res, "Upload")
        try:
            return (res.json() if res.content else None) or {}
        except ValueError:
            return {}

    async def get_bytes(self, path: str, accept: str = "*/*") -> tuple[bytes, str] | None:
        """Binary GET (client images, document attachments). None when Fineract has nothing (404)."""
        try:
            res = await self._client.get(path, headers={"Accept": accept})
        except httpx.HTTPError as exc:
            raise FineractError(f"Core banking unreachable: {exc.__class__.__name__}", 503) from exc
        if res.status_code == 404:
            return None
        self._raise_for(res, "Download")
        return res.content, res.headers.get("content-type", "application/octet-stream")

    async def post_v2(self, path: str, body: dict):
        """POST to the /api/v2 tree (e.g. /clients/search) with the service credentials."""
        base = str(self._client.base_url).rstrip("/")
        url = (base[:-3] if base.endswith("/v1") else base) + "/v2/" + path.lstrip("/")
        try:
            res = await self._client.post(url, json=body)
        except httpx.HTTPError as exc:
            raise FineractError(f"Core banking unreachable: {exc.__class__.__name__}", 503) from exc
        self._raise_for(res, "Search")
        return res.json() if res.content else {}

    async def as_staff(self, basic_key: str, method: str, path: str, body: dict | None = None):
        """Run one call with a Desk user's own credentials (and their 2FA token), so Fineract applies
        that user's permissions and maker-checker, not the service user's."""
        headers = {"Fineract-Platform-TenantId": self._tenant, "Accept": "application/json",
                   "Authorization": f"Basic {basic_key}"}
        if staff_tfa_token.get():
            headers["Fineract-Platform-TFA-Token"] = staff_tfa_token.get()
        async with httpx.AsyncClient(base_url=self._base_url, verify=self._verify, transport=self._transport,
                                     timeout=30.0, headers=headers) as c:
            try:
                res = await c.request(method, path, json=body)
            except httpx.HTTPError as exc:
                raise FineractError(f"Core banking unreachable: {exc.__class__.__name__}", 503) from exc
        try:
            data = res.json() if res.content else None
        except ValueError:
            data = None
        if res.status_code >= 400:
            status = 422 if 400 <= res.status_code < 500 and res.status_code not in (401, 403) else 502
            raise FineractError(_error_message(data, res.status_code), status)
        return data

    # ---------- staff check (Desk -> gateway admin calls) ----------
    async def staff_permissions(self, basic_key: str) -> tuple[str, set[str]] | None:
        """Validate a staff member's Desk credentials against Fineract; return (username, permissions)."""
        try:
            user, password = base64.b64decode(basic_key).decode().split(":", 1)
        except Exception:
            return None
        async with httpx.AsyncClient(base_url=self._base_url, verify=self._verify, transport=self._transport,
                                     timeout=20.0) as c:
            try:
                res = await c.post("/authentication", json={"username": user, "password": password},
                                   headers={"Fineract-Platform-TenantId": self._tenant, "Accept": "application/json"})
            except httpx.HTTPError:
                raise FineractError("Core banking unreachable", 503)
            if res.status_code != 200:
                return None
            data = res.json()
            if not data.get("authenticated"):
                return None
            if data.get("isTwoFactorAuthenticationRequired"):
                # Fineract 2FA is on and this user has no BYPASS_TWOFACTOR: the password alone is not
                # enough. The Desk's access token must be valid: Fineract's filter answers 401 to an
                # invalid one on any call, and /twofactor needs no other permission.
                token = staff_tfa_token.get()
                if not token:
                    return None
                try:
                    chk = await c.get("/twofactor", headers={
                        "Fineract-Platform-TenantId": self._tenant, "Accept": "application/json",
                        "Authorization": f"Basic {basic_key}", "Fineract-Platform-TFA-Token": token})
                except httpx.HTTPError:
                    raise FineractError("Core banking unreachable", 503)
                if chk.status_code != 200:
                    return None
        return data.get("username", user), set(data.get("permissions") or [])
