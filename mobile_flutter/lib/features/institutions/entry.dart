import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'institutions_screens.dart';

final List<FeatureEntry> institutionsEntries = [
  FeatureEntry(
    id: 'institutions',
    title: 'Institutions',
    subtitle: 'Groups and organisations you sign for',
    icon: Icons.apartment_rounded,
    section: FeatureSection.groups,
    order: 20,
    builder: (_) => const InstitutionsScreen(),
  ),
  FeatureEntry(
    id: 'approvals',
    title: 'Approvals',
    subtitle: 'Requests waiting for your signature',
    icon: Icons.fact_check_rounded,
    section: FeatureSection.groups,
    order: 30,
    builder: (_) => const ApprovalsScreen(),
  ),
];
