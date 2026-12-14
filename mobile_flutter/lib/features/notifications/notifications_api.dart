import '../../api/gateway_api.dart';
import '../../models/json.dart';

/// Notification preferences: one switch per category × channel.
/// GET /v1/notifications/preferences → {preferences:{category:{sms, whatsapp, push, email}}, categories[],
/// channels[], locked:["security.sms"]}; PUT {preferences:{category:{channel:bool}}} (same shape back).
class NotificationPrefs {
  NotificationPrefs(Map<String, dynamic> m)
      : prefs = {
          for (final e in jMap(m['preferences']).entries)
            e.key: {for (final c in jMap(e.value).entries) if (c.value is bool) c.key: c.value as bool},
        },
        categories = _strings(m['categories']),
        channels = _strings(m['channels']),
        locked = _strings(m['locked']).toSet();

  final Map<String, Map<String, bool>> prefs;
  final List<String> categories;
  final List<String> channels;

  /// "category.channel" switches that cannot be turned off.
  final Set<String> locked;

  static List<String> _strings(Object? v) => v is List ? [for (final x in v) '$x'] : const [];

  List<String> get allCategories => categories.isEmpty ? prefs.keys.toList() : categories;
  List<String> get allChannels => channels.isEmpty ? const ['sms', 'whatsapp', 'push', 'email'] : channels;
  bool isOn(String cat, String ch) => prefs[cat]?[ch] ?? false;
  bool isLocked(String cat, String ch) => locked.contains('$cat.$ch');
}

extension NotificationsApi on GatewayApi {
  /// POST /v1/devices/push-token {platform android|ios|web, token (>= 20 chars)}.
  Future<void> registerPushToken({required String platform, required String token}) =>
      request('POST', '/v1/devices/push-token', body: {'platform': platform, 'token': token});

  /// DELETE /v1/devices/push-token {token}: stop pushes to this phone (e.g. on unlink).
  Future<void> deletePushToken(String token) => request('DELETE', '/v1/devices/push-token', body: {'token': token});

  Future<NotificationPrefs> notificationPreferences() async =>
      NotificationPrefs(jMap(await request('GET', '/v1/notifications/preferences')));

  /// Sends only the switch that changed.
  Future<NotificationPrefs> setNotificationPreference(String category, String channel, bool on) async =>
      NotificationPrefs(jMap(await request('PUT', '/v1/notifications/preferences', body: {
        'preferences': {
          category: {channel: on},
        },
      })));
}

const categoryLabels = {
  'transactions': ('Transactions', 'Deposits, withdrawals and transfers'),
  'payments': ('Payments', 'When a payment is received or fails'),
  'reminders': ('Reminders', 'Subscription and monthly savings reminders'),
  'goals': ('Savings goals', 'Progress and goals reached'),
  'announcements': ('Announcements', 'Scheme news and events'),
  'opportunities': ('Opportunities', 'Savings and investment opportunities'),
  'education': ('Learning', 'New financial education lessons'),
  'support': ('Support', 'Replies to your enquiries'),
  'security': ('Security', 'Sign-ins, PIN and device changes'),
};

const channelLabels = {'sms': 'SMS', 'whatsapp': 'WhatsApp', 'push': 'Push', 'email': 'Email'};
