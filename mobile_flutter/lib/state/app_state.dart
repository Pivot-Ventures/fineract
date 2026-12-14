import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import '../api/gateway_api.dart';
import '../auth/biometric.dart';
import '../features/registration/registration_api.dart';
import '../models/models.dart';

// Storage keys keep their historic `pivosacc_` prefix so existing installs stay signed up.
const _kDeviceKey = 'pivosacc_device_key';
const _kMemberNo = 'pivosacc_member_no';
const _kFirstName = 'pivosacc_first_name';
const _kApplicationId = 'zcs_application_id';

/// Where the app is in its sign-in lifecycle.
enum AuthPhase {
  booting,

  /// Nothing registered on this device: welcome screen (register / activate / sign in).
  needsActivation,

  /// Registered; PIN (or biometrics) needed.
  locked,

  /// Signed in as an active member.
  unlocked,

  /// Signed in as an applicant (application submitted, not yet active): status + joining fee only.
  applicant,
}

/// Application statuses before approval (docs/zera/PLATFORM.md, member lifecycle; gateway
/// registration_applications.status). `rejected` applicants cannot sign in (423 `rejected`).
const applicantStatuses = {'applied', 'otp_verified', 'submitted', 'verified', 'info_requested', 'pending'};

/// App state. The session token lives in memory only: closing the app, going idle or leaving it in
/// the background locks it, and the member enters their PIN again — like any banking app.
class AppState extends ChangeNotifier with WidgetsBindingObserver {
  AppState({FlutterSecureStorage? storage, GatewayApi? api, BiometricAuthenticator? biometrics, this.demo = false})
    : _storage = storage ?? const FlutterSecureStorage(aOptions: AndroidOptions(encryptedSharedPreferences: true)),
      api = api ?? GatewayApi() {
    vault = BiometricVault(_storage, biometrics ?? LocalAuthBiometrics());
  }

  final FlutterSecureStorage _storage;
  final GatewayApi api;
  late final BiometricVault vault;

  /// Running against the in-app fake backend (--dart-define=DEMO=true).
  final bool demo;

  /// Called when the app locks, so pushed screens are closed (see main.dart).
  VoidCallback? onLocked;

  AuthPhase phase = AuthPhase.booting;
  String? memberNo;
  String? firstName;

  /// Set while the member's own application is not yet approved.
  String? applicationId;

  /// `active`, `suspended`, or one of [applicantStatuses]; null until known.
  String? memberStatus;
  Session? session;
  MemberBundle? bundle;
  bool loading = false;
  String? error;
  bool biometricEnabled = false;

  /// Message shown on the PIN screen after an automatic lock.
  String? lockReason;

  /// The gateway answered 423 `suspended`: the Scheme suspended this membership. The PIN screen
  /// shows a clear notice instead of a generic error until a sign-in succeeds again.
  bool suspended = false;

  // Web sessions are shorter: the browser binding is weaker than a phone keystore.
  static Duration get idleLock => kIsWeb ? const Duration(minutes: 2) : const Duration(minutes: 3);
  static Duration get backgroundLock => kIsWeb ? const Duration(seconds: 30) : const Duration(seconds: 60);
  Timer? _idleTimer;
  DateTime? _backgroundedAt;

  bool get isLoggedIn => phase == AuthPhase.unlocked || phase == AuthPhase.applicant;
  bool get hasRegistration => memberNo != null || applicationId != null;

  Future<void> init() async {
    WidgetsBinding.instance.addObserver(this);
    String? key;
    try {
      key = await _storage.read(key: _kDeviceKey);
      memberNo = await _storage.read(key: _kMemberNo);
      firstName = await _storage.read(key: _kFirstName);
      applicationId = await _storage.read(key: _kApplicationId);
      biometricEnabled = await vault.isEnabled();
    } catch (_) {
      // Keystore unreadable (e.g. restored backup on a new phone): start over with activation.
      await _storage.deleteAll();
    }
    if (key == null) {
      // On the web this lives in browser storage (WebCrypto-wrapped by flutter_secure_storage):
      // weaker than a phone keystore, hence the shorter web session timeouts above.
      key = GatewayApi.newDeviceKey();
      await _storage.write(key: _kDeviceKey, value: key);
    }
    api.deviceKey = key;
    phase = hasRegistration ? AuthPhase.locked : AuthPhase.needsActivation;
    notifyListeners();
  }

  // ---------------------------------------------------------------- activity / auto-lock

  /// Call on any user interaction to postpone the idle lock.
  void touch() {
    if (!isLoggedIn) return;
    _idleTimer?.cancel();
    _idleTimer = Timer(idleLock, () => lock(reason: 'Locked after ${idleLock.inMinutes} minutes without activity.'));
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused || state == AppLifecycleState.hidden) {
      _backgroundedAt ??= DateTime.now();
    } else if (state == AppLifecycleState.resumed) {
      final away = _backgroundedAt;
      _backgroundedAt = null;
      if (away != null && DateTime.now().difference(away) > backgroundLock) {
        lock(reason: 'Locked while the app was in the background.');
      }
    }
  }

  void lock({String? reason}) {
    if (!isLoggedIn) return;
    final t = api.token;
    if (t != null) api.logout().catchError((_) {});
    api.token = null;
    _idleTimer?.cancel();
    session = null;
    bundle = null;
    lockReason = reason;
    phase = AuthPhase.locked;
    onLocked?.call();
    notifyListeners();
  }

  // ---------------------------------------------------------------- sign-in

  Future<void> activate({required String memberNo, required String code, required String pin}) async {
    final res = await api.activate(
      memberNo: memberNo,
      code: code,
      pin: pin,
      deviceKey: api.deviceKey!,
      deviceName: deviceName,
    );
    final no = '${res['memberNo'] ?? memberNo}';
    await _storage.write(key: _kMemberNo, value: no);
    await _storage.write(key: _kFirstName, value: '${res['firstName'] ?? ''}');
    this.memberNo = no;
    firstName = '${res['firstName'] ?? ''}';
    await _signedIn('${res['token']}', 'active');
  }

  static String get deviceName {
    if (kIsWeb) return 'Web browser';
    return switch (defaultTargetPlatform) {
      TargetPlatform.iOS => 'iPhone',
      TargetPlatform.android => 'Android phone',
      _ => 'Device',
    };
  }

  /// Self-registration finished (POST /v1/register/{id}/submit). The PIN chosen there is this
  /// device's PIN; a returned token signs the applicant straight in.
  Future<void> registrationSubmitted({
    required String applicationId,
    required String status,
    String? memberNo,
    String? token,
    String? firstName,
  }) async {
    this.applicationId = applicationId;
    await _storage.write(key: _kApplicationId, value: applicationId);
    if (memberNo != null && memberNo.isNotEmpty) {
      this.memberNo = memberNo;
      await _storage.write(key: _kMemberNo, value: memberNo);
    }
    if (firstName != null) {
      this.firstName = firstName;
      await _storage.write(key: _kFirstName, value: firstName);
    }
    if (token != null && token.isNotEmpty) {
      await _signedIn(token, status);
    } else {
      memberStatus = status;
      phase = AuthPhase.locked;
      notifyListeners();
    }
  }

  /// PIN sign-in. Members (member number known) use POST /v1/auth/login; applicants use
  /// POST /v1/register/login with their application id, which also signs in an applicant whose
  /// application has since been approved (it then answers status `active` + membershipNumber).
  Future<void> unlock(String pin) async {
    final (token, status) = await _signIn(pin);
    await _signedIn(token, status);
  }

  /// Check a PIN with the gateway (a fresh sign-in on this device) without changing screens.
  Future<void> verifyPin(String pin) async {
    final (token, _) = await _signIn(pin);
    api.token = token;
  }

  Future<(String, String)> _signIn(String pin) async {
    try {
      final no = memberNo;
      if (no != null) {
        final res = await api.login(memberNo: no, pin: pin, deviceKey: api.deviceKey!);
        return ('${res['token']}', 'active');
      }
      final res = await api.registerLogin(applicationId: applicationId, pin: pin, deviceKey: api.deviceKey!);
      var status = '${res['status'] ?? 'submitted'}';
      final membership = res['membershipNumber']?.toString();
      if (status == 'active' && membership != null && membership.isNotEmpty) {
        memberNo = membership;
        await _storage.write(key: _kMemberNo, value: membership);
      } else if (status == 'active') {
        status = 'verified'; // approved but not numbered yet: stay on the status screen
      }
      return ('${res['token']}', status);
    } on ApiException catch (e) {
      if (e.suspended != suspended) {
        suspended = e.suspended;
        notifyListeners();
      }
      rethrow;
    }
  }

  /// Sign in someone who already applied, on the phone they applied from, with the phone number and
  /// PIN they chose at registration (POST /v1/register/login with `phone`). Used when the app has
  /// no saved application (reinstalled, or data cleared). Approved members land in the member app.
  Future<void> signInApplicant({required String phone, required String pin}) async {
    final res = await api.registerLogin(phone: phone, pin: pin, deviceKey: api.deviceKey!);
    final token = '${res['token']}';
    api.token = token;
    var status = '${res['status'] ?? 'submitted'}';
    final membership = res['membershipNumber']?.toString();
    // The phone sign-in does not return the application id; ask for it with the new session.
    try {
      final me = await api.registerMe();
      if (me.applicationId != null) {
        applicationId = me.applicationId;
        await _storage.write(key: _kApplicationId, value: me.applicationId!);
      }
    } catch (_) {}
    if (status == 'active' && membership != null && membership.isNotEmpty) {
      memberNo = membership;
      await _storage.write(key: _kMemberNo, value: membership);
    } else if (status == 'active') {
      status = 'verified';
    }
    await _signedIn(token, status);
  }

  /// Biometric sign-in: the prompt releases the stored secret, then a normal PIN sign-in.
  /// Returns false when the member cancelled. A rejected secret switches biometrics off.
  Future<bool> unlockWithBiometrics() async {
    final secret = await vault.unlock(reason: 'Sign in to ${memberNo ?? 'your account'}');
    if (secret == null) {
      biometricEnabled = await vault.isEnabled();
      notifyListeners();
      return false;
    }
    try {
      await unlock(secret);
      return true;
    } on ApiException catch (e) {
      if (e.code == 'wrong_pin' || e.code == 'bad_pin' || e.status == 401) {
        await vault.disable();
        biometricEnabled = false;
        notifyListeners();
      }
      rethrow;
    }
  }

  Future<bool> shouldOfferBiometrics() => vault.shouldOffer();

  Future<bool> enableBiometrics(String pin) async {
    final ok = await vault.enable(pin);
    biometricEnabled = await vault.isEnabled();
    notifyListeners();
    return ok;
  }

  Future<void> declineBiometrics() => vault.decline();

  Future<void> disableBiometrics() async {
    await vault.disable();
    biometricEnabled = false;
    notifyListeners();
  }

  Future<void> changePin(String currentPin, String newPin) async {
    await api.changePin(currentPin, newPin);
    await vault.updateSecret(newPin);
  }

  Future<void> _signedIn(String token, String status) async {
    api.token = token;
    lockReason = null;
    suspended = false;
    memberStatus = status;
    phase = applicantStatuses.contains(status) ? AuthPhase.applicant : AuthPhase.unlocked;
    touch();
    notifyListeners();
    if (phase == AuthPhase.unlocked) await refreshBundle();
  }

  /// Forget this device's registration locally (after the gateway rejected the device or the
  /// member chose to unlink it). A new activation code is needed.
  Future<void> forgetDevice() async {
    api.token = null;
    _idleTimer?.cancel();
    await _storage.delete(key: _kMemberNo);
    await _storage.delete(key: _kFirstName);
    await _storage.delete(key: _kApplicationId);
    await vault.disable();
    biometricEnabled = false;
    memberNo = null;
    firstName = null;
    applicationId = null;
    memberStatus = null;
    session = null;
    bundle = null;
    phase = AuthPhase.needsActivation;
    onLocked?.call();
    notifyListeners();
  }

  Future<void> deregister() async {
    try {
      await api.deregister();
    } finally {
      await forgetDevice();
    }
  }

  /// Handle an API error from any screen: an ended session locks the app.
  bool handleSessionError(Object e) {
    if (e is ApiException && (e.sessionEnded || (e.locked && e.code != 'inactive'))) {
      if (e.suspended) suspended = true;
      lock(reason: e.message);
      return true;
    }
    return false;
  }

  Future<void> refreshBundle() async {
    if (phase != AuthPhase.unlocked) return;
    loading = true;
    error = null;
    notifyListeners();
    try {
      final (s, b) = await api.me();
      session = s;
      bundle = b;
      if (s.firstName.isNotEmpty && s.firstName != firstName) {
        firstName = s.firstName;
        await _storage.write(key: _kFirstName, value: s.firstName);
      }
    } catch (e) {
      if (e is ApiException && e.code == 'inactive') {
        // Fineract client not active yet: the member is still an applicant.
        memberStatus = 'submitted';
        phase = AuthPhase.applicant;
      } else if (!handleSessionError(e)) {
        error = e.toString();
      }
    } finally {
      loading = false;
      notifyListeners();
    }
  }

  /// The applicant's application was approved while signed in: switch to the member app.
  Future<void> becameActive({String? memberNo}) async {
    if (memberNo != null && memberNo.isNotEmpty) {
      this.memberNo = memberNo;
      await _storage.write(key: _kMemberNo, value: memberNo);
    }
    memberStatus = 'active';
    phase = AuthPhase.unlocked;
    notifyListeners();
    await refreshBundle();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _idleTimer?.cancel();
    super.dispose();
  }
}
