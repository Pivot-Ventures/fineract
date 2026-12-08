import 'children/entry.dart';
import 'content/entry.dart';
import 'dashboard/entry.dart';
import 'documents/entry.dart';
import 'feature_entry.dart';
import 'goals/entry.dart';
import 'institutions/entry.dart';
import 'member_card/entry.dart';
import 'notifications/entry.dart';
import 'payments/entry.dart';
import 'profile/entry.dart';
import 'registration/entry.dart';
import 'support/entry.dart';

/// Every feature's navigation entries, collected for the shell, More and the dashboard.
final List<FeatureEntry> allFeatureEntries = [
  ...paymentsEntries,
  ...dashboardEntries,
  ...documentsEntries,
  ...profileEntries,
  ...notificationsEntries,
  ...contentEntries,
  ...supportEntries,
  ...goalsEntries,
  ...memberCardEntries,
  ...childrenEntries,
  ...institutionsEntries,
  ...registrationEntries,
];

List<FeatureEntry> entriesIn(FeatureSection section, {bool applicant = false}) => allFeatureEntries
    .where((e) => e.section == section && (!applicant || e.applicantVisible))
    .toList()
  ..sort((a, b) => a.order.compareTo(b.order));
