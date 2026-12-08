"""Lightweight production monitor for the Pivot SACCO / Zera stack (stdlib only, no Prometheus).

Every MONITOR_INTERVAL seconds it runs a set of checks, compares each result with the last saved
state and alerts staff only when a check changes state (ok -> problem, problem -> ok), plus a
reminder every MONITOR_REMIND_HOURS while a problem persists.

Checks:
  fineract        GET FINERACT_HEALTH_URL answers 200 with status UP
  gateway         GET {GATEWAY_URL}/v1/health answers 200
  gateway_errors  GET {GATEWAY_URL}/v1/ops/metrics (X-Monitor-Key): 5xx rate <= MONITOR_ERROR_RATE
                  (only judged with >= 20 requests in the window)
  alerts          GET {ALERTS_URL}/v1/health answers 200
  caddy_tls       TLS handshake with CADDY_HOST:443 (SNI DESK_DOMAIN); certificate expires in
                  > MONITOR_CERT_WARN_DAYS days (CADDY_TLS=internal: chain not verified, expiry still read)
  disk_root       free space on / >= MONITOR_DISK_MIN_FREE_PCT %
  disk_backups    free space on BACKUP_DIR >= MONITOR_DISK_MIN_FREE_PCT %
  backup_fresh    newest timestamped backup folder in BACKUP_DIR is younger than
                  MONITOR_BACKUP_MAX_AGE_HOURS and contains SHA256SUMS

Alerts go by e-mail (SMTP_*, MONITOR_EMAIL_TO) and by SMS through the alerts service
(POST {ALERTS_URL}/v1/events, type "ops_alert", MONITOR_SMS_TO). The alerts service must
accept the "ops_alert" service type; until it does, the SMS path logs "skipped".

Usage:  python monitor.py          run forever
        python monitor.py --once   run the checks once, print JSON, exit 1 if any problem
"""

import datetime as dt
import json
import logging
import os
import re
import shutil
import smtplib
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("monitor")

STAMP_RE = re.compile(r"^(\d{8}-\d{6})(\.tar\.age)?$")


def env(name, default=""):
    return os.environ.get(name, default)


def envf(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


# ------------------------------------------------------------------ HTTP helper (patched in tests)

def http_get(url, headers=None, timeout=10):
    """Return (status, body_text). Network errors -> (0, reason)."""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (internal URLs only)
            return res.status, res.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # noqa: BLE001
        return 0, exc.__class__.__name__


def http_post_json(url, body, headers=None, timeout=10):
    data = json.dumps(body).encode()
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310
            return res.status, res.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # noqa: BLE001
        return 0, exc.__class__.__name__


# ------------------------------------------------------------------ checks: each returns (ok, detail)

def check_http(url, expect_up=False):
    status, body = http_get(url)
    if status != 200:
        return False, f"HTTP {status or 'unreachable'} ({body[:60] if status == 0 else ''})".strip()
    if expect_up:
        try:
            if json.loads(body).get("status") != "UP":
                return False, "status is not UP"
        except ValueError:
            return False, "health answer is not JSON"
    return True, "ok"


def check_gateway_errors():
    key = env("MONITOR_KEY")
    if not key:
        return True, "MONITOR_KEY not set (check skipped)"
    status, body = http_get(env("GATEWAY_URL", "http://gateway:8000") + "/v1/ops/metrics",
                            {"X-Monitor-Key": key})
    if status != 200:
        return False, f"metrics HTTP {status or 'unreachable'}"
    try:
        m = json.loads(body)
    except ValueError:
        return False, "metrics answer is not JSON"
    requests = int(m.get("requests") or 0)
    errors = int(m.get("errors5xx") or 0)
    rate = float(m.get("errorRate") or (errors / requests if requests else 0))
    limit = envf("MONITOR_ERROR_RATE", "0.05")
    if requests >= 20 and rate > limit:
        return False, f"{errors} of {requests} requests failed (5xx {rate:.1%} > {limit:.0%})"
    return True, f"{errors}/{requests} 5xx"


def cert_not_after(host, port, server_name, verify):
    """Return the leaf certificate's notAfter as an aware datetime."""
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=10) as sock:
        with ctx.wrap_socket(sock, server_hostname=server_name) as tls:
            der = tls.getpeercert(binary_form=True)
    return der_not_after(der)


def der_not_after(der):
    """Read notAfter from a DER certificate without third-party libraries."""
    import tempfile
    pem = ssl.DER_cert_to_PEM_cert(der)
    with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=True) as f:
        f.write(pem)
        f.flush()
        info = ssl._ssl._test_decode_cert(f.name)  # noqa: SLF001 (stdlib, stable for years)
    return dt.datetime.fromtimestamp(ssl.cert_time_to_seconds(info["notAfter"]), dt.timezone.utc)


def check_tls(now=None):
    domain = env("DESK_DOMAIN")
    if not domain:
        return True, "DESK_DOMAIN not set (check skipped)"
    verify = env("CADDY_TLS", "internal") != "internal"
    try:
        not_after = cert_not_after(env("CADDY_HOST", "caddy"), int(env("CADDY_TLS_PORT", "443")), domain, verify)
    except Exception as exc:  # noqa: BLE001
        return False, f"TLS handshake failed: {exc.__class__.__name__}"
    now = now or dt.datetime.now(dt.timezone.utc)
    days = (not_after - now).total_seconds() / 86400
    if days < envf("MONITOR_CERT_WARN_DAYS", "14"):
        return False, f"certificate expires in {days:.1f} days ({not_after:%Y-%m-%d})"
    return True, f"certificate valid {days:.0f} more days"


def check_disk(path):
    if not os.path.exists(path):
        return False, f"{path} not mounted"
    usage = shutil.disk_usage(path)
    free_pct = 100.0 * usage.free / usage.total if usage.total else 0
    if free_pct < envf("MONITOR_DISK_MIN_FREE_PCT", "15"):
        return False, f"only {free_pct:.1f}% free on {path}"
    return True, f"{free_pct:.0f}% free"


def check_backup(backup_dir=None, now=None):
    backup_dir = backup_dir or env("BACKUP_DIR", "/backups")
    try:
        names = os.listdir(backup_dir)
    except OSError:
        return False, f"backup folder {backup_dir} not readable"
    stamps = sorted(n for n in names if STAMP_RE.match(n))
    if not stamps:
        return False, "no backups found"
    newest = stamps[-1]
    path = os.path.join(backup_dir, newest)
    # Encrypted layout: <stamp>/ folder with <stamp>.tar.age + SHA256SUMS. Legacy: plaintext folder.
    if not os.path.isfile(os.path.join(path, "SHA256SUMS")):
        return False, f"newest backup {newest} has no SHA256SUMS (incomplete?)"
    taken = dt.datetime.strptime(STAMP_RE.match(newest).group(1), "%Y%m%d-%H%M%S").replace(
        tzinfo=dt.timezone(dt.timedelta(hours=3)))  # backup.sh stamps in Africa/Kampala (UTC+3)
    now = now or dt.datetime.now(dt.timezone.utc)
    age_h = (now - taken).total_seconds() / 3600
    if age_h > envf("MONITOR_BACKUP_MAX_AGE_HOURS", "26"):
        return False, f"newest backup {newest} is {age_h:.0f} h old"
    return True, f"newest backup {newest} ({age_h:.0f} h old)"


def run_checks():
    gw = env("GATEWAY_URL", "http://gateway:8000")
    checks = {
        "fineract": lambda: check_http(env("FINERACT_HEALTH_URL",
                                           "http://fineract:8080/fineract-provider/actuator/health"), expect_up=True),
        "gateway": lambda: check_http(gw + "/v1/health"),
        "gateway_errors": check_gateway_errors,
        "alerts": lambda: check_http(env("ALERTS_URL", "http://alerts:8095") + "/v1/health"),
        "caddy_tls": check_tls,
        "disk_root": lambda: check_disk("/"),
        "disk_backups": lambda: check_disk(env("BACKUP_DIR", "/backups")),
        "backup_fresh": check_backup,
    }
    results = {}
    for name, fn in checks.items():
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a broken check is itself a problem
            ok, detail = False, f"check crashed: {exc.__class__.__name__}"
        results[name] = {"ok": bool(ok), "detail": str(detail)[:200]}
    return results


# ------------------------------------------------------------------ state + dedupe

def load_state(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(path, state):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(state, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except OSError as exc:
        log.warning("cannot save state to %s: %s", path, exc.__class__.__name__)


def decide(results, state, now_ts, remind_seconds):
    """Return (events, new_state). An event is (kind, check, detail) with kind 'problem'|'recovered'|'reminder'."""
    events, new_state = [], {}
    for name, r in results.items():
        prev = state.get(name) or {}
        entry = {"ok": r["ok"], "detail": r["detail"], "since": prev.get("since", now_ts),
                 "notified_at": prev.get("notified_at", 0)}
        if not prev:  # first run: alert only on problems
            entry["since"] = now_ts
            if not r["ok"]:
                events.append(("problem", name, r["detail"]))
                entry["notified_at"] = now_ts
        elif prev.get("ok") != r["ok"]:
            entry["since"] = now_ts
            events.append(("recovered" if r["ok"] else "problem", name, r["detail"]))
            entry["notified_at"] = now_ts
        elif not r["ok"] and now_ts - prev.get("notified_at", 0) >= remind_seconds:
            events.append(("reminder", name, r["detail"]))
            entry["notified_at"] = now_ts
        new_state[name] = entry
    return events, new_state


# ------------------------------------------------------------------ delivery

def format_message(events):
    domain = env("DESK_DOMAIN", "platform")
    lines = []
    for kind, name, detail in events:
        label = {"problem": "PROBLEM", "recovered": "RECOVERED", "reminder": "STILL FAILING"}[kind]
        lines.append(f"{label} {name}: {detail}")
    subject = f"[{domain}] " + ("; ".join(f"{k.upper()} {n}" for k, n, _ in events))[:150]
    return subject, "\n".join(lines)


def send_email(subject, body):
    host, to = env("SMTP_HOST"), [a.strip() for a in env("MONITOR_EMAIL_TO").split(",") if a.strip()]
    if not host or not to:
        return "skipped (SMTP_HOST or MONITOR_EMAIL_TO not set)"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = env("SMTP_FROM") or env("SMTP_USER") or "monitor@localhost"
    msg["To"] = ", ".join(to)
    msg.set_content(body + "\n\n-- platform monitor (deploy/production/monitor)")
    try:
        with smtplib.SMTP(host, int(env("SMTP_PORT", "587")), timeout=20) as s:
            if env("SMTP_STARTTLS", "true").lower() == "true":
                s.starttls(context=ssl.create_default_context())
            if env("SMTP_USER"):
                s.login(env("SMTP_USER"), env("SMTP_PASSWORD"))
            s.send_message(msg)
        return "sent"
    except Exception as exc:  # noqa: BLE001
        return f"failed ({exc.__class__.__name__})"


def send_sms(events, now_ts):
    phones = [p.strip() for p in env("MONITOR_SMS_TO").split(",") if p.strip()]
    url, key = env("ALERTS_URL"), env("ALERTS_SERVICE_KEY")
    if not phones or not url or not key:
        return "skipped (MONITOR_SMS_TO, ALERTS_URL or ALERTS_SERVICE_KEY not set)"
    _, text = format_message(events)
    out = []
    for i, phone in enumerate(phones):
        status, _ = http_post_json(url.rstrip("/") + "/v1/events", {
            "type": "ops_alert",
            "idempotencyKey": f"ops:{now_ts}:{i}",
            "memberId": "ops",
            "phone": phone,
            "context": {"reference": text[:40], "message": text[:300]},
        }, {"X-Alerts-Service-Key": key})
        out.append("sent" if 200 <= status < 300 else
                   ("skipped (alerts service has no ops_alert type yet)" if status in (400, 404) else f"failed ({status})"))
    return ", ".join(out)


def notify(events, now_ts):
    subject, body = format_message(events)
    log.warning(json.dumps({"msg": "monitor.alert", "subject": subject}))
    email = send_email(subject, body)
    sms = send_sms(events, now_ts)
    log.info(json.dumps({"msg": "monitor.delivery", "email": email, "sms": sms}))
    return email, sms


def cycle(state_path, now_ts=None):
    now_ts = int(now_ts or time.time())
    results = run_checks()
    events, new_state = decide(results, load_state(state_path), now_ts,
                               int(envf("MONITOR_REMIND_HOURS", "6") * 3600))
    if events:
        notify(events, now_ts)
    save_state(state_path, new_state)
    return results, events


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    state_path = env("MONITOR_STATE", "/state/monitor-state.json")
    if "--once" in argv:
        results = run_checks()
        print(json.dumps(results, indent=2, sort_keys=True))
        return 0 if all(r["ok"] for r in results.values()) else 1
    interval = max(30, int(envf("MONITOR_INTERVAL", "300")))
    log.info(json.dumps({"msg": "monitor.start", "interval": interval}))
    while True:
        try:
            results, events = cycle(state_path)
            bad = sorted(n for n, r in results.items() if not r["ok"])
            log.info(json.dumps({"msg": "monitor.cycle", "problems": bad, "alerts": len(events)}))
        except Exception as exc:  # noqa: BLE001 - never die
            log.warning(json.dumps({"msg": "monitor.cycle_failed", "error": exc.__class__.__name__}))
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
