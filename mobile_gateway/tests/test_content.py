# app.main must be imported before any app.routers module (see tests/_wsg_fakes.py)
from tests._wsg_fakes import STAFF, enrol, wsg  # noqa: F401
import time

import pytest

from app.routers import content
from app.store import now

COMMS, OFFICER, TELLER = STAFF["comms"], STAFF["officer"], STAFF["teller"]


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def create(c, **kw):
    body = {"title": "AGM on 20 December", "body": "Join us at **10am**.\n\n- Agenda\n- Elections",
            "category": "agm_notice", "audience": "members", "notify": False}
    body.update(kw)
    r = c.post("/v1/admin/content", json=body, headers=COMMS)
    assert r.status_code == 200, r.text
    return r.json()


def test_markdown_lite_never_produces_html():
    blocks = content.render_blocks("# Hello <script>alert(1)</script>\n\nSee **bold** and *it* "
                                   "[site](https://zera.example) and [bad](javascript:alert(1))\n- one\n> quoted")
    assert blocks[0] == {"type": "h", "level": 1, "spans": [{"text": "Hello <script>alert(1)</script>"}]}
    spans = blocks[1]["spans"]
    assert {"text": "bold", "bold": True} in spans and {"text": "it", "italic": True} in spans
    assert {"text": "site", "href": "https://zera.example"} in spans
    assert not any(s.get("href", "").startswith("javascript") for s in spans)
    assert any("javascript:alert(1)" in s["text"] for s in spans)  # shown as text, not a link
    assert [b["type"] for b in blocks[2:]] == ["li", "quote"]


def test_staff_permissions(wsg):
    c, _, _ = wsg
    assert c.post("/v1/admin/content", json={"title": "x"}).status_code == 401
    assert c.post("/v1/admin/content", json={"title": "x"}, headers=TELLER).status_code == 403
    assert c.post("/v1/admin/content", json={"title": "x"}, headers=OFFICER).status_code == 403
    assert c.get("/v1/admin/content", headers=OFFICER).status_code == 200      # read-only role may look
    assert c.get("/v1/admin/content", headers=TELLER).status_code == 403


def test_validation(wsg):
    c, _, _ = wsg
    assert c.post("/v1/admin/content", json={"title": " "}, headers=COMMS).json()["code"] == "title_required"
    assert c.post("/v1/admin/content", json={"title": "a", "category": "spam"}, headers=COMMS).json()["code"] == "bad_category"
    assert c.post("/v1/admin/content", json={"title": "a", "audience": "everyone"}, headers=COMMS).json()["code"] == "bad_audience"
    r = c.post("/v1/admin/content", json={"title": "a", "publishAt": "2026-12-10T10:00", "expiresAt": "2026-12-09"},
               headers=COMMS)
    assert r.json()["code"] == "bad_expiry"


def test_draft_publish_unpublish_archive(wsg):
    c, _, _ = wsg
    h = enrol(c)
    post = create(c)
    assert post["status"] == "draft" and post["blocks"][0]["type"] == "p"
    assert c.get("/v1/announcements", headers=h).json()["total"] == 0          # drafts are invisible
    r = c.post(f"/v1/admin/content/{post['id']}/publish", json={}, headers=COMMS).json()
    assert r["status"] == "published" and r["publishedAt"]
    feed = c.get("/v1/announcements", headers=h).json()
    assert feed["total"] == 1 and feed["unread"] == 1 and feed["items"][0]["read"] is False
    assert "body" not in feed["items"][0] and feed["items"][0]["blocks"]
    assert c.post(f"/v1/announcements/{post['id']}/read", headers=h).json() == {"ok": True}
    assert c.get("/v1/announcements", headers=h).json()["unread"] == 0
    assert c.get(f"/v1/admin/content/{post['id']}", headers=COMMS).json()["readCount"] == 1
    assert c.post(f"/v1/admin/content/{post['id']}/unpublish", headers=COMMS).json()["status"] == "draft"
    assert c.get(f"/v1/announcements/{post['id']}", headers=h).status_code == 404
    assert c.post(f"/v1/admin/content/{post['id']}/archive", headers=COMMS).json()["status"] == "archived"
    assert c.post(f"/v1/admin/content/{post['id']}/publish", json={}, headers=COMMS).json()["code"] == "archived"


def test_schedule_and_expiry(wsg, monkeypatch):
    c, _, _ = wsg
    h = enrol(c)
    t = now()
    post = create(c, expiresAt=iso(t + 7200))
    r = c.post(f"/v1/admin/content/{post['id']}/publish", json={"publishAt": iso(t + 3600)}, headers=COMMS).json()
    assert r["status"] == "scheduled"
    assert c.get("/v1/announcements", headers=h).json()["total"] == 0
    assert c.get("/v1/admin/content?status=scheduled", headers=COMMS).json()["total"] == 1
    monkeypatch.setattr(content, "now", lambda: t + 3700)
    assert c.get("/v1/announcements", headers=h).json()["total"] == 1
    monkeypatch.setattr(content, "now", lambda: t + 7300)
    assert c.get("/v1/announcements", headers=h).json()["total"] == 0
    assert c.get("/v1/admin/content?status=expired", headers=COMMS).json()["total"] == 1


def test_naive_times_are_kampala():
    assert content.parse_time("2026-12-08T09:00") == content.parse_time("2026-12-08T06:00:00Z")


def test_audience_and_category_filtering(wsg, monkeypatch):
    c, _, _ = wsg
    h = enrol(c)
    for aud in ("all", "members", "applicants", "institutions", "guardians"):
        p = create(c, title=f"for {aud}", audience=aud, category="announcement")
        c.post(f"/v1/admin/content/{p['id']}/publish", json={}, headers=COMMS)
    edu = create(c, title="Budgeting 101", category="education", audience="all")
    c.post(f"/v1/admin/content/{edu['id']}/publish", json={}, headers=COMMS)
    titles = {i["title"] for i in c.get("/v1/announcements", headers=h).json()["items"]}
    assert titles == {"for all", "for members"}
    assert [i["title"] for i in c.get("/v1/education", headers=h).json()["items"]] == ["Budgeting 101"]

    async def guardian(_):
        return {"all", "members", "guardians"}
    monkeypatch.setattr(content, "member_audiences", guardian)
    titles = {i["title"] for i in c.get("/v1/announcements", headers=h).json()["items"]}
    assert titles == {"for all", "for members", "for guardians"}
    # public feed (no sign-in): only everyone / applicants posts, never education
    pub = {i["title"] for i in c.get("/v1/public/announcements").json()["items"]}
    assert pub == {"for all", "for applicants"}


def test_publish_fans_out_once_respecting_preferences(wsg):
    c, _, n = wsg
    h1 = enrol(c)
    h2 = enrol(c, client_id=2, member_no="000000002", device="f" * 43)
    c.post("/v1/devices/push-token", json={"platform": "android", "token": "tok-grace-" + "x" * 20}, headers=h1)
    c.post("/v1/devices/push-token", json={"platform": "ios", "token": "tok-james-" + "y" * 20}, headers=h2)
    # James turns announcement pushes off
    r = c.put("/v1/notifications/preferences", json={"preferences": {"announcements": {"push": False}}}, headers=h2)
    assert r.status_code == 200 and r.json()["preferences"]["announcements"]["push"] is False
    post = create(c, notify=True, title="New savings product")
    c.post(f"/v1/admin/content/{post['id']}/publish", json={}, headers=COMMS)
    c.drain()
    assert [m["token"] for m in n.fcm.sent] == ["tok-grace-" + "x" * 20]
    assert n.fcm.sent[0]["notification"]["title"] == "New savings product"
    assert c.get(f"/v1/admin/content/{post['id']}", headers=COMMS).json()["notifiedAt"]
    # publishing again (or the scheduler job) does not notify twice
    c.post(f"/v1/admin/content/{post['id']}/unpublish", headers=COMMS)
    c.post(f"/v1/admin/content/{post['id']}/publish", json={}, headers=COMMS)
    c.portal.call(content._due_fan_outs)
    c.drain()
    assert len(n.fcm.sent) == 1


def test_scheduled_post_notifies_when_job_runs(wsg, monkeypatch):
    c, _, n = wsg
    h = enrol(c)
    c.post("/v1/devices/push-token", json={"platform": "android", "token": "tok-grace-" + "x" * 20}, headers=h)
    t = now()
    post = create(c, notify=True)
    c.post(f"/v1/admin/content/{post['id']}/publish", json={"publishAt": iso(t + 600)}, headers=COMMS)
    c.portal.call(content._due_fan_outs)
    c.drain()
    assert n.fcm.sent == []                                                  # not yet
    monkeypatch.setattr(content, "now", lambda: t + 700)
    c.portal.call(content._due_fan_outs)
    c.drain()
    assert len(n.fcm.sent) == 1


def test_attachment_pdf_only(wsg):
    c, _, _ = wsg
    h = enrol(c)
    post = create(c, audience="all")
    hdr = dict(COMMS, **{"Content-Type": "application/pdf", "X-Filename": "../../agm notice.pdf"})
    assert c.put(f"/v1/admin/content/{post['id']}/attachment", content=b"MZ\x90", headers=hdr).status_code == 415
    assert c.put(f"/v1/admin/content/{post['id']}/attachment", content=b"%PDF-1.4 x",
                 headers=dict(COMMS, **{"Content-Type": "image/png"})).status_code == 415
    r = c.put(f"/v1/admin/content/{post['id']}/attachment", content=b"%PDF-1.4 hello", headers=hdr)
    assert r.json()["attachment"] == {"name": "agm notice.pdf", "size": 14}
    big = b"%PDF-" + b"0" * (5 * 1024 * 1024)
    assert c.put(f"/v1/admin/content/{post['id']}/attachment", content=big, headers=hdr).status_code == 413
    assert c.get(f"/v1/content/{post['id']}/attachment.pdf", headers=h).status_code == 404   # draft
    c.post(f"/v1/admin/content/{post['id']}/publish", json={}, headers=COMMS)
    r = c.get(f"/v1/content/{post['id']}/attachment.pdf", headers=h)
    assert r.status_code == 200 and r.content == b"%PDF-1.4 hello" and r.headers["content-type"] == "application/pdf"


def test_scheme_public_has_no_internal_ids(wsg):
    c, _, _ = wsg
    r = c.get("/v1/scheme/public")
    assert r.status_code == 200
    body = r.json()
    assert body["fees"]["joiningFee"] == 50000 and body["shares"]["unitPrice"] == 50000
    assert body["savings"]["monthlyMinimum"] == 20000 and body["terms"]["version"]
    assert "fineract" not in r.text and "joiningFeeChargeId" not in r.text
    assert "18" in body["eligibility"]["summary"]


@pytest.mark.parametrize("path", ["/v1/announcements", "/v1/education", "/v1/announcements/1/read"])
def test_member_routes_need_session(wsg, path):
    c, _, _ = wsg
    assert (c.get(path) if "read" not in path else c.post(path)).status_code == 401
