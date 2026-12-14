#!/usr/bin/env bash
# Set the iOS bundle id and home-screen name for a brand before `flutter build ios`.
#   scripts/brand-ios.sh zera   →  ug.zera.member / "Zera"
#   scripts/brand-ios.sh pivot  →  tech.pivotventures.pivosacc / "Pivosacc"
# Pass the same brand to Dart: flutter build ios --dart-define=BRAND=zera
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
  zera)  id=ug.zera.member; name=Zera ;;
  pivot) id=tech.pivotventures.pivosacc; name=Pivosacc ;;
  *) echo "usage: $0 zera|pivot" >&2; exit 2 ;;
esac
cat > ios/Flutter/Brand.xcconfig <<CFG
// White-label identity for iOS. Switch with: scripts/brand-ios.sh zera|pivot
// (Dart side: --dart-define=BRAND=...). Zera bundle id is a placeholder until the Scheme confirms it.
BRAND_BUNDLE_ID = $id
BRAND_DISPLAY_NAME = $name
CFG
echo "iOS brand set to $1 ($id)"
