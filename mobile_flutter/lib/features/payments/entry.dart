import 'package:flutter/material.dart';
import '../../widgets/ui.dart';
import '../feature_entry.dart';
import 'payments_hub_screen.dart';

final List<FeatureEntry> paymentsEntries = [
  FeatureEntry(
    id: 'payments',
    title: 'Payments',
    subtitle: 'Pay fees, buy shares, save; history',
    icon: Icons.payments_rounded,
    section: FeatureSection.money,
    order: 5,
    builder: (_) => const FeatureScaffold(title: 'Payments', body: PaymentsHubScreen()),
  ),
];
