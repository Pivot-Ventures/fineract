import dataclasses
import json
import logging
import os
import re

import httpx
import pytest

os.environ.setdefault("FINERACT_URL", "http://core")
os.environ.setdefault("FINERACT_USER", "svc")
os.environ.setdefault("FINERACT_PASSWORD", "x")

from fastapi.testclient import TestClient  # noqa: E402

from app import config, main  # noqa: E402
from app.routers import registration  # noqa: E402
from registration_fakes import (  # noqa: E402
    DEVICE, JPEG, OFFICER, OTHER_DEVICE, PDF, PIN, PNG, TELLER, VIEWER, configure, details, full_application,
    session, start_and_verify, submit, upload,
)

_real_deliver = registration.deliver_otp     # the fixture replaces it with an outbox


@pytest.fixture
def env(tmp_path, monkeypatch):
    core, outbox = configure(main, tmp_path, monkeypatch)
    return TestClient(main.app), core, outbox


def audit_rows():
    with main.store().conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM audit")]


def app_row(app_id):
    with main.store().conn() as c:
        return dict(c.execute("SELECT * FROM registration_applications WHERE id=?", (app_id,)).fetchone())


def set_app(app_id, **fields):
    with main.store().conn() as c:
        c.execute(f"UPDATE registration_applications SET {', '.join(k + '=?' for k in fields)} WHERE id=?",
                  (*fields.values(), app_id))


# ---------------------------------------------------------------- happy path

def test_registration_to_approval_to_login(env, caplog):
    c, core, outbox = env
    caplog.set_level(logging.DEBUG)
    r = c.post("/v1/register/start", json={"phone": "0772 123456", "channel": "sms"})
    assert r.status_code == 200
    j = r.json()
    assert j["status"] == "applied" and j["destination"] == "+256•••456" and j["resendAfter"] == 60
    app_id, code = j["applicationId"], outbox[-1]["code"]
    assert outbox[-1]["to"] == "+256772123456" and len(code) == 6
    assert app_row(app_id)["otp_hash"] != code and code not in app_row(app_id)["otp_hash"]
    v = c.post(f"/v1/register/{app_id}/verify", json={"code": code}).json()
    h = {"X-Registration-Token": v["registrationToken"]}
    assert app_row(app_id)["token_hash"] != v["registrationToken"]

    r = c.put(f"/v1/register/{app_id}", headers=h, json=details())
    assert r.status_code == 200, r.text
    assert r.json()["missingDocuments"] == ["id_front", "id_back", "selfie"]
    assert {x["check"]: x["ok"] for x in r.json()["checks"]}["documents"] is False
    r = upload(c, app_id, h, {"id_front": JPEG, "id_back": PNG, "photo": JPEG})
    assert r.status_code == 200 and r.json()["missingDocuments"] == []

    r = submit(c, app_id, h)
    assert r.status_code == 200, r.text
    sub = r.json()
    assert sub["status"] == "submitted" and sub["accountStatus"] == "pending" and sub["membershipNumber"] is None
    cid = max(core.clients)
    client = core.clients[cid]
    assert client["active"] is False and client["externalId"] == app_id and client["genderId"] == 22
    assert client["body"]["legalFormId"] == 1 and client["mobileNo"] == "+256772123456"
    assert core.identifiers[cid][0]["documentKey"] == "CF90052100XYZ1"
    assert core.identifiers[cid][0]["body"]["documentTypeId"] == 11
    assert core.family[cid][0]["relationshipId"] == 31 and core.family[cid][0]["firstName"] == "Okello"
    assert len(core.documents[cid]) == 3
    profile = core.datatables[("m_member_profile", cid)][0]
    assert profile["terms_version"] == "2026-11" and profile["terms_accepted_at"]
    assert profile["terms_accepted_ip"] == "testclient" and profile["privacy_accepted"] is True
    assert profile["nationality"] == "UG" and profile["phaneroo_member_no"] == "PH-1001"
    assert core.datatables[("m_member_status", cid)][0]["status"] == "pending"
    row = app_row(app_id)
    assert row["terms_version"] == "2026-11" and row["terms_accepted_at"] and row["token_hash"] is None

    # Restricted session: status yes, ordinary member routes no.
    s = session(sub["token"])
    assert c.get("/v1/register/me", headers=s).json()["status"] == "submitted"
    assert c.get(f"/v1/register/{app_id}/status", headers=s).json()["accountStatus"] == "pending"
    assert c.get("/v1/me", headers=s).status_code == 423
    # The old registration token is gone after submit.
    assert c.get(f"/v1/register/{app_id}/status", headers=h).status_code == 401
    r = c.post("/v1/register/login", json={"phone": "0772123456", "pin": PIN, "deviceKey": DEVICE})
    assert r.status_code == 200 and r.json()["status"] == "submitted"

    # Staff queue and review.
    lst = c.get("/v1/admin/applications", headers=VIEWER).json()
    assert lst["items"][0]["id"] == app_id and lst["items"][0]["phone"] == "+256•••456"
    d = c.get(f"/v1/admin/applications/{app_id}", headers=VIEWER).json()
    assert d["details"]["identification"]["number"] == "CF90052100XYZ1" and d["duplicates"] == []
    assert all(x["ok"] for x in d["checks"])
    doc = c.get(d["documents"][0]["url"], headers=VIEWER)
    assert doc.status_code == 200 and doc.content == JPEG and doc.headers["content-type"] == "image/jpeg"
    assert c.post(f"/v1/admin/applications/{app_id}/approve", headers=VIEWER, json={}).status_code == 403
    assert c.post(f"/v1/admin/applications/{app_id}/verify", headers=OFFICER, json={"note": "ID seen"}).json()["status"] == "verified"
    r = c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["status"] == "active" and a["membershipNumber"] == client["accountNo"] and a["warnings"] == []
    assert client["active"] is True
    assert core.charges == [{"clientId": cid, "chargeId": 5, "amount": 50000, "dueDate": core.charges[0]["dueDate"],
                             "locale": "en", "dateFormat": "yyyy-MM-dd"}]
    sav = core.savings[a["savingsAccountId"]]
    assert sav["productId"] == 3 and sav["state"] == "active"
    assert core.shares[0]["productId"] == 8 and core.shares[0]["requestedShares"] == 1
    assert core.shares[0]["savingsAccountId"] == sav["id"]
    assert [x["status"] for x in core.datatables[("m_member_status", cid)]] == ["pending", "verified", "active"]

    # Full member now: the normal gateway login with the same PIN and phone.
    r = c.post("/v1/auth/login", json={"memberNo": client["accountNo"], "pin": PIN, "deviceKey": DEVICE})
    assert r.status_code == 200, r.text
    st = c.get(f"/v1/register/{app_id}/status", headers=session(r.json()["token"])).json()
    assert st["accountStatus"] == "active" and st["membershipNumber"] == client["accountNo"]

    # Nothing secret in logs, URLs or the audit trail.
    assert not any("CF90052100XYZ1" in path + json.dumps(q) or "772123456" in json.dumps(q) for _, path, q in core.calls)
    audit = json.dumps(audit_rows())
    for secret in (code, PIN, "CF90052100XYZ1", v["registrationToken"], DEVICE):
        assert secret not in caplog.text
        assert secret not in audit
    actions = [a["action"] for a in audit_rows()]
    for act in ("registration_started", "registration_submitted", "application_viewed", "application_document_viewed",
                "application_verified", "application_approved"):
        assert act in actions


# ---------------------------------------------------------------- OTP rules

def test_otp_expiry_and_attempts(env):
    c, _, outbox = env
    app_id = c.post("/v1/register/start", json={"phone": "0772123456"}).json()["applicationId"]
    code = outbox[-1]["code"]
    set_app(app_id, otp_expires_at=1)
    assert c.post(f"/v1/register/{app_id}/verify", json={"code": code}).json()["code"] == "code_expired"

    app_id = c.post("/v1/register/start", json={"phone": "0772123457"}).json()["applicationId"]
    code = outbox[-1]["code"]
    wrong = "000000" if code != "000000" else "111111"
    msgs = [c.post(f"/v1/register/{app_id}/verify", json={"code": wrong}).json() for _ in range(5)]
    assert msgs[0]["code"] == "bad_code" and "4 attempts left" in msgs[0]["message"]
    assert msgs[-1]["code"] == "code_expired"
    # Even the right code is refused now; a new one is needed.
    assert c.post(f"/v1/register/{app_id}/verify", json={"code": code}).json()["code"] == "code_expired"


def test_starting_again_resumes_the_unfinished_application(env):
    c, _, outbox = env
    first = c.post("/v1/register/start", json={"phone": "0772123456"}).json()["applicationId"]
    again = c.post("/v1/register/start", json={"phone": "+256 772 123456"}).json()["applicationId"]
    assert again == first
    code = outbox[-1]["code"]
    assert c.post(f"/v1/register/{first}/verify", json={"code": code}).status_code == 200
    # A code sent to a new email address is a new application: the old one cannot be steered elsewhere.
    other = c.post("/v1/register/start", json={"phone": "0772123456", "email": "x@example.org",
                                               "channel": "email"}).json()["applicationId"]
    assert other != first
    with main.store().conn() as conn:
        n = conn.execute("SELECT COUNT(*) FROM registration_applications WHERE phone='+256772123456'").fetchone()[0]
    assert n == 2


def test_resend_cooldown_and_destination_limit(env):
    c, _, outbox = env
    app_id = c.post("/v1/register/start", json={"phone": "0772123456"}).json()["applicationId"]
    r = c.post(f"/v1/register/{app_id}/resend", json={})
    assert r.status_code == 429 and r.json()["code"] == "resend_too_soon"
    set_app(app_id, otp_sent_at=1)
    first = outbox[-1]["code"]
    assert c.post(f"/v1/register/{app_id}/resend", json={}).status_code == 200
    new = outbox[-1]["code"]
    if new != first:   # the old code no longer works
        assert c.post(f"/v1/register/{app_id}/verify", json={"code": first}).status_code == 401
    assert c.post(f"/v1/register/{app_id}/verify", json={"code": new}).status_code == 200
    # 5 codes per destination per hour (2 used above).
    registration._ip_hits.clear()
    codes = [c.post("/v1/register/start", json={"phone": "+256 772 123456"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert c.post("/v1/register/start", json={"phone": "0772999888"}).status_code == 200   # other numbers fine


def test_phone_rules(env):
    c, _, _ = env
    bad = lambda p: c.post("/v1/register/start", json={"phone": p}).json().get("code")  # noqa: E731
    assert bad("12345") == "bad_phone"
    assert bad("+86 138 0000 0000") == "bad_phone"           # not in the default allowlist
    assert bad("+254 712 345678") is None                      # Kenya allowed
    assert bad("+44 7700 900123") is None                      # UK allowed
    assert registration.normalize_phone("00256772123456", ("UG",)) == "+256772123456"
    assert registration.normalize_phone("+254712345678", ("UG",)) is None


def test_email_otp_without_smtp_is_mocked_and_not_logged(env, monkeypatch, caplog):
    c, _, outbox = env
    monkeypatch.setattr(registration, "deliver_otp", _real_deliver)
    caplog.set_level(logging.DEBUG)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    r = c.post("/v1/register/start", json={"phone": "0772123456", "email": "A@Example.org", "channel": "email"})
    assert r.status_code == 200 and r.json()["delivery"] == "not_configured"
    assert r.json()["destination"] == "a•••@example.org"
    assert "email not configured" in caplog.text
    assert not re.search(r"\b\d{6}\b", caplog.text)


def test_sms_otp_goes_to_alerts_service_and_lifecycle_alerts(env, monkeypatch, caplog):
    c, core, _ = env
    caplog.set_level(logging.DEBUG)
    sent = []

    def handler(request: httpx.Request):
        assert request.headers["X-Alerts-Service-Key"] == "svc-key"
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "status": "sent"})

    base = config.get_settings()
    monkeypatch.setattr(config, "settings", dataclasses.replace(base, alerts_url="http://alerts",
                                                                alerts_service_key="svc-key"))
    monkeypatch.setattr(registration, "alerts_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(registration, "deliver_otp", _real_deliver)
    r = c.post("/v1/register/start", json={"phone": "0772123456"})
    assert r.status_code == 200 and r.json()["delivery"] == "sent"
    path, payload = sent[-1]
    assert path == "/v1/otp" and payload["phone"] == "+256772123456" and payload["purpose"] == "registration"
    code = payload["code"]
    assert code not in caplog.text
    app_id = r.json()["applicationId"]
    tok = c.post(f"/v1/register/{app_id}/verify", json={"code": code}).json()["registrationToken"]
    h = {"X-Registration-Token": tok}
    c.put(f"/v1/register/{app_id}", headers=h, json=details())
    upload(c, app_id, h, {"id_front": JPEG, "id_back": PNG, "selfie": JPEG})
    assert submit(c, app_id, h).status_code == 200
    events = [p for path, p in sent if path == "/v1/events"]
    assert events[-1]["type"] == "registration_received" and events[-1]["context"]["memberName"] == "Achieng"
    c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={})
    events = [p for path, p in sent if path == "/v1/events"]
    assert events[-1]["type"] == "registration_approved"
    assert events[-1]["context"]["reference"] == core.clients[max(core.clients)]["accountNo"]
    for e in events:
        assert "CF90052100XYZ1" not in json.dumps(e) and PIN not in json.dumps(e) and code not in json.dumps(e)



def test_alerts_service_down_refuses_cleanly(env, monkeypatch):
    c, _, _ = env

    def handler(request):
        raise httpx.ConnectError("down")

    base = config.get_settings()
    monkeypatch.setattr(config, "settings", dataclasses.replace(base, alerts_url="http://alerts",
                                                                alerts_service_key="svc-key"))
    monkeypatch.setattr(registration, "alerts_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(registration, "deliver_otp", _real_deliver)
    r = c.post("/v1/register/start", json={"phone": "0772123456"})
    assert r.status_code == 502 and r.json()["code"] == "otp_not_sent"
    with main.store().conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM registration_applications").fetchone()[0] == 0


# ---------------------------------------------------------------- eligibility

def test_duplicate_id_number_is_refused(env):
    c, core, outbox = env
    app_id, h = start_and_verify(c, outbox)
    ident = {"type": "NATIONAL_ID", "number": "CM900000000001", "country": "UG"}
    c.put(f"/v1/register/{app_id}", headers=h, json=details(identification=ident))
    upload(c, app_id, h, {"id_front": JPEG, "id_back": PNG, "selfie": JPEG})
    r = submit(c, app_id, h)
    assert r.status_code == 409 and r.json()["code"] == "duplicate" and r.json()["kinds"] == ["id"]
    assert len(core.clients) == 1          # nothing created in Fineract


def test_duplicate_phone_is_refused(env):
    c, core, outbox = env
    app_id, h = start_and_verify(c, outbox, phone="0772441203")    # Grace's number
    c.put(f"/v1/register/{app_id}", headers=h, json=details(phone="0772441203"))
    upload(c, app_id, h, {"id_front": JPEG, "id_back": PNG, "selfie": JPEG})
    r = submit(c, app_id, h)
    assert r.status_code == 409 and r.json()["kinds"] == ["phone"]


def test_underage_is_refused(env):
    c, core, outbox = env
    app_id, h = start_and_verify(c, outbox)
    c.put(f"/v1/register/{app_id}", headers=h, json=details(dateOfBirth="2012-01-01"))
    upload(c, app_id, h, {"id_front": JPEG, "id_back": PNG, "selfie": JPEG})
    r = submit(c, app_id, h)
    assert r.status_code == 422 and r.json()["code"] == "not_eligible"
    assert {x["check"]: x["ok"] for x in r.json()["checks"]}["age"] is False
    assert len(core.clients) == 1


def test_foreign_national_with_passport(env):
    c, core, outbox = env
    ident = {"type": "PASSPORT", "number": "AK1234567", "country": "KE", "expiry": "2030-02-02"}
    app_id, h = start_and_verify(c, outbox, phone="+254712345678")
    # A Kenyan national ID is not accepted for foreigners (default idTypesForeign = PASSPORT).
    r = c.put(f"/v1/register/{app_id}", headers=h,
              json=details(phone="+254712345678", nationality="KE",
                           identification={"type": "NATIONAL_ID", "number": "12345678", "country": "KE"}))
    assert {x["check"]: x["ok"] for x in r.json()["checks"]}["id_type"] is False
    r = c.put(f"/v1/register/{app_id}", headers=h,
              json=details(phone="+254712345678", nationality="KE", identification=ident))
    assert r.json()["missingDocuments"] == ["passport", "selfie"]
    upload(c, app_id, h, {"passport": PDF, "selfie": JPEG})
    r = submit(c, app_id, h)
    assert r.status_code == 200, r.text
    cid = max(core.clients)
    assert core.identifiers[cid][0]["body"]["documentTypeId"] == 12
    assert core.clients[cid]["mobileNo"] == "+254712345678"


def test_expired_id_and_terms_and_pin_rules(env):
    c, _, outbox = env
    app_id, h = start_and_verify(c, outbox)
    c.put(f"/v1/register/{app_id}", headers=h, json=details(
        identification={"type": "NATIONAL_ID", "number": "CF90052100XYZ1", "country": "UG", "expiry": "2020-01-01"}))
    upload(c, app_id, h, {"id_front": JPEG, "id_back": PNG, "selfie": JPEG})
    assert submit(c, app_id, h, acceptTerms="2025-01").json()["code"] == "terms_outdated"
    assert submit(c, app_id, h, acceptRules=False).json()["code"] == "terms_required"
    assert submit(c, app_id, h, pin="1234").json()["code"] == "weak_pin"
    r = submit(c, app_id, h)
    assert {x["check"]: x["ok"] for x in r.json()["checks"]}["id_valid"] is False


def test_details_must_use_verified_phone(env):
    c, _, outbox = env
    app_id, h = start_and_verify(c, outbox)
    r = c.put(f"/v1/register/{app_id}", headers=h, json=details(phone="0772000999"))
    assert r.json()["code"] == "phone_mismatch"
    assert c.put(f"/v1/register/{app_id}", json=details()).status_code == 401
    assert c.put(f"/v1/register/{app_id}", headers={"X-Registration-Token": "x" * 40}, json=details()).status_code == 401


def test_upload_limits(env, monkeypatch):
    c, _, outbox = env
    app_id, h = start_and_verify(c, outbox)
    assert upload(c, app_id, h, {"id_front": b"GIF89a" + b"0" * 100}).status_code == 415
    assert upload(c, app_id, h, {"licence": JPEG}).json()["code"] == "bad_document_kind"
    monkeypatch.setenv("REGISTRATION_MAX_UPLOAD_BYTES", "100")
    assert upload(c, app_id, h, {"id_front": JPEG}).status_code == 413


# ---------------------------------------------------------------- staff decisions

def test_founder_needs_confirmation(env):
    c, core, outbox = env
    app_id, _ = full_application(c, outbox, memberCategory="founder")
    r = c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={})
    assert r.status_code == 422 and r.json()["code"] == "founder_unconfirmed"
    r = c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={"confirmFounder": True})
    assert r.status_code == 200 and core.shares[0]["productId"] == 9


def test_reject_application(env):
    c, core, outbox = env
    app_id, sub = full_application(c, outbox)
    cid = max(core.clients)
    assert c.post(f"/v1/admin/applications/{app_id}/reject", headers=OFFICER, json={"reason": "x"}).status_code == 422
    r = c.post(f"/v1/admin/applications/{app_id}/reject", headers=OFFICER, json={"reason": "ID could not be verified"})
    assert r.status_code == 200 and r.json()["accountStatus"] == "rejected"
    assert core.clients[cid]["status"]["value"] == "Rejected"
    assert "rejected" in core.notes[-1]["note"]
    assert c.get("/v1/register/me", headers=session(sub["token"])).status_code == 401   # sessions dropped
    r = c.post("/v1/register/login", json={"applicationId": app_id, "pin": PIN, "deviceKey": DEVICE})
    assert r.status_code == 423 and r.json()["code"] == "rejected"
    assert c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={}).status_code == 409


def test_request_more_info_then_resubmit(env):
    c, core, outbox = env
    app_id, sub = full_application(c, outbox)
    cid = max(core.clients)
    r = c.post(f"/v1/admin/applications/{app_id}/request-info", headers=OFFICER,
               json={"message": "The ID photo is blurred. Upload a clearer one.", "documents": ["id_front"]})
    assert r.json()["status"] == "info_requested"
    s = session(sub["token"])
    st = c.get(f"/v1/register/{app_id}/status", headers=s).json()
    assert st["infoRequest"]["documents"] == ["id_front"] and "blurred" in st["infoRequest"]["message"]
    assert upload(c, app_id, s, {"id_front": PNG}).status_code == 200
    r = c.post(f"/v1/register/{app_id}/submit", headers=s,
               json={"acceptTerms": "2026-11", "acceptPrivacy": True, "acceptRules": True})
    assert r.status_code == 200 and r.json()["status"] == "submitted"
    assert len(core.documents[cid]) == 4 and len(core.clients) == 2     # same client, one new document
    d = c.get(f"/v1/admin/applications/{app_id}", headers=VIEWER).json()
    assert sum(1 for x in d["documents"] if x["replaced"]) == 1


def test_activation_held_by_maker_checker(env):
    c, core, outbox = env
    app_id, _ = full_application(c, outbox)
    core.maker_checker.add("activate")
    r = c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={})
    assert r.status_code == 202 and r.json()["status"] == "pending_approval"
    assert core.savings == {} and app_row(app_id)["status"] == "submitted"
    core.maker_checker.clear()
    core.clients[max(core.clients)]["active"] = True     # checker approved it in Fineract
    assert c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={}).json()["status"] == "active"


def test_missing_product_ids_give_warnings(env, tmp_path, monkeypatch):
    c, core, outbox = env
    from app import scheme
    (tmp_path / "scheme.json").write_text("{}")
    scheme.reset_cache()
    app_id, _ = full_application(c, outbox)
    a = c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={}).json()
    assert a["status"] == "active" and len(a["warnings"]) == 3
    assert core.charges == [] and core.savings == {} and core.shares == []


def test_staff_permissions(env):
    c, _, outbox = env
    app_id, _ = full_application(c, outbox)
    assert c.get("/v1/admin/applications").status_code == 401
    assert c.get("/v1/admin/applications", headers=TELLER).status_code == 403
    assert c.post(f"/v1/admin/applications/{app_id}/verify", headers=VIEWER, json={}).status_code == 403
    assert c.get("/v1/admin/applications?status=submitted&q=achieng", headers=VIEWER).json()["total"] == 1
    assert c.get("/v1/admin/applications?q=nobody", headers=VIEWER).json()["total"] == 0


# ---------------------------------------------------------------- suspension

def test_suspended_member_cannot_log_in(env):
    c, core, outbox = env
    app_id, _ = full_application(c, outbox)
    c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={})
    cid = max(core.clients)
    acct = core.clients[cid]["accountNo"]
    tok = c.post("/v1/auth/login", json={"memberNo": acct, "pin": PIN, "deviceKey": DEVICE}).json()["token"]
    r = c.post(f"/v1/admin/members/{cid}/suspend", headers=OFFICER, json={"reason": "Arrears under review"})
    assert r.status_code == 200 and r.json()["status"] == "suspended"
    assert registration.is_suspended(cid) and registration.account_status(cid) == "suspended"
    assert c.get("/v1/me", headers=session(tok)).status_code == 401              # sessions dropped
    r = c.post("/v1/auth/login", json={"memberNo": acct, "pin": PIN, "deviceKey": DEVICE})
    if r.status_code == 200:                                                       # until member_ctx hook lands
        assert c.get("/v1/me", headers=session(r.json()["token"])).status_code == 423
    r = c.post("/v1/register/login", json={"applicationId": app_id, "pin": PIN, "deviceKey": DEVICE})
    assert r.status_code == 423 and r.json()["code"] == "suspended"
    assert core.datatables[("m_member_status", cid)][-1]["status"] == "suspended"
    assert "suspended" in core.notes[-1]["note"]
    assert c.post(f"/v1/admin/members/{cid}/suspend", headers=OFFICER, json={"reason": "again"}).status_code == 409
    m = c.get(f"/v1/admin/members/{cid}/membership", headers=VIEWER).json()
    assert m["status"] == "suspended" and m["reason"] == "Arrears under review"
    r = c.post(f"/v1/admin/members/{cid}/reactivate", headers=OFFICER, json={"reason": "Cleared"})
    assert r.json()["status"] == "active"
    r = c.post("/v1/auth/login", json={"memberNo": acct, "pin": PIN, "deviceKey": DEVICE})
    assert c.get("/v1/me", headers=session(r.json()["token"])).status_code == 200


def test_suspend_needs_decide_permission(env):
    c, _, _ = env
    assert c.post("/v1/admin/members/1/suspend", headers=VIEWER, json={"reason": "test"}).status_code == 403
    m = c.get("/v1/admin/members/1/membership", headers=VIEWER).json()
    assert m["status"] == "active" and m["applicationId"] is None


def test_applicant_login_wrong_device_and_pin(env):
    c, _, outbox = env
    app_id, _ = full_application(c, outbox)
    r = c.post("/v1/register/login", json={"applicationId": app_id, "pin": PIN, "deviceKey": OTHER_DEVICE})
    assert r.json()["code"] == "device_not_registered"
    r = c.post("/v1/register/login", json={"applicationId": app_id, "pin": "9999", "deviceKey": DEVICE})
    assert r.json()["code"] == "wrong_pin"
    r = c.post("/v1/register/login", json={"phone": "0700000000", "pin": PIN, "deviceKey": DEVICE})
    assert r.json()["code"] == "not_registered"
