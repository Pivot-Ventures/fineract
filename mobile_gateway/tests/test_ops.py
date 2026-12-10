# app.main must be imported before any app.routers module (see tests/_wsg_fakes.py)
from tests._wsg_fakes import STAFF, enrol, wsg  # noqa: F401
import json
import logging

from app.deps import store
from app.routers import ops


def test_audit_api_filters_and_permission(wsg):
    c, _, _ = wsg
    enrol(c)                                     # writes activation_code_issued + activated
    st = store()
    st.audit("staff:officer", "statement_savings", 2, {"account": 2}, "10.0.0.1")
    st.audit("member", "pin_failed", 1, {"failures": 1}, "10.0.0.2")
    assert c.get("/v1/admin/audit", headers=STAFF["officer"]).status_code == 403
    r = c.get("/v1/admin/audit", headers=STAFF["auditor"]).json()
    assert r["total"] >= 4 and r["items"][0]["id"] > r["items"][-1]["id"]          # newest first
    assert c.get("/v1/admin/audit?action=pin_failed", headers=STAFF["auditor"]).json()["items"][0]["detail"] == {"failures": 1}
    assert c.get("/v1/admin/audit?clientId=2", headers=STAFF["auditor"]).json()["total"] == 1
    assert all(i["actor"].startswith("staff:officer")
               for i in c.get("/v1/admin/audit?actor=officer", headers=STAFF["auditor"]).json()["items"])
    assert c.get("/v1/admin/audit?q=failures", headers=STAFF["auditor"]).json()["total"] == 1
    assert c.get("/v1/admin/audit?from=2000-01-01&to=2000-01-02", headers=STAFF["auditor"]).json()["total"] == 0
    assert c.get("/v1/admin/audit?from=13-01-2026", headers=STAFF["auditor"]).status_code == 422
    page = c.get("/v1/admin/audit?limit=2&offset=1", headers=STAFF["auditor"]).json()
    assert len(page["items"]) == 2
    actions = c.get("/v1/admin/audit/actions", headers=STAFF["auditor"]).json()["actions"]
    assert {"pin_failed", "statement_savings", "audit_viewed"} <= set(actions)     # viewing is itself audited


def test_metrics_endpoint_needs_monitor_key(wsg):
    c, _, _ = wsg
    assert c.get("/v1/ops/metrics").status_code == 404
    assert c.get("/v1/ops/metrics", headers={"X-Monitor-Key": "wrong"}).status_code == 404
    c.get("/v1/health")
    c.get("/v1/me")                              # 401
    r = c.get("/v1/ops/metrics", headers={"X-Monitor-Key": "monitor-key-for-tests"}).json()
    assert r["ok"] and r["requests"] >= 2 and r["window"] == 300 and 0 <= r["errorRate"] <= 1


def test_metrics_counts_5xx():
    m = ops.Metrics()
    for s in (200, 200, 503, 500):
        m.record(s)
    snap = m.snapshot()
    assert snap["requests"] == 4 and snap["errors5xx"] == 2 and snap["errorRate"] == 0.5 and snap["lastErrorAt"]


def test_logs_are_json_and_masked():
    rec = logging.LogRecord("gateway.x", logging.WARNING, __file__, 1, "alert for %s to grace@example.org failed",
                            ("+256772441203",), None)
    out = json.loads(ops.JsonFormatter().format(rec))
    assert out["level"] == "warning" and "772441203" not in out["msg"] and "grace@" not in out["msg"]
    assert "+256772••••03" in out["msg"] and "g•••@example.org" in out["msg"]
    assert ops.redact("call 0772441203 now") == "call 0772••••03 now"


def test_sentry_off_by_default(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert ops.setup_sentry() == "off"
    monkeypatch.setenv("SENTRY_DSN", "https://key@example.invalid/1")
    assert ops.setup_sentry() == "missing"       # sentry-sdk is optional and not installed
