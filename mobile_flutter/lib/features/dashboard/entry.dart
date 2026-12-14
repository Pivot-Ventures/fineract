import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'dashboard_screens.dart';

final List<FeatureEntry> dashboardEntries = [
  FeatureEntry(
    id: 'savings',
    title: 'My savings',
    subtitle: 'Balance, monthly progress, history',
    icon: Icons.savings_rounded,
    section: FeatureSection.money,
    order: 10,
    builder: (_) => const SavingsScreen(),
  ),
  FeatureEntry(
    id: 'shares',
    title: 'My shares',
    subtitle: 'Share capital and history',
    icon: Icons.pie_chart_rounded,
    section: FeatureSection.money,
    order: 20,
    builder: (_) => const SharesScreen(),
  ),
  FeatureEntry(
    id: 'obligations',
    title: 'Membership payments',
    subtitle: 'Joining fee and subscription',
    icon: Icons.event_repeat_rounded,
    section: FeatureSection.money,
    order: 30,
    builder: (_) => const ObligationsScreen(),
  ),
];
