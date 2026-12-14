import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:flutter/foundation.dart';
import '../../api/gateway_api.dart';
import 'notifications_api.dart';

/// Push notifications are OFF unless built with --dart-define=PUSH=true plus the Firebase
/// options below. Without them the app never touches Firebase, so it builds and runs with no
/// google-services.json / GoogleService-Info.plist. See README "Push notifications".
const bool kPushEnabled = bool.fromEnvironment('PUSH');
const _apiKey = String.fromEnvironment('FIREBASE_API_KEY');
const _appIdAndroid = String.fromEnvironment('FIREBASE_APP_ID_ANDROID');
const _appIdIos = String.fromEnvironment('FIREBASE_APP_ID_IOS');
const _senderId = String.fromEnvironment('FIREBASE_SENDER_ID');
const _projectId = String.fromEnvironment('FIREBASE_PROJECT_ID');
const _iosBundleId = String.fromEnvironment('FIREBASE_IOS_BUNDLE_ID');

/// Message to show in-app (foreground push); the shell listens and shows a banner.
final ValueNotifier<RemoteMessageView?> pushInbox = ValueNotifier(null);

class RemoteMessageView {
  RemoteMessageView(this.title, this.body);
  final String title;
  final String body;
}

class PushService {
  static bool _ready = false;

  static bool get supported =>
      kPushEnabled &&
      !kIsWeb &&
      (defaultTargetPlatform == TargetPlatform.android || defaultTargetPlatform == TargetPlatform.iOS) &&
      _apiKey.isNotEmpty &&
      _senderId.isNotEmpty &&
      _projectId.isNotEmpty;

  static FirebaseOptions get _options => FirebaseOptions(
        apiKey: _apiKey,
        appId: defaultTargetPlatform == TargetPlatform.iOS ? _appIdIos : _appIdAndroid,
        messagingSenderId: _senderId,
        projectId: _projectId,
        iosBundleId: _iosBundleId.isEmpty ? null : _iosBundleId,
      );

  /// After sign-in: ask permission, get the FCM token and register it with the gateway.
  /// Never throws; push is a convenience, not a dependency.
  static Future<void> registerAfterSignIn(GatewayApi api) async {
    if (!supported) return;
    try {
      if (!_ready) {
        await Firebase.initializeApp(options: _options);
        FirebaseMessaging.onMessage.listen((m) {
          final n = m.notification;
          if (n != null) pushInbox.value = RemoteMessageView(n.title ?? '', n.body ?? '');
        });
        _ready = true;
      }
      final fm = FirebaseMessaging.instance;
      final perm = await fm.requestPermission();
      if (perm.authorizationStatus == AuthorizationStatus.denied) return;
      final platform = defaultTargetPlatform == TargetPlatform.iOS ? 'ios' : 'android';
      // onRegistered fires with the token now and again whenever it rotates.
      fm.onRegistered.listen((t) => api.registerPushToken(platform: platform, token: t).catchError((_) {}));
      await fm.register();
    } catch (e) {
      debugPrint('push registration skipped: $e');
    }
  }
}
