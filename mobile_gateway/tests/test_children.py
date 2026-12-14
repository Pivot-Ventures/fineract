"""Children's accounts (scope 4.2): registration, guardianship verification, contributions,
withdrawal restriction, age notices and the transition to adulthood. Uses ZeraCore from test_institutions."""

import asyncio
import logging
from datetime import date, timedelta

import test_institutions
from app import main
from app.routers import children
from test_institutions import PIN, PNG_BYTES, STAFF_H, VIEWER, doc, enrol, set_scheme, years_ago

zenv = test_institutions.zenv     # the shared fixture


def child_body(**over):
    body = {"firstName": "Joy", "lastName": "Nakato", "dateOfBirth": "-".join(f"{x:02d}" for x in years_ago(8)),
            "relationship": "parent", "documents": [doc("birth_certificate", PNG_BYTES, "image/png")]}
    body.update(over)
    return body


def iso(parts):
    return "-".join(f"{x:02d}" for x in parts)


def register_and_verify(z, h, **over):
    r = z.c.post("/v1/children", headers=h, json=child_body(**over))
    assert r.status_code == 200, r.text
    cid = r.json()["clientId"]
    r = z.c.post(f"/v1/admin/children/{cid}/verify", headers=STAFF_H, json={})
    assert r.status_code == 200, r.text
    return cid, r.json()


def run_job(fn):
    asyncio.run(fn())


def test_child_registration_verification_and_contributions(zenv, caplog):
    z = zenv
    caplog.set_level(logging.DEBUG)
    hg = enrol(z, 1)
    r = z.c.post("/v1/children", headers=hg, json=child_body())
    assert r.status_code == 200, r.text
    ch = r.json()
    cid = ch["clientId"]
    assert ch["status"] == "submitted" and ch["ageYears"] == 8
    assert ch["guardians"] == [{"clientId": 1, "name": "Grace", "accountNo": None, "relationship": "parent",
                                "status": "pending", "startedAt": ch["guardians"][0]["startedAt"],
                                "endedAt": None, "endReason": None}]
    # Fineract: a pending person client with a date of birth, the document, a family member on the guardian,
    # and a pending m_guardian_link row on the child.
    created = z.core.created_clients[-1]
    assert created["legalFormId"] == 1 and created["active"] is False and created["dateOfBirth"] == iso(years_ago(8))
    assert z.core.documents[0]["entity"] == "clients" and z.core.documents[0]["id"] == cid
    assert z.core.family == [{"clientId": 1, "firstName": "Joy", "lastName": "Nakato", "dateOfBirth": iso(years_ago(8)),
                              "dateFormat": "yyyy-MM-dd", "locale": "en"}]
    link = z.core.datatables[("m_guardian_link", cid)]
    assert link[0]["guardian_client_id"] == 1 and link[0]["link_status"] == "pending"
    assert [c["clientId"] for c in z.c.get("/v1/children", headers=hg).json()["children"]] == [cid]
    # Not active yet: no deposits.
    assert children.authorise_payment(1, "child_savings_deposit", 999) is None

    queue = z.c.get("/v1/admin/children?status=submitted", headers=STAFF_H).json()
    assert queue["total"] == 1 and queue["children"][0]["flags"] == []
    r = z.c.post(f"/v1/admin/children/{cid}/verify", headers={"X-Staff-Authorization": VIEWER}, json={})
    assert r.status_code == 403
    r = z.c.post(f"/v1/admin/children/{cid}/verify", headers=STAFF_H, json={"shares": 2})
    assert r.status_code == 200, r.text
    det = r.json()
    assert det["status"] == "active" and z.core.clients[cid]["active"] is True
    sav = z.core.savings[det["savingsId"]]
    assert sav["clientId"] == cid and sav["productId"] == 11 and sav["status"] == "Active"
    assert sav["blockDebit"] is True                     # withdrawals not allowed: Fineract blocks debits too
    assert z.core.shares[det["shareId"]]["clientId"] == cid and det["shares"]["shares"] == 2
    assert z.core.datatables[("m_guardian_link", cid)][0]["link_status"] == "active"
    assert z.core.datatables[("m_guardian_link", cid)][0]["verified_by"] == "teller"
    assert [a["clientId"] for a in z.alerts.of("registration_approved")] == [1]

    # Parental visibility and the profile-switch data for the app.
    z.core.post_txn(det["savingsId"], 25000, True)
    view = z.c.get(f"/v1/children/{cid}", headers=hg).json()
    assert view["savings"]["balance"] == 25000 and len(view["savings"]["transactions"]) == 1
    assert view["profile"]["type"] == "child" and view["profile"]["initials"] == "JN"
    assert view["profile"]["actions"] == {"deposit": True, "buyShares": True, "withdraw": False, "startHandover": False}
    assert view["profile"]["payment"] == {"savingsPurpose": "child_savings_deposit", "savingsTargetId": det["savingsId"],
                                          "sharePurpose": "share_purchase", "shareTargetId": det["shareId"]}
    lst = z.c.get("/v1/children", headers=hg).json()["children"]
    assert lst[0]["balance"] == 25000 and lst[0]["shares"] == 2
    st = z.c.get(f"/v1/children/{cid}/statement", headers=hg).json()
    assert st["accounts"][0]["closingBalance"] == 25000
    # The guardian can download the child's statement PDF; the child's account is not "theirs" otherwise.
    pdf = z.c.get(f"/v1/statements.pdf?accountType=savings&accountId={det['savingsId']}&childId={cid}", headers=hg)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-"), pdf.text
    assert z.c.get(f"/v1/statements.pdf?accountType=savings&accountId={det['savingsId']}", headers=hg).status_code == 404

    # Contributions: the guardian only, by default.
    assert children.authorise_payment(1, "child_savings_deposit", det["savingsId"]) is True
    assert children.authorise_payment(1, "share_purchase", det["shareId"]) is True
    assert children.authorise_payment(2, "child_savings_deposit", det["savingsId"]) is False
    assert children.authorise_payment(2, "share_purchase", det["shareId"]) is False
    assert children.authorise_payment(1, "savings_deposit", det["savingsId"]) is None
    set_scheme(z, {"children": {"allowThirdPartyContributions": True}})
    assert children.authorise_payment(2, "child_savings_deposit", det["savingsId"]) is True

    # Other members cannot see the child.
    hj = enrol(z, 2)
    assert z.c.get(f"/v1/children/{cid}", headers=hj).status_code == 404
    assert z.c.get(f"/v1/statements.pdf?accountType=savings&accountId={det['savingsId']}&childId={cid}",
                   headers=hj).status_code == 404
    assert z.c.get("/v1/children", headers=hj).json()["children"] == []
    for secret in ("772441203", PIN):
        assert secret not in caplog.text


def test_registration_rules(zenv):
    z = zenv
    hg = enrol(z, 1)
    cases = [
        (child_body(relationship="guardian"), "guardianship_proof_required"),
        (child_body(documents=[]), "identity_document_required"),
        (child_body(documents=[doc("guardianship_proof")]), "identity_document_required"),
        (child_body(dateOfBirth=iso(years_ago(18, days=1))), "not_a_minor"),
        (child_body(dateOfBirth=(date.fromisoformat(main.today_local()) + timedelta(days=3)).isoformat()), "not_a_minor"),
        (child_body(dateOfBirth="2020-13-01"), "bad_date"),
    ]
    for body, code in cases:
        r = z.c.post("/v1/children", headers=hg, json=body)
        assert r.status_code == 422 and r.json()["code"] == code, (code, r.text)
    assert z.core.created_clients == []
    r = z.c.post("/v1/children", headers=hg, json=child_body(
        relationship="guardian", documents=[doc("birth_certificate"), doc("guardianship_proof")]))
    assert r.status_code == 200
    z.suspended.add(1)
    r = z.c.post("/v1/children", headers=hg, json=child_body())
    # A suspended member's session is refused before any module runs (app.main.member_ctx).
    assert r.status_code == 423 and r.json()["code"] == "suspended"
    # Staff registration for a guardian who is not active is refused too.
    r = z.c.post("/v1/admin/children", headers=STAFF_H, json={**child_body(), "guardianClientId": 5})
    assert r.status_code == 422 and r.json()["code"] == "not_active"
    r = z.c.post("/v1/admin/children", headers=STAFF_H, json={**child_body(firstName="Paul"), "guardianClientId": 2})
    assert r.status_code == 200 and r.json()["createdBy"] == "staff:teller"


def test_staff_reject(zenv):
    z = zenv
    hg = enrol(z, 1)
    cid = z.c.post("/v1/children", headers=hg, json=child_body()).json()["clientId"]
    r = z.c.post(f"/v1/admin/children/{cid}/reject", headers=STAFF_H, json={"reason": "birth certificate unreadable"})
    assert r.json()["status"] == "rejected"
    assert z.core.datatables[("m_guardian_link", cid)][0]["link_status"] == "ended"
    assert z.c.get("/v1/children", headers=hg).json()["children"] == []
    assert z.c.post(f"/v1/admin/children/{cid}/verify", headers=STAFF_H, json={}).status_code == 409


def test_withdrawals_restricted_then_guardian_plus_staff(zenv):
    z = zenv
    hg, hj = enrol(z, 1), enrol(z, 2)
    cid, det = register_and_verify(z, hg)
    z.core.post_txn(det["savingsId"], 40000, True)
    body = {"amount": 10000, "toAccountId": 101, "pin": PIN, "idempotencyKey": "k-child-wd-1"}
    r = z.c.post(f"/v1/children/{cid}/withdrawals", headers=hg, json=body)
    assert r.status_code == 403 and r.json()["code"] == "restricted"
    # Fineract refuses a debit too (a teller cannot pay out by mistake).
    assert z.core.savings[det["savingsId"]]["blockDebit"] is True

    set_scheme(z, {"children": {"withdrawalsAllowed": True}})
    assert z.c.post(f"/v1/children/{cid}/withdrawals", headers=hj, json=body).status_code == 404   # not a guardian
    r = z.c.post(f"/v1/children/{cid}/withdrawals", headers=hg, json={**body, "toAccountId": 102})  # James's account
    assert r.status_code == 422 and r.json()["code"] == "bad_account"
    r = z.c.post(f"/v1/children/{cid}/withdrawals", headers=hg, json=body)
    assert r.status_code == 200 and r.json()["status"] == "pending_staff"
    req = r.json()
    assert z.c.post(f"/v1/children/{cid}/withdrawals", headers=hg, json=body).json()["id"] == req["id"]  # idempotent
    assert z.core.transfers == []
    assert [x["id"] for x in z.c.get("/v1/admin/children/requests", headers=STAFF_H).json()["requests"]] == [req["id"]]
    r = z.c.post(f"/v1/admin/children/requests/{req['id']}/approve", headers={"X-Staff-Authorization": VIEWER},
                 json={"reason": "school fees"})
    assert r.status_code == 403
    r = z.c.post(f"/v1/admin/children/requests/{req['id']}/approve", headers=STAFF_H, json={"reason": "school fees"})
    assert r.status_code == 200 and r.json()["status"] == "executed", r.text
    assert len(z.core.transfers) == 1
    t = z.core.transfers[0]
    assert (t["fromClientId"], t["fromAccountId"], t["toClientId"], t["toAccountId"], t["transferAmount"]) == \
        (cid, det["savingsId"], 1, 101, 10000)
    assert z.core.savings[det["savingsId"]]["blockDebit"] is True        # block restored after the payout
    assert z.c.post(f"/v1/admin/children/requests/{req['id']}/approve", headers=STAFF_H,
                    json={"reason": "again"}).status_code == 409


def test_adult_notice_job_is_idempotent_and_transition(zenv):
    z = zenv
    hg = enrol(z, 1)
    # 18th birthday in 30 days (notice window 60 days).
    dob = date.fromisoformat(iso(years_ago(18))) + timedelta(days=30)
    cid, det = register_and_verify(z, hg, dateOfBirth=dob.isoformat(), documents=[doc("national_id")])
    run_job(children.age_check)
    run_job(children.age_check)
    notices = z.alerts.of("child_adult_notice")
    assert len(notices) == 1 and notices[0]["clientId"] == 1
    assert notices[0]["key"] == f"child_adult_notice:{cid}:1"
    assert z.c.get(f"/v1/children/{cid}", headers=hg).json()["status"] == "active"
    upcoming = z.c.get("/v1/admin/children?transitionsWithinDays=45", headers=STAFF_H).json()
    assert [c["clientId"] for c in upcoming["children"]] == [cid]
    assert z.c.get("/v1/admin/children?transitionsWithinDays=10", headers=STAFF_H).json()["total"] == 0
    # Handover cannot start before adulthood.
    assert z.c.post(f"/v1/children/{cid}/handover", headers=hg).status_code == 409

    # The birthday arrives.
    children._exec("UPDATE children_children SET dob=? WHERE child_client_id=?", (iso(years_ago(18)), cid))
    run_job(children.age_check)
    run_job(children.age_check)
    assert len(z.alerts.of("child_adult_notice")) == 1
    view = z.c.get(f"/v1/children/{cid}", headers=hg).json()
    assert view["status"] == "transition_due" and view["profile"]["actions"]["startHandover"] is True
    assert z.core.datatables[("m_guardian_link", cid)][0]["link_status"] == "transition_due"
    # Deposits by the guardian still allowed until the handover completes.
    assert children.authorise_payment(1, "child_savings_deposit", det["savingsId"]) is True
    r = z.c.post(f"/v1/children/{cid}/handover", headers=hg)
    assert r.json()["status"] == "handover_started"

    r = z.c.post(f"/v1/admin/children/{cid}/transition/complete", headers=STAFF_H, json={"kycConfirmed": False})
    assert r.status_code == 422
    r = z.c.post(f"/v1/admin/children/{cid}/transition/complete", headers=STAFF_H, json={"kycConfirmed": True})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "transitioned"
    assert [g["status"] for g in done["guardians"]] == ["ended"]           # kept for history
    assert done["guardians"][0]["endReason"] == "reached adulthood"
    assert z.core.datatables[("m_guardian_link", cid)][0]["link_status"] == "ended"
    assert z.core.savings[det["savingsId"]]["blockDebit"] is False
    assert z.core.clients[cid]["active"] is True                            # same client, now a full member
    assert z.c.get("/v1/children", headers=hg).json()["children"] == []
    assert z.c.get(f"/v1/children/{cid}", headers=hg).status_code == 404
    assert children.authorise_payment(1, "child_savings_deposit", det["savingsId"]) is False
    # The young adult can now be enrolled for mobile banking like any member.
    r = z.c.post(f"/v1/admin/members/{cid}/activation", headers=STAFF_H)
    assert r.status_code == 200


def test_second_guardian_and_ending_links(zenv):
    z = zenv
    hg, hj = enrol(z, 1), enrol(z, 2)
    cid, _ = register_and_verify(z, hg)
    r = z.c.post(f"/v1/admin/children/{cid}/guardians/1/end", headers=STAFF_H, json={"reason": "custody change"})
    assert r.status_code == 422 and r.json()["code"] == "last_guardian"
    r = z.c.post(f"/v1/admin/children/{cid}/guardians", headers=STAFF_H,
                 json={"guardianClientId": 2, "relationship": "guardian", "reason": "court order"})
    assert r.status_code == 422 and r.json()["code"] == "guardianship_proof_required"
    r = z.c.post(f"/v1/admin/children/{cid}/guardians", headers=STAFF_H,
                 json={"guardianClientId": 2, "relationship": "parent", "reason": "father"})
    assert r.status_code == 200
    assert {g["clientId"]: g["status"] for g in r.json()["guardians"]} == {1: "active", 2: "active"}
    assert len(z.core.family) == 2 and z.core.family[1]["clientId"] == 2
    assert z.c.get(f"/v1/children/{cid}", headers=hj).status_code == 200
    r = z.c.post(f"/v1/admin/children/{cid}/guardians/1/end", headers=STAFF_H, json={"reason": "custody change"})
    assert r.status_code == 200
    assert z.c.get(f"/v1/children/{cid}", headers=hg).status_code == 404
    det = z.c.get(f"/v1/admin/children/{cid}", headers=STAFF_H).json()
    assert {g["clientId"]: g["status"] for g in det["guardians"]} == {1: "ended", 2: "active"}
    rows = {r["guardian_client_id"]: r["link_status"] for r in z.core.datatables[("m_guardian_link", cid)]}
    assert rows == {1: "ended", 2: "active"}


def test_jobs_declared():
    assert [j.name for j in children.JOBS] == ["children_age_check"]
