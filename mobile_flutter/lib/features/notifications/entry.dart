import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'preferences_screen.dart';

final List<FeatureEntry> notificationsEntries = [
  FeatureEntry(
    id: 'notification-preferences',
    title: 'Notifications',
    subtitle: 'Reminders and alerts',
    icon: Icons.notifications_active_rounded,
    section: FeatureSection.account,
    order: 40,
    builder: (_) => const NotificationPreferencesScreen(),
  ),
];
