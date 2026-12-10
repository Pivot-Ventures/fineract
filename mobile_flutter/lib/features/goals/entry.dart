import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'goals_screen.dart';

final List<FeatureEntry> goalsEntries = [
  FeatureEntry(
    id: 'goals',
    title: 'Goals',
    subtitle: 'Savings goals and progress',
    icon: Icons.flag_rounded,
    section: FeatureSection.dashboard,
    order: 20,
    builder: (_) => const GoalsScreen(),
  ),
];
