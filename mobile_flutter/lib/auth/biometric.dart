import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:local_auth/local_auth.dart';

/// Device biometrics (fingerprint, face). Abstracted so tests can swap in a fake.
abstract class BiometricAuthenticator {
  /// The device has biometrics enrolled and the app may use them.
  Future<bool> available();

  /// Prompt the member. True only when they passed.
  Future<bool> authenticate(String reason);
}

class LocalAuthBiometrics implements BiometricAuthenticator {
  LocalAuthBiometrics([LocalAuthentication? auth]) : _auth = auth ?? LocalAuthentication();
  final LocalAuthentication _auth;

  @override
  Future<bool> available() async {
    if (kIsWeb) return false; // browsers: PIN only
    try {
      if (!await _auth.isDeviceSupported()) return false;
      if (!await _auth.canCheckBiometrics) return false;
      return (await _auth.getAvailableBiometrics()).isNotEmpty;
    } on PlatformException {
      return false;
    } on MissingPluginException {
      return false;
    } on LocalAuthException {
      return false;
    }
  }

  @override
  Future<bool> authenticate(String reason) async {
    try {
      return await _auth.authenticate(localizedReason: reason, biometricOnly: true);
    } on PlatformException {
      return false;
    } on LocalAuthException {
      return false;
    }
  }
}

/// Keeps the PIN-equivalent secret that a successful biometric check releases.
///
/// The secret is written only after the member signed in with their PIN on this device and
/// confirmed with a biometric prompt; it lives in the platform keystore (Android Keystore-backed
/// EncryptedSharedPreferences / iOS Keychain, this-device-only), never in plain files or prefs,
/// and is read only after [BiometricAuthenticator.authenticate] succeeds. It is wiped when the
/// PIN is rejected, the PIN changes without the vault being updated, or the device is unlinked.
///
/// Today the secret is the member's PIN (the gateway has no separate biometric credential).
/// When the gateway offers one (e.g. POST /v1/auth/biometric → device-bound token), only this
/// class changes.
class BiometricVault {
  BiometricVault(this._storage, this._bio);
  final FlutterSecureStorage _storage;
  final BiometricAuthenticator _bio;

  static const _kSecret = 'auth_bio_secret';
  static const _kEnabled = 'auth_bio_enabled';
  static const _kDeclined = 'auth_bio_declined';

  Future<bool> isEnabled() async => (await _storage.read(key: _kEnabled)) == '1';

  /// Offer once after the first PIN sign-in on a device with biometrics, unless declined.
  Future<bool> shouldOffer() async {
    if (kIsWeb) return false;
    if (await isEnabled()) return false;
    if ((await _storage.read(key: _kDeclined)) == '1') return false;
    return _bio.available();
  }

  Future<void> decline() => _storage.write(key: _kDeclined, value: '1');

  /// Turn on: confirm with a biometric prompt, then store the secret.
  Future<bool> enable(String pin, {String reason = 'Confirm to use biometrics to sign in'}) async {
    if (kIsWeb || !await _bio.available()) return false;
    if (!await _bio.authenticate(reason)) return false;
    await _storage.write(key: _kSecret, value: pin);
    await _storage.write(key: _kEnabled, value: '1');
    await _storage.delete(key: _kDeclined);
    return true;
  }

  Future<void> disable() async {
    await _storage.delete(key: _kSecret);
    await _storage.delete(key: _kEnabled);
  }

  /// Keep the stored secret in step after a PIN change.
  Future<void> updateSecret(String pin) async {
    if (await isEnabled()) await _storage.write(key: _kSecret, value: pin);
  }

  /// Prompt and release the secret, or null when cancelled / failed / not enabled.
  Future<String?> unlock({String reason = 'Sign in'}) async {
    if (!await isEnabled()) return null;
    if (!await _bio.authenticate(reason)) return null;
    final s = await _storage.read(key: _kSecret);
    if (s == null || s.isEmpty) {
      await disable();
      return null;
    }
    return s;
  }
}
