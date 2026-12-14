import 'package:flutter/material.dart';
import '../feature_entry.dart';
import 'children_screens.dart';

final List<FeatureEntry> childrenEntries = [
  FeatureEntry(
    id: 'children',
    title: 'Children',
    subtitle: 'Child savings and shares',
    icon: Icons.child_care_rounded,
    section: FeatureSection.groups,
    order: 10,
    builder: (_) => const ChildrenScreen(),
  ),
];
