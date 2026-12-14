#!/usr/bin/env bash
# Build the member web portal and copy it to deploy/production/member-web/ (served at /member/).
#
#   mobile_flutter/scripts/build-web.sh                # Zera brand, release
#   BRAND=pivot mobile_flutter/scripts/build-web.sh
#   DEMO=true  mobile_flutter/scripts/build-web.sh     # in-app fake backend (never deploy)
#
# - base href /member/; API is same-origin at /mobile/api (no GATEWAY_URL needed, no CORS).
# - No CDN: CanvasKit and other engine resources are bundled (--no-web-resources-cdn) and the
#   output is checked for third-party URLs; works under CSP script-src 'self' 'wasm-unsafe-eval'.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
repo="$(cd "$here/.." && pwd)"
flutter="${FLUTTER:-$HOME/development/flutter/bin/flutter}"
brand="${BRAND:-zera}"
out="$repo/deploy/production/member-web"

cd "$here"
"$flutter" pub get >/dev/null
"$flutter" build web --release \
  --base-href /member/ \
  --no-web-resources-cdn \
  --csp \
  --dart-define=BRAND="$brand" \
  ${DEMO:+--dart-define=DEMO=$DEMO} \
  ${GATEWAY_URL:+--dart-define=GATEWAY_URL=$GATEWAY_URL}

# Guard: nothing may load code or fonts from a CDN. flutter.js and main.dart.js still contain the
# gstatic URLs as inert defaults; what matters is that the build uses local CanvasKit and that our
# bootstrap overrides the font fallback base URL.
grep -q '"useLocalCanvasKit":true' build/web/flutter_bootstrap.js \
  || { echo "error: CanvasKit would load from the CDN (missing --no-web-resources-cdn?)" >&2; exit 1; }
grep -q 'fontFallbackBaseUrl' build/web/flutter_bootstrap.js \
  || { echo "error: web/flutter_bootstrap.js lost the fontFallbackBaseUrl override" >&2; exit 1; }
if grep -q "<script>" build/web/index.html; then
  echo "error: inline <script> in index.html breaks CSP" >&2
  exit 1
fi

# Brand overlay: favicon and home-screen icons from web/brands/<brand>/, plus the brand's name and
# colours in the page title and web-app manifest. Brands without a folder keep the shared files.
if [[ -d "web/brands/$brand" ]]; then
  cp -R "web/brands/$brand/." build/web/
  BRAND="$brand" python3 - <<'PY'
import json, os
brand = os.environ["BRAND"]
meta = {
    "zera": {"name": "Zera Covenant Scheme", "short": "Zera", "bg": "#05301F", "theme": "#017949"},
}.get(brand)
if meta:
    with open("build/web/manifest.json") as f:
        m = json.load(f)
    m.update(name=meta["name"], short_name=meta["short"], background_color=meta["bg"], theme_color=meta["theme"])
    with open("build/web/manifest.json", "w") as f:
        json.dump(m, f, indent=2)
    with open("build/web/index.html") as f:
        html = f.read()
    html = html.replace("<title>Member portal</title>", f"<title>{meta['name']}</title>")
    html = html.replace('content="Member portal">', f'content="{meta["short"]}">')
    html = html.replace("</head>", f'  <meta name="theme-color" content="{meta["theme"]}">\n</head>', 1)
    with open("build/web/index.html", "w") as f:
        f.write(html)
PY
fi

rm -rf "$out"
mkdir -p "$out"
cp -R build/web/. "$out/"
echo "member web ($brand) → $out"
