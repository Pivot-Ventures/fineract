import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Push tokens and notification preferences (WS-G).
/// POST /v1/devices/push-token {platform:"android"|"ios", token}
/// GET/PUT /v1/notifications/preferences — ASSUMPTION: flat map of booleans, e.g.
///   {"push":true,"sms":true,"email":false,"savingsReminders":true,"subscriptionReminders":true,
///    "announcements":true,"opportunities":true}
/// (also accepted: the same map under "preferences"). Unknown keys are shown with their key name.
extension NotificationsApi on GatewayApi {
  Future<void> registerPushToken({required String platform, required String token}) =>
      request('POST', '/v1/devices/push-token', body: {'platform': platform, 'token': token});

  Future<Map<String, bool>> notificationPreferences() async {
    var m = jMap(await request('GET', '/v1/notifications/preferences'));
    if (m['preferences'] is Map) m = jMap(m['preferences']);
    return {for (final e in m.entries) if (e.value is bool) e.key: e.value as bool};
  }

  Future<void> saveNotificationPreferences(Map<String, bool> prefs) =>
      request('PUT', '/v1/notifications/preferences', body: prefs);
}

const preferenceLabels = {
  'push': ('Push notifications', 'On this phone'),
  'sms': ('SMS', 'Text messages to your phone'),
  'email': ('Email', 'Messages to your email address'),
  'savingsReminders': ('Savings reminders', 'Monthly contribution reminders'),
  'subscriptionReminders': ('Subscription reminders', 'Before your annual subscription is due'),
  'announcements': ('Announcements', 'Scheme news and events'),
  'opportunities': ('New opportunities', 'Savings and investment opportunities'),
  'paymentReceipts': ('Payment confirmations', 'When a payment is received'),
};
