import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pivosacc/api/gateway_api.dart';
import 'package:pivosacc/auth/biometric.dart';
import 'package:pivosacc/demo/fake_backend.dart';
import 'package:pivosacc/state/app_state.dart';
import 'package:pivosacc/theme.dart';
import 'package:provider/provider.dart';

class FakeBiometrics implements BiometricAuthenticator {
  FakeBiometrics({this.isAvailable = true, this.pass = true});
  bool isAvailable;
  bool pass;
  int prompts = 0;
  @override
  Future<bool> available() async => isAvailable;
  @override
  Future<bool> authenticate(String reason) async {
    prompts++;
    return pass;
  }
}

/// AppState wired to a fresh [FakeBackend] and in-memory secure storage.
Future<(AppState, FakeBackend)> makeState({FakeBackend? backend, FakeBiometrics? bio, Map<String, String> stored = const {}}) async {
  FlutterSecureStorage.setMockInitialValues(Map.of(stored));
  final fake = backend ?? FakeBackend();
  final state = AppState(
    api: GatewayApi(baseUrl: 'https://test.invalid/mobile/api', client: fake.client()),
    biometrics: bio ?? FakeBiometrics(isAvailable: false),
  );
  await state.init();
  return (state, fake);
}

Widget wrap(AppState state, Widget child) => ChangeNotifierProvider.value(
      value: state,
      child: MaterialApp(theme: buildAppTheme(), home: child),
    );

/// Pump frames for [d] of fake time (lets timers and fake HTTP futures run).
Future<void> settle(WidgetTester t, [Duration d = const Duration(milliseconds: 200)]) async {
  for (var i = 0; i < 10; i++) {
    await t.pump(d ~/ 10);
  }
  await t.pump();
}

/// A tall phone-sized surface so long forms are fully built without scrolling.
void tallView(WidgetTester t) {
  t.view.physicalSize = const Size(480, 2400);
  t.view.devicePixelRatio = 1;
  addTearDown(t.view.reset);
}
