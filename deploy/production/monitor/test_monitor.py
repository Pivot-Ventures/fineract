"""Unit tests for monitor.py (stdlib unittest, no network).

    docker run --rm -v "$PWD":/src -w /src python:3.12-slim python -m unittest -v test_monitor
"""

import datetime as dt
import json
import os
import ssl
import tempfile
import unittest
from unittest import mock

import monitor

# Self-signed test certificate (CN=desk.test), notAfter 2026-12-18 12:01:34 UTC.
TEST_CERT_PEM = """-----BEGIN CERTIFICATE-----
MIICpDCCAYwCCQCp24vabmZgwjANBgkqhkiG9w0BAQsFADAUMRIwEAYDVQQDDAlk
ZXNrLnRlc3QwHhcNMjYxMjA4MTIwMTM0WhcNMjYxMjE4MTIwMTM0WjAUMRIwEAYD
VQQDDAlkZXNrLnRlc3QwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQDN
cROGoMlnQdx+niDBjWMo3Vve2X573OPUTfRtvcfYE+Lhl+JAHVc+IoP3kyXn3i1R
1tYzRG69q9Idt5hZnup5Odsi89yeKFc67hYwrMW6W9bXSMvepKflcZ6xlU1I58Hf
u6C6hAZCoSMDW/xgi5szzd+6VgHuIovH+ksgbmI7/P0THM3uN8M5Fa3CWKfsdBzj
JNQoDWo4QV/t+8Ttr4yUnT1HBwkpmT1i6r+ZBEkrkybrUsA/R/9WUO19dCxCrSnZ
j1LR+VQwfApxmzNb4jLWuP6bk98iwM0LbZPnkjB9C/+Aq8asibyBLcvyri6UCUkv
VAkuwgRvIyyhcZwOae9FAgMBAAEwDQYJKoZIhvcNAQELBQADggEBAAurJWDkcBC+
p4VCYR0uCqa3NuMC0KUQ9u4i+zNJPxlveetZ0vDxxZnimJLSZPSEJCC6ltYnDYTZ
w/nFaCIrmn4hu6UCf6FexAift81fH101mFCj75RVC+BCN4083HJGaiAoVme2wuZV
qCnKe2WhkJb8bh/c6f2XUCbPaYsCDAYIX2XxAvGKzxkfZrdgVMjn1dXJxjqoxzuh
GywsnVBJyGlB3wnkxoDMo7nFRoQp3YgcLjwL21aKvg+bpWO7Jevk86GqGa3MH8be
+ouPxem3ONjvGdXcCx5JNSMmnmB1L2CuuVqDzoETuxKbArR/fEX69vJ0+I3WMb9Y
9eY5TzuPM28=
-----END CERTIFICATE-----"""

UTC = dt.timezone.utc


def fake_http(routes):
    def get(url, headers=None, timeout=10):
        for prefix, answer in routes.items():
            if url.startswith(prefix):
                if callable(answer):
                    return answer(url, headers or {})
                return answer
        return 0, "ConnectionRefusedError"
    return get


class HttpChecks(unittest.TestCase):
    def test_fineract_up(self):
        with mock.patch.object(monitor, "http_get", fake_http({"http://f": (200, '{"status":"UP"}')})):
            self.assertEqual(monitor.check_http("http://f/health", expect_up=True), (True, "ok"))

    def test_fineract_down_or_unreachable(self):
        with mock.patch.object(monitor, "http_get", fake_http({"http://f": (200, '{"status":"DOWN"}')})):
            self.assertFalse(monitor.check_http("http://f/health", expect_up=True)[0])
        with mock.patch.object(monitor, "http_get", fake_http({})):
            ok, detail = monitor.check_http("http://x/health")
            self.assertFalse(ok)
            self.assertIn("unreachable", detail)

    def test_gateway_error_rate(self):
        seen = {}

        def metrics(body):
            def answer(url, headers):
                seen.update(headers)
                return 200, json.dumps(body)
            return answer
        env = {"MONITOR_KEY": "k", "GATEWAY_URL": "http://gw", "MONITOR_ERROR_RATE": "0.05"}
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(monitor, "http_get", fake_http({"http://gw/v1/ops/metrics": metrics(
                    {"requests": 100, "errors5xx": 10, "errorRate": 0.1})})):
                ok, detail = monitor.check_gateway_errors()
                self.assertFalse(ok)
                self.assertIn("10 of 100", detail)
                self.assertEqual(seen["X-Monitor-Key"], "k")
            # Too few requests to judge.
            with mock.patch.object(monitor, "http_get", fake_http({"http://gw/v1/ops/metrics": metrics(
                    {"requests": 5, "errors5xx": 5, "errorRate": 1.0})})):
                self.assertTrue(monitor.check_gateway_errors()[0])
            with mock.patch.object(monitor, "http_get", fake_http({"http://gw/v1/ops/metrics": (401, "")})):
                self.assertFalse(monitor.check_gateway_errors()[0])


class TlsCheck(unittest.TestCase):
    def test_reads_not_after_from_der(self):
        der = ssl.PEM_cert_to_DER_cert(TEST_CERT_PEM)
        self.assertEqual(monitor.der_not_after(der), dt.datetime(2026, 12, 18, 12, 1, 34, tzinfo=UTC))

    def test_expiry_warning(self):
        exp = dt.datetime(2026, 12, 18, tzinfo=UTC)
        with mock.patch.dict(os.environ, {"DESK_DOMAIN": "desk.test", "CADDY_TLS": "internal"}), \
                mock.patch.object(monitor, "cert_not_after", return_value=exp) as cna:
            ok, detail = monitor.check_tls(now=dt.datetime(2026, 12, 10, tzinfo=UTC))
            self.assertFalse(ok)
            self.assertIn("expires in 8.0 days", detail)
            self.assertFalse(cna.call_args.args[3])  # internal CA: chain not verified
            self.assertTrue(monitor.check_tls(now=dt.datetime(2026, 11, 1, tzinfo=UTC))[0])

    def test_handshake_failure(self):
        with mock.patch.dict(os.environ, {"DESK_DOMAIN": "desk.test"}), \
                mock.patch.object(monitor, "cert_not_after", side_effect=ConnectionRefusedError):
            self.assertFalse(monitor.check_tls()[0])


class BackupAndDisk(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, stamp, sums=True):
        os.makedirs(os.path.join(self.dir, stamp))
        if sums:
            open(os.path.join(self.dir, stamp, "SHA256SUMS"), "w").close()

    def test_no_backups(self):
        self.assertEqual(monitor.check_backup(self.dir)[0], False)

    def test_fresh_and_stale(self):
        self.make("20261207-013000")
        self.make("not-a-backup")
        now = dt.datetime(2026, 12, 7, 12, 0, tzinfo=UTC)  # 13.5 h after 01:30 EAT
        ok, detail = monitor.check_backup(self.dir, now=now)
        self.assertTrue(ok, detail)
        ok, detail = monitor.check_backup(self.dir, now=now + dt.timedelta(days=1))
        self.assertFalse(ok)
        self.assertIn("h old", detail)

    def test_incomplete_backup(self):
        self.make("20261207-013000", sums=False)
        ok, detail = monitor.check_backup(self.dir, now=dt.datetime(2026, 12, 7, 2, tzinfo=UTC))
        self.assertFalse(ok)
        self.assertIn("SHA256SUMS", detail)

    def test_disk(self):
        Usage = type("U", (), {})
        u = Usage()
        u.total, u.free = 100, 10
        with mock.patch.object(monitor.shutil, "disk_usage", return_value=u):
            self.assertFalse(monitor.check_disk(self.dir)[0])
            u.free = 50
            self.assertTrue(monitor.check_disk(self.dir)[0])
        self.assertFalse(monitor.check_disk(os.path.join(self.dir, "missing"))[0])


class Dedupe(unittest.TestCase):
    def test_state_changes_and_reminders(self):
        ok = {"a": {"ok": True, "detail": "ok"}, "b": {"ok": True, "detail": "ok"}}
        events, state = monitor.decide(ok, {}, 1000, 3600)
        self.assertEqual(events, [])  # first run, all fine: silent
        bad = {"a": {"ok": False, "detail": "down"}, "b": {"ok": True, "detail": "ok"}}
        events, state = monitor.decide(bad, state, 1300, 3600)
        self.assertEqual(events, [("problem", "a", "down")])
        events, state = monitor.decide(bad, state, 1600, 3600)
        self.assertEqual(events, [])  # still failing, no reminder yet
        events, state = monitor.decide(bad, state, 1300 + 3600, 3600)
        self.assertEqual(events, [("reminder", "a", "down")])
        events, state = monitor.decide(ok, state, 6000, 3600)
        self.assertEqual(events, [("recovered", "a", "ok")])

    def test_first_run_problem_alerts(self):
        events, _ = monitor.decide({"a": {"ok": False, "detail": "x"}}, {}, 1, 10)
        self.assertEqual(events, [("problem", "a", "x")])


class Delivery(unittest.TestCase):
    def test_sms_through_alerts_service(self):
        calls = []

        def post(url, body, headers=None, timeout=10):
            calls.append((url, body, headers))
            return 400, ""
        env = {"MONITOR_SMS_TO": "+256772000001, +256772000002", "ALERTS_URL": "http://alerts:8095",
               "ALERTS_SERVICE_KEY": "svc"}
        with mock.patch.dict(os.environ, env), mock.patch.object(monitor, "http_post_json", post):
            out = monitor.send_sms([("problem", "gateway", "HTTP 502")], 42)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "http://alerts:8095/v1/events")
        self.assertEqual(calls[0][1]["type"], "ops_alert")
        self.assertEqual(calls[0][2]["X-Alerts-Service-Key"], "svc")
        self.assertIn("no ops_alert type", out)

    def test_unconfigured_channels_skip(self):
        with mock.patch.dict(os.environ, {"SMTP_HOST": "", "MONITOR_SMS_TO": ""}):
            self.assertTrue(monitor.send_email("s", "b").startswith("skipped"))
            self.assertTrue(monitor.send_sms([("problem", "x", "y")], 1).startswith("skipped"))

    def test_email_via_smtp(self):
        sent = []

        class FakeSMTP:
            def __init__(self, host, port, timeout):
                sent.append(("connect", host, port))

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def starttls(self, context):
                sent.append(("starttls",))

            def login(self, u, p):
                sent.append(("login", u))

            def send_message(self, msg):
                sent.append(("send", msg["To"], msg["Subject"]))
        env = {"SMTP_HOST": "smtp.test", "SMTP_PORT": "587", "SMTP_USER": "u", "SMTP_PASSWORD": "p",
               "MONITOR_EMAIL_TO": "ops@example.org", "DESK_DOMAIN": "desk.test"}
        with mock.patch.dict(os.environ, env), mock.patch.object(monitor.smtplib, "SMTP", FakeSMTP):
            subject, body = monitor.format_message([("problem", "alerts", "HTTP 503")])
            self.assertEqual(monitor.send_email(subject, body), "sent")
        self.assertIn(("send", "ops@example.org", "[desk.test] PROBLEM alerts"), sent)

    def test_cycle_saves_state_and_notifies_once(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            results = {"gateway": {"ok": False, "detail": "HTTP 502"}}
            with mock.patch.object(monitor, "run_checks", return_value=results), \
                    mock.patch.object(monitor, "notify") as notify:
                monitor.cycle(path, now_ts=100)
                monitor.cycle(path, now_ts=200)
            self.assertEqual(notify.call_count, 1)
            with open(path) as f:
                self.assertFalse(json.load(f)["gateway"]["ok"])


if __name__ == "__main__":
    unittest.main()
