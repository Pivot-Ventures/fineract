"""WhatsApp (LipaChat) onboarding and payments chat. Real registration module + fake Fineract; no network."""

import asyncio
import json
import os

import httpx
import pytest

os.environ.setdefault("FINERACT_URL", "http://core")
os.environ.setdefault("FINERACT_USER", "svc")
os.environ.setdefault("FINERACT_PASSWORD", "x")

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.routers import whatsapp  # noqa: E402
from registration_fakes import JPEG, OFFICER, configure  # noqa: E402

FROM = "256772123456"                      # the member's WhatsApp number
SECRET = "s3cret-for-tests-0123456789"
IMG = "https://media.lipachat.test/img/1"


class Chat:
    """Plays the LipaChat side: posts inbound callbacks, collects what the bot sent back."""

    def __init__(self, client, sent, who=FROM):
        self.c, self.sent, self.who, self.n = client, sent, who, 0

    def post(self, kind="inbound", token=None, payload=None):
        token = token or whatsapp.webhook_token(SECRET, kind)
        return self.c.post(f"/v1/whatsapp/webhook/{token}/{kind}", json=payload)

    def say(self, text="", button=None, media=None, msg_id=None):
        self.n += 1
        before = len(self.sent)
        m = {"messageId": msg_id or f"in-{self.who}-{self.n}", "from": self.who, "to": "256700000000", "type": "TEXT",
             "text": text}
        if button:
            m.update(type="BUTTON", interactive={"button_reply": {"id": button, "title": button}}, text=None)
        if media:
            m.update(type="IMAGE", image={"url": media}, text=None)
        r = self.post(payload=m)
        assert r.status_code == 200, r.text
        return [x for x in self.sent[before:] if x["to"] == self.who]

    @staticmethod
    def texts(msgs):
        return "\n".join(m.get("message") or m.get("text") or "" for m in msgs)


@pytest.fixture
def env(tmp_path, monkeypatch):
    core, outbox = configure(main, tmp_path, monkeypatch)
    monkeypatch.setenv("LIPACHAT_API_KEY", "key-123")
    monkeypatch.setenv("LIPACHAT_FROM", "256700000000")
    monkeypatch.setenv("WA_WEBHOOK_SECRET", SECRET)
    sent: list = []
    fetched: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "gateway.lipachat.com":
            assert request.headers["apiKey"] == "key-123"
            sent.append(json.loads(request.content))
            return httpx.Response(200, json={"status": "success", "data": {"messageId": "x", "status": "SENT"}})
        fetched.append(str(request.url))
        if request.url.path.endswith("/bad"):
            return httpx.Response(200, content=b"not an image at all")
        return httpx.Response(200, content=JPEG)

    monkeypatch.setattr(whatsapp, "transport", httpx.MockTransport(handler))
    whatsapp._locks.clear()
    return TestClient(main.app), core, outbox, sent, fetched


def last_buttons(msgs):
    return [b["id"] for b in msgs[-1].get("buttons", [])]


def onboard(chat, outbox, nationality="ug", dob="17/05/1990"):
    r = chat.say("Hi")
    assert last_buttons(r) == ["join", "member", "human"]
    r = chat.say(button="join")
    assert last_buttons(r) == ["accept", "read", "decline"]
    r = chat.say(button="accept")
    assert last_buttons(r) == ["ug", "foreign"]
    r = chat.say(button=nationality)
    assert last_buttons(r) == ["sms", "email"]
    r = chat.say(button="sms")
    assert "6-digit code" in chat.texts(r) and "+256•••456" in chat.texts(r)
    r = chat.say(outbox[-1]["code"])
    assert "Number confirmed" in chat.texts(r) and "first name" in chat.texts(r)
    for answer in ["achieng", "AUMA", dob]:
        r = chat.say(answer)
    assert last_buttons(r) == ["male", "female"]
    chat.say(button="female")
    for answer in ["Plot 4 Kira Road", "Kampala", "CF90052100XYZ1", "Okello James", "Spouse", "0752 000111",
                   "PH-1001", "Kampala Central", "achieng@example.org"]:
        r = chat.say(answer)
    return r


def test_full_onboarding_then_payment(env):
    c, core, outbox, sent, fetched = env
    chat = Chat(c, sent)
    r = onboard(chat, outbox)
    assert "front" in chat.texts(r).lower()
    # a non-image is refused politely, a real photo is accepted
    r = chat.say(media="https://media.lipachat.test/img/bad")
    assert "could not read" in chat.texts(r)
    chat.say(media=IMG)
    chat.say(media=IMG)
    r = chat.say(media=IMG)
    assert "All documents received" in chat.texts(r) and last_buttons(r) == ["submit", "restart"]
    assert "•••XYZ1" in chat.texts(r) and "CF90052100XYZ1" not in chat.texts(r)
    r = chat.say(button="submit")
    assert "Application received" in chat.texts(r) and "pending review" in chat.texts(r)

    cid = max(core.clients)
    client = core.clients[cid]
    assert client["active"] is False and client["mobileNo"] == "+256772123456"
    with main.store().conn() as db:
        app = dict(db.execute("SELECT * FROM registration_applications").fetchone())
        # the terms acceptance is recorded against the WhatsApp conversation, and the token is gone
        assert app["status"] == "submitted" and app["terms_ip"].startswith("wa-")
        sess = db.execute("SELECT * FROM whatsapp_sessions").fetchone()
        assert sess["reg_token"] is None and sess["app_id"] == app["id"]
        assert FROM not in json.dumps(dict(sess))
    r = chat.say("status")      # not a member yet: STATUS is only for members, so this is a normal message
    assert "pending review" in chat.texts(r)

    # staff approve it in the usual way; the same chat now shows the member menu
    assert c.post(f"/v1/admin/applications/{app['id']}/verify", headers=OFFICER, json={"note": "seen"}).status_code == 200
    ra = c.post(f"/v1/admin/applications/{app['id']}/approve", headers=OFFICER, json={})
    assert ra.status_code == 200, ra.text
    r = chat.say("menu")
    assert last_buttons(r) == ["pay", "balances", "deposit"] and client["accountNo"] in chat.texts(r)

    # payments and balances go through the gateway as the member (stubbed here; Payments has its own tests)
    calls = []

    async def fake_as_member(client_id, digits, method, path, **kw):
        calls.append((client_id, method, path, kw.get("json")))
        if path == "/v1/obligations":
            return httpx.Response(200, json={
                "name": "Achieng Auma", "memberNo": client["accountNo"],
                "joiningFee": {"status": "due"}, "subscription": {"status": "due"},
                "shares": {"held": 0, "required": 1, "unitPrice": 50000, "value": 0},
                "savings": {"thisMonth": 0, "monthlyMinimum": 20000},
                "actions": [{"kind": "joining_fee", "amount": 50000},
                            {"kind": "annual_subscription", "amount": 20000},
                            {"kind": "shares", "shares": 1, "amount": 50000}]})
        if path == "/v1/savings/summary":
            return httpx.Response(200, json={"totalBalance": 40000})
        if path == "/v1/payments" and method == "POST":
            return httpx.Response(200, json={"id": "pi_1", "reference": "ZCS-ABC123", "amount": kw["json"]["amount"],
                                             "status": "pending", "purpose": kw["json"]["purpose"]})
        if path == "/v1/payments/pi_1":
            return httpx.Response(200, json={"id": "pi_1", "reference": "ZCS-ABC123", "amount": 120000, "status": "posted",
                                             "purpose": "joining_fee", "receiptNo": "RCP-2026-1"})
        raise AssertionError(path)

    whatsapp._as_member = fake_as_member
    r = chat.say(button="balances")
    assert "Savings balance: UGX 40,000" in chat.texts(r)
    chat.say("menu")
    r = chat.say(button="pay")
    t = chat.texts(r)
    assert "1. Joining fee — UGX 50,000" in t and "Buy shares" in t
    r = chat.say("1")
    assert last_buttons(r) == ["yes", "other", "cancel"] and "MTN" in chat.texts(r)
    r = chat.say(button="yes")
    pay = [x for x in calls if x[2] == "/v1/payments" and x[1] == "POST"][0]
    assert pay[3]["channel"] == "mtn" and pay[3]["purpose"] == "joining_fee" and pay[3]["amount"] == 50000
    assert "approve" in chat.texts(r).lower() and "never ask for your PIN" in chat.texts(r)
    # the result message is sent by the watcher once the payment is posted, then the watch row is removed
    before = len(sent)
    asyncio.run(whatsapp._watch_job())
    got = chat.texts([m for m in sent[before:] if m["to"] == FROM])
    assert "Payment received" in got and "ZCS-ABC123" in got and "RCP-2026-1" in got
    with main.store().conn() as db:
        assert db.execute("SELECT COUNT(*) FROM whatsapp_watch").fetchone()[0] == 0


def test_underage_applicant_is_stopped_with_the_reason(env):
    c, core, outbox, sent, _ = env
    chat = Chat(c, sent)
    this_year = __import__("datetime").date.today().year
    r = onboard(chat, outbox, dob=f"01/01/{this_year - 10}")
    assert "cannot take this application" in chat.texts(r) and "at least" in chat.texts(r)
    assert not core.clients.get(2)


def test_stop_start_and_dedupe_and_bad_token(env):
    c, core, outbox, sent, _ = env
    chat = Chat(c, sent)
    assert chat.post(token="x" * 40, payload={}).status_code == 404
    assert chat.post(kind="status", token=whatsapp.webhook_token(SECRET, "inbound"), payload={}).status_code == 404
    r = chat.say("hello", msg_id="dup-1")
    assert r
    assert chat.say("hello", msg_id="dup-1") == []                     # provider retry: answered once
    assert "will not get more messages" in chat.texts(chat.say("STOP"))
    assert chat.say("join") == []                                       # opted out: silence
    r = chat.say("START")
    assert last_buttons(r) == ["join", "member", "human"]


def test_member_number_unknown_and_decline(env):
    c, core, outbox, sent, _ = env
    chat = Chat(c, sent)
    chat.say("hi")
    assert "could not find a member" in chat.texts(chat.say(button="member"))
    chat.say("menu")
    chat.say(button="join")
    r = chat.say(button="decline")
    assert "Nothing was saved" in chat.texts(r)
    with main.store().conn() as db:
        assert db.execute("SELECT COUNT(*) FROM registration_applications").fetchone()[0] == 0


def test_callbacks_helper_and_status_updates(env):
    c, *_ = env
    r = c.get("/v1/admin/whatsapp/callbacks", headers=OFFICER)
    assert r.status_code == 200
    assert r.json()["inbound"] == f"/v1/whatsapp/webhook/{whatsapp.webhook_token(SECRET, 'inbound')}/inbound"
    tok = whatsapp.webhook_token(SECRET, "status")
    r = c.post(f"/v1/whatsapp/webhook/{tok}/status", json=[{"event": "MESSAGE_STATUS", "messageStatus": {
        "messageId": "m1", "status": "DELIVERED"}}])
    assert r.json()["updated"] == 1
    with main.store().conn() as db:
        assert db.execute("SELECT status FROM whatsapp_status WHERE message_id='m1'").fetchone()[0] == "delivered"


def test_media_links_must_be_public_https():
    for bad in ("http://x.com/a.jpg", "https://localhost/a", "https://10.0.0.5/a", "https://127.0.0.1/a",
                "https://db.internal/a", "https://[::1]/a"):
        assert whatsapp._safe_https(bad) is None
    assert whatsapp._safe_https("https://media.lipachat.com/a.jpg")
