"""WhatsApp (LipaChat) onboarding and payments chat. Real registration module + fake Fineract; no network."""

import asyncio
import json
import re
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
        return "\n".join(m.get("message") or m.get("text") or m.get("body") or "" for m in msgs)


@pytest.fixture
def env(tmp_path, monkeypatch):
    core, outbox = configure(main, tmp_path, monkeypatch)
    monkeypatch.setenv("LIPACHAT_API_KEY", "key-123")
    monkeypatch.setenv("LIPACHAT_FROM", "256700000000")
    monkeypatch.setenv("WA_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("WA_IMAGE_PAUSE", "0")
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


def test_full_onboarding_then_payment(env, monkeypatch):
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
    assert "Welcome back, *Achieng* 👋" in chat.texts(r) and client["accountNo"] in chat.texts(r)
    menu = [m for m in r if "buttons" in m and m["buttons"] and "sectionItems" in m["buttons"][0]][0]
    rows = [i for sec in menu["buttons"] for i in sec["sectionItems"]]
    assert menu["buttonText"] == "Menu" and [i["id"] for i in rows] == [str(n) for n in range(1, 11)]
    assert all(len(i["title"]) <= 24 and len(i["description"]) <= 72 for i in rows)
    assert [s_["sectionTitle"] for s_ in menu["buttons"]] == ["Money", "Records", "Family and groups", "More"]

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

    monkeypatch.setattr(whatsapp, "_as_member", fake_as_member)
    r = chat.say("2")
    assert "UGX 40,000" in chat.texts(r)
    chat.say("menu")
    r = chat.say("1")
    t = chat.texts(r)
    assert "1. Joining fee — UGX 50,000" in t and "Buy shares" in t
    r = chat.say("1")
    assert last_buttons(r) == ["momo", "card", "bank"]
    r = chat.say(button="momo")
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


def test_first_welcome_has_logo_and_note_later_ones_do_not(env):
    c, core, outbox, sent, _ = env
    chat = Chat(c, sent)
    r = chat.say("Hi")
    img = [m for m in r if m.get("mediaType") == "IMAGE"]
    assert len(img) == 1 and img[0]["mediaUrl"] == "https://testserver/v1/whatsapp/brand/zera-welcome.png"
    assert "Welcome to Zera Covenant Scheme" in img[0]["caption"] and "Multiplying the seed" in img[0]["caption"]
    assert last_buttons(r) == ["join", "member", "human"]
    notes = [m for m in r if "Good to know" in (m.get("message") or "")][0]["message"]
    assert "UGX 50,000" in notes and "UGX 20,000" in notes and "first 12 months" in notes and "Save. Invest. Build." in img[0]["caption"]
    png = c.get("/v1/whatsapp/brand/zera-welcome.png")
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n" and png.headers["content-type"] == "image/png"
    r = chat.say("menu")                                   # not the first time: words and buttons only, no picture
    assert "Welcome to Zera Covenant Scheme" in chat.texts(r) and "Good to know" not in chat.texts(r)
    assert not [m for m in r if m.get("mediaType")]


def test_code_can_be_sent_in_the_chat_itself(env, monkeypatch):
    c, core, outbox, sent, _ = env
    monkeypatch.setenv("WA_OTP_CHANNEL", "whatsapp")
    whatsapp._otp_patched = False
    chat = Chat(c, sent)
    for step in [dict(text="Hi"), dict(button="join"), dict(button="accept"), dict(button="ug")]:
        r = chat.say(**step)
    assert last_buttons(r) == ["sms", "email"] and "Here in WhatsApp" in str(r)
    before = len(outbox)
    r = chat.say(button="sms")
    assert "in this chat" in chat.texts(r) and len(outbox) == before           # not sent by SMS
    code = re.search(r"verification code is \*(\d{6})\*", chat.texts(r)).group(1)
    assert "Number confirmed" in chat.texts(chat.say(code))


def test_menu_list_falls_back_to_text_when_lists_are_refused(env, monkeypatch):
    c, core, outbox, sent, _ = env
    async def refuse(*a, **k):
        raise whatsapp.SendError("no lists")
    monkeypatch.setattr(whatsapp, "send_list", refuse)
    out = whatsapp.Out("256772123456")
    whatsapp._member_menu(out, {}, {"account_no": "000000007", "details": '{"firstName": "Achieng"}'})
    import asyncio
    asyncio.run(out.flush())
    last = sent[-1]
    assert "6️⃣  Children" in last["message"] and "Welcome back, *Achieng*" in last["message"]


def test_banner_returns_for_a_new_conversation_and_on_start(env):
    c, core, outbox, sent, _ = env
    chat = Chat(c, sent)
    chat.say("Hi")
    assert not [m for m in chat.say("menu") if m.get("mediaType")]
    with main.store().conn() as db:                      # the last conversation timed out
        db.execute("UPDATE whatsapp_sessions SET updated_at = updated_at - 7 * 86400")
    assert [m for m in chat.say("Hi") if m.get("mediaType") == "IMAGE"]
    chat.say("stop")
    assert [m for m in chat.say("start") if m.get("mediaType") == "IMAGE"]


def test_logo_failure_still_sends_the_welcome_words(env, monkeypatch):
    c, core, outbox, sent, _ = env

    async def broken(to, url, caption):
        raise whatsapp.SendError("no media")

    monkeypatch.setattr(whatsapp, "send_image", broken)
    r = Chat(c, sent).say("Hi")
    assert "Welcome to Zera Covenant Scheme" in Chat.texts(r) and last_buttons(r) == ["join", "member", "human"]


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


# ---------------------------------------------------------------- everything after approval, against a stubbed gateway

@pytest.fixture
def member_chat(env, monkeypatch):
    """A chat with an active member (row inserted directly) and a stub for the gateway calls made as that member."""
    c, core, outbox, sent, fetched = env
    with main.store().conn() as db:
        db.execute("""INSERT INTO registration_applications (id, kind, status, channel, phone, client_id, account_no,
                      created_at, updated_at) VALUES ('app_' || hex(randomblob(10)), 'individual', 'active', 'sms',
                      '+256772123456', 7, '000000007', 1, 1)""")
    calls = []
    script = {}

    async def stub(client_id, digits, method, path, **kw):
        calls.append((method, path, kw.get("json"), kw.get("params")))
        hit = script.get((method, path))
        if callable(hit):
            hit = hit(kw)
        if hit is None:
            raise AssertionError(f"unexpected call {method} {path}")
        return hit

    monkeypatch.setattr(whatsapp, "_as_member", stub)
    return Chat(c, sent), c, sent, calls, script


def J(body, status=200):
    return httpx.Response(status, json=body)


def test_card_and_bank_payments_give_a_link_or_instructions(member_chat):
    chat, c, sent, calls, script = member_chat
    script[("GET", "/v1/obligations")] = J({"actions": [{"kind": "annual_subscription", "amount": 20000}]})
    script[("POST", "/v1/payments")] = lambda kw: J({
        "id": "pi_9", "reference": "ZCS-CARD01", "amount": kw["json"]["amount"], "status": "pending",
        "purpose": kw["json"]["purpose"], "checkoutUrl": "https://pay.example/checkout/abc",
        "bankInstructions": {"bank": "Stanbic", "account": "9030001234"}})
    chat.say("menu")
    chat.say("1")
    r = chat.say("1")
    assert last_buttons(r) == ["momo", "card", "bank"]
    assert "email" in chat.texts(chat.say(button="card")).lower()
    r = chat.say("sarah@example.org")
    assert "https://pay.example/checkout/abc" in chat.texts(r) and "ZCS-CARD01" in chat.texts(r)
    post = [x for x in calls if x[0] == "POST"][0][2]
    assert post["channel"] == "card" and post["payer"] == "sarah@example.org"
    chat.say("1")
    chat.say("1")
    r = chat.say(button="bank")
    assert "Stanbic" in chat.texts(r) and "ZCS-CARD01" in chat.texts(r)
    assert [x for x in calls if x[0] == "POST"][-1][2]["channel"] == "bank"


def test_receipts_statements_and_news(member_chat):
    chat, c, sent, calls, script = member_chat
    pdf = httpx.Response(200, content=b"%PDF-1.4 fake", headers={"content-type": "application/pdf"})
    script[("GET", "/v1/payments")] = J({"items": [
        {"id": "pi_1", "reference": "ZCS-AAA111", "amount": 50000, "status": "posted", "purpose": "joining_fee", "message": ""},
        {"id": "pi_2", "reference": "ZCS-BBB222", "amount": 20000, "status": "failed", "purpose": "savings_deposit", "message": ""}]})
    script[("GET", "/v1/receipts/pi_1.pdf")] = pdf
    script[("GET", "/v1/savings/summary")] = J({"accounts": [{"id": 3, "accountNo": "000003"}], "totalBalance": 1})
    script[("GET", "/v1/statements.pdf")] = pdf
    script[("GET", "/v1/announcements")] = J({"items": [{"title": "AGM on 20 Dec", "summary": "All members are invited."}]})
    chat.say("menu")
    r = chat.say("4")
    assert "ZCS-AAA111" in chat.texts(r) and "ZCS-BBB222" in chat.texts(r)
    assert "not been completed" in chat.texts(chat.say("2"))
    before = len(sent)
    chat.say("1")
    media = [m for m in sent[before:] if m.get("mediaType") == "DOCUMENT"]
    assert len(media) == 1 and media[0]["filename"] == "Receipt-ZCS-AAA111.pdf" and media[0]["mediaUrl"].startswith("https://testserver/v1/whatsapp/files/")
    path = media[0]["mediaUrl"].replace("https://testserver", "")
    got = c.get(path)
    assert got.status_code == 200 and got.content == b"%PDF-1.4 fake" and got.headers["content-type"] == "application/pdf"
    assert c.get(path.rsplit("/", 2)[0] + "/wrong/x.pdf").status_code == 404
    chat.say("menu")
    before = len(sent)
    chat.say("5")
    assert any(m.get("mediaType") == "DOCUMENT" and m["filename"].startswith("Savings-statement") for m in sent[before:])
    chat.say("menu")
    assert "AGM on 20 Dec" in chat.texts(chat.say("9"))


def test_update_details_goes_through_change_requests(member_chat):
    chat, c, sent, calls, script = member_chat
    script[("POST", "/v1/profile/change-requests")] = J({"applied": ["email"], "requests": [{"id": 1}]})
    chat.say("menu")
    assert "new phone" in chat.texts(chat.say("8") and chat.say("1")).lower()
    chat.say("0772 555 666")
    r = chat.say("new@example.org")
    assert "sent to our staff for approval" in chat.texts(r) and "updated: email" in chat.texts(r)
    sent_body = [x for x in calls if x[1] == "/v1/profile/change-requests"][0][2]
    assert sent_body == {"kind": "contact", "changes": {"phone": "+256772555666", "email": "new@example.org"}}
    chat.say("menu")
    chat.say("8")
    chat.say("3")
    chat.say("Okello James")
    chat.say("Brother")
    r = chat.say("0752 000111")
    assert [x for x in calls if x[1] == "/v1/profile/change-requests"][-1][2]["kind"] == "next_of_kin"


def test_family_register_child_upload_docs_and_save_for_child(member_chat):
    chat, c, sent, calls, script = member_chat
    script[("GET", "/v1/children")] = J({"children": [
        {"clientId": 31, "displayName": "Grace Auma", "ageYears": 9, "status": "active", "savingsId": 77, "balance": 20000},
        {"clientId": 32, "displayName": "Ben Auma", "ageYears": 4, "status": "submitted", "savingsId": None}]})
    script[("POST", "/v1/children")] = J({"clientId": 40, "displayName": "Joy Auma", "status": "submitted"})
    script[("POST", "/v1/children/40/documents")] = J({})
    script[("GET", "/v1/obligations")] = J({"actions": []})
    script[("POST", "/v1/payments")] = lambda kw: J({"id": "pi_c", "reference": "ZCS-KID001", "amount": kw["json"]["amount"],
                                                     "status": "pending", "purpose": kw["json"]["purpose"]})
    chat.say("menu")
    r = chat.say("6")
    t = chat.texts(r)
    assert "Grace Auma" in t and "UGX 20,000" in t and "waiting for staff" in t
    assert "not active yet" in chat.texts(chat.say("2"))
    chat.say("add")
    chat.say("Joy")
    chat.say("Auma")
    chat.say("03/02/2019")
    r = chat.say(button="parent")
    assert "registered and waiting" in chat.texts(r) and "birth certificate" in chat.texts(r)
    body = [x for x in calls if x[1] == "/v1/children" and x[0] == "POST"][0][2]
    assert body == {"firstName": "Joy", "lastName": "Auma", "dateOfBirth": "2019-02-03", "relationship": "parent"}
    r = chat.say(media=IMG)
    assert "staff will verify" in chat.texts(r)
    doc = [x for x in calls if x[1] == "/v1/children/40/documents"][0][2]
    assert doc["kind"] == "birth_certificate" and doc["contentType"] == "image/jpeg" and doc["dataBase64"]
    # saving for an active child uses the child purpose and the child's savings account
    chat.say("menu")
    chat.say("6")
    r = chat.say("1")
    assert "Grace" in chat.texts(r) and "How much" in chat.texts(r)
    chat.say("20000")
    chat.say(button="momo")
    chat.say(button="yes")
    post = [x for x in calls if x[1] == "/v1/payments" and x[0] == "POST"][-1][2]
    assert post["purpose"] == "child_savings_deposit" and post["targetId"] == 77 and post["amount"] == 20000


def test_group_registration_collects_signatories_owners_and_documents(member_chat):
    chat, c, sent, calls, script = member_chat
    script[("GET", "/v1/institutions")] = J({"institutions": [{"id": 5, "name": "Old Group", "status": "active"}]})
    script[("GET", "/v1/approvals")] = J({"approvals": [{"id": "a1"}]})
    created = []

    def create(kw):
        created.append(kw["json"])
        return J({"id": 9, "name": "Kampala Youth Fellowship", "status": "submitted"})
    script[("POST", "/v1/institutions")] = create
    script[("POST", "/v1/institutions/9/documents")] = J({})
    chat.say("menu")
    r = chat.say("7")
    assert "Old Group" in chat.texts(r) and "1 payment approval" in chat.texts(r) and "PIN" in chat.texts(r)
    chat.say("add")
    chat.say(button="legal")
    chat.say("4")                                    # ngo
    chat.say("Kampala Youth Fellowship")
    chat.say("80020123")
    chat.say("Ntinda, Kampala")
    r = chat.say("0772 000 111")
    assert "Beneficial owners" in chat.texts(r)
    chat.say("Peter Okello")
    chat.say("cf90052100abc1")
    chat.say("ug")
    r = chat.say("60")
    assert "Added" in chat.texts(r)
    r = chat.say("done")
    assert "at least *2*" in chat.texts(r)
    assert "need at least 2" in chat.texts(chat.say("done"))
    r = chat.say("000000007")                        # their own number is refused
    assert "different member" in chat.texts(r)
    r = chat.say("000000012")
    assert "DONE" in chat.texts(r)
    r = chat.say("done")
    assert "waiting for staff approval" in chat.texts(r) and "certificate" in chat.texts(r)
    body = created[0]
    assert body["kind"] == "legal" and body["category"] == "ngo" and body["registrationNo"] == "80020123"
    assert body["signatories"] == [{"memberNo": "000000012"}] and body["phone"] == "+256772000111"
    assert body["beneficialOwners"] == [{"name": "Peter Okello", "idNumber": "CF90052100ABC1", "nationality": "UG", "ownershipPct": 60.0}]
    chat.say(media=IMG)
    r = chat.say("skip")                             # constitution later
    assert "Staff will review" in chat.texts(r)
    assert [x for x in calls if x[1] == "/v1/institutions/9/documents"][0][2]["kind"] == "certificate"


def test_staff_asks_for_more_information_and_member_resends(env):
    c, core, outbox, sent, fetched = env
    chat = Chat(c, sent)
    onboard(chat, outbox)
    for _ in range(3):
        chat.say(media=IMG)
    chat.say(button="submit")
    with main.store().conn() as db:
        app = dict(db.execute("SELECT * FROM registration_applications").fetchone())
    r = c.post(f"/v1/admin/applications/{app['id']}/request-info", headers=OFFICER,
               json={"message": "Your selfie is blurred.", "documents": ["selfie"]})
    assert r.status_code == 200, r.text
    r = chat.say("status")
    assert "selfie is blurred" in chat.texts(r) and "selfie" in chat.texts(r).lower()
    r = chat.say(media=IMG)
    assert "sent your application back for review" in chat.texts(r)
    with main.store().conn() as db:
        assert db.execute("SELECT status FROM registration_applications").fetchone()[0] == "submitted"
