import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'member_card_screen.dart';

final List<FeatureEntry> memberCardEntries = [
  FeatureEntry(
    id: 'member-card',
    title: 'ID card',
    subtitle: 'Digital membership card',
    icon: Icons.badge_rounded,
    section: FeatureSection.dashboard,
    order: 10,
    builder: (_) => const MemberCardScreen(),
  ),
];
