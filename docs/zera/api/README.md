# Platform APIs

Scope §7 "Integration": documented APIs for banks, payment providers and future applications.

## Member gateway (`/mobile/api`)

`gateway-openapi.json` in this folder is the OpenAPI 3 description of every gateway route (member, staff,
public, provider callbacks). The running gateway does **not** serve it (`docs_url`/`openapi_url` are off in
production); it is generated from the code:

```bash
cd mobile_gateway
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD/..":/repo -w /repo/mobile_gateway python:3.12-slim \
  sh -c "pip install -q -r requirements.txt && python scripts/dump_openapi.py"
```

`scripts/dump_openapi.py` imports the FastAPI app with every feature module mounted and writes
`docs/zera/api/gateway-openapi.json`. Regenerate it whenever a route changes and commit it with the change.
View it with any OpenAPI viewer (e.g. `npx @redocly/cli preview-docs docs/zera/api/gateway-openapi.json`).

Base URL: `https://<DESK_DOMAIN>/mobile/api`. Errors are JSON `{"code": "...", "message": "..."}`.

| Caller | Authentication |
|---|---|
| Member app (web, Android, iOS) | `Authorization: Bearer <session token>` + `X-Device-Key: <device key>` from `/v1/auth/login` (PIN on a registered device; 5 min idle, 1 h max) |
| Desk staff (`/v1/admin/...`) | `X-Staff-Authorization: Basic <Desk session key>` — checked against Fineract on every call, plus the named Fineract permission; Desk also sends `X-Staff-TFA-Token` |
| Monitor (`/v1/ops/metrics`) | `X-Monitor-Key: $MONITOR_KEY` (internal network only) |
| Public (registration, `/v1/scheme/public`, provider callbacks) | none; throttled per IP. Callbacks are signature/allowlist checked and always re-verified with the provider |

Money is whole UGX. Every payment-creating call takes an `idempotencyKey`. Personal data never goes in URLs.

## Fineract (core banking) — for banks and integrators

The system of record is Apache Fineract (`/fineract-provider/api/v1`). Its Swagger UI and API docs are
disabled in production. Use:
- the upstream reference: <https://fineract.apache.org/> (API docs for the release in use), or
- generate the OpenAPI spec offline from this repository: `./gradlew :fineract-provider:resolve` writes
  `fineract-provider/build/resources/main/static/fineract.json`.

External systems should integrate through the gateway or a dedicated Fineract service user with only the
permissions it needs (never a staff account), and are subject to the same TLS and audit controls.
