import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'support_screens.dart';

final List<FeatureEntry> supportEntries = [
  FeatureEntry(
    id: 'support',
    title: 'Help & support',
    subtitle: 'Ask a question, track replies',
    icon: Icons.support_agent_rounded,
    section: FeatureSection.help,
    applicantVisible: true,
    order: 20,
    builder: (_) => const SupportScreen(),
  ),
];
