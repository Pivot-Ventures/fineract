"""Write docs/zera/api/gateway-openapi.json: the OpenAPI 3 description of every gateway route.

The running gateway serves no docs (docs_url/openapi_url are off in production); this script imports the
app with every feature module mounted and dumps FastAPI's schema, adding the security schemes. It never
connects to Fineract.   Usage (from mobile_gateway/): python scripts/dump_openapi.py [output-path]
"""
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
for k, v in {"FINERACT_URL": "http://fineract", "FINERACT_USER": "docs", "FINERACT_PASSWORD": "docs"}.items():
    os.environ.setdefault(k, v)

from fastapi.openapi.utils import get_openapi  # noqa: E402

from app.main import app  # noqa: E402  (mounts app/routers/*)

spec = get_openapi(
    title="Zera Covenant Scheme member gateway", version=os.environ.get("GATEWAY_VERSION", "1.0"),
    description=("Member, staff (Desk) and public API in front of Fineract. Base URL https://<DESK_DOMAIN>/mobile/api. "
                 "Errors are {code, message}. Money is whole UGX. See docs/zera/api/README.md."),
    routes=app.routes, servers=[{"url": "/mobile/api"}])
spec["components"] = spec.get("components", {})
spec["components"]["securitySchemes"] = {
    "member": {"type": "http", "scheme": "bearer", "description": "Session token from /v1/auth/login; send X-Device-Key too"},
    "deviceKey": {"type": "apiKey", "in": "header", "name": "X-Device-Key"},
    "staff": {"type": "apiKey", "in": "header", "name": "X-Staff-Authorization",
              "description": "Basic <Desk session key>, checked against Fineract with the route's permission"},
    "monitor": {"type": "apiKey", "in": "header", "name": "X-Monitor-Key"},
}
for path, ops in spec["paths"].items():
    for op in ops.values():
        if path.startswith("/v1/admin/"):
            op["security"] = [{"staff": []}]
        elif path == "/v1/ops/metrics":
            op["security"] = [{"monitor": []}]
        elif any(p.get("name") == "authorization" for p in op.get("parameters", [])):
            op["security"] = [{"member": [], "deviceKey": []}]

out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "docs" / "zera" / "api" / "gateway-openapi.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
print(f"wrote {out} ({len(spec['paths'])} paths)")
