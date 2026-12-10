# Member app — web portal, Android and iOS (one Flutter codebase)

White-label member app for the Zera Covenant Scheme and Pivosacc (Pivot SACCO). It talks only to the
member gateway (`../mobile_gateway`), holds no staff credentials and never calls Fineract directly.

## Brands

`--dart-define=BRAND=zera|pivot` (default `pivot`, so existing Pivosacc build commands are unchanged).
Everything brand-specific lives in `lib/brand/brand.dart`: names, wording ("the Scheme office" vs
"a Pivot SACCO branch"), colour tokens and the logo asset (`assets/brand/*_logo.svg`). The Zera logo
and colours are **placeholders**: replace `assets/brand/zera_logo.svg` (same name) and the
`Brand.zera.colors` values when the brand guide is approved.

| | Zera | Pivosacc |
|---|---|---|
| Bottom bar | Home (Scheme dashboard) · Savings · **Pay** · Inbox · More | Home · Transfer · **Deposit** · Bills · Loans · More |
| Android applicationId | `ug.zera.member` (placeholder) | `tech.pivotventures.pivosacc` |
| iOS bundle id | `scripts/brand-ios.sh zera` → `ug.zera.member` | `scripts/brand-ios.sh pivot` |

Android picks the applicationId and launcher label from the same `BRAND` dart-define (see
`android/app/build.gradle.kts`). iOS reads `ios/Flutter/Brand.xcconfig`; run `scripts/brand-ios.sh`
before `flutter build ios`.

## Features (scope sections)

| Scope | Where |
|---|---|
| 3.1 self-registration: phone/email OTP → personal details (Ugandan NIN vs foreign passport/alien ID, from scheme eligibility) → next of kin → Phaneroo + referral source → documents (camera/gallery; file picker on web; compressed to ≤ 5 MB) → review → rules/privacy/terms → PIN → submit → application status. Unfinished applications resume (draft in secure storage; expired registration token → re-verify OTP and continue). | `lib/features/registration/` |
| Applicant (submitted, not active): status timeline, pay joining fee, announcements, support; switches to the member app when approved | `registration/application_status_screen.dart` |
| 3.6 dashboard: status + member no., total savings, share capital, membership/subscription status, reminders, quick actions, announcements | `features/dashboard/member_dashboard.dart` |
| Savings and share histories; obligations | `features/dashboard/dashboard_screens.dart` |
| Payments: joining fee, subscription, share purchase (share-count picker within the category limit), savings / child / group deposits; MTN, Airtel, card (checkout page + polling), bank (reference + instructions); live status | `features/payments/` |
| Statements (PDF by account and period) and receipts: share sheet on mobile, browser download on web | `features/documents/` |
| Profile, change requests (+ documents), change PIN, biometrics, this device / unlink | `features/profile/` |
| Announcements (incl. "Opportunities" filter), reminders inbox, financial education | `features/content/` |
| 4.2 children: list, register (birth certificate / guardianship proof), child dashboard, deposits and shares on their behalf | `features/children/` |
| 4.1 institutions: my institutions, balances, statements, approvals inbox (approve/reject with PIN) | `features/institutions/` |
| 4.3 / 5.4: push notifications (flagged), contribution reminders, savings goals, support enquiries, digital ID card with QR, referral source, opportunities | `features/notifications`, `goals`, `support`, `member_card`, `content` |
| Existing: transfers, loans, deposits, bills, statement | `lib/screens/` (unchanged behaviour) |

Each feature has `<feature>_api.dart` (an `extension on GatewayApi`; **payload assumptions are
documented there**) and `entry.dart` (`List<FeatureEntry>`), collected in `lib/features/registry.dart`
for the More screen and dashboard shortcuts.

### Payment status rules

Only `posted` means the money is in the account. `succeeded` shows "Payment received — crediting your
account, not complete yet" and keeps polling; `post_failed` shows "received — under review" (staff
finish it); `posted_pending_approval` shows "awaiting approval"; `failed`/`expired`/`reversed` offer a
retry. Receipts are offered only for `posted`. Each confirmed attempt carries one idempotency key.

## Security

- First run: register, or activate an existing membership with a branch activation code; the PIN is
  bound to this device's key. Every open, idle timeout or background period → PIN screen.
- Session token in memory only. Device key in the platform keystore (Android Keystore-backed
  EncryptedSharedPreferences / iOS Keychain).
- **Biometrics** (Android/iOS, `local_auth`): offered once after a PIN sign-in on a device with enrolled
  biometrics. Turning it on needs a passing biometric prompt; the PIN-equivalent secret is then kept in
  secure storage and released only after a successful prompt. A rejected secret (PIN changed at the
  branch) switches biometrics off; changing the PIN in the app updates it; unlinking wipes it.
  Payments and approvals still ask for the PIN.
- **Web**: no biometrics. The device key lives in browser storage (WebCrypto-wrapped by
  `flutter_secure_storage`), which is weaker than a phone keystore (readable by anything running in
  that browser profile, cleared with site data). Web sessions are therefore shorter (2 min idle,
  30 s in another tab vs 3 min / 60 s on phones) and the app tells members not to use shared computers.
- Release builds: HTTPS only (except a web build opened on localhost), Android `FLAG_SECURE`,
  no backups.

## Build

```bash
F=~/development/flutter/bin/flutter
$F analyze && $F test

# Android (gateway URL fixed at build time; release refuses non-https)
$F build apk --release --dart-define=BRAND=zera --dart-define=GATEWAY_URL=https://desk.example.co.ug/mobile/api

# iOS
scripts/brand-ios.sh zera
$F build ios --dart-define=BRAND=zera --dart-define=GATEWAY_URL=https://desk.example.co.ug/mobile/api

# Web portal → deploy/production/member-web/ (served at /member/, API same-origin /mobile/api)
scripts/build-web.sh            # BRAND=zera by default
```

The web build uses `--no-web-resources-cdn` (CanvasKit bundled) and `--csp`; `index.html` has no inline
script, so it runs under `script-src 'self' 'wasm-unsafe-eval'`. The server must serve `.wasm` as
`application/wasm` and route unknown `/member/*` paths to `index.html`.

Fonts never come from Google: on web the app uses the bundled Roboto (`assets/fonts`, Apache 2.0) and
`web/flutter_bootstrap.js` points the engine's glyph fallback (`fontFallbackBaseUrl`) at this origin. No
Noto fallback fonts are shipped, so characters Roboto lacks (CJK, emoji) show as boxes; add the files under
`assets/fallback-fonts/` if that ever matters. Checked: a CSP-headed load of the release build makes only
same-origin requests.

### Demo mode (no gateway)

`--dart-define=DEMO=true` runs against the in-app fake backend (`lib/demo/fake_backend.dart`, also
used by the tests). Member `000000001`, activation code `1234 5678`; registration OTP `123456`.
Payments progress pending → succeeded → posted as the app polls; a payer number ending `000` fails;
an amount ending `13` ends in `post_failed`. A "DEMO" ribbon is shown. Never ship a DEMO build.

```bash
$F run -d chrome --dart-define=BRAND=zera --dart-define=DEMO=true
```

### Web against the demo gateway

```bash
# 1. gateway with the in-memory fake core (from mobile_gateway/)
docker run --rm -p 8700:8000 -v "$PWD":/src -w /src python:3.12-slim \
  sh -c "pip install -q -r requirements-dev.txt && python -m tests.demo"
# 2. build and serve the portal same-origin, like production (from mobile_flutter/)
$F build web --release --base-href /member/ --no-web-resources-cdn --csp --dart-define=BRAND=zera
python3 scripts/serve-web-local.py --gateway http://127.0.0.1:8700
# open http://localhost:8080/member/
```

The demo gateway has today's endpoints only (activation, /me, transfers, loans, momo); Zera screens
whose module is not deployed yet show "not available yet" until WS-A/B/D/E/G land.

## Push notifications (optional)

Off by default; the app builds and runs without any Firebase files. To enable on Android/iOS:

1. Create a Firebase project with Android (`ug.zera.member`) and iOS apps; upload the APNs key.
2. Build with the options as dart-defines (no `google-services.json` / plist needed):
   `--dart-define=PUSH=true --dart-define=FIREBASE_API_KEY=… --dart-define=FIREBASE_PROJECT_ID=…
   --dart-define=FIREBASE_SENDER_ID=… --dart-define=FIREBASE_APP_ID_ANDROID=… --dart-define=FIREBASE_APP_ID_IOS=…
   --dart-define=FIREBASE_IOS_BUNDLE_ID=ug.zera.member`
3. iOS: enable the Push Notifications and Background Modes → Remote notifications capabilities.

After sign-in the app asks permission and registers the FCM token with `POST /v1/devices/push-token`.
Foreground messages show as an in-app banner. Web push is not enabled.

## Before store release

- Real upload keystore / signing (`android/app/build.gradle.kts` still signs release with the debug key);
  iOS signing team. Confirm the Zera package name / bundle id.
- Replace placeholder logo, colours and launcher icons.
