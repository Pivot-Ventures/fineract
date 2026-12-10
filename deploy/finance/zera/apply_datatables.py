#!/usr/bin/env python3
"""Create the Zera Covenant Scheme datatables (datatables.json) in a Fineract tenant.

Idempotent and additive: a missing table is created (POST /datatables); a table that exists only gets the
columns it lacks (PUT /datatables/{name} with addColumns). Nothing is ever dropped, renamed or changed.
New columns on an existing table are added as optional even if marked mandatory (Fineract cannot add a
mandatory column to a table that has rows).

DRY RUN BY DEFAULT: it reads the tenant and prints the plan. Add --apply to write.

  python3 apply_datatables.py --url https://desk.example/fineract-provider/api/v1 --user mifos [--tenant default]
  python3 apply_datatables.py --url ... --user mifos --apply

The password is read from $FINERACT_PASSWORD or prompted; it is never printed. Standard library only.
After applying, grant the gateway service user READ/CREATE/UPDATE_<datatable> for m_member_profile and
m_member_status (see mobile_gateway/README.md).
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
COLUMN_KEYS = ("name", "type", "length", "mandatory", "unique", "indexed", "code")


class ApiError(Exception):
    pass


class Fineract:
    def __init__(self, url, tenant, user, password, cacert, insecure):
        self.base = url.rstrip("/")
        self.headers = {
            "Fineract-Platform-TenantId": tenant,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode(),
        }
        if insecure:
            host = urllib.parse.urlparse(url).hostname or ""
            if host not in ("localhost", "127.0.0.1"):
                sys.exit("--insecure is only allowed for localhost")
            self.ctx = ssl._create_unverified_context()
        else:
            self.ctx = ssl.create_default_context(cafile=cacert) if cacert else ssl.create_default_context()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=120) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            try:
                j = json.loads(detail)
                errs = j.get("errors") or []
                detail = "; ".join(x.get("developerMessage") or x.get("defaultUserMessage", "") for x in errs) \
                    or j.get("developerMessage", detail)
            except ValueError:
                pass
            raise ApiError(f"{method} {path} -> HTTP {e.code}: {detail[:600]}") from None


def clean_column(col: dict, optional: bool = False) -> dict:
    out = {k: col[k] for k in COLUMN_KEYS if k in col}
    if optional:
        out.pop("mandatory", None)
    return out


def validate(spec: dict) -> list[dict]:
    tables = spec.get("datatables") or []
    seen = set()
    for t in tables:
        name = t["datatableName"]
        if name in seen:
            raise SystemExit(f"duplicate datatable {name}")
        seen.add(name)
        if t.get("apptableName") not in ("m_client", "m_group"):
            raise SystemExit(f"{name}: only m_client and m_group tables are expected here")
        if (t["apptableName"] == "m_client") != bool(t.get("entitySubType")):
            raise SystemExit(f"{name}: entitySubType is required for m_client tables and not allowed otherwise")
        cols = [c["name"] for c in t["columns"]]
        if len(cols) != len(set(cols)) or {"id", "client_id", "group_id"} & set(cols):
            raise SystemExit(f"{name}: duplicate or reserved column name")
        for c in t["columns"]:
            if c["type"] == "string" and not c.get("length"):
                raise SystemExit(f"{name}.{c['name']}: string columns need a length")
    return tables


def plan(tables: list[dict], existing: dict[str, set[str]]) -> list[tuple]:
    steps = []
    for t in tables:
        name = t["datatableName"]
        if name not in existing:
            body = {"datatableName": name, "apptableName": t["apptableName"],
                    "multiRow": bool(t.get("multiRow")), "columns": [clean_column(c) for c in t["columns"]]}
            if t.get("entitySubType"):
                body["entitySubType"] = t["entitySubType"]
            steps.append(("create", name, "POST", "/datatables", body))
            continue
        missing = [c for c in t["columns"] if c["name"] not in existing[name]]
        if missing:
            steps.append(("add columns", name, "PUT", f"/datatables/{urllib.parse.quote(name)}",
                          {"addColumns": [clean_column(c, optional=True) for c in missing]}))
    return steps


def existing_tables(api: Fineract) -> dict[str, set[str]]:
    out = {}
    for t in api.call("GET", "/datatables") or []:
        out[t.get("registeredTableName")] = {h.get("columnName") for h in t.get("columnHeaderData") or []}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", required=True, help="Fineract API base incl. /api/v1")
    ap.add_argument("--tenant", default="default")
    ap.add_argument("--user", required=True)
    ap.add_argument("--file", default=str(HERE / "datatables.json"))
    ap.add_argument("--cacert")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification (localhost only)")
    ap.add_argument("--apply", action="store_true", help="write to the tenant (default: dry run)")
    args = ap.parse_args(argv)

    tables = validate(json.loads(Path(args.file).read_text()))
    password = os.environ.get("FINERACT_PASSWORD") or getpass.getpass(f"Fineract password for {args.user}: ")
    api = Fineract(args.url, args.tenant, args.user, password, args.cacert, args.insecure)
    steps = plan(tables, existing_tables(api))
    mode = "APPLY" if args.apply else "DRY RUN (add --apply to write)"
    print(f"{mode}: {len(tables)} datatables in {Path(args.file).name}, {len(steps)} change(s)")
    if not steps:
        print("  nothing to do: every table and column exists")
    failures = 0
    for what, name, method, path, body in steps:
        detail = ", ".join(c["name"] for c in body.get("columns") or body.get("addColumns"))
        print(f"  {what:<12} {name}: {detail}")
        if not args.apply:
            continue
        try:
            api.call(method, path, body)
            print("    ok")
        except ApiError as exc:
            failures += 1
            print(f"    FAILED {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
