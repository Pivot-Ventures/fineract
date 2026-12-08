import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'content_screens.dart';

final List<FeatureEntry> contentEntries = [
  FeatureEntry(
    id: 'announcements',
    title: 'Announcements',
    subtitle: 'News and new opportunities',
    icon: Icons.campaign_rounded,
    section: FeatureSection.help,
    applicantVisible: true,
    order: 10,
    builder: (_) => const AnnouncementsScreen(),
  ),
  FeatureEntry(
    id: 'education',
    title: 'Learn',
    subtitle: 'Financial education',
    icon: Icons.school_rounded,
    section: FeatureSection.dashboard,
    applicantVisible: true,
    order: 40,
    builder: (_) => const EducationScreen(),
  ),
];
