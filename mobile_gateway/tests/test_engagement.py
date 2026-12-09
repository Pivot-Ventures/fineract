# app.main must be imported before any app.routers module (see tests/_wsg_fakes.py)
from tests._wsg_fakes import PNG, STAFF, enrol, wsg  # noqa: F401
import base64
import json

import httpx
import pytest

from app import notify
from app.deps import store
from app.routers import engagement
from tests.test_statements import add_intents

OFFICER = STAFF["officer"]


# ---------------------------------------------------------------- preferences and push

def test_preferences_defaults_and_locked_security(wsg):
    c, _, _ = wsg
    h = enrol(c)
    p = c.get("/v1/notifications/preferences", headers=h).json()
    assert p["preferences"]["payments"] == {"sms": True, "whatsapp": False, "push": True, "email": True}
    assert "security.sms" in p["locked"]
    r = c.put("/v1/notifications/preferences", json={"preferences": {"security": {"sms": False}}}, headers=h)
    assert r.json()["code"] == "locked"
    assert c.put("/v1/notifications/preferences", json={"preferences": {"spam": {"sms": True}}},
                 headers=h).json()["code"] == "bad_category"
    r = c.put("/v1/notifications/preferences", json={"preferences": {"payments": {"email": False, "whatsapp": True}}},
              headers=h).json()
    assert r["preferences"]["payments"] == {"sms": True, "whatsapp": True, "push": True, "email": False}


def test_push_token_moves_between_members_and_caps(wsg):
    c, _, _ = wsg
    h1 = enrol(c)
    h2 = enrol(c, client_id=2, member_no="000000002", device="f" * 43)
    tok = "shared-phone-token-" + "z" * 10
    assert c.post("/v1/devices/push-token", json={"platform": "android", "token": tok}, headers=h1).json()["pushMode"] == "mock"
    c.post("/v1/devices/push-token", json={"platform": "android", "token": tok}, headers=h2)
    with store().conn() as conn:
        assert conn.execute("SELECT client_id FROM engagement_push_tokens WHERE token=?", (tok,)).fetchone()[0] == 2
    for i in range(7):
        c.post("/v1/devices/push-token", json={"platform": "ios", "token": f"device-token-{i:02d}-" + "q" * 10}, headers=h1)
    with store().conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM engagement_push_tokens WHERE client_id=1").fetchone()[0] == 5
    assert c.post("/v1/devices/push-token", json={"platform": "symbian", "token": tok}, headers=h1).status_code == 422


def test_notify_member_fans_out_per_preferences(wsg, monkeypatch):
    c, _, n = wsg
    h = enrol(c)
    c.post("/v1/devices/push-token", json={"platform": "android", "token": "grace-phone-token-" + "x" * 10}, headers=h)
    events = []

    def alerts(request):
        events.append(json.loads(request.content))
        return httpx.Response(202, json={"ok": True})
    from app import config
    import dataclasses
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.get_settings(), alerts_url="http://alerts",
                                                                alerts_service_key="k"))
    n._alerts_transport = httpx.MockTransport(alerts)

    async def go():
        ch = notify.notify_member(1, "payments", "payment_received",
                                  {"amount": 50000, "reference": "ZCS-7Q2K9D", "pin": "1234"},
                                  idempotency_key="payment_received:pi_1")
        assert ch == ["sms", "push", "email"]
        await n.drain()
        assert notify.notify_member(1, "payments", "payment_received", {"amount": 50000},
                                    idempotency_key="payment_received:pi_1") == ["sms", "push", "email"]
        await n.drain()
    c.portal.call(go)
    assert len(events) == 1                                                       # idempotent per channel
    ev = events[0]
    assert ev["type"] == "payment_received" and ev["phone"] == "+256772441203" and ev["channels"] == ["sms"]
    assert "pin" not in ev["context"] and ev["context"]["reference"] == "ZCS-7Q2K9D"
    assert len(n.fcm.sent) == 1 and n.fcm.sent[0]["notification"]["body"] == "We received UGX 50,000. Reference ZCS-7Q2K9D."
    assert len(n.email.sent) == 1 and n.email.sent[0]["To"] == "grace@example.org"
    with pytest.raises(ValueError):
        notify.notify_member(1, "nope", "x")


def test_fcm_sender_live_mode_with_mocked_google(tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    sa = tmp_path / "sa.json"
    sa.write_text(json.dumps({"project_id": "zera-app", "client_email": "push@zera-app.iam.gserviceaccount.com",
                              "private_key": pem, "token_uri": "https://oauth2.googleapis.com/token"}))
    calls = []

    def google(request):
        calls.append(request)
        if request.url.host == "oauth2.googleapis.com":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            assert form["grant_type"].startswith("urn")
            import jwt
            claims = jwt.decode(form["assertion"], key.public_key(), algorithms=["RS256"],
                                audience="https://oauth2.googleapis.com/token")
            assert claims["scope"] == notify.FcmSender.SCOPE
            return httpx.Response(200, json={"access_token": "ya29.token", "expires_in": 3600})
        assert request.url.path == "/v1/projects/zera-app/messages:send"
        assert request.headers["authorization"] == "Bearer ya29.token"
        msg = json.loads(request.content)["message"]
        if msg["token"] == "dead":
            return httpx.Response(404, json={"error": {"status": "NOT_FOUND"}})
        return httpx.Response(200, json={"name": "projects/zera-app/messages/1"})

    import asyncio
    fcm = notify.FcmSender(str(sa), transport=httpx.MockTransport(google))
    assert fcm.mode == "live"

    async def run():
        assert await fcm.send("live-token", "Hi", "Body", {"n": 1}) == "ok"
        assert await fcm.send("dead", "Hi", "Body") == "unregistered"
        await fcm.close()
    asyncio.run(run())
    assert sum(1 for r in calls if r.url.host == "oauth2.googleapis.com") == 1   # token cached
    assert notify.FcmSender("/nonexistent.json").mode == "mock"


# ---------------------------------------------------------------- goals

def test_goal_linked_to_savings_reaches_target_and_alerts_once(wsg):
    c, core, n = wsg
    h = enrol(c)
    c.post("/v1/devices/push-token", json={"platform": "android", "token": "grace-phone-token-" + "x" * 10}, headers=h)
    assert c.post("/v1/goals", json={"name": "School fees", "targetAmount": 100000, "savingsAccountId": 2},
                  headers=h).status_code == 404                                   # not her account
    g = c.post("/v1/goals", json={"name": "School fees", "targetAmount": 100000, "savingsAccountId": 1,
                                  "targetDate": "2030-01-31"}, headers=h).json()
    assert g["saved"] == 58300 and g["progress"] == 0.583 and not g["reached"] and g["monthlyNeeded"] > 0
    core.savings[1]["balance"] = 120000.0
    g = c.get("/v1/goals", headers=h).json()["items"][0]
    assert g["reached"] and g["progress"] == 1.0
    c.get("/v1/goals", headers=h)
    c.drain()
    assert [m["data"]["type"] for m in n.fcm.sent] == ["goal_reached"]
    assert c.post("/v1/goals", json={"name": "x", "targetAmount": 5000, "targetDate": "2020-01-01"},
                  headers=h).json()["code"] == "bad_date"


def test_goal_from_tagged_deposits(wsg):
    c, _, _ = wsg
    h = enrol(c)
    add_intents()
    with store().conn() as conn:
        conn.execute("UPDATE payments_intents SET purpose='savings_deposit' WHERE id='pi_posted'")
    g = c.post("/v1/goals", json={"name": "Christmas", "targetAmount": 200000}, headers=h).json()
    assert g["saved"] == 0
    for bad in ("pi_pending", "pi_failed", "pi_other", "nope"):
        assert c.post(f"/v1/goals/{g['id']}/deposits", json={"intentId": bad}, headers=h).status_code == 404, bad
    g = c.post(f"/v1/goals/{g['id']}/deposits", json={"intentId": "pi_posted"}, headers=h).json()
    assert g["saved"] == 50000 and g["progress"] == 0.25
    assert c.post(f"/v1/goals/{g['id']}/deposits", json={"intentId": "pi_posted"}, headers=h).status_code == 409
    g = c.put(f"/v1/goals/{g['id']}", json={"name": "Christmas 2026", "targetAmount": 50000}, headers=h).json()
    assert g["reached"] and g["name"] == "Christmas 2026"
    h2 = enrol(c, client_id=2, member_no="000000002", device="f" * 43)
    assert c.put(f"/v1/goals/{g['id']}", json={"name": "mine"}, headers=h2).status_code == 404
    assert c.delete(f"/v1/goals/{g['id']}", headers=h2).status_code == 404
    assert c.delete(f"/v1/goals/{g['id']}", headers=h).json() == {"ok": True}


# ---------------------------------------------------------------- support

def test_support_thread_sla_assignment_and_privacy(wsg, monkeypatch):
    c, _, n = wsg
    h = enrol(c)
    h2 = enrol(c, client_id=2, member_no="000000002", device="f" * 43)
    e = c.post("/v1/support/enquiries", json={"subject": "Payment not showing", "category": "payments",
                                               "message": "I paid 50,000 by MTN yesterday."}, headers=h).json()
    assert e["ref"].startswith("ENQ-") and e["status"] == "open" and len(e["messages"]) == 1
    # Members never see queue fields.
    for staff_only in ("assignee", "priority", "slaDueAt", "overdue", "clientId", "memberNo", "memberName"):
        assert staff_only not in e
        assert staff_only not in c.get("/v1/support/enquiries", headers=h).json()["items"][0]
    # attachment: sniffed type, size cap, ownership
    up = lambda data, hdrs: c.post(f"/v1/support/enquiries/{e['id']}/attachments", content=data,
                                   headers=dict(hdrs, **{"X-Filename": "receipt"}))
    assert up(b"MZ\x90\x00", h).status_code == 415
    r = up(PNG, h).json()
    att = r["messages"][0]["attachments"][0]
    assert att["contentType"] == "image/png" and att["name"] == "receipt.png"
    assert up(PNG, h2).status_code == 404
    assert c.get(f"/v1/support/attachments/{att['id']}", headers=h2).status_code == 404
    assert c.get(f"/v1/support/enquiries/{e['id']}", headers=h2).status_code == 404
    assert c.get(f"/v1/support/attachments/{att['id']}", headers=h).content == PNG

    # staff inbox
    assert c.get("/v1/admin/support/enquiries", headers=STAFF["auditor"]).status_code == 403
    box = c.get("/v1/admin/support/enquiries?status=open", headers=OFFICER).json()
    assert box["total"] == 1 and box["counts"]["open"] == 1
    assert c.get("/v1/admin/support/enquiries?assignee=-", headers=OFFICER).json()["total"] == 1
    r = c.post(f"/v1/admin/support/enquiries/{e['id']}/messages", json={"body": "Checking with MTN", "internal": True},
               headers=OFFICER).json()
    assert r["status"] == "open" and r["firstResponseAt"] is None
    # member never sees internal notes
    assert len(c.get(f"/v1/support/enquiries/{e['id']}", headers=h).json()["messages"]) == 1
    c.post("/v1/devices/push-token", json={"platform": "android", "token": "grace-phone-token-" + "x" * 10}, headers=h)
    r = c.post(f"/v1/admin/support/enquiries/{e['id']}/messages", json={"body": "Found it, posted now."},
               headers=OFFICER).json()
    assert r["status"] == "pending_member" and r["firstResponseAt"] and r["assignee"] == "officer"
    c.drain()
    assert n.fcm.sent[-1]["data"]["type"] == "support_reply"
    msgs = c.get(f"/v1/support/enquiries/{e['id']}", headers=h).json()["messages"]
    assert [m["author"] for m in msgs] == ["member", "staff"] and msgs[1]["staff"] is None   # staff name hidden
    # member reply re-opens it
    assert c.get(f"/v1/admin/support/enquiries/{e['id']}", headers=OFFICER).json()["messages"][1]["internal"] is True
    c.put(f"/v1/admin/support/enquiries/{e['id']}", json={"status": "resolved"}, headers=OFFICER)
    r = c.post(f"/v1/support/enquiries/{e['id']}/messages", json={"message": "Thanks, but the amount is wrong"}, headers=h)
    assert r.json()["status"] == "open"
    r = c.put(f"/v1/admin/support/enquiries/{e['id']}", json={"assignee": "maria", "priority": "high"}, headers=OFFICER).json()
    assert r["assignee"] == "maria" and r["priority"] == "high"
    assert c.put(f"/v1/admin/support/enquiries/{e['id']}", json={"status": "lost"}, headers=OFFICER).status_code == 422
    assert c.get(f"/v1/admin/support/attachments/{att['id']}", headers=OFFICER).status_code == 200
    with store().conn() as conn:
        actions = {r[0] for r in conn.execute("SELECT action FROM audit WHERE actor='staff:officer'")}
    assert {"support_enquiry_viewed", "support_reply", "support_note", "support_attachment_viewed"} <= actions


def test_support_sla_overdue(wsg, monkeypatch):
    c, _, _ = wsg
    h = enrol(c)
    e = c.post("/v1/support/enquiries", json={"subject": "Card", "message": "Where is my card?"}, headers=h).json()
    real = engagement.now
    monkeypatch.setattr(engagement, "now", lambda: real() + 25 * 3600)
    box = c.get("/v1/admin/support/enquiries?overdue=true", headers=OFFICER).json()
    assert box["total"] == 1 and box["items"][0]["id"] == e["id"] and box["counts"]["overdue"] == 1


def test_support_flood_guard(wsg):
    c, _, _ = wsg
    h = enrol(c)
    for i in range(5):
        assert c.post("/v1/support/enquiries", json={"subject": f"Q {i}", "message": "?"}, headers=h).status_code == 200
    assert c.post("/v1/support/enquiries", json={"subject": "Q 6", "message": "?"}, headers=h).status_code == 429


# ---------------------------------------------------------------- referrals

def test_referral_sources(wsg):
    c, core, _ = wsg
    r = c.get("/v1/admin/analytics/referrals", headers=OFFICER).json()
    assert r == {"total": 4, "sources": [{"source": "Church service", "count": 2}, {"source": "Friend", "count": 1},
                                         {"source": "Not stated", "count": 1}]}
    assert core.datatable_queries[0]["request"]["resultColumns"] == ["client_id", "referral_source"]
    assert c.get("/v1/admin/analytics/referrals", headers=STAFF["teller"]).status_code == 403


# ---------------------------------------------------------------- member card

def test_member_card_and_staff_verification(wsg):
    c, _, _ = wsg
    h = enrol(c)
    card = c.get("/v1/member-card", headers=h).json()
    assert card["name"] == "Grace Nakato" and card["memberNo"] == "000000001" and card["status"] == "active"
    assert card["validUntil"] and card["validUntil"].endswith("-03-15")
    assert card["photoUrl"] == "/mobile/api/v1/member-card/photo" and card["qr"].startswith("ZCS1.")
    photo = c.get("/v1/member-card/photo", headers=h)
    assert photo.headers["content-type"] == "image/png" and photo.content == PNG

    ok = c.post("/v1/admin/member-card/verify", json={"payload": card["qr"]}, headers=OFFICER).json()
    assert ok["valid"] and ok["clientId"] == 1 and ok["name"] == "Grace Nakato" and ok["current"]

    prefix, body, mac = card["qr"].split(".")
    data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    data["c"] = 2                                                              # tamper: someone else's member id
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    bad = c.post("/v1/admin/member-card/verify", json={"payload": f"{prefix}.{forged}.{mac}"}, headers=OFFICER).json()
    assert bad == {"valid": False, "reason": "bad_signature"}
    assert c.post("/v1/admin/member-card/verify", json={"payload": "hello"}, headers=OFFICER).json()["reason"] == "not_a_card"
    assert c.post("/v1/admin/member-card/verify", json={"payload": card["qr"]}, headers=STAFF["teller"]).status_code == 403


def test_member_card_key_required(wsg, monkeypatch):
    c, _, _ = wsg
    h = enrol(c)
    monkeypatch.setenv("MEMBER_CARD_KEY", "")
    assert c.get("/v1/member-card", headers=h).status_code == 503


def test_card_signed_with_other_key_is_rejected(monkeypatch):
    monkeypatch.setenv("MEMBER_CARD_KEY", "key-one")
    token = engagement.sign_card({"c": 1, "m": "000000001", "v": "2027-03-15", "i": 1})
    assert engagement.verify_card(token)["valid"]
    monkeypatch.setenv("MEMBER_CARD_KEY", "key-two")
    assert engagement.verify_card(token) == {"valid": False, "reason": "bad_signature"}
