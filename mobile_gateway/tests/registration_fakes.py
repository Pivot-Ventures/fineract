"""Fake Fineract and helpers for the registration and profile tests. No network."""

import base64
import json
import re

import httpx

from app.store import Store

DEVICE = "r" * 43
OTHER_DEVICE = "s" * 43
PIN = "4826"


def basic(user: str, pw: str = "secret") -> str:
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


OFFICER = {"X-Staff-Authorization": basic("officer")}
VIEWER = {"X-Staff-Authorization": basic("viewer")}
TELLER = {"X-Staff-Authorization": basic("teller")}

STAFF_PERMS = {
    "officer": ["READ_CLIENT", "ACTIVATE_CLIENT", "UPDATE_CLIENT"],
    "viewer": ["READ_CLIENT"],
    "teller": ["UPDATE_CLIENT"],
}

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
PDF = b"%PDF-1.4\n" + b"0" * 200


class RegCore:
    """Enough of Fineract for onboarding: pending clients, activation, rejection, identifiers, family members,
    documents, datatables, client charges, savings, shares, notes and search."""

    def __init__(self):
        self.clients: dict[int, dict] = {
            1: {"id": 1, "accountNo": "000000001", "firstname": "Grace", "lastname": "Nakato",
                "displayName": "Grace Nakato", "officeId": 1, "mobileNo": "+256772441203", "active": True,
                "status": {"value": "Active"}},
        }
        self.identifiers: dict[int, list] = {1: [{"id": 1, "documentKey": "CM900000000001",
                                                  "documentType": {"id": 11, "name": "National ID"}}]}
        self.family: dict[int, list] = {}
        self.documents: dict[int, list] = {}
        self.datatables: dict[tuple, list] = {}
        self.charges: list = []
        self.savings: dict[int, dict] = {}
        self.shares: list = []
        self.notes: list = []
        self.calls: list = []
        self.maker_checker: set[str] = set()
        self.no_reject_reasons = False

    def _json(self, request):
        return json.loads(request.content) if request.content else {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q, m = request.url.path, request.url.params, request.method
        self.calls.append((m, path, dict(q)))
        ok = lambda body: httpx.Response(200, json=body)  # noqa: E731
        if path == "/authentication":
            b = self._json(request)
            user = b.get("username")
            if user in STAFF_PERMS and b.get("password") == "secret":
                return ok({"authenticated": True, "username": user, "permissions": STAFF_PERMS[user]})
            return httpx.Response(401, json={})
        if path == "/v2/clients/search" and m == "POST":
            text = self._json(request)["request"]["text"].lower()
            hits = [c for cid, c in self.clients.items()
                    if text in (c.get("mobileNo") or "").lower() or text in c["accountNo"]
                    or text in c["displayName"].lower()
                    or any(text in r["documentKey"].lower() for r in self.identifiers.get(cid, []))]
            return ok({"content": [{"id": c["id"], "displayName": c["displayName"], "accountNumber": c["accountNo"],
                                    "mobileNo": c.get("mobileNo"), "status": c.get("status")} for c in hits],
                       "totalElements": len(hits)})
        if path == "/clients/template":
            if q.get("commandParam") == "reject":
                return ok({"narrations": [] if self.no_reject_reasons else [{"id": 71, "name": "Other"}]})
            return ok({"genderOptions": [{"id": 21, "name": "Male"}, {"id": 22, "name": "Female"}]})
        if path == "/clients" and m == "POST":
            b = self._json(request)
            cid = max(self.clients) + 1
            self.clients[cid] = {"id": cid, "accountNo": f"{cid:09d}", "firstname": b["firstname"],
                                 "middlename": b.get("middlename"), "lastname": b["lastname"],
                                 "displayName": f"{b['firstname']} {b['lastname']}", "officeId": b["officeId"],
                                 "mobileNo": b.get("mobileNo"), "emailAddress": b.get("emailAddress"),
                                 "externalId": b.get("externalId"), "genderId": b.get("genderId"),
                                 "dateOfBirth": [int(x) for x in b["dateOfBirth"].split("-")],
                                 "active": False, "status": {"value": "Pending"}, "body": b}
            return ok({"clientId": cid, "resourceId": cid, "officeId": 1})
        mm = re.fullmatch(r"/clients/external-id/(.+)", path)
        if mm:
            for c in self.clients.values():
                if c.get("externalId") == mm.group(1):
                    return ok(c)
            return httpx.Response(404, json={"errors": [{"defaultUserMessage": "not found"}]})
        mm = re.fullmatch(r"/clients/(\d+)(/.*)?", path)
        if mm:
            cid, rest = int(mm.group(1)), mm.group(2) or ""
            if cid not in self.clients:
                return httpx.Response(404, json={"errors": [{"defaultUserMessage": "Client not found"}]})
            c = self.clients[cid]
            if rest == "" and m == "GET":
                return ok(c)
            if rest == "" and m == "PUT":
                b = self._json(request)
                for k in ("firstname", "middlename", "lastname", "mobileNo", "emailAddress"):
                    if k in b:
                        c[k] = b[k]
                if "dateOfBirth" in b:
                    c["dateOfBirth"] = [int(x) for x in b["dateOfBirth"].split("-")]
                c["displayName"] = f"{c['firstname']} {c['lastname']}"
                return ok({"resourceId": cid, "changes": b})
            if rest == "" and m == "POST":
                cmd, b = q.get("command"), self._json(request)
                if cmd in self.maker_checker:
                    return ok({"commandId": 950})
                if cmd == "activate":
                    c["active"], c["status"] = True, {"value": "Active"}
                elif cmd == "reject":
                    assert b["rejectionReasonId"] == 71
                    c["status"] = {"value": "Rejected"}
                return ok({"resourceId": cid})
            if rest == "/accounts":
                return ok({"savingsAccounts": [], "loanAccounts": []})
            if rest == "/identifiers/template":
                return ok({"allowedDocumentTypes": [{"id": 11, "name": "National ID"}, {"id": 12, "name": "Passport"}]})
            if rest == "/identifiers":
                if m == "POST":
                    b = self._json(request)
                    row = {"id": 100 + sum(map(len, self.identifiers.values())), "documentKey": b["documentKey"],
                           "documentType": {"id": b["documentTypeId"]}, "expiryDate": b.get("expiryDate"),
                           "status": b.get("status"), "body": b}
                    self.identifiers.setdefault(cid, []).append(row)
                    return ok({"resourceId": row["id"]})
                return ok(self.identifiers.get(cid, []))
            if rest == "/familymembers/template":
                return ok({"relationshipIdOptions": [{"id": 31, "name": "Spouse"}, {"id": 32, "name": "Sibling"}]})
            mm2 = re.fullmatch(r"/familymembers(?:/(\d+))?", rest)
            if mm2:
                if m == "POST":
                    b = self._json(request)
                    row = {"id": 200 + len(self.family.get(cid, [])), **b}
                    self.family.setdefault(cid, []).append(row)
                    return ok({"resourceId": row["id"]})
                if m == "PUT":
                    fid = int(mm2.group(1))
                    for row in self.family.get(cid, []):
                        if row["id"] == fid:
                            row.update(self._json(request))
                    return ok({"resourceId": fid})
                return ok(self.family.get(cid, []))
            if rest == "/documents" and m == "POST":
                ctype = request.headers.get("content-type", "")
                assert ctype.startswith("multipart/form-data")
                body = request.content
                self.documents.setdefault(cid, []).append({"size": len(body), "raw": body})
                return ok({"resourceId": 300 + len(self.documents[cid])})
            if rest == "/charges" and m == "POST":
                self.charges.append({"clientId": cid, **self._json(request)})
                return ok({"resourceId": 400 + len(self.charges)})
            if rest == "/notes" and m == "POST":
                self.notes.append({"clientId": cid, **self._json(request)})
                return ok({"resourceId": 500 + len(self.notes)})
            return httpx.Response(404, json={})
        mm = re.fullmatch(r"/datatables/([a-z_]+)/(\d+)", path)
        if mm:
            key = (mm.group(1), int(mm.group(2)))
            if m == "POST":
                self.datatables.setdefault(key, []).append(self._json(request))
                return ok({"resourceId": int(mm.group(2))})
            if m == "PUT":
                rows = self.datatables.get(key)
                if not rows:
                    return httpx.Response(404, json={"errors": [{"defaultUserMessage": "no row"}]})
                rows[0].update(self._json(request))
                return ok({"resourceId": int(mm.group(2))})
            return ok(self.datatables.get(key, []))
        if path == "/savingsaccounts" and m == "POST":
            b = self._json(request)
            sid = 600 + len(self.savings)
            self.savings[sid] = {"id": sid, "clientId": b["clientId"], "productId": b["productId"], "state": "submitted"}
            return ok({"savingsId": sid, "resourceId": sid})
        mm = re.fullmatch(r"/savingsaccounts/(\d+)", path)
        if mm and m == "POST":
            s = self.savings[int(mm.group(1))]
            s["state"] = {"approve": "approved", "activate": "active"}[q["command"]]
            return ok({"resourceId": s["id"]})
        if path == "/accounts/share" and m == "POST":
            self.shares.append(self._json(request))
            return ok({"resourceId": 700 + len(self.shares)})
        return httpx.Response(404, json={})


SCHEME_IDS = {"fineract": {"officeId": 1, "joiningFeeChargeId": 5, "savingsProductId": 3,
                           "shareProductIdOrdinary": 8, "shareProductIdFounder": 9}}


def configure(main, tmp_path, monkeypatch, scheme_over: dict | None = SCHEME_IDS):
    from app import scheme
    from app.fineract import Fineract
    from app.routers import profile, registration
    path = tmp_path / "scheme.json"
    path.write_text(json.dumps(scheme_over or {}))
    monkeypatch.setenv("SCHEME_CONFIG", str(path))
    scheme.reset_cache()
    core = RegCore()
    main.configure(Store(str(tmp_path / "g.sqlite3")),
                   Fineract("http://core", "default", "svc", "x", transport=httpx.MockTransport(core.handler)))
    main._client_locks.clear()
    main._ip_hits.clear()
    registration.reset_limits()
    profile.reset_limits()
    registration.alerts_transport = None
    outbox: list = []

    async def fake_deliver(app_id, channel, destination, code, purpose="registration"):
        outbox.append({"app": app_id, "channel": channel, "to": destination, "code": code})
        return "sent"

    monkeypatch.setattr(registration, "deliver_otp", fake_deliver)
    return core, outbox


def details(**over) -> dict:
    base = {
        "firstName": "Achieng", "lastName": "Auma", "dateOfBirth": "1990-05-17", "gender": "female",
        "nationality": "UG", "phone": "0772 123456", "email": "achieng@example.org",
        "residentialAddress": {"street": "Plot 4 Kira Road", "district": "Kampala", "country": "UG"},
        "nextOfKin": {"name": "Okello James", "relationship": "Spouse", "phone": "0752 000111"},
        "phaneroo": {"memberNo": "PH-1001", "branch": "Kampala Central"},
        "referralSource": "Fellowship", "memberCategory": "ordinary",
        "identification": {"type": "NATIONAL_ID", "number": "CF90052100XYZ1", "country": "UG", "expiry": "2031-01-01"},
    }
    base.update(over)
    return base


def start_and_verify(c, outbox, phone="0772123456", channel="sms", email=None):
    r = c.post("/v1/register/start", json={"kind": "individual", "phone": phone, "email": email, "channel": channel})
    assert r.status_code == 200, r.text
    app_id = r.json()["applicationId"]
    code = outbox[-1]["code"]
    r = c.post(f"/v1/register/{app_id}/verify", json={"code": code})
    assert r.status_code == 200, r.text
    return app_id, {"X-Registration-Token": r.json()["registrationToken"]}


def upload(c, app_id, headers, files: dict):
    return c.post(f"/v1/register/{app_id}/documents", headers=headers,
                  files={k: (f"{k}.bin", v, "application/octet-stream") for k, v in files.items()})


def submit(c, app_id, headers, **over):
    body = {"acceptTerms": "2026-11", "acceptPrivacy": True, "acceptRules": True, "pin": PIN,
            "deviceKey": DEVICE, "deviceName": "Tecno Spark"}
    body.update(over)
    return c.post(f"/v1/register/{app_id}/submit", headers=headers, json=body)


def full_application(c, outbox, **detail_over):
    app_id, h = start_and_verify(c, outbox, phone=detail_over.get("phone", "0772123456"))
    r = c.put(f"/v1/register/{app_id}", headers=h, json=details(**detail_over))
    assert r.status_code == 200, r.text
    ident = detail_over.get("identification") or {}
    files = {"passport": PDF} if ident.get("type") == "PASSPORT" else {"id_front": JPEG, "id_back": PNG}
    files["selfie"] = JPEG
    assert upload(c, app_id, h, files).status_code == 200
    r = submit(c, app_id, h)
    assert r.status_code == 200, r.text
    return app_id, r.json()


def session(token: str, device: str = DEVICE) -> dict:
    return {"Authorization": f"Bearer {token}", "X-Device-Key": device}
