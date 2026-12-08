import 'package:flutter/material.dart';

/// Where a feature shows up in navigation.
enum FeatureSection {
  /// Shortcut tiles on the member dashboard.
  dashboard,

  /// "Money" group in More.
  money,

  /// "Family & groups" group in More (children, institutions).
  groups,

  /// "Account" group in More.
  account,

  /// "Help & information" group in More.
  help,
}

/// One navigable feature. Each feature folder exposes `entry.dart` with a `List<FeatureEntry>`;
/// lib/features/registry.dart collects them for the shell, More and the dashboard.
class FeatureEntry {
  const FeatureEntry({
    required this.id,
    required this.title,
    required this.subtitle,
    required this.icon,
    required this.section,
    required this.builder,
    this.applicantVisible = false,
    this.order = 100,
  });

  final String id;
  final String title;
  final String subtitle;
  final IconData icon;
  final FeatureSection section;

  /// Builds the full screen (with its own Scaffold/AppBar); pushed on the navigator.
  final WidgetBuilder builder;

  /// Also offered to applicants (submitted, not yet active).
  final bool applicantVisible;
  final int order;

  void open(BuildContext context) =>
      Navigator.of(context).push(MaterialPageRoute(builder: builder, settings: RouteSettings(name: id)));
}
