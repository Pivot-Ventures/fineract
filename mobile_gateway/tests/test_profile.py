import json
import os

import pytest

os.environ.setdefault("FINERACT_URL", "http://core")
os.environ.setdefault("FINERACT_USER", "svc")
os.environ.setdefault("FINERACT_PASSWORD", "x")

from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from registration_fakes import (  # noqa: E402
    DEVICE, JPEG, OFFICER, PIN, TELLER, VIEWER, configure, full_application, session,
)


@pytest.fixture
def member(tmp_path, monkeypatch):
    core, outbox = configure(main, tmp_path, monkeypatch)
    c = TestClient(main.app)
    app_id, sub = full_application(c, outbox)
    cid = max(core.clients)
    return c, core, cid, app_id, session(sub["token"])


def approve(c, app_id, core, cid):
    c.post(f"/v1/admin/applications/{app_id}/approve", headers=OFFICER, json={})
    r = c.post("/v1/auth/login", json={"memberNo": core.clients[cid]["accountNo"], "pin": PIN, "deviceKey": DEVICE})
    return session(r.json()["token"])


def test_applicant_can_read_profile_and_member_too(member):
    c, core, cid, app_id, s = member
    p = c.get("/v1/profile", headers=s).json()
    assert p["accountStatus"] == "pending" and p["membershipNumber"] is None
    assert p["phone"] == "+256•••456" and p["address"]["district"] == "Kampala"
    assert p["identification"][0]["number"] == "•••XYZ1"
    assert p["nextOfKin"][0]["phone"] == "+256•••111"
    s2 = approve(c, app_id, core, cid)
    p = c.get("/v1/profile", headers=s2).json()
    assert p["accountStatus"] == "active" and p["membershipNumber"] == core.clients[cid]["accountNo"]
    assert c.get("/v1/profile").status_code == 401


def test_low_risk_changes_apply_directly(member):
    c, core, cid, _, s = member
    r = c.post("/v1/profile/change-requests", headers=s,
               json={"kind": "contact", "changes": {"email": "New@Example.org"}})
    assert r.status_code == 200 and r.json()["applied"] == ["email"] and r.json()["requests"] == []
    assert core.clients[cid]["emailAddress"] == "new@example.org"
    r = c.post("/v1/profile/change-requests", headers=s,
               json={"kind": "address", "changes": {"street": "Plot 9 Ntinda", "district": "Wakiso", "country": "ug"}})
    assert r.json()["applied"] == ["address"]
    assert core.datatables[("m_member_profile", cid)][0]["residential_district"] == "Wakiso"
    assert c.post("/v1/profile/change-requests", headers=s,
                  json={"kind": "contact", "changes": {"email": "nope"}}).json()["code"] == "bad_email"


def test_identity_change_needs_staff_approval(member):
    c, core, cid, _, s = member
    r = c.post("/v1/profile/change-requests", headers=s,
               json={"kind": "identity", "changes": {"lastName": "okello", "dateOfBirth": "1990-05-18"}})
    rid = r.json()["requests"][0]
    assert core.clients[cid]["lastname"] == "Auma"                       # not applied yet
    items = c.get("/v1/admin/profile-requests", headers=VIEWER).json()["items"]
    assert items[0]["id"] == rid and items[0]["changes"] == {"lastName": "Okello", "dateOfBirth": "1990-05-18"}
    assert items[0]["current"]["lastName"] == "Auma"
    assert c.post(f"/v1/admin/profile-requests/{rid}/approve", headers=VIEWER).status_code == 403
    r = c.post(f"/v1/admin/profile-requests/{rid}/approve", headers=TELLER)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert core.clients[cid]["lastname"] == "Okello" and core.clients[cid]["dateOfBirth"] == [1990, 5, 18]
    assert c.post(f"/v1/admin/profile-requests/{rid}/approve", headers=TELLER).status_code == 409


def test_phone_next_of_kin_and_id_requests(member):
    c, core, cid, _, s = member
    r = c.post("/v1/profile/change-requests", headers=s,
               json={"kind": "contact", "changes": {"phone": "0782 555444"}}).json()
    phone_req = r["requests"][0]
    r = c.post("/v1/profile/change-requests", headers=s,
               json={"kind": "next_of_kin", "changes": {"name": "Auma Mary", "relationship": "Sibling",
                                                       "phone": "0701 222333"}}).json()
    kin_req = r["requests"][0]
    r = c.post("/v1/profile/change-requests", headers=s,
               json={"kind": "identification", "changes": {"type": "PASSPORT", "number": "B 1234567",
                                                          "country": "UG", "expiry": "2033-03-03"}}).json()
    id_req = r["requests"][0]
    for rid in (phone_req, kin_req, id_req):
        assert c.post(f"/v1/admin/profile-requests/{rid}/approve", headers=TELLER).status_code == 200
    assert core.clients[cid]["mobileNo"] == "+256782555444"
    assert core.family[cid][0]["firstName"] == "Auma" and core.family[cid][0]["relationshipId"] == 32
    assert core.identifiers[cid][-1]["documentKey"] == "B1234567"
    assert core.identifiers[cid][-1]["body"]["documentTypeId"] == 12


def test_new_id_document_and_rejection(member):
    c, core, cid, _, s = member
    before = len(core.documents[cid])
    r = c.post("/v1/profile/documents", headers=s, files={"id_front": ("x.jpg", JPEG, "image/jpeg")})
    assert r.status_code == 200
    rid = r.json()["requests"][0]
    item = c.get("/v1/admin/profile-requests", headers=VIEWER).json()["items"][0]
    doc = c.get(item["documents"][0]["url"], headers=VIEWER)
    assert doc.content == JPEG
    assert c.post(f"/v1/admin/profile-requests/{rid}/approve", headers=TELLER).status_code == 200
    assert len(core.documents[cid]) == before + 1
    r = c.post("/v1/profile/change-requests", headers=s, json={"kind": "identity", "changes": {"firstName": "Ann"}})
    rid = r.json()["requests"][0]
    r = c.post(f"/v1/admin/profile-requests/{rid}/reject", headers=TELLER, json={"reason": "No supporting document"})
    assert r.json()["status"] == "rejected"
    mine = c.get("/v1/profile", headers=s).json()["requests"]
    assert {x["status"] for x in mine} == {"approved", "rejected"}
    with main.store().conn() as conn:
        audit = json.dumps([dict(x) for x in conn.execute("SELECT action, detail FROM audit")])
    assert "profile_request_approved" in audit and "B1234567" not in audit
