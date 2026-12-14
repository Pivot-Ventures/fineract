import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:local_auth/local_auth.dart';
import 'package:pivosacc/auth/biometric.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/state/app_state.dart';
import 'helpers.dart';

/// Mock of the local_auth plugin class itself (so LocalAuthBiometrics is exercised too).
class MockLocalAuth implements LocalAuthentication {
  bool supported = true, canCheck = true, pass = true, throwOnAuth = false;
  List<BiometricType> enrolled = [BiometricType.fingerprint];
  int prompts = 0;
  @override
  Future<bool> isDeviceSupported() async => supported;
  @override
  Future<bool> get canCheckBiometrics async => canCheck;
  @override
  Future<List<BiometricType>> getAvailableBiometrics() async => enrolled;
  @override
  Future<bool> authenticate({
    required String localizedReason,
    Iterable<dynamic> authMessages = const [],
    bool biometricOnly = false,
    bool sensitiveTransaction = true,
    bool persistAcrossBackgrounding = false,
  }) async {
    prompts++;
    if (throwOnAuth) throw PlatformException(code: 'NotAvailable');
    return pass;
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}

/// Activate the demo member on this device with PIN 1357, then lock.
Future<(AppState, FakeBackend, MockLocalAuth)> activated() async {
  final local = MockLocalAuth();
  FakeBiometrics? none;
  final (state, fake) = await makeState(bio: none);
  // Rebuild with the local_auth-backed authenticator.
  final s2 = AppState(api: state.api, biometrics: LocalAuthBiometrics(local));
  await s2.init();
  await s2.activate(memberNo: '000000001', code: FakeBackend.activationCode, pin: '1357');
  s2.lock();
  return (s2, fake, local);
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('LocalAuthBiometrics.available needs support, permission and an enrolled biometric', () async {
    final l = MockLocalAuth();
    final b = LocalAuthBiometrics(l);
    expect(await b.available(), isTrue);
    l.enrolled = [];
    expect(await b.available(), isFalse);
    l
      ..enrolled = [BiometricType.face]
      ..supported = false;
    expect(await b.available(), isFalse);
    l
      ..supported = true
      ..throwOnAuth = true;
    expect(await b.authenticate('x'), isFalse, reason: 'platform errors count as a failed prompt');
  });

  test('offer once after PIN sign-in; declining stops the offer', () async {
    final (s, _, _) = await activated();
    await s.unlock('1357');
    expect(await s.shouldOfferBiometrics(), isTrue);
    await s.declineBiometrics();
    expect(await s.shouldOfferBiometrics(), isFalse);
  });

  test('no offer when the device has no biometrics', () async {
    final (s, _, local) = await activated();
    local.enrolled = [];
    await s.unlock('1357');
    expect(await s.shouldOfferBiometrics(), isFalse);
    expect(await s.enableBiometrics('1357'), isFalse);
    expect(s.biometricEnabled, isFalse);
  });

  test('enable requires a passing prompt; then biometric unlock signs in', () async {
    final (s, _, local) = await activated();
    await s.unlock('1357');
    local.pass = false;
    expect(await s.enableBiometrics('1357'), isFalse);
    expect(s.biometricEnabled, isFalse);

    local.pass = true;
    expect(await s.enableBiometrics('1357'), isTrue);
    expect(s.biometricEnabled, isTrue);
    expect(await s.shouldOfferBiometrics(), isFalse, reason: 'already on');

    s.lock();
    expect(s.phase, AuthPhase.locked);
    expect(await s.unlockWithBiometrics(), isTrue);
    expect(s.phase, AuthPhase.unlocked);
  });

  test('cancelled prompt keeps the app locked and biometrics on', () async {
    final (s, _, local) = await activated();
    await s.unlock('1357');
    await s.enableBiometrics('1357');
    s.lock();
    local.pass = false;
    expect(await s.unlockWithBiometrics(), isFalse);
    expect(s.phase, AuthPhase.locked);
    expect(s.biometricEnabled, isTrue);
  });

  test('PIN changed elsewhere: the stored secret is rejected and biometrics switch off', () async {
    final (s, fake, _) = await activated();
    await s.unlock('1357');
    await s.enableBiometrics('1357');
    s.lock();
    fake.members['000000001']!['pin'] = '2468'; // changed at the branch
    await expectLater(s.unlockWithBiometrics(), throwsA(anything));
    expect(s.biometricEnabled, isFalse);
    expect(s.phase, AuthPhase.locked);
  });

  test('changing the PIN in the app keeps biometric unlock working', () async {
    final (s, _, _) = await activated();
    await s.unlock('1357');
    await s.enableBiometrics('1357');
    await s.changePin('1357', '2580');
    s.lock();
    expect(await s.unlockWithBiometrics(), isTrue);
  });

  test('forgetting the device wipes the biometric secret', () async {
    final (s, _, _) = await activated();
    await s.unlock('1357');
    await s.enableBiometrics('1357');
    await s.forgetDevice();
    expect(s.biometricEnabled, isFalse);
    expect(await s.vault.isEnabled(), isFalse);
    expect(s.phase, AuthPhase.needsActivation);
  });
}
