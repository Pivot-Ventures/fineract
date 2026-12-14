"""Operations: structured logs, optional error monitoring, request/error metrics for the monitor service,
and the staff view of the gateway audit trail (scope 3.7 audit trails, 7 system monitoring).

On import (when app.main mounts the routers) this module:
  * switches logging to one JSON object per line when LOG_FORMAT=json (production), with phone numbers and
    e-mail addresses masked in every message;
  * initialises Sentry when SENTRY_DSN is set AND sentry-sdk is installed (it is not, by default: add
    `sentry-sdk==2.x` to requirements.txt to use it). PII is never sent (send_default_pii=False);
  * counts requests and 5xx responses in a 5-minute window, served to the monitor at GET /v1/ops/metrics
    (header X-Monitor-Key = MONITOR_KEY; 404 when MONITOR_KEY is unset).
"""

from __future__ import annotations

import collections
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Query, Request

from ..deps import ApiError, client_ip, staff_with, store

router = APIRouter()
TZ = ZoneInfo("Africa/Kampala")
WINDOW = 300
_started = time.time()

# ---------------------------------------------------------------- logging

_PHONE = re.compile(r"(?<!\d)(\+?256|0)(7\d{2})\d{4}(\d{2})(?!\d)")
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")


def redact(text: str) -> str:
    text = _PHONE.sub(lambda m: f"{m.group(1)}{m.group(2)}••••{m.group(3)}", text)
    return _EMAIL.sub(lambda m: f"{m.group(1)}•••@{m.group(2)}", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": datetime.fromtimestamp(record.created, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
               "level": record.levelname.lower(), "logger": record.name, "msg": redact(record.getMessage())}
        if record.exc_info:
            out["exc"] = record.exc_info[0].__name__ if record.exc_info[0] else "Exception"
        return json.dumps(out, ensure_ascii=False)


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        return True


def setup_logging() -> None:
    fmt = os.environ.get("LOG_FORMAT", "text").lower()
    root = logging.getLogger()
    if getattr(root, "_gateway_configured", False):
        return
    root._gateway_configured = True  # type: ignore[attr-defined]
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for h in logging.getLogger(name).handlers:
            h.addFilter(RedactFilter())
            if fmt == "json":
                h.setFormatter(JsonFormatter())


def setup_sentry() -> str:
    dsn = os.environ.get("SENTRY_DSN", "")
    if not dsn:
        return "off"
    try:
        import sentry_sdk  # type: ignore
    except ImportError:
        logging.getLogger("gateway.ops").warning("SENTRY_DSN is set but sentry-sdk is not installed; error monitoring off")
        return "missing"

    def scrub(event, _hint):
        req = event.get("request") or {}
        req.pop("cookies", None)
        req.pop("data", None)
        headers = req.get("headers") or {}
        for h in list(headers):
            if h.lower() in ("authorization", "x-staff-authorization", "x-device-key", "x-staff-tfa-token",
                             "x-monitor-key", "cookie"):
                headers[h] = "[removed]"
        return event

    sentry_sdk.init(dsn=dsn, send_default_pii=False, traces_sample_rate=0.0, before_send=scrub,
                    environment=os.environ.get("SENTRY_ENVIRONMENT", "production"))
    return "on"


# ---------------------------------------------------------------- metrics middleware

class Metrics:
    def __init__(self):
        self.events: collections.deque = collections.deque()  # (t, status)
        self.last_error_at: float | None = None
        self._lock = threading.Lock()

    def record(self, status: int):
        t = time.time()
        with self._lock:
            self.events.append((t, status))
            if status >= 500:
                self.last_error_at = t
            while self.events and self.events[0][0] < t - WINDOW:
                self.events.popleft()

    def snapshot(self) -> dict:
        t = time.time()
        with self._lock:
            ev = [s for ts, s in self.events if ts >= t - WINDOW]
        errors = sum(1 for s in ev if s >= 500)
        return {"window": WINDOW, "requests": len(ev), "errors5xx": errors,
                "errorRate": round(errors / len(ev), 4) if ev else 0.0,
                "lastErrorAt": datetime.fromtimestamp(self.last_error_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if self.last_error_at else None}


metrics = Metrics()


class MetricsMiddleware:
    """Pure ASGI middleware (no response buffering): counts every HTTP response, and unhandled
    exceptions as 500."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "").endswith("/v1/ops/metrics"):
            return await self.app(scope, receive, send)
        status = {"code": 500}

        async def wrapped(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, wrapped)
        finally:
            metrics.record(status["code"])


def _install():
    setup_logging()
    setup_sentry()
    from .. import main  # the app object is defined before main mounts the routers
    if not getattr(main.app.state, "ops_metrics", False):
        main.app.add_middleware(MetricsMiddleware)
        main.app.state.ops_metrics = True


_install()


@router.get("/v1/ops/metrics")
async def ops_metrics(x_monitor_key: str = Header(default="")):
    key = os.environ.get("MONITOR_KEY", "")
    if not key or not secrets.compare_digest(x_monitor_key.encode(), key.encode()):
        raise ApiError(404, "not_found", "Not found.")
    return {"ok": True, "uptimeSeconds": int(time.time() - _started), **metrics.snapshot()}


# ---------------------------------------------------------------- audit trail (staff)

AUDIT = staff_with("READ_AUDIT", message="Your role cannot view the audit trail.")


def _day_bounds(value: str | None, end: bool) -> int | None:
    if not value:
        return None
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise ApiError(422, "bad_date", "Dates must be YYYY-MM-DD.")
    if end:
        d += timedelta(days=1)
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp())


@router.get("/v1/admin/audit")
async def admin_audit(request: Request, from_: str | None = Query(None, alias="from"), to: str | None = None,
                      actor: str = "", action: str = "", clientId: int | None = None, q: str = "",
                      limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0), staff: str = Depends(AUDIT)):
    where, args = [], []
    lo, hi = _day_bounds(from_, False), _day_bounds(to, True)
    if lo is not None:
        where.append("ts >= ?")
        args.append(lo)
    if hi is not None:
        where.append("ts < ?")
        args.append(hi)
    if actor:
        where.append("actor LIKE ?")
        args.append(f"%{actor.strip()[:60]}%")
    if action:
        where.append("action = ?")
        args.append(action.strip()[:60])
    if clientId is not None:
        where.append("client_id = ?")
        args.append(clientId)
    if q:
        where.append("(detail LIKE ? OR action LIKE ? OR actor LIKE ?)")
        args += [f"%{q.strip()[:60]}%"] * 3
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with store().conn() as c:
        total = c.execute(f"SELECT COUNT(*) FROM audit {clause}", args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM audit {clause} ORDER BY id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    # Viewing the trail is itself recorded (first page only, so paging an export doesn't flood it).
    if offset == 0:
        store().audit(f"staff:{staff}", "audit_viewed", None,
                      {k: v for k, v in {"from": from_, "to": to, "actor": actor, "action": action,
                                         "clientId": clientId, "q": q}.items() if v}, client_ip(request))
    items = []
    for r in rows:
        try:
            detail = json.loads(r["detail"]) if r["detail"] else None
        except ValueError:
            detail = r["detail"]
        items.append({"id": r["id"], "ts": datetime.fromtimestamp(r["ts"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "actor": r["actor"], "action": r["action"], "clientId": r["client_id"], "detail": detail,
                      "ip": r["ip"]})
    return {"items": items, "total": total}


@router.get("/v1/admin/audit/actions")
async def admin_audit_actions(staff: str = Depends(AUDIT)):
    with store().conn() as c:
        return {"actions": [r[0] for r in c.execute("SELECT DISTINCT action FROM audit ORDER BY action")]}
