import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'profile_screens.dart';

final List<FeatureEntry> profileEntries = [
  FeatureEntry(
    id: 'profile-details',
    title: 'My details',
    subtitle: 'Personal details, next of kin, ID',
    icon: Icons.person_rounded,
    section: FeatureSection.account,
    applicantVisible: true,
    order: 10,
    builder: (_) => const ProfileDetailsScreen(),
  ),
  FeatureEntry(
    id: 'security',
    title: 'PIN & security',
    subtitle: 'PIN, biometrics, this device',
    icon: Icons.verified_user_rounded,
    section: FeatureSection.account,
    applicantVisible: true,
    order: 20,
    builder: (_) => const SecurityScreen(),
  ),
];
