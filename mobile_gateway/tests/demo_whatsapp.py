"""Zera WhatsApp journey demo: the real gateway on a fake core banking, with LipaChat connected.
Never use in production. Start it with scripts/wa-demo.sh (it asks for the LipaChat key silently).

* Registration codes are sent to the applicant on WhatsApp itself (demo only; production uses SMS/email).
* Staff approval:  curl -u officer:secret -X POST localhost:8701/v1/admin/applications/<id>/approve  (see wa-demo.sh)
* State lives in demo-wa.sqlite3 next to this file's parent (git-ignored); delete it to start over.
"""
import base64
import json
import os
import tempfile

os.environ.setdefault("FINERACT_URL", "http://core")
os.environ.setdefault("FINERACT_USER", "demo")
os.environ.setdefault("FINERACT_PASSWORD", "demo")

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from app import main, scheme  # noqa: E402
from app.fineract import Fineract  # noqa: E402
from app.routers import registration, whatsapp  # noqa: E402
from app.store import Store  # noqa: E402
from tests.registration_fakes import SCHEME_IDS, RegCore  # noqa: E402

cfg_file = os.path.join(tempfile.gettempdir(), "zera-demo-scheme.json")
with open(cfg_file, "w") as f:
    json.dump(SCHEME_IDS, f)
os.environ["SCHEME_CONFIG"] = cfg_file
scheme.reset_cache()

core = RegCore()
main.configure(Store(os.environ.get("DEMO_DB", "demo-wa.sqlite3")),
               Fineract("http://core", "default", "demo", "demo", transport=httpx.MockTransport(core.handler)))


async def deliver_otp(app_id, channel, destination, code, purpose="registration"):
    if channel == "sms":
        await whatsapp.send_text(destination.lstrip("+"), f"Your Zera verification code is {code}")
    else:
        print(f"[demo] e-mail code for {destination}: {code}")
    return "sent"


registration.deliver_otp = deliver_otp
c = whatsapp.cfg()
print("WhatsApp configured:", c.configured, "| dry run:", c.dry_run)
if c.configured:
    print("Inbound path: /v1/whatsapp/webhook/%s/inbound" % whatsapp.webhook_token(c.secret, "inbound"))
    print("Status path:  /v1/whatsapp/webhook/%s/status" % whatsapp.webhook_token(c.secret, "status"))
uvicorn.run(main.app, host="127.0.0.1", port=int(os.environ.get("PORT", "8701")))
