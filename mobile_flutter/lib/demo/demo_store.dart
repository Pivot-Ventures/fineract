import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'fake_backend.dart';

const _kDemoState = 'zcs_demo_backend_state';

/// The in-app demo backend, with its registrations and members saved on the device so a demo
/// registration is still there after the app is closed (DEMO builds only).
Future<FakeBackend> demoBackend() async {
  const storage = FlutterSecureStorage();
  Timer? pending;
  late final FakeBackend backend;
  backend = FakeBackend(
    latency: const Duration(milliseconds: 350),
    onChange: () {
      // Coalesce bursts of writes (a registration step makes several requests).
      pending?.cancel();
      pending = Timer(const Duration(milliseconds: 300), () {
        try {
          storage.write(
            key: _kDemoState,
            value: jsonEncode(backend.snapshot(), toEncodable: (_) => null),
          );
        } catch (e) {
          debugPrint('demo state not saved: $e');
        }
      });
    },
  );
  try {
    final raw = await storage.read(key: _kDemoState);
    if (raw != null) backend.restore(Map<String, dynamic>.from(jsonDecode(raw) as Map));
  } catch (e) {
    debugPrint('demo state not restored: $e');
  }
  return backend;
}
